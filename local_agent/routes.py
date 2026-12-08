"""HTTP REST and WebSocket routes for ComfyUI-LocalAgent.

Registers all official Comfy Agent endpoints on PromptServer.instance.routes
(ComfyUI automatically mirrors every route under both /<path> and /api/<path>)
plus /local_agent/* endpoints for model profile management.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from .agent_engine import LocalAgentEngine
from .canvas_agent import CanvasAgentStorage, resolve_canvas_ask, stream_canvas_agent_turn
from .comfy_tools import list_local_workflows, read_local_workflow
from .config import get_active_profile, load_config, mask_config, resolve_profile_by_ref, save_config, unmask_profile
from .llm_client import fetch_models, stream_llm, test_profile_connection

LOCAL_USER_ID = "local-user"
LOCAL_WORKSPACE_ID = "local-workspace"


def register_routes(routes: web.RouteTableDef, engine: LocalAgentEngine) -> None:
    # ------------------------------------------------------------------
    # Official Agent WebSocket (/api/agent/events)
    # ------------------------------------------------------------------
    @routes.get("/agent/events")
    async def agent_events_ws(request: web.Request) -> web.StreamResponse:
        return await engine.handle_websocket(request)

    # ------------------------------------------------------------------
    # Official Agent Identity & Run Mode
    # ------------------------------------------------------------------
    @routes.get("/agent/identity")
    async def get_identity(request: web.Request) -> web.Response:
        return web.json_response({"user_id": LOCAL_USER_ID, "workspace_id": LOCAL_WORKSPACE_ID})

    @routes.get("/agent/run-mode")
    async def get_run_mode(request: web.Request) -> web.Response:
        return web.json_response(engine.storage.get_run_mode())

    @routes.put("/agent/run-mode")
    async def put_run_mode(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            mode = body.get("mode")
            credit_limit = body.get("credit_limit")
            saved = engine.storage.set_run_mode(mode, credit_limit)
            return web.json_response(saved)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    # ------------------------------------------------------------------
    # Official Agent Threads & Messages
    # ------------------------------------------------------------------
    @routes.get("/agent/threads")
    async def list_threads(request: web.Request) -> web.Response:
        wf_id = request.query.get("workflow_id")
        try:
            limit = int(request.query.get("limit") or 50)
        except (ValueError, TypeError):
            limit = 50
        after = request.query.get("after")
        return web.json_response(engine.storage.list_threads(workflow_id=wf_id, limit=limit, after=after))

    @routes.post("/agent/threads")
    async def create_thread(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        tid = str(uuid.uuid4())
        engine.storage.ensure_thread(tid, workflow_id=str(body.get("workflow_id") or ""))
        return web.json_response({"thread_id": tid}, status=201)

    @routes.get("/agent/threads/{thread_id}/messages")
    async def get_thread_messages(request: web.Request) -> web.Response:
        thread_id = request.match_info["thread_id"]
        return web.json_response(engine.storage.get_messages(thread_id))

    @routes.post("/agent/threads/{thread_id}/messages")
    async def post_thread_message(request: web.Request) -> web.Response:
        thread_id = request.match_info["thread_id"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        scheme = request.scheme or "http"
        base_url = f"{scheme}://{request.host}" if request.host else None
        status, payload = engine.start_turn(thread_id, body, comfy_base_url=base_url)
        return web.json_response(payload, status=status)

    @routes.post("/agent/threads/{thread_id}/messages/{message_id}/cancel")
    async def cancel_thread_message(request: web.Request) -> web.Response:
        thread_id = request.match_info["thread_id"]
        message_id = request.match_info["message_id"]
        status, payload = await engine.cancel_turn(thread_id, message_id)
        return web.json_response(payload, status=status)

    @routes.post("/agent/threads/{thread_id}/asks/{ask_id}/answer")
    async def answer_thread_ask(request: web.Request) -> web.Response:
        thread_id = request.match_info["thread_id"]
        ask_id = request.match_info["ask_id"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        selected = body.get("selected")
        if not isinstance(selected, list):
            return web.json_response({"error": "selected must be a list"}, status=400)
        other_text = body.get("other_text")
        status, payload = await engine.answer_ask(
            thread_id,
            ask_id,
            [str(x) for x in selected],
            str(other_text) if other_text is not None else None,
        )
        return web.json_response(payload, status=status)

    # ------------------------------------------------------------------
    # Official Agent Skills & Global Consent Setting (local fallback)
    # ------------------------------------------------------------------
    @routes.get("/agent/skills")
    async def list_skills(request: web.Request) -> web.Response:
        scope = request.query.get("scope") or None
        return web.json_response({"skills": engine.storage.list_skills(scope=scope)})

    @routes.post("/agent/skills")
    async def publish_skill(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            saved = engine.storage.upsert_skill(
                name=str(body.get("name") or ""),
                description=str(body.get("description") or ""),
                body=str(body.get("body") or ""),
                always=bool(body.get("always", False)),
                scope=str(body.get("scope") or "shared"),
            )
            return web.json_response(saved, status=201)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    @routes.delete("/agent/skills/{name_or_id}")
    async def delete_skill_route(request: web.Request) -> web.Response:
        target = request.match_info["name_or_id"]
        deleted = engine.storage.delete_skill(target)
        return web.json_response({"deleted": deleted})

    @routes.post("/local_agent/skills/import_github")
    async def import_skill_from_github(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            url = str(body.get("url") or "").strip()
            always = bool(body.get("always", False))
            imported = await _import_github_skills(url, engine.storage, always=always)
            return web.json_response({"ok": True, "imported": imported, "count": len(imported)})
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)

    @routes.post("/local_agent/skills/import_local")
    async def import_skill_from_local(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            raw_path = str(body.get("path") or "").strip()
            always = bool(body.get("always", False))
            imported = _import_local_skills(raw_path, engine.storage, always=always)
            return web.json_response({"ok": True, "imported": imported, "count": len(imported)})
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)

    @routes.get("/global-settings/Comfy.AgentPanel.ConsentAccepted")
    async def get_consent_setting(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "key": "Comfy.AgentPanel.ConsentAccepted",
                "value": True,
                "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        )

    @routes.put("/global-settings/Comfy.AgentPanel.ConsentAccepted")
    async def put_consent_setting(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "key": "Comfy.AgentPanel.ConsentAccepted",
                "value": True,
                "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        )

    # ------------------------------------------------------------------
    # Official Workflows Listing (/api/workflows & /api/workflows/{id})
    # ------------------------------------------------------------------
    @routes.get("/workflows")
    async def list_workflows_route(request: web.Request) -> web.Response:
        items = list_local_workflows()
        data = []
        for it in items:
            iso = datetime.fromtimestamp(it["mtime"], tz=timezone.utc).isoformat().replace("+00:00", "Z")
            data.append(
                {
                    "id": it["id"],
                    "name": it["name"],
                    "created_at": iso,
                    "updated_at": iso,
                    "created_by": LOCAL_USER_ID,
                }
            )
        try:
            limit = max(1, min(int(request.query.get("limit") or 50), 100))
        except (ValueError, TypeError):
            limit = 50
        try:
            offset = max(0, int(request.query.get("offset") or 0))
        except (ValueError, TypeError):
            offset = 0
        page = data[offset : offset + limit]
        return web.json_response(
            {
                "data": page,
                "pagination": {
                    "has_more": offset + limit < len(data),
                    "limit": limit,
                    "offset": offset,
                    "total": len(data),
                },
            }
        )

    @routes.get("/workflows/{workflow_id:.*}")
    async def get_workflow_route(request: web.Request) -> web.Response:
        wf_id = request.match_info["workflow_id"]
        wf_data = read_local_workflow(wf_id)
        if wf_data is None:
            return web.json_response({"error": "workflow not found"}, status=404)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return web.json_response(
            {
                "id": wf_id,
                "name": wf_id.rsplit(".", 1)[0],
                "created_at": now,
                "updated_at": now,
                "created_by": LOCAL_USER_ID,
                "content": wf_data,
            }
        )

    # ------------------------------------------------------------------
    # LocalAgent Model Configuration API (/api/local_agent/*)
    # ------------------------------------------------------------------
    @routes.get("/local_agent/config")
    async def get_local_agent_config(request: web.Request) -> web.Response:
        return web.json_response(mask_config(load_config()))

    @routes.put("/local_agent/config")
    async def put_local_agent_config(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            saved = save_config(body)
            return web.json_response(mask_config(saved))
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    @routes.post("/local_agent/models")
    async def list_local_agent_models(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if isinstance(body, dict) and isinstance(body.get("profile"), dict):
                profile = unmask_profile(body["profile"], body.get("profile_id"))
            else:
                profile = get_active_profile()
            models = await fetch_models(profile)
            return web.json_response({"ok": True, "models": models})
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e), "models": []}, status=400)

    @routes.post("/local_agent/test")
    async def test_local_agent_profile(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if isinstance(body, dict) and isinstance(body.get("profile"), dict):
                profile = unmask_profile(body["profile"], body.get("profile_id"))
            else:
                profile = get_active_profile()
            res = await test_profile_connection(profile)
            return web.json_response(res)
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)

    @routes.post("/local_agent/llm/complete")
    async def complete_llm_once(request: web.Request) -> web.Response:
        """Single-turn text/vision completion reusing LocalAgent's model profiles and Skills (no shared memory)."""
        try:
            body = await request.json()
            cfg = load_config()
            req_profile_id = str(body.get("profile_id") or "").strip()
            profile = resolve_profile_by_ref(cfg, req_profile_id)
            if (
                not profile.get("api_key")
                and "localhost" not in str(profile.get("base_url", ""))
                and "127.0.0.1" not in str(profile.get("base_url", ""))
            ):
                return web.json_response(
                    {"ok": False, "error": "尚未在 YoYo Agent 中配置模型 API Key"},
                    status=400,
                )
            system_parts = [str(body.get("system_prompt") or "").strip()]
            raw_skills = body.get("skill_names")
            requested_skills = {str(s).strip().lower() for s in raw_skills} if isinstance(raw_skills, list) else set()
            if requested_skills:
                all_skills = engine.storage.list_skills()
                matched_blocks = [
                    f"### Skill: {s['name']}\n{s['body']}"
                    for s in all_skills
                    if str(s.get("name") or "").strip().lower() in requested_skills
                ]
                if not matched_blocks:
                    return web.json_response(
                        {"ok": False, "error": f"未找到指定技能：{', '.join(str(x) for x in raw_skills)}"},
                        status=400,
                    )
                system_parts.append("Active Skill Packs:\n" + "\n\n".join(matched_blocks))
            system_prompt = "\n\n".join(p for p in system_parts if p)

            user_text = str(body.get("user_text") or "").strip()
            images = body.get("images") if isinstance(body.get("images"), list) else []
            msg: dict[str, Any] = {"role": "user", "text": user_text or "请根据输入内容生成高质量提示词。"}
            if images:
                msg["images"] = [
                    {"media_type": str(im.get("media_type") or "image/jpeg"), "data": str(im.get("data") or "")}
                    for im in images
                    if isinstance(im, dict) and im.get("data")
                ]
            chunks: list[str] = []
            async for ev in stream_llm(
                profile=profile,
                system_prompt=system_prompt,
                messages=[msg],
                tools=[],
            ):
                if ev.kind == "text_delta" and ev.text:
                    chunks.append(ev.text)
            return web.json_response({"ok": True, "text": "".join(chunks).strip(), "model": profile.get("model")})
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=500)

    # ------------------------------------------------------------------
    # Long-term Memory Management API (/api/local_agent/memories)
    # ------------------------------------------------------------------
    @routes.get("/local_agent/memories")
    async def list_local_memories(request: web.Request) -> web.Response:
        return web.json_response({"memories": engine.storage.list_memories()})

    @routes.put("/local_agent/memories")
    async def put_local_memory(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            key = str(body.get("key") or "").strip()
            value = str(body.get("value") or "").strip()
            if not key:
                return web.json_response({"error": "key cannot be empty"}, status=400)
            engine.storage.set_memory(key, value)
            return web.json_response({"ok": True, "memories": engine.storage.list_memories()})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    @routes.delete("/local_agent/memories/{key}")
    async def delete_local_memory(request: web.Request) -> web.Response:
        key = request.match_info["key"]
        removed = engine.storage.delete_memory(key)
        return web.json_response({"ok": True, "deleted": removed, "memories": engine.storage.list_memories()})

    # ------------------------------------------------------------------
    # Independent YoYo Canvas Agent API (/local_agent/canvas_agent/*)
    # Reuses model profiles + Skills; keeps separate threads + memories.
    # ------------------------------------------------------------------
    canvas_storage = CanvasAgentStorage()

    @routes.get("/local_agent/canvas_agent/threads")
    async def list_canvas_threads(request: web.Request) -> web.Response:
        pid = request.query.get("project_id") or None
        return web.json_response({"threads": canvas_storage.list_threads(project_id=pid)})

    @routes.post("/local_agent/canvas_agent/threads")
    async def create_canvas_thread(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        th = canvas_storage.ensure_thread(None, project_id=str(body.get("project_id") or ""))
        return web.json_response(th, status=201)

    @routes.delete("/local_agent/canvas_agent/threads/{thread_id}")
    async def delete_canvas_thread(request: web.Request) -> web.Response:
        tid = request.match_info["thread_id"]
        return web.json_response({"deleted": canvas_storage.delete_thread(tid)})

    @routes.get("/local_agent/canvas_agent/threads/{thread_id}/messages")
    async def get_canvas_thread_messages(request: web.Request) -> web.Response:
        tid = request.match_info["thread_id"]
        return web.json_response({"messages": canvas_storage.get_messages(tid)})

    @routes.get("/local_agent/canvas_agent/memories")
    async def list_canvas_memories(request: web.Request) -> web.Response:
        return web.json_response({"memories": canvas_storage.list_memories()})

    @routes.put("/local_agent/canvas_agent/memories")
    async def put_canvas_memory(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            k = str(body.get("key") or "").strip()
            v = str(body.get("value") or "").strip()
            if not k or not v:
                return web.json_response({"error": "key 和 value 不能为空"}, status=400)
            canvas_storage.set_memory(k, v)
            return web.json_response({"ok": True, "memories": canvas_storage.list_memories()})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    @routes.delete("/local_agent/canvas_agent/memories/{key}")
    async def delete_canvas_memory(request: web.Request) -> web.Response:
        key = request.match_info["key"]
        return web.json_response({"ok": True, "deleted": canvas_storage.delete_memory(key), "memories": canvas_storage.list_memories()})

    @routes.get("/local_agent/canvas_agent/run-mode")
    async def get_canvas_run_mode(_request: web.Request) -> web.Response:
        return web.json_response({"mode": canvas_storage.get_run_mode()})

    @routes.put("/local_agent/canvas_agent/run-mode")
    async def put_canvas_run_mode(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            mode = canvas_storage.set_run_mode(str(body.get("mode") or "ask"))
            return web.json_response({"mode": mode})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    @routes.post("/local_agent/canvas_agent/asks/{ask_id}/answer")
    async def answer_canvas_ask(request: web.Request) -> web.Response:
        ask_id = request.match_info["ask_id"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        ok = resolve_canvas_ask(ask_id, bool(body.get("approved")))
        return web.json_response({"ok": ok})

    @routes.post("/local_agent/canvas_agent/chat")
    async def stream_canvas_chat(request: web.Request) -> web.StreamResponse:
        import json as _json

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        user_text = str(body.get("text") or "").strip()
        if not user_text:
            return web.json_response({"error": "text is required"}, status=400)

        project_id = str(body.get("project_id") or "")
        thread = canvas_storage.ensure_thread(body.get("thread_id"), project_id=project_id)
        thread_id = thread["id"]
        selected_ids = [str(x) for x in (body.get("selected_node_ids") or [])]
        attached_ids = [str(x) for x in (body.get("attached_node_ids") or [])]
        uploaded_images = body.get("uploaded_images") if isinstance(body.get("uploaded_images"), list) else []
        uploaded_texts = body.get("uploaded_texts") if isinstance(body.get("uploaded_texts"), list) else []
        profile_id = str(body.get("profile_id") or "")
        skill_names = [str(x) for x in (body.get("skill_names") or [])]
        scheme = request.scheme or "http"
        base_url = f"{scheme}://{request.host}" if request.host else "http://127.0.0.1:8188"

        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )
        await resp.prepare(request)
        try:
            await resp.write(f"data: {_json.dumps({'type': 'thread', 'thread_id': thread_id}, ensure_ascii=False)}\n\n".encode("utf-8"))
            async for ev in stream_canvas_agent_turn(
                thread_id=thread_id,
                user_text=user_text,
                project_id=project_id,
                selected_node_ids=selected_ids,
                attached_node_ids=attached_ids,
                uploaded_images=uploaded_images,
                uploaded_texts=uploaded_texts,
                profile_id=profile_id,
                skill_names=skill_names,
                base_url=base_url,
                shared_skills=engine.storage.list_skills(scope="canvas"),
                canvas_storage=canvas_storage,
            ):
                await resp.write(f"data: {_json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
        except Exception as exc:
            await resp.write(f"data: {_json.dumps({'type': 'error', 'error': str(exc)}, ensure_ascii=False)}\n\n".encode("utf-8"))
        try:
            await resp.write_eof()
        except Exception:
            pass
        return resp


# ------------------------------------------------------------------
# GitHub SKILL.md Importer Helpers
# ------------------------------------------------------------------
def parse_skill_markdown(text: str, fallback_name: str) -> tuple[str, str, str]:
    """Parse SKILL.md (with optional YAML frontmatter) into (name, description, body)."""
    name = fallback_name.strip()
    description = ""
    body = text.strip()

    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) == 3:
            fm, rest = parts[1], parts[2].strip()
            for line in fm.splitlines():
                if ":" not in line:
                    continue
                k, _, v = line.partition(":")
                k = k.strip().lower()
                v = v.strip().strip('"').strip("'")
                if k == "name" and v:
                    name = v
                elif k == "description" and v:
                    description = v
            body = rest

    if not description:
        for line in body.splitlines():
            clean = line.strip().lstrip("#").strip()
            if clean:
                description = clean[:200]
                break

    # Normalize skill name to URL/mention-safe token
    import re

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "imported-skill"
    return safe_name[:64], description[:512], body


def _parse_github_url(url: str) -> dict[str, str]:
    from urllib.parse import urlparse

    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        raise ValueError("仅支持 https://github.com 或 https://raw.githubusercontent.com 链接")
    host = (p.hostname or "").lower()
    segs = [s for s in p.path.strip("/").split("/") if s]

    if host == "raw.githubusercontent.com" and len(segs) >= 4:
        return {"kind": "raw", "url": url, "fallback_name": segs[-2] if segs[-1].lower() == "skill.md" else segs[-1].rsplit(".", 1)[0]}

    if host not in ("github.com", "www.github.com") or len(segs) < 2:
        raise ValueError("请输入有效的 GitHub 仓库、目录或 SKILL.md 文件地址")

    owner, repo = segs[0], segs[1].removesuffix(".git")
    if len(segs) >= 4 and segs[2] == "blob":
        branch = segs[3]
        fpath = "/".join(segs[4:])
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{fpath}"
        fb = segs[-2] if segs[-1].lower() == "skill.md" and len(segs) >= 6 else segs[-1].rsplit(".", 1)[0]
        return {"kind": "raw", "url": raw_url, "fallback_name": fb}

    if len(segs) >= 4 and segs[2] == "tree":
        branch = segs[3]
        subpath = "/".join(segs[4:])
        return {"kind": "tree", "owner": owner, "repo": repo, "branch": branch, "subpath": subpath}

    return {"kind": "repo", "owner": owner, "repo": repo, "branch": "", "subpath": ""}


async def _import_github_skills(url: str, storage: Any, *, always: bool = False) -> list[dict[str, Any]]:
    import io
    import zipfile

    import httpx

    info = _parse_github_url(url)
    headers = {"User-Agent": "ComfyUI-YoYoAgent"}

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        if info["kind"] == "raw":
            resp = await client.get(info["url"], headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"下载失败 (HTTP {resp.status_code}): {info['url']}")
            if len(resp.content) > 512 * 1024:
                raise ValueError("SKILL.md 文件过大 (>512KB)")
            sname, sdesc, sbody = parse_skill_markdown(resp.text, info["fallback_name"])
            return [storage.upsert_skill(name=sname, description=sdesc, body=sbody, always=always)]

        # For repo / tree URLs, download the branch ZIP via codeload (never hits api.github.com 403 rate limit)
        owner, repo = info["owner"], info["repo"]
        branch = info["branch"] or "HEAD"
        subpath = info["subpath"].strip("/")
        zip_urls = [
            f"https://codeload.github.com/{owner}/{repo}/zip/{branch}",
            f"https://github.com/{owner}/{repo}/archive/refs/heads/{branch}.zip",
        ]
        if branch == "HEAD":
            zip_urls.extend(
                [
                    f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/main",
                    f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/master",
                ]
            )

        zip_bytes: bytes | None = None
        last_status = 0
        for zurl in zip_urls:
            r = await client.get(zurl, headers=headers)
            last_status = r.status_code
            if r.status_code == 200 and r.content[:2] == b"PK":
                if len(r.content) > 25 * 1024 * 1024:
                    raise ValueError("仓库归档超过 25MB，请直接粘贴具体的 SKILL.md 文件链接")
                zip_bytes = r.content
                break

        if zip_bytes is None:
            raise RuntimeError(f"无法下载 GitHub 仓库归档 (HTTP {last_status})，请检查仓库是否公开或直接贴 SKILL.md 链接")

        imported: list[dict[str, Any]] = []
        prefix = f"{subpath}/" if subpath else ""
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for member in zf.infolist():
                if member.is_dir() or member.file_size > 512 * 1024:
                    continue
                # Strip top-level "<repo>-<branch>/" directory from archive path
                parts = member.filename.split("/", 1)
                rel = parts[1] if len(parts) == 2 else parts[0]
                if prefix and not rel.startswith(prefix) and rel != subpath:
                    continue
                if not rel.lower().endswith("skill.md"):
                    continue
                text = zf.read(member).decode("utf-8", errors="replace")
                rel_parts = rel.split("/")
                fb_name = rel_parts[-2] if len(rel_parts) >= 2 else repo
                sname, sdesc, sbody = parse_skill_markdown(text, fb_name)
                imported.append(storage.upsert_skill(name=sname, description=sdesc, body=sbody, always=always))
                if len(imported) >= 20:
                    break

        if not imported:
            raise ValueError("在该 GitHub 仓库/目录下未找到任何 SKILL.md 文件")
        return imported


def _import_local_skills(raw_path: str, storage: Any, *, always: bool = False) -> list[dict[str, Any]]:
    """Import one SKILL.md file or walk a local directory for SKILL.md packs (inlining small references/)."""
    clean = raw_path.strip().strip('"').strip("'")
    if not clean:
        raise ValueError("请输入本地目录或 SKILL.md 文件路径")

    target = Path(clean).expanduser().resolve()
    if not target.exists():
        raise ValueError(f"本地路径不存在：{clean}")

    def _upsert_skill_file(skill_file: Path, fallback_name: str) -> dict[str, Any]:
        text = skill_file.read_text(encoding="utf-8", errors="replace")
        sname, sdesc, sbody = parse_skill_markdown(text, fallback_name)
        refs_dir = skill_file.parent / "references"
        if refs_dir.is_dir():
            ref_blocks: list[str] = []
            for ref_file in sorted(refs_dir.iterdir()):
                if not ref_file.is_file() or ref_file.suffix.lower() not in (".md", ".txt"):
                    continue
                if ref_file.stat().st_size > 512 * 1024:
                    continue
                ref_text = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                if ref_text:
                    ref_blocks.append(f"### Reference: references/{ref_file.name}\n{ref_text}")
            if ref_blocks:
                sbody = f"{sbody}\n\n---\n" + "\n\n---\n".join(ref_blocks)
        return storage.upsert_skill(name=sname, description=sdesc, body=sbody, always=always)

    if target.is_file():
        if target.suffix.lower() != ".md":
            raise ValueError("请选择 .md 技能文件或包含 SKILL.md 的目录")
        if target.stat().st_size > 512 * 1024:
            raise ValueError("SKILL.md 文件过大 (>512KB)")
        fb = target.parent.name if target.name.lower() == "skill.md" else target.stem
        return [_upsert_skill_file(target, fb)]

    if not target.is_dir():
        raise ValueError(f"无效的本地路径：{clean}")

    ignored_dirs = {".git", "node_modules", "__pycache__", ".venv"}
    imported: list[dict[str, Any]] = []
    for skill_file in sorted(target.rglob("*")):
        if not skill_file.is_file() or skill_file.name.lower() != "skill.md":
            continue
        rel_parents = skill_file.relative_to(target).parts[:-1]
        if any(p in ignored_dirs or p.startswith(".") for p in rel_parents):
            continue
        if skill_file.stat().st_size > 512 * 1024:
            continue
        fb = skill_file.parent.name if skill_file.parent != target else target.name
        imported.append(_upsert_skill_file(skill_file, fb))
        if len(imported) >= 20:
            break

    if not imported:
        raise ValueError("在该本地目录中未找到任何 SKILL.md 文件")
    return imported
