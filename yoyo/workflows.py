"""ComfyUI workflow discovery, import, parameter injection, and HTTP execution engine."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import random
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import httpx

from .blobs import atomic_write_text
from .config import get_comfy_base_url, get_workflows_dir
from .db import db_transaction, now_ms
from .workflow_compiler import analyze_workflow, compile_ui_to_api, is_api_prompt, is_ui_workflow

logger = logging.getLogger("ComfyUI-YoYo-Canvas")

PORT_KIND_BY_CLASS: dict[str, str] = {
    "YoYoLiteInputImage": "image",
    "YoYoLiteInputText": "text",
    "YoYoLiteInputNumber": "number",
    "YoYoLiteInputMedia": "media",
    # Legacy marker compatibility for workflows created with ComfyUI-YoYo-Canvas
    "YoYoInputImage": "image",
    "YoYoInputText": "text",
    "YoYoInputNumber": "number",
    "YoYoInputMedia": "media",
}
OUTPUT_MARKER_CLASSES = frozenset({"YoYoLiteOutput", "YoYoOutput"})

_ACTIVE_POLL_TASKS: dict[str, asyncio.Task[Any]] = {}
_LOCAL_ANALYSIS_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_PROMPT_PROGRESS: dict[str, dict[str, Any]] = {}
COMPILER_VERSION = 9

_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov", ".mkv", ".avi"})
_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".opus"})
_TOKEN_RE = re.compile(r"@\[node:([^\]]+)\]")


def get_local_workflows_dir() -> Path:
    override = os.environ.get("YOYO_LITE_LOCAL_WORKFLOWS_DIR", "").strip()
    if override:
        return Path(override).resolve()
    try:
        import folder_paths  # type: ignore

        return (Path(folder_paths.get_user_directory()) / "default" / "workflows").resolve()
    except Exception:
        return (Path.cwd() / "user" / "default" / "workflows").resolve()


def _is_within_dir(base_dir: Path, candidate: Path) -> bool:
    try:
        return os.path.commonpath([str(base_dir.resolve()), str(candidate.resolve())]) == str(base_dir.resolve())
    except ValueError:
        return False


def parse_workflow_ports(api_graph: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan ComfyUI API-format graph for YoYoInput* and YoYoOutput marker nodes."""
    ports: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    seen_ports: set[str] = set()
    seen_outputs: set[str] = set()

    for node_id in sorted(api_graph.keys(), key=lambda x: (len(str(x)), str(x))):
        node = api_graph.get(node_id)
        if not isinstance(node, dict):
            continue
        ctype = node.get("class_type")
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        if ctype in PORT_KIND_BY_CLASS:
            raw_name = str(inputs.get("name") or "").strip()
            if not raw_name:
                raise ValueError(f"节点 {node_id}（{ctype}）缺少端口名 name")
            if raw_name in seen_ports:
                raise ValueError(f"工作流中存在重复的输入端口名「{raw_name}」，请修改后重新发布")
            seen_ports.add(raw_name)
            ports.append(
                {
                    "name": raw_name,
                    "kind": PORT_KIND_BY_CLASS[ctype],
                    "nodeId": str(node_id),
                }
            )
        elif ctype in OUTPUT_MARKER_CLASSES:
            raw_name = str(inputs.get("name") or "输出").strip() or "输出"
            if raw_name in seen_outputs:
                raise ValueError(f"工作流中存在重复的输出端口名「{raw_name}」，请修改后重新发布")
            seen_outputs.add(raw_name)
            outputs.append({"name": raw_name, "nodeId": str(node_id), "classType": str(ctype)})

    if not ports and not outputs:
        raise ValueError("请先放置 YoYo 输入/输出节点（YoYoLiteInput* / YoYoLiteOutput 或 YoYoInput* / YoYoOutput）")
    return ports, outputs


def _analyze_local_file(full_path: Path, rel_path: str) -> dict[str, Any] | None:
    try:
        st = full_path.stat()
        cache_key = str(full_path)
        cached = _LOCAL_ANALYSIS_CACHE.get(cache_key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]

        raw = json.loads(full_path.read_text(encoding="utf-8"))
        analyzed = analyze_workflow(raw)
        wf_id = f"local:{rel_path}"
        display_name = rel_path[:-5] if rel_path.lower().endswith(".json") else rel_path
        record = {
            "id": wf_id,
            "name": display_name,
            "source": "local",
            "relPath": rel_path,
            "ui": raw if is_ui_workflow(raw) else None,
            "api": analyzed["api"],
            "ports": analyzed["ports"],
            "outputs": analyzed["outputs"],
            "warnings": analyzed.get("warnings", []),
            "updatedAt": int(st.st_mtime * 1000),
        }
        _LOCAL_ANALYSIS_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, record)
        return record
    except Exception as exc:
        logger.debug("[workflows] skip local workflow %s: %s", rel_path, exc)
        return None


