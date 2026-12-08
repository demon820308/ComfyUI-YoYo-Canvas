"""Independent YoYo Canvas Agent backend living inside ComfyUI-LocalAgent.

Reuses LocalAgent's model profiles (config.json) and Skills (local_agent.db),
while keeping completely separate chat threads, memories, system prompt, and
canvas tools in data/canvas_agent.db so ComfyUI Agent and Canvas Agent never mix.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator

import httpx

from .config import DATA_DIR, get_active_profile, load_config
from .llm_client import ToolCallChunk, stream_llm

CANVAS_DB_PATH = Path(DATA_DIR) / "canvas_agent.db"

CANVAS_SYSTEM_PROMPT = (
    "你是 YoYo 画布专属 AI 创作助手（YoYo Agent · 画布模式）。\n"
    "你的职责是协助用户在 YoYo 无限画布中进行视觉创作、看图反推提示词、编写/润色分镜提示词、"
    "挑选并配置本地 ComfyUI 工作流节点、串联图片/文本/视频节点，以及在用户允许时触发运行。\n"
    "规则：\n"
    "1. 需要了解画布内容时先调用 canvas_get_state；需要看图片内容时调用 canvas_read_image。\n"
    "2. 修改画布（新建/更新/连线）后，用简洁中文汇报做了什么。\n"
    "3. 除非用户明确要求运行，不要擅自调用 canvas_run_node。\n"
    "4. 可以使用 canvas_save_memory 记住用户在画布创作中的偏好（与 ComfyUI 底层编辑记忆独立）。"
)

CANVAS_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "canvas_get_state",
        "description": "Inspect the active YoYo Canvas project: returns all nodes (#seq, id, type, title, prompt, content, status, x, y), edges, and currently selected node IDs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Optional project ID (defaults to active canvas project)."}
            },
        },
    },
    {
        "name": "canvas_read_image",
        "description": "Visually inspect an image (or video poster) from a YoYo Canvas node so you can see its content, reverse-engineer prompts, or check generation quality.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "description": "Canvas node ID or #seq number."}
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "canvas_list_workflows",
        "description": "List available local/imported ComfyUI workflows for YoYo Canvas workflow nodes, including their input ports and outputs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional keyword filter on workflow name."}
            },
        },
    },
    {
        "name": "canvas_add_node",
        "description": "Create a new node card on the active YoYo Canvas project (e.g. 'text', 'workflow', 'llm-prompt', 'video-relay', 'video-frames', 'audio-extract', 'video-compose', 'image-mask', 'sticky-note').",
        "input_schema": {
            "type": "object",
            "properties": {
                "type": {
                    "type": "string",
                    "enum": ["text", "workflow", "llm-prompt", "video-relay", "video-frames", "audio-extract", "video-compose", "image-mask", "sticky-note"],
                },
                "title": {"type": "string"},
                "prompt": {"type": "string"},
                "content": {"description": "String or JSON object (for workflow nodes: {workflowId, bindings, values, enabledOutputs})."},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["type"],
        },
    },
    {
        "name": "canvas_update_node",
        "description": "Update an existing YoYo Canvas node's title, prompt, or content.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string"},
                "title": {"type": "string"},
                "prompt": {"type": "string"},
                "content": {"description": "String or JSON object to write to node content."},
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "canvas_connect",
        "description": "Connect two nodes on the YoYo Canvas (source_node_id -> target_node_id).",
        "input_schema": {
            "type": "object",
            "properties": {
                "source_node_id": {"type": "string"},
                "target_node_id": {"type": "string"},
            },
            "required": ["source_node_id", "target_node_id"],
        },
    },
    {
        "name": "canvas_run_node",
        "description": "Trigger execution of a YoYo Canvas 'workflow' node or 'tool' node (including 'llm-prompt').",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string"},
                "node_kind": {"type": "string", "enum": ["workflow", "tool"], "default": "workflow"},
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "canvas_save_memory",
        "description": "Save a user preference specific to YoYo Canvas creation (separate from ComfyUI workflow-editor memory).",
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "canvas_delete_node",
        "description": "Delete one or more nodes from the active YoYo Canvas project.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of canvas node IDs to delete.",
                }
            },
            "required": ["node_ids"],
        },
    },
    {
        "name": "canvas_disconnect",
        "description": "Delete an edge (connection) on the active YoYo Canvas project.",
        "input_schema": {
            "type": "object",
            "properties": {
                "edge_id": {"type": "string", "description": "Canvas edge ID to remove."}
            },
            "required": ["edge_id"],
        },
    },
]

_PENDING_ASKS: dict[str, asyncio.Future[bool]] = {}


def resolve_canvas_ask(ask_id: str, approved: bool) -> bool:
    fut = _PENDING_ASKS.get(ask_id)
    if fut and not fut.done():
        fut.set_result(bool(approved))
        return True
    return False

_DEFAULT_SIZES: dict[str, tuple[int, int, str]] = {
    "text": (280, 180, "文本节点"),
    "sticky-note": (240, 180, "便签"),
    "workflow": (360, 420, "Comfyui工作流"),
    "llm-prompt": (320, 230, "AI 提示词"),
    "video-relay": (280, 180, "视频接力"),
    "video-frames": (260, 180, "视频抽帧"),
    "audio-extract": (260, 150, "提取音频"),
    "video-compose": (260, 160, "视频配乐"),
    "image-mask": (260, 180, "涂抹蒙版"),
}


class CanvasAgentStorage:
    """Dedicated SQLite store for Canvas Agent threads, messages, and memories."""

    def __init__(self, db_path: Path = CANVAS_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path), timeout=15.0)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._lock, self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '新对话',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '',
                    thinking TEXT NOT NULL DEFAULT '',
                    tool_calls_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_canvas_msgs_thread ON messages(thread_id, created_at);
                CREATE TABLE IF NOT EXISTS memories (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
            if "thinking" not in cols:
                c.execute("ALTER TABLE messages ADD COLUMN thinking TEXT NOT NULL DEFAULT ''")

    def get_run_mode(self) -> str:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key = 'run_mode'").fetchone()
            val = row["value"] if row else "ask"
            return val if val in ("ask", "auto") else "ask"

    def set_run_mode(self, mode: str) -> str:
        clean = "auto" if mode == "auto" else "ask"
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO settings(key, value) VALUES ('run_mode', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (clean,),
            )
        return clean

    def list_threads(self, project_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            if project_id:
                rows = c.execute(
                    "SELECT * FROM threads WHERE project_id = ? OR project_id = '' ORDER BY updated_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM threads ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def ensure_thread(self, thread_id: str | None, project_id: str = "", title: str = "新对话") -> dict[str, Any]:
        tid = (thread_id or "").strip() or str(uuid.uuid4())
        now = time.time()
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
            if row:
                return dict(row)
            c.execute(
                "INSERT INTO threads(id, project_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (tid, project_id, title[:60] or "新对话", now, now),
            )
            return {"id": tid, "project_id": project_id, "title": title[:60] or "新对话", "created_at": now, "updated_at": now}

    def delete_thread(self, thread_id: str) -> bool:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM messages WHERE thread_id = ?", (thread_id,))
            cur = c.execute("DELETE FROM threads WHERE id = ?", (thread_id,))
            return cur.rowcount > 0

    def get_messages(self, thread_id: str) -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT id, thread_id, role, text, thinking, tool_calls_json, created_at FROM messages WHERE thread_id = ? ORDER BY created_at ASC",
                (thread_id,),
            ).fetchall()
            out = []
            for r in rows:
                try:
                    tcs = json.loads(r["tool_calls_json"] or "[]")
                except Exception:
                    tcs = []
                out.append(
                    {
                        "id": r["id"],
                        "thread_id": r["thread_id"],
                        "role": r["role"],
                        "text": r["text"],
                        "thinking": r["thinking"] or "",
                        "tool_calls": tcs,
                        "created_at": r["created_at"],
                    }
                )
            return out

    def add_message(
        self,
        thread_id: str,
        role: str,
        text: str,
        thinking: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        update_title_if_default: str | None = None,
    ) -> dict[str, Any]:
        mid = str(uuid.uuid4())
        now = time.time()
        tcs = tool_calls or []
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO messages(id, thread_id, role, text, thinking, tool_calls_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, thread_id, role, text, thinking, json.dumps(tcs, ensure_ascii=False), now),
            )
            if update_title_if_default:
                c.execute(
                    "UPDATE threads SET title = ?, updated_at = ? WHERE id = ? AND title = '新对话'",
                    (update_title_if_default[:60], now, thread_id),
                )
            c.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now, thread_id))
        return {"id": mid, "thread_id": thread_id, "role": role, "text": text, "thinking": thinking, "tool_calls": tcs, "created_at": now}

    def list_memories(self) -> dict[str, str]:
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT key, value FROM memories ORDER BY updated_at DESC").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def set_memory(self, key: str, value: str) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO memories(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key.strip(), value.strip(), time.time()),
            )

    def delete_memory(self, key: str) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM memories WHERE key = ?", (key,))
            return cur.rowcount > 0


async def _canvas_action(base_url: str, action: str, args: dict[str, Any]) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/yoyo_canvas_lite/actions"
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        resp = await client.post(url, json={"action": action, "args": args})
        if resp.status_code == 404:
            raise RuntimeError("未检测到 ComfyUI-YoYo-Canvas 服务（/yoyo_canvas_lite/actions 不可用）")
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or data.get("ok") is False:
            raise RuntimeError(str(data.get("error") or f"HTTP {resp.status_code}"))
        return data.get("data") if isinstance(data.get("data"), dict) else data


def _encode_image_bytes(raw: bytes, max_side: int = 1280) -> dict[str, str]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            if max(im.size) > max_side:
                im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}
    except Exception:
        return {"media_type": "image/png", "data": base64.b64encode(raw).decode("ascii")}


async def _resolve_project_id(base_url: str, args: dict[str, Any], active_project_id: str) -> str:
    pid = str(args.get("project_id") or active_project_id or "").strip()
    if pid:
        return pid
    res = await _canvas_action(base_url, "listProjects", {})
    projects = res.get("projects") or []
    if not projects:
        raise RuntimeError("当前没有打开的 YoYo 画布项目")
    return str(projects[0]["id"])


async def _save_canvas_graph(base_url: str, proj: dict[str, Any], nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    project_obj = proj.get("project") or {}
    pid = str(project_obj.get("id") or "")
    vp = {
        "x": float(project_obj.get("viewportX") or 0),
        "y": float(project_obj.get("viewportY") or 0),
        "zoom": float(project_obj.get("viewportZoom") or 1),
    }
    known_ids = [str(n["id"]) for n in (proj.get("nodes") or []) if n.get("id")]
    return await _canvas_action(
        base_url,
        "saveGraph",
        {
            "projectId": pid,
            "viewport": vp,
            "nodes": nodes,
            "edges": edges,
            "knownNodeIds": known_ids,
        },
    )


async def execute_canvas_tool(
    name: str,
    args: dict[str, Any],
    *,
    base_url: str,
    project_id: str,
    selected_node_ids: list[str],
    canvas_storage: CanvasAgentStorage,
) -> tuple[dict[str, Any], list[dict[str, str]], bool]:
    """Execute one canvas tool. Returns (result_dict, inspect_images, mutated_canvas)."""
    if name == "canvas_save_memory":
        k = str(args.get("key") or "").strip()
        v = str(args.get("value") or "").strip()
        if not k or not v:
            return {"error": "key 和 value 不能为空"}, [], False
        canvas_storage.set_memory(k, v)
        return {"ok": True, "saved": {k: v}}, [], False

    if name == "canvas_get_state":
        pid = await _resolve_project_id(base_url, args, project_id)
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        nodes_out = [
            {
                "id": n.get("id"),
                "seq": n.get("seq"),
                "type": n.get("type"),
                "title": n.get("title"),
                "prompt": str(n.get("prompt") or "")[:400],
                "content": str(n.get("content") or "")[:400],
                "genStatus": n.get("genStatus"),
                "genSize": n.get("genSize"),
                "x": n.get("x"),
                "y": n.get("y"),
            }
            for n in (proj.get("nodes") or [])
        ]
        edges_out = [
            {"id": e.get("id"), "fromNodeId": e.get("fromNodeId"), "toNodeId": e.get("toNodeId")}
            for e in (proj.get("edges") or [])
        ]
        return {
            "project_id": pid,
            "project_name": (proj.get("project") or {}).get("name"),
            "selected_node_ids": selected_node_ids,
            "nodes": nodes_out,
            "edges": edges_out,
        }, [], False

    if name == "canvas_read_image":
        pid = await _resolve_project_id(base_url, args, project_id)
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        target_key = str(args.get("node_id") or "").strip().lstrip("#")
        node = next(
            (
                n
                for n in (proj.get("nodes") or [])
                if str(n.get("id")) == target_key or (target_key.isdigit() and str(n.get("seq")) == target_key)
            ),
            None,
        )
        if not node:
            return {"error": f"画布中未找到节点 {args.get('node_id')}"}, [], False
        raw_bytes: bytes | None = None
        fp = str(node.get("filePath") or "").strip()
        if fp and Path(fp).is_file() and Path(fp).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            raw_bytes = Path(fp).read_bytes()
        else:
            media_url = node.get("posterUrl") if node.get("type") == "video" else (node.get("mediaUrl") or node.get("posterUrl"))
            if isinstance(media_url, str) and media_url:
                full_url = media_url if media_url.startswith("http") else f"{base_url.rstrip('/')}{media_url}"
                async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
                    r = await client.get(full_url)
                    if r.status_code == 200 and r.content:
                        raw_bytes = r.content
        if not raw_bytes:
            return {"error": f"节点 #{node.get('seq')} ({node.get('title')}) 没有可读取的图片内容"}, [], False
        return {
            "ok": True,
            "node_id": node.get("id"),
            "seq": node.get("seq"),
            "title": node.get("title"),
            "size": node.get("genSize"),
        }, [_encode_image_bytes(raw_bytes)], False

    if name == "canvas_list_workflows":
        res = await _canvas_action(base_url, "listWorkflows", {})
        wfs = res.get("workflows") or []
        q = str(args.get("query") or "").strip().lower()
        if q:
            wfs = [w for w in wfs if q in str(w.get("name") or "").lower() or q in str(w.get("id") or "").lower()]
        compact = [
            {
                "id": w.get("id"),
                "name": w.get("name"),
                "source": w.get("source"),
                "ports": [
                    {
                        "key": p.get("key") or p.get("name"),
                        "name": p.get("name"),
                        "kind": p.get("kind"),
                        "nodeId": p.get("nodeId"),
                    }
                    for p in (w.get("ports") or [])
                    if not p.get("advanced")
                ],
                "outputs": [
                    {"nodeId": o.get("nodeId"), "name": o.get("name"), "defaultEnabled": o.get("defaultEnabled", True)}
                    for o in (w.get("outputs") or [])
                ],
            }
            for w in wfs[:40]
        ]
        return {"count": len(wfs), "workflows": compact}, [], False

    if name == "canvas_add_node":
        pid = await _resolve_project_id(base_url, args, project_id)
        ntype = str(args.get("type") or "text")
        w, h, def_title = _DEFAULT_SIZES.get(ntype, (280, 180, ntype))
        x, y = args.get("x"), args.get("y")
        if x is None or y is None:
            proj = await _canvas_action(base_url, "getProject", {"id": pid})
            nodes = proj.get("nodes") or []
            if nodes:
                max_x = max(float(n.get("x") or 0) + float(n.get("width") or 260) for n in nodes)
                avg_y = sum(float(n.get("y") or 0) for n in nodes) / len(nodes)
                x = max_x + 80 if x is None else x
                y = avg_y if y is None else y
            else:
                x = 120 if x is None else x
                y = 120 if y is None else y
        content = args.get("content")
        content_str = json.dumps(content, ensure_ascii=False) if isinstance(content, (dict, list)) else str(content or "")
        prompt_str = str(args.get("prompt") or "")
        if ntype == "text" and prompt_str and not content_str:
            content_str = prompt_str
        created = await _canvas_action(
            base_url,
            "addNode",
            {
                "projectId": pid,
                "node": {
                    "id": str(uuid.uuid4()),
                    "type": ntype,
                    "x": float(x),
                    "y": float(y),
                    "width": w,
                    "height": h,
                    "title": str(args.get("title") or def_title),
                    "prompt": prompt_str,
                    "content": content_str,
                    "status": "idle",
                    "hidden": False,
                    "groupId": None,
                    "color": None,
                    "freeResize": False,
                    "fontSize": None,
                    "genRatio": None,
                    "genDuration": None,
                    "genMode": None,
                },
            },
        )
        return {"ok": True, "node": created.get("node", created)}, [], True

    if name == "canvas_update_node":
        pid = await _resolve_project_id(base_url, args, project_id)
        node_id = str(args.get("node_id") or "").strip()
        if not node_id:
            return {"error": "node_id 不能为空"}, [], False
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        nodes = list(proj.get("nodes") or [])
        edges = list(proj.get("edges") or [])
        target = next((n for n in nodes if str(n.get("id")) == node_id), None)
        if not target:
            return {"error": f"未找到节点 {node_id}"}, [], False
        if "title" in args:
            target["title"] = str(args["title"])
        if "prompt" in args:
            target["prompt"] = str(args["prompt"])
        if "content" in args:
            c = args["content"]
            target["content"] = json.dumps(c, ensure_ascii=False) if isinstance(c, (dict, list)) else str(c)
        res = await _save_canvas_graph(base_url, proj, nodes, edges)
        return {"ok": True, "result": res}, [], True

    if name == "canvas_connect":
        pid = await _resolve_project_id(base_url, args, project_id)
        src = str(args.get("source_node_id") or "").strip()
        dst = str(args.get("target_node_id") or "").strip()
        if not src or not dst:
            return {"error": "source_node_id 和 target_node_id 不能为空"}, [], False
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        nodes = list(proj.get("nodes") or [])
        edges = list(proj.get("edges") or [])
        existing = next(
            (e for e in edges if str(e.get("fromNodeId")) == src and str(e.get("toNodeId")) == dst),
            None,
        )
        if existing:
            return {"ok": True, "edge": existing, "already_connected": True}, [], False
        new_edge = {"id": str(uuid.uuid4()), "fromNodeId": src, "toNodeId": dst}
        edges.append(new_edge)
        await _save_canvas_graph(base_url, proj, nodes, edges)
        return {"ok": True, "edge": new_edge}, [], True

    if name == "canvas_delete_node":
        pid = await _resolve_project_id(base_url, args, project_id)
        raw_ids = args.get("node_ids") or []
        ids = {str(x).strip() for x in raw_ids if str(x).strip()}
        if not ids:
            return {"error": "node_ids 不能为空"}, [], False
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        nodes = [n for n in (proj.get("nodes") or []) if str(n.get("id")) not in ids]
        edges = [
            e
            for e in (proj.get("edges") or [])
            if str(e.get("fromNodeId")) not in ids and str(e.get("toNodeId")) not in ids
        ]
        res = await _save_canvas_graph(base_url, proj, nodes, edges)
        return {"ok": True, "deleted": list(ids), "result": res}, [], True

    if name == "canvas_disconnect":
        pid = await _resolve_project_id(base_url, args, project_id)
        edge_id = str(args.get("edge_id") or "").strip()
        if not edge_id:
            return {"error": "edge_id 不能为空"}, [], False
        proj = await _canvas_action(base_url, "getProject", {"id": pid})
        nodes = list(proj.get("nodes") or [])
        edges = [e for e in (proj.get("edges") or []) if str(e.get("id")) != edge_id]
        res = await _save_canvas_graph(base_url, proj, nodes, edges)
        return {"ok": True, "deleted_edge": edge_id, "result": res}, [], True

    if name == "canvas_run_node":
        node_id = str(args.get("node_id") or "").strip()
        node_kind = str(args.get("node_kind") or "workflow")
        if not node_id:
            return {"error": "node_id 不能为空"}, [], False
        action_name = "runToolNode" if node_kind == "tool" else "runWorkflowNode"
        res = await _canvas_action(base_url, action_name, {"nodeId": node_id})
        return {"ok": True, "result": res}, [], True

    return {"error": f"Unknown canvas tool: {name}"}, [], False


async def stream_canvas_agent_turn(
    *,
    thread_id: str,
    user_text: str,
    project_id: str,
    selected_node_ids: list[str],
    attached_node_ids: list[str] | None = None,
    uploaded_images: list[dict[str, str]] | None = None,
    uploaded_texts: list[dict[str, str]] | None = None,
    profile_id: str,
    skill_names: list[str],
    base_url: str,
    shared_skills: list[dict[str, Any]],
    canvas_storage: CanvasAgentStorage,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run one multi-tool turn for Canvas Agent, yielding SSE event dicts."""
    cfg = load_config()
    profiles_map = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    profile = profiles_map.get(profile_id) if profile_id else None
    if not isinstance(profile, dict):
        profile = get_active_profile(cfg)
    if (
        not profile.get("api_key")
        and "localhost" not in str(profile.get("base_url", ""))
        and "127.0.0.1" not in str(profile.get("base_url", ""))
    ):
        yield {"type": "error", "error": "尚未配置模型 API Key，请点击右上角「设置」配置模型。"}
        return

    canvas_storage.ensure_thread(thread_id, project_id=project_id)
    canvas_storage.add_message(thread_id, "user", user_text, update_title_if_default=user_text)

    # Preload any @-referenced canvas nodes (images -> VLM attachments, texts -> context)
    attached_images: list[dict[str, str]] = []
    for up in (uploaded_images or [])[:4]:
        if not isinstance(up, dict):
            continue
        if up.get("data"):
            try:
                raw_up = base64.b64decode(str(up["data"]))
                attached_images.append(_encode_image_bytes(raw_up))
            except Exception:
                pass
        elif up.get("url"):
            try:
                u = str(up["url"])
                full_u = u if u.startswith("http") else f"{base_url.rstrip('/')}{u}"
                async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
                    r = await client.get(full_u)
                    if r.status_code == 200 and r.content:
                        attached_images.append(_encode_image_bytes(r.content))
            except Exception:
                pass
    attached_notes: list[str] = []
    for ut in (uploaded_texts or [])[:6]:
        if isinstance(ut, dict) and ut.get("content"):
            tname = str(ut.get("name") or "文档")
            tcontent = str(ut["content"])[:24000]
            attached_notes.append(f"附加文档「{tname}」：\n```\n{tcontent}\n```")
    ref_ids = [str(x).strip() for x in (attached_node_ids or []) if str(x).strip()]
    if ref_ids:
        try:
            pid = await _resolve_project_id(base_url, {}, project_id)
            proj = await _canvas_action(base_url, "getProject", {"id": pid})
            nodes_by_id = {str(n.get("id")): n for n in (proj.get("nodes") or [])}
            for rid in ref_ids[:6]:
                rn = nodes_by_id.get(rid)
                if not rn:
                    continue
                rtype = rn.get("type")
                if rtype in ("image", "image-mask", "video") and len(attached_images) < 4:
                    _, imgs, _ = await execute_canvas_tool(
                        "canvas_read_image",
                        {"node_id": rid},
                        base_url=base_url,
                        project_id=pid,
                        selected_node_ids=selected_node_ids,
                        canvas_storage=canvas_storage,
                    )
                    if imgs:
                        attached_images.extend(imgs)
                        attached_notes.append(f"已附加图片节点 #{rn.get('seq')} ({rn.get('title')}, id={rid})")
                else:
                    txt = (rn.get("prompt") or rn.get("content") or "").strip()
                    attached_notes.append(
                        f"引用节点 #{rn.get('seq')} [{rtype}] ({rn.get('title')}, id={rid}): {txt[:800]}"
                    )
        except Exception:
            pass

    # Build Canvas-only system prompt (shared Skills, separate Canvas memories)
    sys_parts = [CANVAS_SYSTEM_PROMPT]
    memories = canvas_storage.list_memories()
    if memories:
        mem_lines = "\n".join(f"- {k}: {v}" for k, v in memories.items())
        sys_parts.append(f"画布专属记忆：\n{mem_lines}")

    requested = {s.strip().lower() for s in skill_names if s.strip()}
    user_lower = user_text.lower()
    active_skills = [
        s
        for s in shared_skills
        if s.get("always")
        or str(s.get("name") or "").strip().lower() in requested
        or f"/{str(s.get('name') or '').strip().lower()}" in user_lower
    ]
    if active_skills:
        sys_parts.append(
            "Active Skill Packs:\n" + "\n\n".join(f"### Skill: {s['name']}\n{s['body']}" for s in active_skills)
        )

    sys_parts.append(
        f"当前画布上下文：project_id={project_id or '(自动检测)'}，"
        f"selected_node_ids={json.dumps(selected_node_ids, ensure_ascii=False)}"
    )
    if attached_notes:
        sys_parts.append("用户 @ 引用的节点：\n" + "\n".join(attached_notes))
    system_prompt = "\n\n".join(sys_parts)

    history_rows = canvas_storage.get_messages(thread_id)
    llm_messages: list[dict[str, Any]] = [
        {"role": r["role"], "text": r["text"]} for r in history_rows[-24:] if r["role"] in ("user", "assistant")
    ]
    if attached_images and llm_messages and llm_messages[-1]["role"] == "user":
        llm_messages[-1]["images"] = attached_images[:4]

    full_text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_summaries: list[dict[str, Any]] = []
    max_rounds = min(15, int(cfg.get("max_tool_rounds") or 15))

    for _round in range(max_rounds):
        round_text: list[str] = []
        round_thinking_blocks: list[dict[str, Any]] = []
        round_tool_calls: list[ToolCallChunk] = []

        async for ev in stream_llm(
            profile=profile,
            system_prompt=system_prompt,
            messages=llm_messages,
            tools=CANVAS_TOOL_SCHEMAS,
        ):
            if ev.kind == "thinking_delta" and ev.text:
                thinking_parts.append(ev.text)
                yield {"type": "thinking", "delta": ev.text}
            elif ev.kind == "thinking_block" and ev.thinking_block:
                round_thinking_blocks.append(ev.thinking_block)
            elif ev.kind == "text_delta" and ev.text:
                round_text.append(ev.text)
                full_text_parts.append(ev.text)
                yield {"type": "delta", "delta": ev.text}
            elif ev.kind == "tool_call" and ev.tool_call:
                round_tool_calls.append(ev.tool_call)

        if not round_tool_calls:
            break

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "text": "".join(round_text),
            "tool_calls": [
                {"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in round_tool_calls
            ],
        }
        if round_thinking_blocks:
            assistant_msg["thinking_blocks"] = round_thinking_blocks
        llm_messages.append(assistant_msg)

        pending_images: list[dict[str, str]] = []
        for tc in round_tool_calls:
            yield {"type": "tool_start", "id": tc.id, "name": tc.name, "args": tc.arguments}
            ok = True
            mutated = False
            try:
                if tc.name == "canvas_run_node" and canvas_storage.get_run_mode() != "auto":
                    ask_id = f"ask_{uuid.uuid4().hex[:10]}"
                    loop = asyncio.get_running_loop()
                    fut: asyncio.Future[bool] = loop.create_future()
                    _PENDING_ASKS[ask_id] = fut
                    yield {
                        "type": "ask",
                        "ask_id": ask_id,
                        "node_id": str(tc.arguments.get("node_id") or ""),
                        "node_kind": str(tc.arguments.get("node_kind") or "workflow"),
                    }
                    try:
                        approved = await asyncio.wait_for(fut, timeout=180.0)
                    except asyncio.TimeoutError:
                        approved = False
                    finally:
                        _PENDING_ASKS.pop(ask_id, None)
                    if not approved:
                        res_obj, imgs, mutated = {"ok": False, "cancelled": True, "message": "用户取消了运行"}, [], False
                        ok = False
                    else:
                        res_obj, imgs, mutated = await execute_canvas_tool(
                            tc.name,
                            tc.arguments,
                            base_url=base_url,
                            project_id=project_id,
                            selected_node_ids=selected_node_ids,
                            canvas_storage=canvas_storage,
                        )
                else:
                    res_obj, imgs, mutated = await execute_canvas_tool(
                        tc.name,
                        tc.arguments,
                        base_url=base_url,
                        project_id=project_id,
                        selected_node_ids=selected_node_ids,
                        canvas_storage=canvas_storage,
                    )
                if isinstance(res_obj, dict) and (res_obj.get("error") or res_obj.get("ok") is False):
                    ok = False
                if imgs:
                    pending_images.extend(imgs)
            except Exception as exc:
                ok = False
                res_obj = {"error": str(exc)}

            summary = {
                "id": tc.id,
                "name": tc.name,
                "status": "success" if ok else "error",
                "args": tc.arguments,
            }
            tool_summaries.append(summary)
            yield {"type": "tool_done", **summary, "mutated": mutated}
            llm_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "text": json.dumps(res_obj, ensure_ascii=False)[:48000],
                    "is_error": not ok,
                }
            )

        if pending_images:
            llm_messages.append(
                {
                    "role": "user",
                    "text": "[Visual output from canvas_read_image — inspect the image(s) above.]",
                    "images": pending_images[:4],
                }
            )

    final_text = "".join(full_text_parts).strip()
    final_thinking = "".join(thinking_parts).strip()
    canvas_storage.add_message(
        thread_id,
        "assistant",
        final_text,
        thinking=final_thinking,
        tool_calls=tool_summaries,
    )
    yield {"type": "done", "thread_id": thread_id, "text": final_text}
