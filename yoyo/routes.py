"""HTTP routes mounted on ComfyUI PromptServer under /yoyo_canvas_lite/*."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from aiohttp import web

from .actions import ACTIONS, ValidationError, ensure_actions_registered
from .blobs import object_path_for, read_blob_meta
from .config import CANVAS_DIST_DIR
from .db import get_db
from .workflows import (
    delete_workflow_by_id,
    get_comfy_progress,
    get_workflow_by_id,
    import_workflow,
    list_workflows_summary,
    publish_workflow,
    record_comfy_progress_event,
)

logger = logging.getLogger("ComfyUI-YoYo-Canvas")

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
}


async def handle_healthz(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "app": "yoyo-comfy-canvas-lite"})


def _check_same_origin(request: web.Request) -> web.Response | None:
    origin = request.headers.get("origin")
    if origin and request.host:
        parsed = urlparse(origin)
        if parsed.netloc and parsed.netloc.lower() != request.host.lower():
            return web.json_response({"error": "cross_origin_forbidden"}, status=403)
    return None


async def handle_actions(request: web.Request) -> web.Response:
    if err := _check_same_origin(request):
        return err
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "请求缺少 action"}, status=400)
    if not isinstance(body, dict) or not body.get("action"):
        return web.json_response({"error": "请求缺少 action"}, status=400)
    action = str(body["action"])
    args = body.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return web.json_response({"error": "参数不合要求：args 必须是对象"}, status=400)
    handler = ACTIONS.get(action)
    if handler is None:
        return web.json_response({"error": f"未知动作：{action}"}, status=404)
    try:
        result = await handler(args)
        return web.json_response(result)
    except ValidationError as exc:
        return web.json_response({"error": f"参数不合要求：{exc}"}, status=400)
    except Exception as exc:
        logger.exception("[actions] %s failed", action)
        return web.json_response({"error": str(exc)}, status=500)


async def handle_blobs(request: web.Request) -> web.StreamResponse:
    raw_key = request.match_info.get("key", "")
    key = "/".join(unquote(seg) for seg in raw_key.split("/"))

    def _lookup() -> tuple[Path, str] | None:
        meta = read_blob_meta(key)
        if not meta:
            return None
        path = object_path_for(key)
        if not path.is_file():
            return None
        return path, str(meta.get("contentType") or "application/octet-stream")

    try:
        found = await asyncio.to_thread(_lookup)
    except ValueError:
        return web.Response(text="invalid blob key", status=400)
    if found is None:
        return web.Response(text="blob not found", status=404)
    path, content_type = found
    clean_ct = content_type.split(";", 1)[0].strip().lower()
    headers = {
        "Content-Type": content_type,
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if clean_ct == "image/svg+xml" or not (
        clean_ct.startswith("image/") or clean_ct.startswith("video/") or clean_ct.startswith("audio/")
    ):
        headers["Content-Disposition"] = "attachment"
    return web.FileResponse(path, headers=headers)


def _serve_static_file(rel_path: str) -> web.StreamResponse:
    dist_root = CANVAS_DIST_DIR.resolve()
    rel = "index.html" if not rel_path or rel_path == "/" else rel_path.lstrip("/")
    target = (dist_root / rel).resolve()
    root_norm = os.path.normcase(str(dist_root))
    target_norm = os.path.normcase(str(target))
    if target_norm != root_norm and not target_norm.startswith(root_norm + os.sep):
        return web.Response(text="forbidden", status=403)
    if not target.is_file():
        target = dist_root / "index.html"
    if not target.is_file():
        return web.Response(
            text="前端尚未构建：请先在 frontend 目录运行 bun run build",
            status=503,
            content_type="text/plain",
            charset="utf-8",
        )
    ctype = STATIC_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    return web.FileResponse(
        target,
        headers={"Content-Type": ctype, "Cache-Control": "no-cache"},
    )


async def handle_static(request: web.Request) -> web.Response:
    tail = request.match_info.get("tail", "")
    return _serve_static_file(tail)


async def handle_index(request: web.Request) -> web.Response:
    if request.path == "/yoyo_canvas_lite":
        qs = f"?{request.query_string}" if request.query_string else ""
        raise web.HTTPFound(location=f"/yoyo_canvas_lite/{qs}")
    return _serve_static_file("index.html")


async def handle_workflows_list(_request: web.Request) -> web.Response:
    return web.json_response({"workflows": await asyncio.to_thread(list_workflows_summary)})


async def handle_workflows_publish(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "无效的 JSON 请求体"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "请求体必须是对象"}, status=400)
    try:
        res = await asyncio.to_thread(
            publish_workflow,
            str(body.get("name") or ""),
            body.get("ui"),
            body.get("api"),
        )
        return web.json_response(res)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        logger.exception("[workflows] publish failed")
        return web.json_response({"error": str(exc)}, status=500)


async def handle_workflows_import(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "无效的 JSON 请求体"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "请求体必须是对象"}, status=400)
    try:
        res = await asyncio.to_thread(
            import_workflow,
            str(body.get("name") or ""),
            body.get("workflow") if body.get("workflow") is not None else body,
            api_override=body.get("api") if isinstance(body.get("api"), dict) else None,
        )
        return web.json_response(res)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        logger.exception("[workflows] import failed")
        return web.json_response({"error": str(exc)}, status=500)


async def handle_workflow_get(request: web.Request) -> web.Response:
    wf_id = request.match_info.get("wf_id", "")
    wf = await asyncio.to_thread(get_workflow_by_id, wf_id)
    if not wf:
        return web.json_response({"error": "工作流不存在"}, status=404)
    return web.json_response(wf)


async def handle_workflow_delete(request: web.Request) -> web.Response:
    wf_id = request.match_info.get("wf_id", "")
    ok = await asyncio.to_thread(delete_workflow_by_id, wf_id)
    if not ok:
        return web.json_response({"error": "工作流不存在"}, status=404)
    return web.json_response({"ok": True})


async def handle_workflow_progress(request: web.Request) -> web.Response:
    pid = request.rel_url.query.get("promptId", "")
    nid = request.rel_url.query.get("nodeId", "")
    prog = await asyncio.to_thread(get_comfy_progress, pid, nid)
    return web.json_response({"progress": prog})


def _collect_system_stats() -> dict[str, Any]:
    vram_used_gb = 0.0
    vram_total_gb = 0.0
    ram_percent = 0
    cpu_percent = 0
    try:
        import comfy.model_management as mm  # type: ignore

        dev = mm.get_torch_device()
        vram_total = mm.get_total_memory(dev)
        vram_free = mm.get_free_memory(dev)
        if vram_total > 0:
            vram_total_gb = round(vram_total / (1024 ** 3), 1)
            vram_used_gb = round(max(0, vram_total - vram_free) / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        import psutil  # type: ignore

        ram_percent = round(psutil.virtual_memory().percent)
        cpu_percent = round(psutil.cpu_percent(interval=None))
    except Exception:
        try:
            import comfy.model_management as mm  # type: ignore

            cpu_dev = mm.torch.device("cpu")
            rt = mm.get_total_memory(cpu_dev)
            rf = mm.get_free_memory(cpu_dev)
            if rt > 0:
                ram_percent = round((rt - rf) * 100 / rt)
        except Exception:
            pass
    return {
        "vramUsedGb": vram_used_gb,
        "vramTotalGb": vram_total_gb,
        "ramPercent": ram_percent,
        "cpuPercent": cpu_percent,
    }


async def handle_system_stats(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(_collect_system_stats))


async def handle_free_memory(_request: web.Request) -> web.Response:
    try:
        from server import PromptServer  # type: ignore

        inst = getattr(PromptServer, "instance", None)
        if inst is not None and hasattr(inst, "prompt_queue"):
            inst.prompt_queue.set_flag("unload_models", True)
            inst.prompt_queue.set_flag("free_memory", True)
    except Exception:
        pass
    try:
        import comfy.model_management as mm  # type: ignore

        mm.unload_all_models()
        mm.soft_empty_cache()
    except Exception:
        pass
    return web.json_response({"ok": True, **_collect_system_stats()})


def register_routes(routes: web.RouteTableDef) -> None:
    routes.get("/yoyo_canvas_lite/healthz")(handle_healthz)
    routes.get("/yoyo_canvas_lite/system-stats")(handle_system_stats)
    routes.post("/yoyo_canvas_lite/free-memory")(handle_free_memory)
    routes.post("/yoyo_canvas_lite/actions")(handle_actions)
    routes.get("/yoyo_canvas_lite/blobs/{key:.+}")(handle_blobs)
    routes.get("/yoyo_canvas_lite/workflows")(handle_workflows_list)
    routes.get("/yoyo_canvas_lite/workflows/progress")(handle_workflow_progress)
    routes.post("/yoyo_canvas_lite/workflows/publish")(handle_workflows_publish)
    routes.post("/yoyo_canvas_lite/workflows/import")(handle_workflows_import)
    routes.get("/yoyo_canvas_lite/workflows/{wf_id}")(handle_workflow_get)
    routes.delete("/yoyo_canvas_lite/workflows/{wf_id}")(handle_workflow_delete)
    routes.get("/yoyo_canvas_lite")(handle_index)
    routes.get("/yoyo_canvas_lite/")(handle_index)
    routes.get("/yoyo_canvas_lite/{tail:.*}")(handle_static)


def setup_plugin(server: Any) -> None:
    get_db()
    ensure_actions_registered()
    register_routes(server.routes)

    orig_send_sync = getattr(server, "send_sync", None)
    if callable(orig_send_sync) and not getattr(server, "_yoyo_lite_progress_hooked", False):
        def _yoyo_lite_send_sync(event: Any, data: Any, sid: Any = None) -> Any:
            try:
                record_comfy_progress_event(str(event), data)
            except Exception:
                pass
            return orig_send_sync(event, data, sid)

        server.send_sync = _yoyo_lite_send_sync
        server._yoyo_lite_progress_hooked = True