def _summary_of(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": record["id"],
        "name": record["name"],
        "source": record.get("source", "saved"),
        "ports": record.get("ports", []),
        "outputs": record.get("outputs", []),
        "warnings": record.get("warnings", []),
        "updatedAt": record.get("updatedAt", 0),
    }


def list_workflows_summary() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    # 1. Local ComfyUI workflows (user/default/workflows/**/*.json)
    local_dir = get_local_workflows_dir()
    if local_dir.is_dir():
        for root, _dirs, files in os.walk(local_dir):
            for fname in sorted(files):
                if not fname.lower().endswith(".json"):
                    continue
                full = Path(root) / fname
                rel = os.path.relpath(full, local_dir).replace("\\", "/")
                rec = _analyze_local_file(full, rel)
                if rec:
                    out.append(_summary_of(rec))

    # 2. Imported / legacy published workflows (user/yoyo_canvas_lite/workflows/*.json)
    wf_dir = get_workflows_dir()
    if wf_dir.is_dir():
        for p in sorted(wf_dir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if data.get("ui") and (
                    "ports" not in data
                    or (data.get("compilerVersion", 0) < COMPILER_VERSION and not data.get("hasMarkers"))
                ):
                    analyzed = analyze_workflow(data["ui"])
                    if not analyzed.get("hasMarkers"):
                        data["ports"] = analyzed["ports"]
                        data["outputs"] = analyzed["outputs"]
                        data["api"] = analyzed["api"]
                        data["compilerVersion"] = COMPILER_VERSION
                        atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))
                data.setdefault("source", "saved")
                out.append(_summary_of(data))
            except Exception:
                continue

    out.sort(key=lambda x: (0 if x.get("source") == "saved" else 1, -int(x.get("updatedAt", 0)), str(x.get("name", ""))))
    return out


def get_workflow_by_id(wf_id: str) -> dict[str, Any] | None:
    clean_id = (wf_id or "").strip()
    if not clean_id:
        return None

    if clean_id.startswith("local:"):
        rel = clean_id[len("local:"):].lstrip("/\\")
        if not rel:
            return None
        local_dir = get_local_workflows_dir()
        candidate = (local_dir / rel).resolve()
        if not _is_within_dir(local_dir, candidate) or not candidate.is_file():
            return None
        return _analyze_local_file(candidate, rel.replace("\\", "/"))

    safe_id = os.path.basename(clean_id)
    if not safe_id:
        return None
    p = get_workflows_dir() / f"{safe_id}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("ui") and (
            not data.get("ports")
            or (data.get("compilerVersion", 0) < COMPILER_VERSION and not data.get("hasMarkers"))
        ):
            analyzed = analyze_workflow(data["ui"])
            if not analyzed.get("hasMarkers"):
                data["ports"] = analyzed["ports"]
                data["outputs"] = analyzed["outputs"]
                data["api"] = analyzed["api"]
                data["compilerVersion"] = COMPILER_VERSION
                atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))
        return data
    except Exception:
        return None


def delete_workflow_by_id(wf_id: str) -> bool:
    clean_id = (wf_id or "").strip()
    if not clean_id or clean_id.startswith("local:"):
        return False
    safe_id = os.path.basename(clean_id)
    if not safe_id:
        return False
    p = get_workflows_dir() / f"{safe_id}.json"
    if p.is_file():
        p.unlink(missing_ok=True)
        return True
    return False


