"""Shared contracts, validation helpers, ratio math, sequence numbering, and graph helpers."""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from ..blobs import get_blob_url
from ..config import get_data_dir, get_projects_dir
from ..db import now_ms
from . import ValidationError

NODE_TYPES = frozenset(
    {
        "image",
        "video",
        "text",
        "audio",
        "group",
        "video-frames",
        "video-relay",
        "audio-extract",
        "video-compose",
        "image-mask",
        "llm-prompt",
        "sticky-note",
        "workflow",
    }
)
NODE_STATUSES = frozenset({"idle", "loading", "success", "error"})
GEN_STATUSES = frozenset({"idle", "queued", "working", "done", "failed"})
GEN_KINDS = frozenset({"image", "video", "audio", "text", "tool"})
GEN_MODES = frozenset({"image", "text", "video", "audio"})
TOOL_TYPES = frozenset(
    {
        "video-frames",
        "video-relay",
        "audio-extract",
        "video-compose",
        "image-mask",
        "llm-prompt",
    }
)

IMAGE_RATIO_SIZES: dict[str, str] = {
    "16:9": "2048x1152",
    "9:16": "1152x2048",
    "1:1": "1600x1600",
    "3:2": "1920x1280",
    "2:3": "1280x1920",
    "4:3": "1792x1344",
    "3:4": "1344x1792",
    "21:9": "2352x1008",
}

EXT_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/wav": ".wav",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
}

SAFE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


def validate_media_mime(kind: str, mime_type: str, context: str = "") -> str:
    clean = (mime_type or "").split(";", 1)[0].strip().lower()
    expected = "image" if kind == "image-mask" else kind
    if not clean.startswith(f"{expected}/"):
        raise RuntimeError(f"{context}: mimeType {mime_type} does not match {kind}")
    if expected == "image" and clean not in SAFE_IMAGE_MIMES:
        raise ValidationError(f"不支持的图片 MIME 类型：{mime_type}")
    return clean


