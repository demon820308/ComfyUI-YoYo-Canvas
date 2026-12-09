"""Tool dispatch, video poster/proxy helpers, and shared deliver_generated_file."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..blobs import object_path_for, put_blob
from ..config import get_comfy_base_url
from ..db import db_transaction, now_ms
from ..media.files import mirror_blob_to_file, probe_media_file
from ..media.ops import (
    compose_video,
    extract_audio,
    extract_frames,
    make_playback_proxy,
    make_poster,
)
from . import register_action
from .common import (
    attach_result_node,
    expand_home,
    ext_for_mime,
    get_node_row,
    get_project_row,
    is_in_project_dir,
    measured_card_size,
    normalize_image_ratio,
    opt_str,
    project_dir_base,
    record_media_asset,
    req_str,
    safe_blob_url,
)
from .records import record_generation_outcome


def guess_mime(path: str, fallback: str = "application/octet-stream") -> str:
    ext = Path(path).suffix.lower()
    known = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
    }
    return known.get(ext) or mimetypes.guess_type(path)[0] or fallback


def resolve_usable_file(
    conn: sqlite3.Connection, project: sqlite3.Row, node: sqlite3.Row
) -> str | None:
    if node["file_path"]:
        fp = Path(expand_home(node["file_path"]))
        if fp.is_file():
            return str(fp)
    if node["media_blob_key"]:
        try:
            fp_str = mirror_blob_to_file(
                node["media_blob_key"],
                project_dir_base(project),
                f"{node['id']}{ext_for_mime(node['mime_type'])}",
                expand_home(project["workspace_dir"]),
            )
            conn.execute(
                "UPDATE canvas_nodes SET file_path = ?, updated_at = ? WHERE id = ?",
                (fp_str, now_ms(), node["id"]),
            )
            return fp_str
        except Exception:
            return None
    return None


def ensure_poster(conn: sqlite3.Connection, node: sqlite3.Row) -> str | None:
    if node["type"] != "video" or node["poster_blob_key"]:
        return node["poster_blob_key"]
    proj = get_project_row(conn, node["project_id"])
    if not proj:
        return None
    fp = resolve_usable_file(conn, proj, node)
    if not fp:
        return None
    poster_path = make_poster(
        fp, expand_home(proj["workspace_dir"]), f"poster-{node['id'][:8]}.jpg"
    )
    if not poster_path:
        return None
    key = f"media/{node['project_id']}/{node['id']}-poster"
    put_blob(key, Path(poster_path).read_bytes(), "image/jpeg")
    conn.execute(
        "UPDATE canvas_nodes SET poster_blob_key = ?, updated_at = ? WHERE id = ?",
        (key, now_ms(), node["id"]),
    )
    return key


def ensure_proxy(conn: sqlite3.Connection, node: sqlite3.Row) -> str | None:
    if node["type"] != "video" or node["proxy_blob_key"]:
        return node["proxy_blob_key"]
    proj = get_project_row(conn, node["project_id"])
    if not proj:
        return None
    fp = resolve_usable_file(conn, proj, node)
    if not fp:
        return None
    proxy_path = make_playback_proxy(
        fp, expand_home(proj["workspace_dir"]), f"proxy-{node['id'][:8]}.mp4"
    )
    if not proxy_path:
        return None
    key = f"media/{node['project_id']}/{node['id']}-proxy"
    put_blob(key, Path(proxy_path).read_bytes(), "video/mp4")
    conn.execute(
        "UPDATE canvas_nodes SET proxy_blob_key = ?, updated_at = ? WHERE id = ?",
        (key, now_ms(), node["id"]),
    )
    return key


def attach_produced_file(
    conn: sqlite3.Connection,
    source_node: sqlite3.Row,
    *,
    file_path: str,
    kind: str,
    title: str,
    prompt: str = "",
) -> str:
    p = Path(file_path)
    mime = guess_mime(file_path, f"{kind}/octet-stream")
    blob_key = f"media/{source_node['project_id']}/{uuid.uuid4()}"
    put_blob(blob_key, p.read_bytes(), mime)

    gen_size: str | None = None
    gen_ratio: str | None = None
    gen_duration: int | None = None
    if kind != "audio":
        try:
            probe = probe_media_file(file_path)
            if probe.get("width") and probe.get("height"):
                gen_size = f"{probe['width']}x{probe['height']}"
                if kind == "image":
                    gen_ratio = normalize_image_ratio(f"{probe['width']}:{probe['height']}")
                elif kind == "video":
                    gen_ratio = f"{probe['width']}:{probe['height']}"
            if probe.get("duration"):
                gen_duration = max(1, round(float(probe["duration"])))
        except Exception:
            pass

    row = attach_result_node(
        conn,
        source_node,
        kind=kind,
        title=title,
        prompt=prompt,
        media_blob_key=blob_key,
        mime_type=mime,
        file_path=str(p.resolve()),
        gen_ratio=gen_ratio,
        gen_size=gen_size,
        gen_duration=gen_duration,
    )
    return str(row["id"])


def deliver_generated_file(
    conn: sqlite3.Connection,
    *,
    node_id: str,
    file_path: str,
    kind: str,
    title: str | None = None,
    prompt: str | None = None,
    engine: str = "workflow",
    force_attach: bool = False,
) -> dict[str, Any]:
    node = get_node_row(conn, node_id)
    if not node:
        return {"status": "failed", "resultNodeId": None, "error": "节点不存在"}
    if node["gen_status"] not in ("working", "queued"):
        return {
            "status": "failed",
            "resultNodeId": None,
            "error": "该节点的生成已停止或已结束，忽略这次迟到交付",
        }
    proj = get_project_row(conn, node["project_id"])
    if proj and not is_in_project_dir(proj, file_path):
        err = f"成片不在本项目的工作目录内（{expand_home(proj['workspace_dir'])}），已拒绝回传"
        mark_node_failed(conn, node_id, err, engine=engine)
        return {"status": "failed", "resultNodeId": None, "error": err}

    p = Path(file_path)
    if not p.is_file():
        err = f"交付的文件不存在：{file_path}"
        mark_node_failed(conn, node_id, err, engine=engine)
        return {"status": "failed", "resultNodeId": None, "error": err}

    mime = guess_mime(file_path)
    if not mime.startswith(f"{kind}/"):
        err = f"交付的文件类型不匹配（期望 {kind}/*，实际 {mime}）"
        mark_node_failed(conn, node_id, err, engine=engine)
        return {"status": "failed", "resultNodeId": None, "error": err}

    gen_size: str | None = None
    gen_ratio: str | None = node["gen_ratio"]
    gen_duration: int | None = node["gen_duration"]
    if kind != "audio":
        try:
            probe = probe_media_file(file_path)
            if probe.get("width") and probe.get("height"):
                gen_size = f"{probe['width']}x{probe['height']}"
                if kind == "image":
                    gen_ratio = normalize_image_ratio(f"{probe['width']}:{probe['height']}")
            if probe.get("duration"):
                gen_duration = max(1, round(float(probe["duration"])))
        except Exception:
            pass

    result_id = str(uuid.uuid4())
    blob_key = f"media/{node['project_id']}/{result_id}"
    put_blob(blob_key, p.read_bytes(), mime)

    default_title = "生成图片" if kind == "image" else "生成视频" if kind == "video" else "生成音频"
    result_title = title or (f"{node['title']} · {default_title}" if node["title"] else default_title)
    own_prompt = (node["prompt"] or node["content"] or "").strip()
    record_prompt = (prompt or "").strip() or own_prompt

    in_place = (not force_attach) and (node["type"] == kind)
    ts = now_ms()
    if in_place:
        w, h = float(node["width"]), float(node["height"])
        if gen_size and kind in ("image", "video") and not node["free_resize"]:
            fitted = measured_card_size(gen_size, kind)
            if fitted:
                w, h = float(fitted[0]), float(fitted[1])
        conn.execute(
            """
            UPDATE canvas_nodes SET
                width = ?, height = ?, content = '', status = 'success',
                gen_status = 'done', gen_error = NULL, gen_started_at = NULL,
                gen_task_id = NULL, gen_claim_token = NULL,
                gen_ratio = ?, gen_size = ?, gen_duration = ?, gen_kind = ?,
                media_blob_key = ?, mime_type = ?, file_path = ?,
                poster_blob_key = NULL, proxy_blob_key = NULL, updated_at = ?
            WHERE id = ?
            """,
            (w, h, gen_ratio, gen_size, gen_duration, kind, blob_key, mime, str(p.resolve()), ts, node["id"]),
        )
        landed_id = str(node["id"])
    else:
        landed_row = attach_result_node(
            conn,
            node,
            kind=kind,
            title=result_title,
            prompt=record_prompt,
            media_blob_key=blob_key,
            mime_type=mime,
            file_path=str(p.resolve()),
            gen_ratio=gen_ratio,
            gen_size=gen_size,
            gen_duration=gen_duration,
        )
        landed_id = str(landed_row["id"])
        conn.execute(
            """
            UPDATE canvas_nodes SET
                status = 'success', gen_status = 'done', gen_error = NULL,
                gen_started_at = NULL, gen_task_id = NULL, gen_claim_token = NULL, updated_at = ?
            WHERE id = ?
            """,
            (ts, node["id"]),
        )

    landed = get_node_row(conn, landed_id)
    if landed and kind == "video":
        try:
            ensure_poster(conn, landed)
        except Exception:
            pass
        try:
            fresh = get_node_row(conn, landed_id)
            if fresh:
                ensure_proxy(conn, fresh)
        except Exception:
            pass

    final_landed = get_node_row(conn, landed_id)
    if final_landed:
        record_media_asset(conn, final_landed, title=result_title, prompt=record_prompt)
    record_generation_outcome(
        conn,
        node,
        status="done",
        result_node_id=landed_id,
        gen_engine=engine,
        media_blob_key=blob_key,
        mime_type=mime,
        file_path=str(p.resolve()),
        gen_size=gen_size,
    )
    return {"status": "done", "resultNodeId": landed_id, "error": None}


def mark_node_failed(
    conn: sqlite3.Connection, node_id: str, error: str, engine: str | None = None
) -> None:
    node = get_node_row(conn, node_id)
    ts = now_ms()
    conn.execute(
        """
        UPDATE canvas_nodes SET
            status = 'error', gen_status = 'failed', gen_error = ?,
            gen_started_at = NULL, gen_task_id = NULL, gen_claim_token = NULL, updated_at = ?
        WHERE id = ?
        """,
        (error, ts, node_id),
    )
    if node:
        record_generation_outcome(
            conn, node, status="failed", error=error, gen_engine=engine
        )


def collect_inputs(conn: sqlite3.Connection, node: sqlite3.Row) -> list[sqlite3.Row]:
    edges = conn.execute(
        """
        SELECT from_node_id FROM canvas_edges
        WHERE project_id = ? AND to_node_id = ?
        ORDER BY sort_order ASC, created_at ASC
        """,
        (node["project_id"], node["id"]),
    ).fetchall()
    out: list[sqlite3.Row] = []
    seen: set[str] = set()
    for e in edges:
        src = get_node_row(conn, e["from_node_id"])
        if not src:
            continue
        if src["type"] == "group":
            members = conn.execute(
                "SELECT * FROM canvas_nodes WHERE project_id = ? AND group_id = ? ORDER BY sort_order ASC",
                (node["project_id"], src["id"]),
            ).fetchall()
            for m in members:
                if m["id"] not in seen:
                    seen.add(m["id"])
                    out.append(m)
        elif src["id"] not in seen:
            seen.add(src["id"])
            out.append(src)
    return out


async def prepare_poster(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node:
                return {"posterUrl": None}
            key = ensure_poster(conn, node)
            return {"posterUrl": safe_blob_url(key)}

    return await asyncio.to_thread(_run)


def _encode_image_for_llm(raw_img: bytes) -> dict[str, str]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_img)) as im:
            im = im.convert("RGB")
            if max(im.size) > 1280:
                im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}
    except Exception:
        return {"media_type": "image/png", "data": base64.b64encode(raw_img).decode("ascii")}


def _call_local_agent_llm(
    *,
    system_prompt: str,
    user_text: str,
    images: list[dict[str, str]],
    profile_id: str | None = None,
    skill_names: list[str] | None = None,
) -> str:
    base_url = get_comfy_base_url().rstrip("/")
    with httpx.Client(timeout=180.0, trust_env=False) as client:
        resp = client.post(
            f"{base_url}/local_agent/llm/complete",
            json={
                "system_prompt": system_prompt,
                "user_text": user_text,
                "images": images,
                "profile_id": profile_id or None,
                "skill_names": skill_names or [],
            },
        )
    if resp.status_code == 404:
        raise RuntimeError("未检测到 ComfyUI-LocalAgent 服务，请先安装并重启 ComfyUI")
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or not data.get("ok"):
        raise RuntimeError(str(data.get("error") or f"LLM 请求失败（HTTP {resp.status_code}）"))
    text = str(data.get("text") or "").strip()
    if not text:
        raise RuntimeError("模型未返回任何文本内容")
    return text


async def run_tool_node(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    opts = args.get("options") if isinstance(args.get("options"), dict) else {}

    def _opt(key: str, default: Any = None) -> Any:
        if key in opts and opts[key] is not None:
            return opts[key]
        if key in args and args[key] is not None:
            return args[key]
        return default

    frames_action = _opt("framesAction")
    frames_action = str(frames_action) if frames_action is not None else None
    grid = _opt("grid")
    grid = str(grid) if grid is not None else None
    first_offset = float(_opt("firstOffsetSec", 0.0))
    last_offset = float(_opt("lastOffsetSec", 0.05))
    loop_audio = bool(_opt("loopAudio", True))

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node:
                return {"status": "failed", "error": "节点不存在"}
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                return {"status": "failed", "error": "项目不存在"}
            inputs = collect_inputs(conn, node)
            out_dir = expand_home(proj["workspace_dir"])
            tag = node["id"][:8]
            ntype = node["type"]
            if ntype in ("video-frames", "audio-extract"):
                vid = next((n for n in inputs if n["type"] == "video"), None)
                if not vid:
                    err = f"{'视频抽帧' if ntype == 'video-frames' else '提取音频'}需要连入一个视频节点"
                    mark_node_failed(conn, node_id, err)
                    return {"status": "failed", "error": err}
                vpath = resolve_usable_file(conn, proj, vid)
                if not vpath:
                    err = "连入的视频文件不可用"
                    mark_node_failed(conn, node_id, err)
                    return {"status": "failed", "error": err}
                vid_title = vid["title"] or "视频"
            elif ntype == "video-compose":
                vid = next((n for n in inputs if n["type"] == "video"), None)
                aud = next((n for n in inputs if n["type"] == "audio"), None)
                if not vid or not aud:
                    err = "视频配乐需要同时连入一个视频节点和一个音频节点"
                    mark_node_failed(conn, node_id, err)
                    return {"status": "failed", "error": err}
                vpath = resolve_usable_file(conn, proj, vid)
                apath = resolve_usable_file(conn, proj, aud)
                if not vpath or not apath:
                    err = "连入的视频或音频文件不可用"
                    mark_node_failed(conn, node_id, err)
                    return {"status": "failed", "error": err}
                vid_title = vid["title"] or "视频"
            elif ntype == "video-relay":
                relay_action = str(opts.get("relayAction") or "")
                if relay_action != "ai-prompt":
                    err = "视频接力需连接右侧 ComfyUI 工作流节点，并在工作流节点上运行"
                    mark_node_failed(conn, node_id, err, engine="local")
                    return {"status": "failed", "error": err}
                vid = next((n for n in inputs if n["type"] == "video"), None)
                if not vid:
                    err = "视频接力 AI 续写需要先连入一个视频节点"
                    mark_node_failed(conn, node_id, err, engine="local")
                    return {"status": "failed", "error": err}
                vpath = resolve_usable_file(conn, proj, vid)
                if not vpath:
                    err = "连入的视频文件不可用"
                    mark_node_failed(conn, node_id, err, engine="local")
                    return {"status": "failed", "error": err}
                from .generation import collect_video_source_prompt, parse_video_relay_config

                cfg_offset, _wrap, legacy_prompt = parse_video_relay_config(node["content"])
                raw_offset = opts.get("lastOffsetSec")
                relay_offset = float(raw_offset) if raw_offset is not None else cfg_offset
                if "h3Format" in opts:
                    relay_h3_format = bool(opts.get("h3Format"))
                else:
                    try:
                        relay_h3_format = bool(json.loads(node["content"] or "{}").get("h3Format", False))
                    except Exception:
                        relay_h3_format = False
                if "noDialogue" in opts:
                    relay_no_dialogue = bool(opts.get("noDialogue"))
                else:
                    try:
                        relay_no_dialogue = bool(json.loads(node["content"] or "{}").get("noDialogue", False))
                    except Exception:
                        relay_no_dialogue = False
                relay_prev_prompt = collect_video_source_prompt(conn, vid)
                relay_text_hints = [
                    (n["prompt"] or n["content"] or "").strip()
                    for n in inputs
                    if n["type"] in ("text", "sticky-note")
                ]
                relay_user_dir = "\n".join(
                    p for p in [(node["prompt"] or legacy_prompt).strip(), *relay_text_hints] if p
                )
            elif ntype == "llm-prompt":
                llm_images: list[dict[str, str]] = []
                llm_texts: list[str] = []
                for inp in inputs:
                    if inp["type"] in ("text", "sticky-note"):
                        t = (inp["prompt"] or inp["content"] or "").strip()
                        if t:
                            llm_texts.append(t)
                    elif inp["type"] in ("image", "image-mask", "video") and len(llm_images) < 4:
                        raw_img: bytes | None = None
                        if inp["type"] == "video":
                            pkey = ensure_poster(conn, inp)
                            if pkey:
                                bp = object_path_for(pkey)
                                if bp.is_file():
                                    raw_img = bp.read_bytes()
                        else:
                            fp = resolve_usable_file(conn, proj, inp)
                            if fp and Path(fp).is_file():
                                raw_img = Path(fp).read_bytes()
                            elif inp["media_blob_key"]:
                                bp = object_path_for(inp["media_blob_key"])
                                if bp.is_file():
                                    raw_img = bp.read_bytes()
                        if raw_img:
                            llm_images.append(_encode_image_for_llm(raw_img))
                llm_instruction = (node["prompt"] or "").strip()
                raw_cfg = (node["content"] or "").strip()
                llm_profile_id = ""
                llm_skill_names: list[str] = []
                llm_mode = ""
                three_view_preset = "normal"
                if raw_cfg.startswith("{"):
                    try:
                        parsed_cfg = json.loads(raw_cfg)
                        if isinstance(parsed_cfg, dict):
                            llm_mode = str(parsed_cfg.get("mode") or "").strip()
                            llm_profile_id = str(parsed_cfg.get("profileId") or "").strip()
                            if str(parsed_cfg.get("threeViewPreset") or "").strip() == "ghost":
                                three_view_preset = "ghost"
                            if isinstance(parsed_cfg.get("skillNames"), list):
                                llm_skill_names = [str(s).strip() for s in parsed_cfg["skillNames"] if str(s).strip()]
                            prompts_map = parsed_cfg.get("prompts")
                            if isinstance(prompts_map, dict) and llm_mode in prompts_map:
                                llm_instruction = str(prompts_map.get(llm_mode) or "").strip()
                    except Exception:
                        pass
                elif raw_cfg in ("reverse", "expand", "three-view", "custom"):
                    llm_mode = raw_cfg
                if not llm_mode:
                    llm_mode = "reverse" if llm_images else "expand"
                if llm_mode == "three-view" and not llm_instruction:
                    llm_instruction = (
                        "请根据参考图或设定生成幽灵人台（无头）三视图角色设定卡，固定 16:9"
                        if three_view_preset == "ghost"
                        else "请根据参考图或设定生成正常三视图角色设定卡，固定 16:9"
                    )
                if not llm_images and not llm_texts and not llm_instruction:
                    err = "请先连入图片/文本节点，或在卡片内填写提示词指令"
                    mark_node_failed(conn, node_id, err, engine="local")
                    return {"status": "failed", "error": err}
            else:
                err = "不是工具节点"
                mark_node_failed(conn, node_id, err, engine="local")
                return {"status": "failed", "error": err}

        # Run slow FFmpeg subprocess or LLM HTTP call outside _DB_LOCK
        llm_result_text = ""
        try:
            if ntype == "video-frames":
                grid_map = {
                    "3x3": (3, 3, False),
                    "4x3": (4, 3, False),
                    "4x4": (4, 4, False),
                    "auto": (3, 2, True),
                }
                gc, gr, ga = grid_map.get(grid or "", (3, 2, False))
                frames = extract_frames(
                    vpath,
                    out_dir,
                    f"frames-{tag}-{now_ms()}",
                    mode=frames_action or "all",
                    first_offset_sec=first_offset,
                    last_offset_sec=last_offset,
                    grid_cols=gc,
                    grid_rows=gr,
                    grid_auto=ga,
                )
            elif ntype == "audio-extract":
                apath_out = extract_audio(vpath, out_dir, f"audio-{tag}-{now_ms()}.mp3")
            elif ntype == "video-compose":
                cpath = compose_video(vpath, apath, out_dir, f"composed-{tag}-{now_ms()}.mp4", loop_audio=loop_audio)
            elif ntype == "video-relay":
                relay_dir = str(Path(tempfile.gettempdir()) / "yoyo_canvas_relay")
                frames = extract_frames(
                    vpath,
                    relay_dir,
                    f"relay-{tag}-{now_ms()}",
                    mode="last",
                    last_offset_sec=relay_offset,
                )
                last_path = frames.get("lastPath")
                if not last_path or not Path(last_path).is_file():
                    raise RuntimeError("未能从原视频提取到尾帧")
                relay_img = _encode_image_for_llm(Path(last_path).read_bytes())
                if relay_h3_format:
                    silent_rule = (
                        "所有角色全程保持沉默，严禁编写任何人物对白、旁白或人声，并在 overall_soundscape 中明确写明无对白（No dialogue, no spoken voice）；"
                        if relay_no_dialogue
                        else ""
                    )
                    relay_sys = (
                        "你是严格遵循 MiniMax H3 提示词规范的 AI 视频续写专家。"
                        "请仔细观察提供的原视频尾帧图片（作为下一段 I2VA 视频的首帧参考），"
                        "结合前段视频提示词与用户续接方向，严格按照 Active Skill Packs 中 minimax-h3 的 I2VA 格式编写下一段续接提示词。"
                        "要求：包含首帧对齐指令与 integrated_multimodal_description、overall_soundscape、non_diegetic_music 三个字段（英文描述，保留原语言台词/歌词）；"
                        f"{silent_rule}"
                        "紧接尾帧当前姿态、光影、人物外观与场景继续推进后续动作与运镜，不要重复前段已完成的动作；"
                        "只输出最终 H3 提示词正文，不要任何解释或多余寒暄。"
                    )
                else:
                    silent_rule = (
                        "所有角色全程保持沉默，严禁编写任何人物对白、旁白、张嘴说话或人声描述；"
                        if relay_no_dialogue
                        else "仅当前段明确包含台词、旁白或背景音乐时才延续对应声音，否则不要强行加入人声说话；"
                    )
                    relay_sys = (
                        "你是专业的 AI 视频续写提示词专家。请仔细观察提供的原视频尾帧图片，"
                        "结合前段视频提示词与用户续接方向，编写一段可直接用于图生视频（I2V）模型的下一段续接提示词。"
                        "要求：紧接尾帧画面当前姿态、光影、人物外观与场景继续推进后续动作与运镜；"
                        f"不要重复前段已经完成的动作；{silent_rule}"
                        "只输出最终提示词正文，不要任何解释或多余寒暄。"
                    )
                relay_parts = ["请根据这张原视频尾帧编写下一段视频的续接提示词。"]
                if relay_prev_prompt:
                    relay_parts.append(f"前段视频提示词：\n{relay_prev_prompt}")
                if relay_user_dir:
                    relay_parts.append(f"用户续接方向 / 参考文本：\n{relay_user_dir}")
                llm_result_text = _call_local_agent_llm(
                    system_prompt=relay_sys,
                    user_text="\n\n".join(relay_parts),
                    images=[relay_img],
                    skill_names=["minimax-h3"] if relay_h3_format else [],
                )
            elif ntype == "llm-prompt":
                three_view_prompts = {
                    "normal": (
                        "你是严格遵循 yoyo-lira 写实角色设定规范的 AI 提示词专家。请根据输入参考图及用户要求，用流畅自然的中文散文（1000 汉字以内，纯正向描述、禁止使用否定词堆砌或手绘/原画/设定集等插画词）编写【正常三视图 · 16:9 写实角色设定卡】中文提示词，严格包含以下结构：\n"
                        "1) 整体构图：画面比例固定为 16:9 横版，在同一张无分割线、无边框的平坦中性灰棚拍背景与同一地面上，从左到右横向并排展示同一位真实人物的三联写实棚拍照片；\n"
                        "2) 左侧特写头像面板：证件照式构图，头部端正水平、正对镜头、视线平视、头发静止对称、中性表情；\n"
                        "3) 中间正面全身面板：人物站姿端正、正对镜头、双臂自然垂放体侧，完整呈现身材比例与从领口到鞋履的全套服装；\n"
                        "4) 右侧背面全身面板：正背对镜头站立，清晰记录背面发型与服装背部结构；\n"
                        "5) 在三联中重复锁定同一人物身份锚点与完全一致的服装材质细节，采用侧向主光、60/30/10 色彩比例分配与一条简洁的摄影技术参数描述；只输出最终中文提示词正文，不要多余寒暄。"
                    ),
                    "ghost": (
                        "你是严格遵循 yoyo-lira-nohead（幽灵人台 / 无头三视图变体）规范的 AI 提示词专家。请根据输入参考图及用户要求，用流畅自然的中文散文（1000 汉字以内，不要使用负面标签堆砌，也不要使用手绘/原画/设定集等插画词）编写【幽灵人台（无头）三视图 · 16:9 写实角色设定卡】中文提示词，必须严格包含以下三联结构与核心描述：\n"
                        "1) 整体构图：画面比例固定为 16:9 横版，在同一张无分割线、无边框的平坦中性灰棚拍背景与同一地面上，从左到右横向并排展示三联写实棚拍照片，三个面板分工承载身份；\n"
                        "2) 左侧特写头像面板（全图唯一可读的人脸）：头部端正水平、正对镜头、视线平视、头发静止对称、中性表情；\n"
                        "3) 中间正面全身面板（幽灵人台 / 隐形穿着者，最关键）：必须明确写出中间正面全身展示的是由隐形穿着者撑起的同款服装（如同电商幽灵人台棚拍），具有自然的肩宽与肩斜轮廓、正面直立、双臂自然垂放体侧、约占面板高度四分之三；该面板中完全没有头、没有脖子、没有头发，肩膀上方直接留白为平坦中性灰背景，领口或连帽保持穿着时的空置立体形态且内部呈柔和阴影，仅承载身材比例、轮廓与从领口到鞋履的全套服装；\n"
                        "4) 右侧背面全身面板：保留头部以正背面视角完整记录背面发型与服装背部结构（不露脸）；\n"
                        "5) 在三联中保持服装材质、结构与细节完全一致，使用侧向主光、60/30/10 色彩比例与一条简洁的摄影技术参数描述；只输出最终中文提示词正文，不要多余寒暄。"
                    ),
                }
                sys_prompts = {
                    "reverse": "你是专业 AI 绘画与视频提示词专家。请仔细观察输入图片，反推出可直接用于 ComfyUI 生图/生视频的高质量提示词（包含主体、构图、光线、镜头、风格与细节），只输出最终提示词正文，不要多余寒暄。",
                    "expand": "你是专业 AI 提示词优化专家。请将用户的简短想法或草稿扩写润色为细节丰富、画面感强、可直接用于 ComfyUI 生成的高质量提示词，只输出最终提示词正文，不要多余寒暄。",
                    "three-view": three_view_prompts[three_view_preset],
                    "custom": "你是专业 AI 提示词与分镜助手。请严格按照用户的自定义指令与输入内容生成高质量结果，只输出最终结果正文，不要多余寒暄。",
                }
                parts: list[str] = []
                if llm_instruction:
                    parts.append(f"指令：{llm_instruction}")
                if llm_texts:
                    parts.append("参考文本：\n" + "\n---\n".join(llm_texts))
                if not parts:
                    parts.append("请根据输入图片反推高质量生成提示词。")
                base_url = get_comfy_base_url().rstrip("/")
                if llm_mode == "custom" and llm_skill_names:
                    sys_base = (
                        "你是一个严格遵循 Skill 规范的 AI 提示词助手。请严格按照下方 Active Skill Packs 中的规则、模板、数量与输出格式要求完成任务，不要擅自删减或合并条目。"
                        "如果任务需要输出多条彼此独立的提示词（例如多个分镜或视频提示词），请在每条独立提示词之间使用单独一行的 `<<<SPLIT>>>` 分隔；若只需单条结果则不要输出分隔符。"
                    )
                else:
                    sys_base = sys_prompts.get(llm_mode) or sys_prompts["custom"]
                    if llm_skill_names and llm_mode != "three-view":
                        sys_base += (
                            "\n\n重要：用户已显式指定以下 Skill 技能规范，请优先严格遵循 Active Skill Packs 中的模板、结构、数量与约束。"
                            "若 Skill 要求输出多条独立提示词，请在每条之间用单独一行的 `<<<SPLIT>>>` 分隔。"
                        )
                req_skills = [] if llm_mode == "three-view" else llm_skill_names
                llm_result_text = _call_local_agent_llm(
                    system_prompt=sys_base,
                    user_text="\n\n".join(parts),
                    images=llm_images,
                    profile_id=llm_profile_id or None,
                    skill_names=req_skills,
                )
        except Exception as exc:
            msg = str(exc)
            with db_transaction() as conn:
                mark_node_failed(conn, node_id, msg, engine="local")
            return {"status": "failed", "error": msg}

        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node:
                return {"status": "failed", "error": "节点不存在"}
            if ntype == "video-frames":
                produced = 0
                if frames["firstPath"]:
                    attach_produced_file(
                        conn, node, file_path=frames["firstPath"], kind="image", title=f"{vid_title} · 首帧"
                    )
                    produced += 1
                if frames["lastPath"]:
                    attach_produced_file(
                        conn, node, file_path=frames["lastPath"], kind="image", title=f"{vid_title} · 尾帧"
                    )
                    produced += 1
                if frames["gridPath"]:
                    title = f"{vid_title} · 抽帧表" if grid and grid != "3x2" else f"{vid_title} · 六宫格"
                    attach_produced_file(
                        conn, node, file_path=frames["gridPath"], kind="image", title=title
                    )
                    produced += 1
                if produced == 0:
                    err = "视频抽帧未产出任何图像，请确认 ffmpeg 可用且视频有效"
                    mark_node_failed(conn, node_id, err)
                    return {"status": "failed", "error": err}
                conn.execute(
                    "UPDATE canvas_nodes SET status='success', gen_status='done', gen_error=NULL, updated_at=? WHERE id=?",
                    (now_ms(), node_id),
                )
                return {"status": "done", "error": None}
            if ntype == "audio-extract":
                attach_produced_file(
                    conn, node, file_path=apath_out, kind="audio", title=f"{vid_title} · 音频"
                )
                conn.execute(
                    "UPDATE canvas_nodes SET status='success', gen_status='done', gen_error=NULL, updated_at=? WHERE id=?",
                    (now_ms(), node_id),
                )
                return {"status": "done", "error": None}
            if ntype == "video-relay":
                try:
                    cur_cfg = json.loads(node["content"] or "{}")
                    if not isinstance(cur_cfg, dict):
                        cur_cfg = {}
                except Exception:
                    cur_cfg = {}
                cur_cfg["wrapPrompt"] = False
                conn.execute(
                    "UPDATE canvas_nodes SET prompt=?, content=?, status='success', gen_status='done', gen_error=NULL, updated_at=? WHERE id=?",
                    (llm_result_text, json.dumps(cur_cfg, ensure_ascii=False), now_ms(), node_id),
                )
                return {"status": "done", "error": None}
            if ntype == "llm-prompt":
                segments = [seg.strip() for seg in llm_result_text.split("<<<SPLIT>>>") if seg.strip()]
                if not segments:
                    segments = [llm_result_text]
                base_title = node["title"] or "AI 提示词"
                for idx, seg in enumerate(segments, start=1):
                    card_title = f"{base_title} · 结果" if len(segments) == 1 else f"{base_title} · {idx}"
                    attach_result_node(
                        conn,
                        node,
                        kind="text",
                        title=card_title,
                        content=seg,
                        prompt=seg,
                    )
                conn.execute(
                    "UPDATE canvas_nodes SET status='success', gen_status='done', gen_error=NULL, updated_at=? WHERE id=?",
                    (now_ms(), node_id),
                )
                return {"status": "done", "error": None}
            if ntype == "video-compose":
                res_id = attach_produced_file(
                    conn, node, file_path=cpath, kind="video", title=f"{vid_title} · 配乐版"
                )
                res_row = get_node_row(conn, res_id)
                if res_row:
                    try:
                        ensure_poster(conn, res_row)
                    except Exception:
                        pass
            conn.execute(
                "UPDATE canvas_nodes SET status='success', gen_status='done', gen_error=NULL, updated_at=? WHERE id=?",
                (now_ms(), node_id),
            )
            return {"status": "done", "error": None}

    return await asyncio.to_thread(_run)


def register_tool_actions() -> None:
    register_action("preparePoster", prepare_poster)
    register_action("runToolNode", run_tool_node)