def import_workflow(name: str, raw_data: Any, *, api_override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Import an arbitrary UI or API workflow JSON into YoYo Canvas workflow library."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("工作流名称不能为空")
    if not isinstance(raw_data, dict):
        raise ValueError("工作流必须是 JSON 对象")

    ui_part = raw_data.get("ui") if isinstance(raw_data.get("ui"), dict) else (raw_data if is_ui_workflow(raw_data) else None)
    api_part = api_override if isinstance(api_override, dict) else (raw_data.get("api") if isinstance(raw_data.get("api"), dict) else (raw_data if is_api_prompt(raw_data) else None))

    source_for_analysis = ui_part if ui_part is not None else api_part
    if source_for_analysis is None:
        raise ValueError("无法识别的工作流 JSON（需包含 nodes 列表或 API class_type 节点）")

    analyzed = analyze_workflow(source_for_analysis)
    final_api = api_part if (api_part and not ui_part) else analyzed["api"]
    if api_override and is_api_prompt(api_override):
        final_api = api_override

    wf_dir = get_workflows_dir()
    wf_dir.mkdir(parents=True, exist_ok=True)

    wf_id: str | None = None
    for p in sorted(wf_dir.glob("*.json")):
        try:
            ex = json.loads(p.read_text(encoding="utf-8"))
            if ex.get("name") == clean_name:
                wf_id = str(ex["id"])
                break
        except Exception:
            continue
    if not wf_id:
        wf_id = str(uuid.uuid4())

    record = {
        "id": wf_id,
        "name": clean_name,
        "source": "saved",
        "compilerVersion": COMPILER_VERSION,
        "ui": ui_part,
        "api": final_api,
        "ports": analyzed["ports"],
        "outputs": analyzed["outputs"],
        "warnings": analyzed.get("warnings", []),
        "updatedAt": now_ms(),
    }
    atomic_write_text(wf_dir / f"{wf_id}.json", json.dumps(record, ensure_ascii=False, indent=2))
    return _summary_of(record)


def publish_workflow(name: str, ui: Any, api: dict[str, Any]) -> dict[str, Any]:
    """Legacy publish endpoint retained for backward compatibility with YoYoInput*/YoYoOutput."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("工作流名称不能为空")
    if not isinstance(api, dict):
        raise ValueError("api 必须是 ComfyUI API 格式对象")

    ports, outputs = parse_workflow_ports(api)
    wf_dir = get_workflows_dir()
    wf_dir.mkdir(parents=True, exist_ok=True)

    wf_id: str | None = None
    for existing in list_workflows_summary():
        if existing.get("source") == "saved" and existing["name"] == clean_name:
            wf_id = existing["id"]
            break
    if not wf_id:
        wf_id = str(uuid.uuid4())

    record = {
        "id": wf_id,
        "name": clean_name,
        "source": "saved",
        "ui": ui,
        "api": api,
        "ports": ports,
        "outputs": outputs,
        "hasMarkers": True,
        "compilerVersion": COMPILER_VERSION,
        "updatedAt": now_ms(),
    }
    atomic_write_text(wf_dir / f"{wf_id}.json", json.dumps(record, ensure_ascii=False, indent=2))
    return _summary_of(record)


def _get_comfy_input_dir() -> Path:
    try:
        import folder_paths  # type: ignore

        return Path(folder_paths.get_input_directory())
    except Exception:
        return Path.cwd() / "input"


def _get_comfy_dir(kind: str) -> Path:
    try:
        import folder_paths  # type: ignore

        if kind == "output":
            return Path(folder_paths.get_output_directory()).resolve()
        if kind == "temp":
            return Path(folder_paths.get_temp_directory()).resolve()
        return Path(folder_paths.get_input_directory()).resolve()
    except Exception:
        return (Path.cwd() / kind).resolve()


def _safe_comfy_asset_path(folder: str, filename: str, subfolder: str = "") -> Path | None:
    base = _get_comfy_dir(folder)
    parts = [p for p in (subfolder.strip("/\\"), filename.lstrip("/\\")) if p]
    if not parts:
        return None
    full = (base.joinpath(*parts)).resolve()
    if not _is_within_dir(base, full) or not full.is_file():
        return None
    return full


def _format_comfy_node_errors(payload: dict[str, Any]) -> str:
    err = payload.get("error")
    parts: list[str] = []
    if isinstance(err, dict) and err.get("message"):
        parts.append(str(err["message"]))
    node_errors = payload.get("node_errors")
    if isinstance(node_errors, dict):
        for nid, detail in node_errors.items():
            if not isinstance(detail, dict):
                continue
            ctype = detail.get("class_type") or nid
            errs = detail.get("errors") or []
            for e in errs[:3]:
                if isinstance(e, dict):
                    msg = e.get("details") or e.get("message") or str(e)
                    parts.append(f"{ctype}: {msg}")
    return "；".join(parts) if parts else "ComfyUI 拒绝了工作流（HTTP 400）"


def _resolve_mentions(text: str, upstream_by_id: dict[str, dict[str, Any]]) -> str:
    if "@[node:" not in text:
        return text

    def _sub(m: re.Match[str]) -> str:
        nid = m.group(1)
        up = upstream_by_id.get(nid)
        if up and up.get("title"):
            return f"@{up['title']}"
        return ""

    return _TOKEN_RE.sub(_sub, text).strip()


def _file_sha256_prefix(src: Path, length: int = 16) -> str:
    h = hashlib.sha256()
    with src.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:length]


def _copy_media_to_comfy_input(src: Path) -> str:
    """Copy/link media into ComfyUI input/ using content hash so ComfyUI node cache hits across runs."""
    input_sub = _get_comfy_input_dir() / "yoyo_canvas_lite"
    input_sub.mkdir(parents=True, exist_ok=True)
    ext = src.suffix or ".png"
    dest_name = f"media_{_file_sha256_prefix(src)}{ext}"
    dest = input_sub / dest_name
    if not dest.exists():
        try:
            os.link(src, dest)
        except Exception:
            shutil.copy2(src, dest)
    return f"yoyo_canvas_lite/{dest_name}"


def _prune_disabled_outputs(
    api_graph: dict[str, Any],
    wf_outputs: list[Any],
    enabled_output_ids: set[str] | None,
) -> None:
    """Remove unchecked leaf output nodes so ComfyUI skips computing/encoding unused branches."""
    if not enabled_output_ids or not any(eid in api_graph for eid in enabled_output_ids):
        return
    all_output_ids = {
        str(o["nodeId"]) for o in wf_outputs if isinstance(o, dict) and o.get("nodeId")
    }
    disabled_ids = (all_output_ids - enabled_output_ids) & set(api_graph.keys())
    if not disabled_ids:
        return
    referenced: set[str] = set()
    for nid, ndef in api_graph.items():
        if nid in disabled_ids or not isinstance(ndef, dict):
            continue
        inputs = ndef.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for val in inputs.values():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], (str, int)):
                referenced.add(str(val[0]))
    for nid in disabled_ids:
        if nid not in referenced:
            api_graph.pop(nid, None)


def prepare_workflow_execution(
    workflow: dict[str, Any],
    canvas_node_id: str,
    bindings: dict[str, str],
    values: dict[str, Any],
    upstream_by_id: dict[str, dict[str, Any]],
    *,
    enabled_output_ids: set[str] | None = None,
) -> tuple[dict[str, Any], str]:
    """Deep-copy/compile workflow API graph, inject bound/overridden inputs, and return (api_graph, effective_prompt)."""
    ports = workflow.get("ports") or []

    # Check if any bypassed optional port was explicitly bound or given a value -> unbypass its node(s)
    unbypass_ids: set[str] = set()
    for port in ports:
        if not port.get("bypassed"):
            continue
        pkey = str(port.get("key") or port["name"])
        pname = str(port["name"])
        bound_id = bindings.get(pkey) or bindings.get(pname)
        has_val = pkey in values or pname in values
        if bound_id or has_val:
            unbypass_ids.add(str(port["nodeId"]))

    if unbypass_ids and isinstance(workflow.get("ui"), dict):
        api_graph, _ = compile_ui_to_api(workflow["ui"], unbypass_ids=unbypass_ids)
    else:
        api_graph = copy.deepcopy(workflow.get("api") or {})

    is_legacy_marker = any(
        isinstance(n, dict) and str(n.get("class_type") or "") in PORT_KIND_BY_CLASS
        for n in api_graph.values()
    )

    prompt_texts: list[str] = []

    for port in ports:
        pname = str(port["name"])
        pkey = str(port.get("key") or pname)
        pkind = str(port["kind"])
        prole = str(port.get("role") or pkind)
        targets = port.get("targets") or [{"nodeId": str(port["nodeId"]), "input": "image" if pkind == "image" else "path" if pkind == "media" else "text" if pkind == "text" else "value"}]

        bound_id = bindings.get(pkey) or bindings.get(pname)
        upstream = upstream_by_id.get(bound_id) if bound_id else None
        has_direct_val = (pkey in values and values[pkey] != "") or (pname in values and values[pname] != "")
        direct_val = values[pkey] if pkey in values else values.get(pname)

        if pkind in ("image", "video", "audio", "media"):
            if upstream:
                fp_str = str(upstream.get("filePath") or "")
                if not fp_str or not Path(fp_str).is_file():
                    raise ValueError(f"端口「{pname}」连接的媒体文件不存在：{fp_str}")
                src = Path(fp_str)
                injected_val = str(src.resolve()) if pkind == "media" else _copy_media_to_comfy_input(src)
                for tgt in targets:
                    tnid = str(tgt["nodeId"])
                    tkey = str(tgt["input"])
                    if tnid in api_graph:
                        api_graph[tnid].setdefault("inputs", {})[tkey] = injected_val
            elif is_legacy_marker:
                raise ValueError(f"端口「{pname}」未连接媒体节点或文件不可用")
        elif pkind == "text":
            if upstream:
                raw_txt = (upstream.get("prompt") or upstream.get("content") or "").strip()
                text_val = _resolve_mentions(raw_txt, upstream_by_id)
            elif has_direct_val:
                text_val = str(direct_val)
            elif is_legacy_marker:
                if pname in values:
                    text_val = str(values.get(pname) or "")
                elif port.get("defaultValue") is not None:
                    text_val = str(port.get("defaultValue") or "")
                else:
                    raise ValueError(f"端口「{pname}」未连接且未填写文本")
            else:
                text_val = str(port.get("defaultValue") or "")

            if upstream or has_direct_val or is_legacy_marker:
                for tgt in targets:
                    tnid = str(tgt["nodeId"])
                    tkey = str(tgt["input"])
                    if tnid in api_graph:
                        node_inputs = api_graph[tnid].setdefault("inputs", {})
                        json_path = tgt.get("jsonPath")
                        if json_path:
                            cur_raw = node_inputs.get(tkey)
                            try:
                                obj = json.loads(cur_raw) if isinstance(cur_raw, str) and cur_raw.strip() else (dict(cur_raw) if isinstance(cur_raw, dict) else {})
                            except Exception:
                                obj = {}
                            if not isinstance(obj, dict):
                                obj = {}
                            obj[str(json_path)] = text_val
                            node_inputs[tkey] = json.dumps(obj, ensure_ascii=False)
                        else:
                            node_inputs[tkey] = text_val

            if prole == "prompt" and text_val.strip():
                prompt_texts.append(text_val.strip())
        elif pkind == "select":
            if has_direct_val:
                opts = port.get("options") or []
                if isinstance(direct_val, int) and not isinstance(direct_val, bool):
                    sel_val: Any = direct_val
                elif any(isinstance(o, int) and not isinstance(o, bool) and str(o) == str(direct_val) for o in opts):
                    sel_val = int(direct_val)
                else:
                    sel_val = str(direct_val)
                for tgt in targets:
                    tnid = str(tgt["nodeId"])
                    tkey = str(tgt["input"])
                    if tnid in api_graph:
                        api_graph[tnid].setdefault("inputs", {})[tkey] = sel_val
        elif pkind == "number":
            if upstream:
                raw_v = (upstream.get("prompt") or upstream.get("content") or "").strip()
            elif has_direct_val:
                raw_v = direct_val
            elif is_legacy_marker:
                raw_v = values.get(pname) if pname in values else port.get("defaultValue")
                if raw_v is None or raw_v == "":
                    raise ValueError(f"端口「{pname}」未连接且未填写数值")
            else:
                raw_v = None

            if raw_v is not None and raw_v != "":
                try:
                    num_val = float(raw_v)
                except Exception as exc:
                    raise ValueError(f"端口「{pname}」数值无效：{raw_v}") from exc
                for tgt in targets:
                    tnid = str(tgt["nodeId"])
                    tkey = str(tgt["input"])
                    if tnid in api_graph:
                        inp_dict = api_graph[tnid].setdefault("inputs", {})
                        orig = inp_dict.get(tkey)
                        inp_dict[tkey] = int(round(num_val)) if (isinstance(orig, int) and not isinstance(orig, bool)) or prole in ("seed", "steps", "width", "height") else num_val
                        # Explicit seed override disables auto-randomize flag
                        if prole == "seed":
                            inp_dict.pop(f"__yoyo_randomize_{tkey}", None)

    # Apply randomize flags & strip internal __yoyo_* metadata
    for node_def in api_graph.values():
        if not isinstance(node_def, dict):
            continue
        inp = node_def.get("inputs")
        if not isinstance(inp, dict):
            continue
        rand_keys = [k for k in inp.keys() if k.startswith("__yoyo_randomize_")]
        for rk in rand_keys:
            real_key = rk[len("__yoyo_randomize_"):]
            inp.pop(rk, None)
            if real_key in inp and not isinstance(inp[real_key], list):
                inp[real_key] = random.randint(1, 2**31 - 1)
        for skey in ("seed", "noise_seed"):
            if skey in inp and inp[skey] == "randomize":
                inp[skey] = random.randint(1, 2**31 - 1)

    _prune_disabled_outputs(api_graph, workflow.get("outputs") or [], enabled_output_ids)

    effective_prompt = "\n".join(prompt_texts).strip()
    return api_graph, effective_prompt


def prepare_api_prompt(
    workflow: dict[str, Any],
    canvas_node_id: str,
    bindings: dict[str, str],
    values: dict[str, Any],
    upstream_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Backward-compatible wrapper returning only the prepared API graph."""
    api_graph, _ = prepare_workflow_execution(
        workflow, canvas_node_id, bindings, values, upstream_by_id
    )
    return api_graph


async def stop_comfy_prompt(prompt_id: str, *, node_id: str = "") -> None:
    """Safely cancel a ComfyUI prompt (in-process when inside ComfyUI, HTTP fallback otherwise)."""
    if node_id:
        task = _ACTIVE_POLL_TASKS.pop(node_id, None)
        if task and not task.done():
            task.cancel()

    # 1) Direct in-process cancellation when running inside ComfyUI (instant, port-agnostic)
    handled_in_process = False
    try:
        import nodes as comfy_nodes  # type: ignore
        from server import PromptServer  # type: ignore

        inst = getattr(PromptServer, "instance", None)
        pq = getattr(inst, "prompt_queue", None) if inst is not None else None
        if pq is not None:
            handled_in_process = True
            pq.delete_queue_item(lambda a: len(a) >= 2 and a[1] == prompt_id)
            running, _ = pq.get_current_queue()
            for item in running:
                if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1] == prompt_id:
                    comfy_nodes.interrupt_processing()
                    break
    except Exception:
        pass

    if handled_in_process:
        return

    # 2) HTTP fallback (standalone test / external ComfyUI server)
    base = get_comfy_base_url()
    async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
        try:
            await client.post(f"{base}/queue", json={"delete": [prompt_id]})
        except Exception:
            pass
        try:
            await client.post(f"{base}/interrupt", json={"prompt_id": prompt_id})
        except Exception:
            pass