def decode_b64_bytes(data_b64: str) -> bytes:
    try:
        return base64.b64decode("".join(data_b64.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(f"Base64 数据无效：{exc}") from exc

CHROME_W = 14
CHROME_H = 33


def iso_from_ms(ms: int | None) -> str | None:
    if ms is None:
        return None
    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def req_str(
    args: dict[str, Any],
    key: str,
    *,
    min_len: int = 0,
    max_len: int | None = None,
    default: str | None = None,
) -> str:
    val = args.get(key)
    if val is None:
        if default is not None:
            return default
        raise ValidationError(f"缺少必填字段 {key}")
    if not isinstance(val, str):
        raise ValidationError(f"{key} 必须是字符串")
    if len(val) < min_len:
        raise ValidationError(f"{key} 长度不能小于 {min_len}")
    if max_len is not None and len(val) > max_len:
        raise ValidationError(f"{key} 长度不能超过 {max_len}")
    return val


def opt_str(args: dict[str, Any], key: str, max_len: int | None = None) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValidationError(f"{key} 必须是字符串或 null")
    if max_len is not None and len(val) > max_len:
        raise ValidationError(f"{key} 长度不能超过 {max_len}")
    return val


def req_num(
    args: dict[str, Any],
    key: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    default: float | None = None,
) -> float:
    val = args.get(key)
    if val is None:
        if default is not None:
            return default
        raise ValidationError(f"缺少必填数值 {key}")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValidationError(f"{key} 必须是数字")
    f = float(val)
    if not math.isfinite(f):
        raise ValidationError(f"{key} 必须是有限数字")
    if min_val is not None and f < min_val:
        raise ValidationError(f"{key} 不能小于 {min_val}")
    if max_val is not None and f > max_val:
        raise ValidationError(f"{key} 不能大于 {max_val}")
    return f


def req_enum(args: dict[str, Any], key: str, allowed: frozenset[str], default: str | None = None) -> str:
    val = args.get(key)
    if val is None:
        if default is not None:
            return default
        raise ValidationError(f"缺少必填字段 {key}")
    if not isinstance(val, str) or val not in allowed:
        raise ValidationError(f"{key} 取值无效：{val}")
    return val


def opt_enum(args: dict[str, Any], key: str, allowed: frozenset[str]) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str) or val not in allowed:
        raise ValidationError(f"{key} 取值无效：{val}")
    return val


def parse_node_input(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("node 必须是对象")
    seq = raw.get("seq")
    if seq is not None:
        if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
            raise ValidationError("node.seq 必须是正整数或 null")
    font_size = raw.get("fontSize")
    if font_size is not None and (isinstance(font_size, bool) or not isinstance(font_size, (int, float))):
        raise ValidationError("node.fontSize 必须是数字或 null")
    gen_dur = raw.get("genDuration")
    if gen_dur is not None and (isinstance(gen_dur, bool) or not isinstance(gen_dur, (int, float))):
        raise ValidationError("node.genDuration 必须是数字或 null")
    return {
        "id": req_str(raw, "id"),
        "type": req_enum(raw, "type", NODE_TYPES),
        "title": req_str(raw, "title"),
        "x": req_num(raw, "x"),
        "y": req_num(raw, "y"),
        "width": req_num(raw, "width"),
        "height": req_num(raw, "height"),
        "content": req_str(raw, "content"),
        "prompt": req_str(raw, "prompt"),
        "status": req_enum(raw, "status", NODE_STATUSES),
        "hidden": bool(raw.get("hidden", False)),
        "groupId": opt_str(raw, "groupId"),
        "color": opt_str(raw, "color"),
        "freeResize": bool(raw.get("freeResize", False)),
        "fontSize": float(font_size) if font_size is not None else None,
        "genRatio": opt_str(raw, "genRatio"),
        "genDuration": int(gen_dur) if gen_dur is not None else None,
        "genMode": opt_enum(raw, "genMode", GEN_MODES),
        "seq": seq,
    }


def safe_blob_url(key: str | None) -> str | None:
    if not key:
        return None
    try:
        return get_blob_url(key)
    except Exception:
        return None


def parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return [x for x in val if isinstance(x, str)] if isinstance(val, list) else []
    except Exception:
        return []


def to_node(row: sqlite3.Row) -> dict[str, Any]:
    media_url = safe_blob_url(row["media_blob_key"])
    poster_url = safe_blob_url(row["poster_blob_key"])
    proxy_url = safe_blob_url(row["proxy_blob_key"])
    content = row["content"] if row["content"] != "" else (media_url or "")
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "seq": row["seq"],
        "type": row["type"],
        "title": row["title"],
        "x": row["x"],
        "y": row["y"],
        "width": row["width"],
        "height": row["height"],
        "content": content,
        "prompt": row["prompt"],
        "status": row["status"],
        "hidden": bool(row["hidden"]),
        "groupId": row["group_id"],
        "color": row["color"],
        "freeResize": bool(row["free_resize"]),
        "fontSize": row["font_size"],
        "genStatus": row["gen_status"],
        "genError": row["gen_error"],
        "genStartedAt": iso_from_ms(row["gen_started_at"]),
        "genRatio": row["gen_ratio"],
        "genSize": row["gen_size"],
        "genDuration": row["gen_duration"],
        "genKind": row["gen_kind"],
        "genMode": row["gen_mode"],
        "mediaBlobKey": row["media_blob_key"],
        "mediaUrl": media_url,
        "mimeType": row["mime_type"],
        "filePath": row["file_path"],
        "posterBlobKey": row["poster_blob_key"],
        "posterUrl": poster_url,
        "proxyBlobKey": row["proxy_blob_key"],
        "proxyUrl": proxy_url,
    }


def to_edge(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "fromNodeId": row["from_node_id"],
        "toNodeId": row["to_node_id"],
    }


# ---------- Project dirs ----------


def project_dir_name(name: str, proj_id: str) -> str:
    slug = re.sub(r'[\\/:*?"<>|#]+', "-", name.strip())
    slug = re.sub(r"\s+", "-", slug)[:40].strip("-")
    return f"{slug or 'project'}-{proj_id[:8]}"


def project_dir_base(project_row: sqlite3.Row) -> str:
    ws = (project_row["workspace_dir"] or "").replace("\\", "/").strip("/")
    if ws:
        return ws.split("/")[-1]
    return project_dir_name(project_row["name"], project_row["id"])


def expand_home(path: str) -> str:
    legacy = "~/workspace/yoyo-canvas-projects/"
    if path.startswith(legacy):
        return str(get_projects_dir() / path[len(legacy) :])
    if path.startswith("~/"):
        return str(get_data_dir() / path[2:])
    return path


def is_in_project_dir(project_row: sqlite3.Row, file_path: str) -> bool:
    ws = expand_home(project_row["workspace_dir"] or "")
    if not ws:
        return False
    d = os.path.normcase(os.path.abspath(ws)).rstrip("\\/")
    f = os.path.normcase(os.path.abspath(expand_home(file_path)))
    return f == d or f.startswith(d + os.sep)


def ext_for_mime(mime_type: str | None, fallback: str = ".png") -> str:
    if mime_type and mime_type in EXT_BY_MIME:
        return EXT_BY_MIME[mime_type]
    return fallback


# ---------- Ratios ----------


def parse_ratio(value: str | None) -> tuple[float, float] | None:
    if not value:
        return None
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?):([0-9]+(?:\.[0-9]+)?)$", value.strip(), re.ASCII)
    if not m:
        return None
    w, h = float(m.group(1)), float(m.group(2))
    return (w, h) if w > 0 and h > 0 else None


