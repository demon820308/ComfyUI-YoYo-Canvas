"""Media upload/replace (P1) and media editing actions (P2)."""

from __future__ import annotations

import asyncio
import base64
import uuid
from typing import Any

from ..blobs import put_blob
from ..db import db_transaction, now_ms
from ..media.files import probe_media_file, write_project_file_b64
from ..media.ops import crop_image, extract_frames, merge_videos, split_image, upscale_image
from . import ValidationError, register_action
from .common import (
    decode_b64_bytes,
    expand_home,
    ext_for_mime,
    get_node_row,
    get_project_row,
    measured_card_size,
    normalize_image_ratio,
    opt_str,
    project_dir_base,
    record_media_asset,
    req_enum,
    req_num,
    req_str,
    reserve_node_seqs,
    to_node,
    validate_media_mime,
)
from .tools import attach_produced_file, ensure_poster, ensure_proxy, resolve_usable_file

MEDIA_KINDS = frozenset({"image", "video", "audio"})


async def replace_node_media(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    file_name = req_str(args, "fileName", max_len=300)
    mime_type = req_str(args, "mimeType", max_len=120)
    data_b64 = req_str(args, "dataBase64", max_len=14_000_000)
    strokes_b64 = opt_str(args, "strokesBase64", max_len=14_000_000)
    mask_state_json = opt_str(args, "maskStateJson", max_len=4_000)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node or node["type"] not in ("image", "image-mask", "video", "audio"):
                raise RuntimeError("replaceNodeMedia: node not found or not a media node")
            clean_mime = validate_media_mime(node["type"], mime_type, "replaceNodeMedia")
            raw_bytes = decode_b64_bytes(data_b64)
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                raise RuntimeError("replaceNodeMedia: project not found")

            blob_key = f"media/{node['project_id']}/{node['id']}"
            put_blob(blob_key, raw_bytes, clean_mime)

            file_path = None
            try:
                file_path = write_project_file_b64(
                    project_dir_base(proj),
                    f"{node['id']}{ext_for_mime(mime_type, '.bin')}",
                    data_b64,
                    expand_home(proj["workspace_dir"]),
                )
            except Exception:
                file_path = None

            gen_size = None
            new_ratio = node["gen_ratio"]
            new_w = float(node["width"])
            new_h = float(node["height"])
            if file_path and node["type"] != "audio":
                try:
                    probe = probe_media_file(file_path)
                    if probe.get("width") and probe.get("height"):
                        gen_size = f"{probe['width']}x{probe['height']}"
                        if node["type"] == "image":
                            new_ratio = normalize_image_ratio(f"{probe['width']}:{probe['height']}")
                        elif node["type"] == "video":
                            new_ratio = f"{probe['width']}:{probe['height']}"
                        fitted = measured_card_size(gen_size, "video" if node["type"] == "video" else "image")
                        if fitted:
                            new_w, new_h = float(fitted[0]), float(fitted[1])
                except Exception:
                    gen_size = None

            poster_key = None
            if node["type"] == "image-mask" and strokes_b64:
                poster_key = f"media/{node['project_id']}/{node['id']}/mask-strokes"
                put_blob(poster_key, decode_b64_bytes(strokes_b64), "image/png")

            new_prompt = (
                mask_state_json
                if node["type"] == "image-mask" and mask_state_json is not None
                else node["prompt"]
            )
            conn.execute(
                """
                UPDATE canvas_nodes SET
                    title = ?, content = '', prompt = ?, width = ?, height = ?, status = 'success',
                    gen_status = 'idle', gen_error = NULL, gen_ratio = ?, gen_size = ?,
                    media_blob_key = ?, mime_type = ?, file_path = ?,
                    poster_blob_key = ?, proxy_blob_key = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    file_name or node["title"],
                    new_prompt,
                    new_w,
                    new_h,
                    new_ratio,
                    gen_size,
                    blob_key,
                    mime_type,
                    file_path,
                    poster_key,
                    now_ms(),
                    node["id"],
                ),
            )
            final_row = get_node_row(conn, node["id"])
            assert final_row is not None
            record_media_asset(
                conn,
                final_row,
                title=final_row["title"] or file_name or "未命名素材",
                prompt=final_row["prompt"] or "",
            )
            return {"node": to_node(final_row), "filePath": file_path}

    return await asyncio.to_thread(_run)


async def upload_media(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    kind = req_enum(args, "kind", MEDIA_KINDS)
    file_name = req_str(args, "fileName", max_len=300)
    mime_type = req_str(args, "mimeType", max_len=120)
    data_b64 = req_str(args, "dataBase64", max_len=14_000_000)
    x = req_num(args, "x")
    y = req_num(args, "y")
    width = req_num(args, "width", min_val=40, max_val=4000)
    height = req_num(args, "height", min_val=30, max_val=4000)

    def _run() -> dict[str, Any]:
        clean_mime = validate_media_mime(kind, mime_type, "uploadMedia")
        raw_bytes = decode_b64_bytes(data_b64)
        with db_transaction() as conn:
            proj = get_project_row(conn, project_id)
            if not proj:
                raise RuntimeError("uploadMedia: project not found")
            node_id = str(uuid.uuid4())
            blob_key = f"media/{project_id}/{node_id}"
            put_blob(blob_key, raw_bytes, clean_mime)

            file_path = None
            if proj:
                try:
                    file_path = write_project_file_b64(
                        project_dir_base(proj),
                        f"{node_id}{ext_for_mime(mime_type, '.bin')}",
                        data_b64,
                        expand_home(proj["workspace_dir"]),
                    )
                except Exception:
                    file_path = None

            gen_size = None
            gen_ratio = "16:9" if kind == "video" else "1:1" if kind == "image" else None
            if file_path and kind != "audio":
                try:
                    probe = probe_media_file(file_path)
                    if probe.get("width") and probe.get("height"):
                        gen_size = f"{probe['width']}x{probe['height']}"
                        if kind == "image":
                            gen_ratio = normalize_image_ratio(f"{probe['width']}:{probe['height']}")
                        elif kind == "video":
                            gen_ratio = f"{probe['width']}:{probe['height']}"
                        fitted = measured_card_size(gen_size, kind)
                        if fitted:
                            width, height = float(fitted[0]), float(fitted[1])
                except Exception:
                    gen_size = None

            ts = now_ms()
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM canvas_nodes WHERE project_id = ?", (project_id,)
            ).fetchone()["c"]
            seq = reserve_node_seqs(conn, project_id, 1)[0]
            conn.execute(
                """
                INSERT INTO canvas_nodes (
                    id, project_id, seq, type, title, x, y, width, height, content, prompt,
                    status, hidden, group_id, color, gen_status, gen_ratio, gen_size, gen_kind,
                    media_blob_key, mime_type, file_path, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 'success', 0, NULL, NULL, 'idle', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    node_id,
                    project_id,
                    seq,
                    kind,
                    file_name,
                    x,
                    y,
                    width,
                    height,
                    gen_ratio,
                    gen_size,
                    kind,
                    blob_key,
                    mime_type,
                    file_path,
                    count,
                    ts,
                    ts,
                ),
            )
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
            final_row = get_node_row(conn, node_id)
            assert final_row is not None
            record_media_asset(
                conn,
                final_row,
                title=final_row["title"] or file_name or "未命名素材",
                prompt="",
            )
            return {"node": to_node(final_row), "filePath": file_path}

    return await asyncio.to_thread(_run)


async def crop_node_image(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    rect = args.get("rect")
    if not isinstance(rect, dict):
        raise ValidationError("rect 必须是对象")
    rx = req_num(rect, "x", min_val=0, max_val=1)
    ry = req_num(rect, "y", min_val=0, max_val=1)
    rw = req_num(rect, "width", min_val=0.0001, max_val=1)
    rh = req_num(rect, "height", min_val=0.0001, max_val=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node or node["type"] != "image":
                return {"status": "failed", "resultNodeId": None, "error": "图片节点不存在"}
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                return {"status": "failed", "resultNodeId": None, "error": "项目不存在"}
            fp = resolve_usable_file(conn, proj, node)
            if not fp:
                return {"status": "failed", "resultNodeId": None, "error": "图片文件不可用"}
            try:
                probe = probe_media_file(fp)
                w, h = probe.get("width"), probe.get("height")
                if not w or not h:
                    return {"status": "failed", "resultNodeId": None, "error": "无法读取原图尺寸"}
                px = max(0, min(w - 1, round(rx * w)))
                py = max(0, min(h - 1, round(ry * h)))
                pw = max(1, min(w - px, round(rw * w)))
                ph = max(1, min(h - py, round(rh * h)))
                out = crop_image(
                    fp,
                    expand_home(proj["workspace_dir"]),
                    f"crop-{node['id'][:8]}-{now_ms()}.png",
                    px,
                    py,
                    pw,
                    ph,
                )
                rid = attach_produced_file(
                    conn, node, file_path=out, kind="image", title=f"{node['title'] or '图片'} · 裁剪"
                )
                return {"status": "done", "resultNodeId": rid, "error": None}
            except Exception as exc:
                return {"status": "failed", "resultNodeId": None, "error": str(exc)}

    return await asyncio.to_thread(_run)


async def split_node_image(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    rows = int(req_num(args, "rows", min_val=1, max_val=12))
    cols = int(req_num(args, "columns", min_val=1, max_val=12))
    h_lines = args.get("horizontalLines")
    v_lines = args.get("verticalLines")
    if not isinstance(h_lines, list) or not isinstance(v_lines, list):
        raise ValidationError("horizontalLines / verticalLines 必须是数组")

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node or node["type"] != "image":
                return {"status": "failed", "resultNodeIds": [], "error": "图片节点不存在"}
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                return {"status": "failed", "resultNodeIds": [], "error": "项目不存在"}
            fp = resolve_usable_file(conn, proj, node)
            if not fp:
                return {"status": "failed", "resultNodeIds": [], "error": "图片文件不可用"}
            try:
                probe = probe_media_file(fp)
                w, h = probe.get("width"), probe.get("height")
                if not w or not h:
                    return {"status": "failed", "resultNodeIds": [], "error": "无法读取原图尺寸"}
                sh = sorted(float(x) for x in h_lines)
                sv = sorted(float(x) for x in v_lines)
                if len(sh) != rows - 1 or len(sv) != cols - 1:
                    return {"status": "failed", "resultNodeIds": [], "error": "切分线数量与行列数不一致"}
                y_bounds = [0, *[round(f * h) for f in sh], h]
                x_bounds = [0, *[round(f * w) for f in sv], w]
                stamp = now_ms()
                tag = node["id"][:8]
                tiles = []
                for r in range(rows):
                    for c in range(cols):
                        tiles.append(
                            {
                                "fileName": f"split-{tag}-{stamp}-{r+1}-{c+1}.png",
                                "x": x_bounds[c],
                                "y": y_bounds[r],
                                "width": max(1, x_bounds[c + 1] - x_bounds[c]),
                                "height": max(1, y_bounds[r + 1] - y_bounds[r]),
                            }
                        )
                paths = split_image(fp, expand_home(proj["workspace_dir"]), tiles)
                res_ids: list[str] = []
                for idx, path in enumerate(paths):
                    r, c = divmod(idx, cols)
                    rid = attach_produced_file(
                        conn,
                        node,
                        file_path=path,
                        kind="image",
                        title=f"{node['title'] or '图片'} · 切分 {r+1}-{c+1}",
                    )
                    res_ids.append(rid)
                # Arrange tiles in a grid below the source image
                tile_rows = [get_node_row(conn, rid) for rid in res_ids]
                col_w = max([80.0] + [float(tr["width"]) for tr in tile_rows if tr])
                row_h = max([80.0] + [float(tr["height"]) for tr in tile_rows if tr])
                ts = now_ms()
                for idx, rid in enumerate(res_ids):
                    r, c = divmod(idx, cols)
                    conn.execute(
                        "UPDATE canvas_nodes SET x = ?, y = ?, updated_at = ? WHERE id = ?",
                        (
                            float(node["x"]) + c * (col_w + 16),
                            float(node["y"]) + float(node["height"]) + 40 + r * (row_h + 16),
                            ts,
                            rid,
                        ),
                    )
                return {"status": "done", "resultNodeIds": res_ids, "error": None}
            except Exception as exc:
                return {"status": "failed", "resultNodeIds": [], "error": str(exc)}

    return await asyncio.to_thread(_run)


async def upscale_node_image(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    target_long = int(req_num(args, "targetLongEdge", min_val=64, max_val=4096))
    algorithm = req_enum(args, "algorithm", frozenset({"high", "bilinear", "nearest"}))

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node or node["type"] != "image":
                return {"status": "failed", "resultNodeId": None, "error": "图片节点不存在"}
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                return {"status": "failed", "resultNodeId": None, "error": "项目不存在"}
            fp = resolve_usable_file(conn, proj, node)
            if not fp:
                return {"status": "failed", "resultNodeId": None, "error": "图片文件不可用"}
            try:
                probe = probe_media_file(fp)
                w, h = probe.get("width"), probe.get("height")
                if not w or not h:
                    return {"status": "failed", "resultNodeId": None, "error": "无法读取原图尺寸"}
                long_edge = max(w, h)
                if target_long <= long_edge:
                    return {
                        "status": "failed",
                        "resultNodeId": None,
                        "error": f"原图长边已是 {long_edge}px，不小于目标 {target_long}px",
                    }
                scale = target_long / long_edge
                even = lambda v: max(2, round(v / 2) * 2)
                nw, nh = even(w * scale), even(h * scale)
                out = upscale_image(
                    fp,
                    expand_home(proj["workspace_dir"]),
                    f"upscale-{node['id'][:8]}-{now_ms()}.png",
                    nw,
                    nh,
                    algorithm,
                )
                rid = attach_produced_file(
                    conn,
                    node,
                    file_path=out,
                    kind="image",
                    title=f"{node['title'] or '图片'} · 放大 {target_long}",
                )
                return {"status": "done", "resultNodeId": rid, "error": None}
            except Exception as exc:
                return {"status": "failed", "resultNodeId": None, "error": str(exc)}

    return await asyncio.to_thread(_run)


async def extract_video_frame_action(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)
    mode = req_enum(args, "mode", frozenset({"first", "last"}))

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node or node["type"] != "video":
                return {"status": "failed", "resultNodeId": None, "error": "视频节点不存在"}
            proj = get_project_row(conn, node["project_id"])
            if not proj:
                return {"status": "failed", "resultNodeId": None, "error": "项目不存在"}
            fp = resolve_usable_file(conn, proj, node)
            if not fp:
                return {"status": "failed", "resultNodeId": None, "error": "视频文件不可用"}
            try:
                frames = extract_frames(
                    fp,
                    expand_home(proj["workspace_dir"]),
                    f"frame-{node['id'][:8]}-{now_ms()}",
                    mode=mode,
                )
                frame_path = frames["firstPath"] if mode == "first" else frames["lastPath"]
                if not frame_path:
                    return {"status": "failed", "resultNodeId": None, "error": "未能提取到视频帧"}
                label = "首帧" if mode == "first" else "尾帧"
                rid = attach_produced_file(
                    conn, node, file_path=frame_path, kind="image", title=f"{node['title'] or '视频'} · {label}"
                )
                return {"status": "done", "resultNodeId": rid, "error": None}
            except Exception as exc:
                return {"status": "failed", "resultNodeId": None, "error": str(exc)}

    return await asyncio.to_thread(_run)


async def merge_videos_action(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    node_ids = args.get("nodeIds")
    if not isinstance(node_ids, list) or len(node_ids) < 2:
        raise ValidationError("nodeIds 至少包含 2 个视频节点")
    raw_trim = args.get("trimSeamFrames")
    try:
        trim_seam_frames = max(0, min(10, int(raw_trim))) if raw_trim is not None else 0
    except (TypeError, ValueError):
        trim_seam_frames = 0

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            proj = get_project_row(conn, project_id)
            if not proj:
                return {"status": "failed", "resultNodeId": None, "error": "项目不存在"}
            sources: list[tuple[Any, str]] = []
            for nid in node_ids:
                n = get_node_row(conn, str(nid))
                if not n or n["type"] != "video":
                    return {"status": "failed", "resultNodeId": None, "error": "所选节点不是视频节点"}
                if n["project_id"] != project_id:
                    return {"status": "failed", "resultNodeId": None, "error": "所选视频不属于当前项目"}
                fp = resolve_usable_file(conn, proj, n)
                if not fp:
                    return {"status": "failed", "resultNodeId": None, "error": "视频文件不可用"}
                sources.append((n, fp))
            try:
                merged = merge_videos(
                    [fp for _, fp in sources],
                    expand_home(proj["workspace_dir"]),
                    f"merged-{now_ms()}.mp4",
                    trim_seam_frames=trim_seam_frames,
                )
                anchor = sources[-1][0]
                rid = attach_produced_file(
                    conn, anchor, file_path=merged, kind="video", title=f"合并视频 ({len(sources)}段)"
                )
                res_row = get_node_row(conn, rid)
                if res_row:
                    try:
                        ensure_poster(conn, res_row)
                    except Exception:
                        pass
                    try:
                        fresh = get_node_row(conn, rid)
                        if fresh:
                            ensure_proxy(conn, fresh)
                    except Exception:
                        pass
                return {"status": "done", "resultNodeId": rid, "error": None}
            except Exception as exc:
                return {"status": "failed", "resultNodeId": None, "error": str(exc)}

    return await asyncio.to_thread(_run)


def register_media_edit_actions() -> None:
    register_action("replaceNodeMedia", replace_node_media)
    register_action("uploadMedia", upload_media)
    register_action("cropNodeImage", crop_node_image)
    register_action("splitNodeImage", split_node_image)
    register_action("upscaleNodeImage", upscale_node_image)
    register_action("extractVideoFrame", extract_video_frame_action)
    register_action("mergeVideos", merge_videos_action)