def _infer_media_kind_from_path(fp: Path, fallback: str = "image") -> str:
    ext = fp.suffix.lower()
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    return fallback


def _extract_history_outputs(
    outputs: dict[str, Any],
    output_meta_by_id: dict[str, dict[str, Any]],
    enabled_output_ids: set[str] | None,
) -> list[dict[str, Any]]:
    """Collect unified output items [{kind, path?, text?, name}] from ComfyUI /history outputs."""
    all_items: list[dict[str, Any]] = []
    filtered_items: list[dict[str, Any]] = []

    for nid, out_val in outputs.items():
        if not isinstance(out_val, dict):
            continue
        meta = output_meta_by_id.get(str(nid), {})
        out_name = str(meta.get("name") or "")
        is_enabled = True if enabled_output_ids is None else (str(nid) in enabled_output_ids)

        node_items: list[dict[str, Any]] = []
        has_yoyo_items = False
        # 1. Legacy YoYoOutput items
        if isinstance(out_val.get("yoyo"), list) and out_val["yoyo"]:
            has_yoyo_items = True
            for item in out_val["yoyo"]:
                if isinstance(item, dict):
                    copied = dict(item)
                    if copied.get("kind") != "text" and isinstance(copied.get("path"), str):
                        fp = Path(copied["path"])
                        if not (
                            _is_within_dir(_get_comfy_dir("output"), fp)
                            or _is_within_dir(_get_comfy_dir("temp"), fp)
                        ):
                            continue
                    node_items.append(copied)

        if not has_yoyo_items:
            # 2. Standard images / gifs (VHS_VideoCombine) / videos (SaveVideo -> images)
            for field_key in ("images", "gifs", "videos"):
                entries = out_val.get(field_key)
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if not isinstance(item, dict) or not item.get("filename"):
                        continue
                    fname = str(item["filename"])
                    sub = str(item.get("subfolder") or "")
                    ftype = str(item.get("type") or "output")
                    resolved = _safe_comfy_asset_path(ftype, fname, sub)
                    if not resolved and isinstance(item.get("fullpath"), str):
                        fp = Path(item["fullpath"])
                        if fp.is_file() and (_is_within_dir(_get_comfy_dir("output"), fp) or _is_within_dir(_get_comfy_dir("temp"), fp)):
                            resolved = fp.resolve()
                    if not resolved:
                        continue
                    kind = _infer_media_kind_from_path(resolved, "video" if field_key == "gifs" and "video" in str(item.get("format", "")) else "image")
                    node_items.append({"name": out_name, "kind": kind, "path": str(resolved)})

            # 3. Audio outputs (SaveAudio / SaveAudioMP3 / PreviewAudio)
            if isinstance(out_val.get("audio"), list):
                for item in out_val["audio"]:
                    if not isinstance(item, dict) or not item.get("filename"):
                        continue
                    resolved = _safe_comfy_asset_path(str(item.get("type") or "output"), str(item["filename"]), str(item.get("subfolder") or ""))
                    if resolved:
                        node_items.append({"name": out_name, "kind": "audio", "path": str(resolved)})

            # 4. Text outputs (PreviewAny / easy showAnything)
            if isinstance(out_val.get("text"), list):
                for t in out_val["text"]:
                    if isinstance(t, str) and t.strip():
                        node_items.append({"name": out_name or "文本输出", "kind": "text", "text": t})

        all_items.extend(node_items)
        if is_enabled:
            filtered_items.extend(node_items)

    return filtered_items if filtered_items else all_items