def normalize_image_ratio(ratio: str | None) -> str:
    raw = (ratio or "").strip()
    if raw in IMAGE_RATIO_SIZES:
        return raw
    parsed = parse_ratio(raw)
    if not parsed:
        return "1:1"
    input_log = math.log(parsed[0] / parsed[1])
    best = "1:1"
    best_dist = float("inf")
    for tier in IMAGE_RATIO_SIZES:
        tp = parse_ratio(tier)
        if not tp:
            continue
        dist = abs(input_log - math.log(tp[0] / tp[1]))
        if dist < best_dist:
            best_dist = dist
            best = tier
    return best


def normalize_video_ratio(ratio: str | None) -> str:
    raw = (ratio or "").strip()
    if raw in ("", "auto"):
        return "16:9"
    return raw if parse_ratio(raw) else "16:9"


def compute_video_size(ratio: str | None) -> str:
    parsed = parse_ratio(normalize_video_ratio(ratio))
    if not parsed:
        return "1280x720"
    p = 720
    even = lambda v: max(2, round(v / 2) * 2)
    landscape = parsed[0] >= parsed[1]
    w = even((p * parsed[0]) / parsed[1] if landscape else p)
    h = even(p if landscape else (p * parsed[1]) / parsed[0])
    return f"{w}x{h}"


def clamp_video_seconds(value: int | float | None) -> int:
    try:
        sec = int(value) if value is not None and int(value) != 0 else 5
    except Exception:
        sec = 5
    return max(1, min(30, sec))


def parse_gen_size(gen_size: str | None) -> tuple[int, int] | None:
    if not gen_size:
        return None
    m = re.match(r"^([0-9]+)x([0-9]+)$", gen_size.strip(), re.ASCII)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    return (w, h) if w > 0 and h > 0 else None


def measured_card_size(gen_size: str | None, kind: str) -> tuple[int, int] | None:
    measured = parse_gen_size(gen_size)
    if not measured:
        return None
    w, h = measured
    base = 420 if kind == "video" else 320
    if w >= h:
        return (base, max(120, round(CHROME_H + ((base - CHROME_W) * h) / w)))
    return (max(140, round(CHROME_W + ((base - CHROME_H) * w) / h)), base)