async def _poll_workflow_result(
    node_id: str,
    prompt_id: str,
    workflow_name: str,
    *,
    effective_prompt: str = "",
    output_meta_by_id: dict[str, dict[str, Any]] | None = None,
    enabled_output_ids: set[str] | None = None,
) -> None:
    from .actions.common import attach_result_node, expand_home, get_node_row, get_project_row
    from .actions.records import record_generation_outcome
    from .actions.tools import deliver_generated_file, mark_node_failed

    base = get_comfy_base_url()
    meta_map = output_meta_by_id or {}
    def _still_working() -> bool:
        with db_transaction() as conn:
            cur = get_node_row(conn, node_id)
            return bool(cur and cur["gen_status"] == "working" and cur["gen_task_id"] == prompt_id)

    def _fail_in_db(msg: str) -> None:
        with db_transaction() as conn:
            mark_node_failed(conn, node_id, msg, engine="workflow")

    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            for _ in range(3600):
                await asyncio.sleep(1.0)
                if not await asyncio.to_thread(_still_working):
                    return

                try:
                    resp = await client.get(f"{base}/history/{prompt_id}")
                except Exception:
                    continue
                if resp.status_code != 200:
                    continue
                hist = resp.json()
                entry = hist.get(prompt_id)
                if not isinstance(entry, dict):
                    continue

                status_info = entry.get("status") or {}
                if status_info.get("status_str") == "error":
                    msgs = status_info.get("messages") or []
                    err_text = "ComfyUI 执行工作流失败"
                    for m in msgs:
                        if isinstance(m, list) and len(m) >= 2 and m[0] == "execution_error":
                            d = m[1] if isinstance(m[1], dict) else {}
                            err_text = f"{d.get('node_type', '节点')} 出错：{d.get('exception_message', '未知错误')}"
                            break
                    await asyncio.to_thread(_fail_in_db, err_text)
                    return

                outputs = entry.get("outputs") or {}
                if not status_info.get("completed"):
                    continue

                collected = _extract_history_outputs(outputs, meta_map, enabled_output_ids)

                def _land_all() -> None:
                    with db_transaction() as conn:
                        node = get_node_row(conn, node_id)
                        if not node or node["gen_status"] != "working":
                            return
                        proj = get_project_row(conn, node["project_id"])
                        if not proj:
                            mark_node_failed(conn, node_id, "项目不存在", engine="workflow")
                            return
                        if not collected:
                            mark_node_failed(
                                conn,
                                node_id,
                                "工作流已完成，但未检测到任何保存或预览输出节点的结果",
                                engine="workflow",
                            )
                            return

                        proj_dir = Path(expand_home(proj["workspace_dir"])).resolve()
                        proj_dir.mkdir(parents=True, exist_ok=True)
                        last_result_id: str | None = None
                        landed_count = 0
                        last_err: str | None = None

                        for idx, item in enumerate(collected):
                            kind = item.get("kind", "image")
                            out_name = item.get("name") or workflow_name
                            title_str = f"{workflow_name} · {out_name}" if out_name and out_name != workflow_name else workflow_name
                            if kind == "text":
                                txt = str(item.get("text") or "")
                                r = attach_result_node(
                                    conn,
                                    node,
                                    kind="text",
                                    title=title_str,
                                    content=txt,
                                    prompt=txt,
                                )
                                last_result_id = str(r["id"])
                                landed_count += 1
                            else:
                                src_path = Path(str(item.get("path") or ""))
                                if not src_path.is_file():
                                    last_err = f"输出文件不存在：{src_path}"
                                    continue
                                dest_path = proj_dir / f"wf_{node_id[:8]}_{now_ms()}_{idx}{src_path.suffix}"
                                shutil.copy2(src_path, dest_path)
                                conn.execute(
                                    "UPDATE canvas_nodes SET gen_status='working' WHERE id=?",
                                    (node_id,),
                                )
                                res = deliver_generated_file(
                                    conn,
                                    node_id=node_id,
                                    file_path=str(dest_path),
                                    kind=kind if kind in ("image", "video", "audio") else "image",
                                    title=title_str,
                                    prompt=effective_prompt,
                                    engine="workflow",
                                    force_attach=True,
                                )
                                if res.get("status") == "done" and res.get("resultNodeId"):
                                    last_result_id = str(res["resultNodeId"])
                                    landed_count += 1
                                elif res.get("error"):
                                    last_err = str(res["error"])

                        if landed_count == 0:
                            mark_node_failed(
                                conn,
                                node_id,
                                last_err or "工作流未产出可用的结果文件",
                                engine="workflow",
                            )
                            return

                        conn.execute(
                            """
                            UPDATE canvas_nodes SET
                                status='success', gen_status='done', gen_error=NULL,
                                gen_started_at=NULL, gen_task_id=NULL, updated_at=?
                            WHERE id=?
                            """,
                            (now_ms(), node_id),
                        )
                        record_generation_outcome(
                            conn,
                            node,
                            status="done",
                            result_node_id=last_result_id,
                            gen_engine="workflow",
                        )

                await asyncio.to_thread(_land_all)
                return

        await asyncio.to_thread(_fail_in_db, "工作流执行超时（超过 1 小时未完成）")
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.exception("[workflow] polling failed for %s", node_id)
        await asyncio.to_thread(_fail_in_db, f"工作流轮询异常：{exc}")
    finally:
        _ACTIVE_POLL_TASKS.pop(node_id, None)


_ACTIVE_PROMPT_ID: str | None = None


def record_comfy_progress_event(event: str, data: Any) -> None:
    global _ACTIVE_PROMPT_ID
    if not isinstance(data, dict):
        return
    pid = str(data.get("prompt_id") or "").strip()
    if event in ("execution_start", "executing") and pid:
        _ACTIVE_PROMPT_ID = pid
    if not pid and event == "progress":
        pid = _ACTIVE_PROMPT_ID or ""
    if not pid:
        return
    if len(_PROMPT_PROGRESS) > 200 and pid not in _PROMPT_PROGRESS:
        oldest = next(iter(_PROMPT_PROGRESS))
        _PROMPT_PROGRESS.pop(oldest, None)
    cur = _PROMPT_PROGRESS.setdefault(
        pid,
        {"promptId": pid, "state": "running", "value": 0, "max": 0, "percent": 0, "node": None},
    )
    if event == "execution_start":
        cur["state"] = "running"
        cur["value"] = 0
        cur["max"] = 0
        cur["percent"] = 0
    elif event == "executing":
        node_ref = data.get("node")
        cur["node"] = str(node_ref) if node_ref is not None else None
        if node_ref is None:
            cur["state"] = "done"
            cur["percent"] = 100
    elif event == "progress":
        val = int(data.get("value") or 0)
        mx = int(data.get("max") or 0)
        cur["value"] = val
        cur["max"] = mx
        cur["percent"] = min(100, max(0, round(val * 100 / mx))) if mx > 0 else 0
    elif event == "progress_state":
        nodes_map = data.get("nodes")
        if isinstance(nodes_map, dict):
            running_nodes = [
                n for n in nodes_map.values()
                if isinstance(n, dict) and str(n.get("state") or "") == "running"
            ]
            # Prefer a running node that reports step max > 0, else first running node
            target = next((n for n in running_nodes if float(n.get("max") or 0) > 0), None)
            if target is None and running_nodes:
                target = running_nodes[0]
            if target is not None:
                val = int(round(float(target.get("value") or 0)))
                mx = int(round(float(target.get("max") or 0)))
                cur["node"] = str(target.get("display_node_id") or target.get("node_id") or cur.get("node") or "")
                cur["value"] = val
                cur["max"] = mx
                cur["percent"] = min(100, max(0, round(val * 100 / mx))) if mx > 0 else 0
    elif event == "execution_error":
        cur["state"] = "error"