def frame_fits_measured_size(width: float, height: float, gen_size: str | None) -> bool:
    measured = parse_gen_size(gen_size)
    if not measured:
        return True
    mw = width - CHROME_W
    mh = height - CHROME_H
    if mw <= 0 or mh <= 0:
        return False
    frame_aspect = mw / mh
    measured_aspect = measured[0] / measured[1]
    return abs(frame_aspect - measured_aspect) / measured_aspect <= 0.02


# ---------- DB & Graph helpers ----------


def get_project_row(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM projects WHERE id = ? LIMIT 1", (project_id,)).fetchone()


def get_node_row(conn: sqlite3.Connection, node_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM canvas_nodes WHERE id = ? LIMIT 1", (node_id,)).fetchone()


def reserve_node_seqs(conn: sqlite3.Connection, project_id: str, count: int) -> list[int]:
    if count <= 0:
        return []
    row = conn.execute(
        "UPDATE projects SET node_seq_counter = node_seq_counter + ? WHERE id = ? RETURNING node_seq_counter",
        (count, project_id),
    ).fetchone()
    end = int(row["node_seq_counter"]) if row else count
    return [end - count + 1 + i for i in range(count)]


def assign_node_seqs(
    conn: sqlite3.Connection,
    project_id: str,
    entries: list[tuple[str, int | None]],
) -> dict[str, int | None]:
    existing = conn.execute(
        "SELECT id, seq FROM canvas_nodes WHERE project_id = ?", (project_id,)
    ).fetchall()
    proj = conn.execute(
        "SELECT node_seq_counter FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    issued_counter = int(proj["node_seq_counter"]) if proj else 0
    stored_seq = {r["id"]: r["seq"] for r in existing}
    held_seqs = {r["seq"] for r in existing if r["seq"] is not None}
    seq_by_id: dict[str, int | None] = {}
    fresh_ids: list[str] = []
    for nid, claim in entries:
        if nid in stored_seq:
            seq_by_id[nid] = stored_seq[nid]
            continue
        if claim is not None and claim <= issued_counter and claim not in held_seqs:
            held_seqs.add(claim)
            seq_by_id[nid] = claim
            continue
        fresh_ids.append(nid)
    fresh_seqs = reserve_node_seqs(conn, project_id, len(fresh_ids))
    for nid, s in zip(fresh_ids, fresh_seqs):
        seq_by_id[nid] = s
    return seq_by_id


def plan_node_deletions(
    existing_ids: list[str], payload_ids: set[str], known_ids: set[str] | None
) -> list[str]:
    out: list[str] = []
    for nid in existing_ids:
        if nid in payload_ids:
            continue
        if known_ids is None or nid in known_ids:
            out.append(nid)
    return out


def plan_edge_deletions(
    existing_edges: list[sqlite3.Row],
    payload_edge_ids: set[str],
    payload_ids: set[str],
    known_ids: set[str] | None,
) -> list[str]:
    def accounted(nid: str) -> bool:
        return nid in payload_ids or known_ids is None or nid in known_ids

    return [
        e["id"]
        for e in existing_edges
        if e["id"] not in payload_edge_ids
        and accounted(e["from_node_id"])
        and accounted(e["to_node_id"])
    ]


def record_media_asset(
    conn: sqlite3.Connection,
    node_row: sqlite3.Row,
    title: str | None = None,
    prompt: str | None = None,
) -> None:
    if not node_row["media_blob_key"]:
        return
    if node_row["type"] not in ("image", "video", "audio"):
        return
    existing = conn.execute(
        "SELECT id FROM assets WHERE project_id = ? AND media_blob_key = ? LIMIT 1",
        (node_row["project_id"], node_row["media_blob_key"]),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE assets SET title = ?, prompt = ?, file_path = ?, poster_blob_key = ? WHERE id = ?",
            (
                title or node_row["title"] or "未命名素材",
                prompt if prompt is not None else (node_row["prompt"] or ""),
                node_row["file_path"],
                node_row["poster_blob_key"],
                existing["id"],
            ),
        )
        return
    conn.execute(
        """
        INSERT INTO assets (
            id, project_id, kind, title, content, prompt, color, tags,
            source_node_id, media_blob_key, mime_type, file_path, poster_blob_key, created_at
        ) VALUES (?, ?, ?, ?, '', ?, ?, '[]', ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            node_row["project_id"],
            node_row["type"],
            title or node_row["title"] or "未命名素材",
            prompt if prompt is not None else (node_row["prompt"] or ""),
            node_row["color"],
            node_row["id"],
            node_row["media_blob_key"],
            node_row["mime_type"],
            node_row["file_path"],
            node_row["poster_blob_key"],
            now_ms(),
        ),
    )


def find_free_spot(
    conn: sqlite3.Connection,
    project_id: str,
    pref_x: float,
    pref_y: float,
    width: float,
    height: float,
) -> tuple[float, float]:
    rows = conn.execute(
        "SELECT x, y, width, height FROM canvas_nodes WHERE project_id = ? AND hidden = 0 AND type != 'group'",
        (project_id,),
    ).fetchall()
    rects = [(float(r["x"]), float(r["y"]), float(r["width"]), float(r["height"])) for r in rows]

    def overlaps(cx: float, cy: float) -> bool:
        for rx, ry, rw, rh in rects:
            if cx < rx + rw and cx + width > rx and cy < ry + rh and cy + height > ry:
                return True
        return False

    if not overlaps(pref_x, pref_y):
        return (pref_x, pref_y)

    step_x = width + 48.0
    step_y = height + 28.0
    candidates: list[tuple[float, float, float]] = []
    for col in range(3):
        for row in range(4):
            if col == 0 and row == 0:
                continue
            dx = col * step_x
            dy = row * step_y
            candidates.append((dx * dx + dy * dy, pref_x + dx, pref_y + dy))
    candidates.sort(key=lambda c: c[0])
    for _dist2, cx, cy in candidates:
        if not overlaps(cx, cy):
            return (cx, cy)
    return (pref_x, pref_y)


def attach_result_node(
    conn: sqlite3.Connection,
    source_node: sqlite3.Row,
    *,
    kind: str,
    title: str,
    content: str = "",
    prompt: str = "",
    media_blob_key: str | None = None,
    mime_type: str | None = None,
    file_path: str | None = None,
    poster_blob_key: str | None = None,
    proxy_blob_key: str | None = None,
    gen_ratio: str | None = None,
    gen_size: str | None = None,
    gen_duration: int | None = None,
) -> sqlite3.Row:
    if kind == "video":
        w, h = 420.0, 236.0
    elif kind == "audio":
        w, h = 340.0, 120.0
    elif kind == "text":
        w, h = 320.0, 220.0
    else:
        w, h = 320.0, 320.0
    if gen_size and kind in ("image", "video"):
        fitted = measured_card_size(gen_size, kind)
        if fitted:
            w, h = float(fitted[0]), float(fitted[1])
    pref_x = float(source_node["x"]) + float(source_node["width"]) + 60.0
    pref_y = float(source_node["y"])
    x, y = find_free_spot(conn, source_node["project_id"], pref_x, pref_y, w, h)
    node_id = str(uuid.uuid4())
    seq = reserve_node_seqs(conn, source_node["project_id"], 1)[0]
    ts = now_ms()
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM canvas_nodes WHERE project_id = ?",
        (source_node["project_id"],),
    ).fetchone()["c"]
    conn.execute(
        """
        INSERT INTO canvas_nodes (
            id, project_id, seq, type, title, x, y, width, height, content, prompt,
            status, hidden, group_id, color, free_resize, font_size,
            gen_status, gen_error, gen_started_at, gen_ratio, gen_size, gen_duration, gen_kind,
            media_blob_key, mime_type, file_path, poster_blob_key, proxy_blob_key,
            sort_order, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'success', 0, NULL, NULL, 0, NULL,
                  'done', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            node_id,
            source_node["project_id"],
            seq,
            kind,
            title,
            x,
            y,
            w,
            h,
            content,
            prompt,
            gen_ratio,
            gen_size,
            gen_duration,
            kind if kind in GEN_KINDS else None,
            media_blob_key,
            mime_type,
            file_path,
            poster_blob_key,
            proxy_blob_key,
            count,
            ts,
            ts,
        ),
    )
    edge_count = conn.execute(
        "SELECT COUNT(*) AS c FROM canvas_edges WHERE project_id = ?",
        (source_node["project_id"],),
    ).fetchone()["c"]
    conn.execute(
        """
        INSERT INTO canvas_edges (id, project_id, from_node_id, to_node_id, sort_order, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), source_node["project_id"], source_node["id"], node_id, edge_count, ts),
    )
    conn.execute(
        "UPDATE projects SET updated_at = ? WHERE id = ?",
        (ts, source_node["project_id"]),
    )
    row = get_node_row(conn, node_id)
    assert row is not None
    record_media_asset(conn, row, title=title, prompt=prompt)
    return row


def fork_sibling_for_regen(conn: sqlite3.Connection, source: sqlite3.Row) -> sqlite3.Row:
    """Fork a sibling node directly below `source` when regenerating an already-filled media node."""
    if not source["media_blob_key"] or source["type"] not in ("image", "video", "audio"):
        return source
    siblings = conn.execute(
        "SELECT x, y, width, height FROM canvas_nodes WHERE project_id = ?",
        (source["project_id"],),
    ).fetchall()
    sx, sy = float(source["x"]), float(source["y"])
    sw, sh = float(source["width"]), float(source["height"])
    step_y = sh + 28.0
    chosen_y = sy + step_y
    for row_idx in range(1, 21):
        yy = sy + row_idx * step_y
        hit = any(
            sx < float(s["x"]) + float(s["width"])
            and sx + sw > float(s["x"])
            and yy < float(s["y"]) + float(s["height"])
            and yy + sh > float(s["y"])
            for s in siblings
        )
        if not hit:
            chosen_y = yy
            break

    new_id = str(uuid.uuid4())
    new_seq = reserve_node_seqs(conn, source["project_id"], 1)[0]
    ts = now_ms()
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM canvas_nodes WHERE project_id = ?",
        (source["project_id"],),
    ).fetchone()["c"]
    conn.execute(
        """
        INSERT INTO canvas_nodes (
            id, project_id, seq, type, title, x, y, width, height, content, prompt,
            status, hidden, group_id, color, free_resize, font_size,
            gen_status, gen_error, gen_started_at, gen_ratio, gen_size, gen_duration, gen_kind, gen_mode,
            media_blob_key, mime_type, file_path, poster_blob_key, proxy_blob_key,
            sort_order, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 'idle', 0, ?, ?, ?, ?,
                  'idle', NULL, NULL, ?, NULL, ?, NULL, ?,
                  NULL, NULL, NULL, NULL, NULL, ?, ?, ?)
        """,
        (
            new_id,
            source["project_id"],
            new_seq,
            source["type"],
            source["title"],
            sx,
            chosen_y,
            sw,
            sh,
            source["prompt"] or "",
            source["group_id"],
            source["color"],
            source["free_resize"],
            source["font_size"],
            source["gen_ratio"],
            source["gen_duration"],
            source["gen_mode"],
            count,
            ts,
            ts,
        ),
    )
    in_edges = conn.execute(
        "SELECT from_node_id FROM canvas_edges WHERE project_id = ? AND to_node_id = ? ORDER BY sort_order ASC",
        (source["project_id"], source["id"]),
    ).fetchall()
    edge_count = conn.execute(
        "SELECT COUNT(*) AS c FROM canvas_edges WHERE project_id = ?",
        (source["project_id"],),
    ).fetchone()["c"]
    for idx, edge in enumerate(in_edges):
        conn.execute(
            """
            INSERT INTO canvas_edges (id, project_id, from_node_id, to_node_id, sort_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), source["project_id"], edge["from_node_id"], new_id, edge_count + idx, ts),
        )
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, source["project_id"]))
    forked = get_node_row(conn, new_id)
    assert forked is not None
    return forked