def is_workflow_polling(node_id: str) -> bool:
    t = _ACTIVE_POLL_TASKS.get(node_id)
    return bool(t and not t.done())


def get_comfy_progress(prompt_id: str, node_id: str = "") -> dict[str, Any] | None:
    pid = (prompt_id or "").strip()
    if not pid and node_id:
        try:
            row = None
            with db_transaction() as conn:
                row = conn.execute(
                    "SELECT gen_task_id FROM canvas_nodes WHERE id = ?",
                    (node_id.strip(),),
                ).fetchone()
            if row and row["gen_task_id"]:
                pid = str(row["gen_task_id"]).strip()
        except Exception:
            pass
    if not pid:
        return None
    return _PROMPT_PROGRESS.get(pid)


def start_workflow_poll(
    node_id: str,
    prompt_id: str,
    workflow_name: str,
    *,
    effective_prompt: str = "",
    output_meta_by_id: dict[str, dict[str, Any]] | None = None,
    enabled_output_ids: set[str] | None = None,
) -> None:
    if prompt_id:
        _PROMPT_PROGRESS.setdefault(
            prompt_id,
            {"promptId": prompt_id, "state": "queued", "value": 0, "max": 0, "percent": 0, "node": None},
        )
    prev = _ACTIVE_POLL_TASKS.pop(node_id, None)
    if prev and not prev.done():
        prev.cancel()
    task = asyncio.create_task(
        _poll_workflow_result(
            node_id,
            prompt_id,
            workflow_name,
            effective_prompt=effective_prompt,
            output_meta_by_id=output_meta_by_id,
            enabled_output_ids=enabled_output_ids,
        )
    )
    _ACTIVE_POLL_TASKS[node_id] = task
