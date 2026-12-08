"""Asset library actions: listAssets, addAsset, uploadAsset, insertAssetToCanvas, removeAsset, renameAsset."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from typing import Any

from ..blobs import put_blob
from ..db import db_transaction, now_ms
from ..media.files import mirror_blob_to_file, probe_media_file
from . import ValidationError, register_action
from .common import (
    NODE_TYPES,
    decode_b64_bytes,
    expand_home,
    ext_for_mime,
    get_node_row,
    get_project_row,
    is_in_project_dir,
    measured_card_size,
    normalize_image_ratio,
    opt_str,
    parse_tags,
    project_dir_base,
    req_enum,
    req_num,
    req_str,
    reserve_node_seqs,
    safe_blob_url,
    to_node,
    validate_media_mime,
)

MEDIA_KINDS = frozenset({"image", "video", "audio"})


async def list_assets(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM assets WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
            return {
                "assets": [
                    {
                        "id": a["id"],
                        "projectId": a["project_id"],
                        "kind": a["kind"],
                        "title": a["title"],
                        "content": a["content"],
                        "prompt": a["prompt"],
                        "color": a["color"],
                        "tags": parse_tags(a["tags"]),
                        "sourceNodeId": a["source_node_id"],
                        "mediaBlobKey": a["media_blob_key"],
                        "mediaUrl": safe_blob_url(a["media_blob_key"]),
                        "mimeType": a["mime_type"],
                        "filePath": a["file_path"],
                        "posterBlobKey": a["poster_blob_key"],
                        "posterUrl": safe_blob_url(a["poster_blob_key"]),
                    }
                    for a in rows
                ]
            }

    return await asyncio.to_thread(_run)


async def add_asset(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    kind = req_enum(args, "kind", NODE_TYPES)
    title = req_str(args, "title", min_len=1, max_len=120)
    content = req_str(args, "content", default="")
    prompt = req_str(args, "prompt", default="")
    color = opt_str(args, "color")
    raw_tags = args.get("tags")
    if raw_tags is None:
        tags: list[str] = []
    elif isinstance(raw_tags, list) and all(isinstance(t, str) for t in raw_tags):
        tags = raw_tags
    else:
        raise ValidationError("tags 必须是字符串数组")
    source_node_id = opt_str(args, "sourceNodeId")
    media_blob_key = opt_str(args, "mediaBlobKey")
    mime_type = opt_str(args, "mimeType")
    file_path = opt_str(args, "filePath")
    poster_blob_key = opt_str(args, "posterBlobKey")

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            if not get_project_row(conn, project_id):
                raise RuntimeError("addAsset: project not found")
            if source_node_id:
                src = get_node_row(conn, source_node_id)
                if not src or src["project_id"] != project_id:
                    raise RuntimeError("addAsset: source node does not belong to this project")
            aid = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO assets (
                    id, project_id, kind, title, content, prompt, color, tags,
                    source_node_id, media_blob_key, mime_type, file_path, poster_blob_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    project_id,
                    kind,
                    title,
                    content,
                    prompt,
                    color,
                    json.dumps(tags, ensure_ascii=False),
                    source_node_id,
                    media_blob_key,
                    mime_type,
                    file_path,
                    poster_blob_key,
                    now_ms(),
                ),
            )
            return {"id": aid}

    return await asyncio.to_thread(_run)


async def upload_asset(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    kind = req_enum(args, "kind", MEDIA_KINDS)
    file_name = req_str(args, "fileName", min_len=1, max_len=300)
    mime_type = req_str(args, "mimeType", max_len=120)
    data_b64 = req_str(args, "dataBase64", max_len=350_000_000)

    def _run() -> dict[str, Any]:
        clean_mime = validate_media_mime(kind, mime_type, "uploadAsset")
        raw_bytes = decode_b64_bytes(data_b64)
        with db_transaction() as conn:
            if not get_project_row(conn, project_id):
                raise RuntimeError("uploadAsset: project not found")
            aid = str(uuid.uuid4())
            blob_key = f"assets/{aid}"
            put_blob(blob_key, raw_bytes, clean_mime)
            conn.execute(
                """
                INSERT INTO assets (
                    id, project_id, kind, title, content, prompt, color, tags,
                    source_node_id, media_blob_key, mime_type, file_path, poster_blob_key, created_at
                ) VALUES (?, ?, ?, ?, '', '', NULL, '[]', NULL, ?, ?, NULL, NULL, ?)
                """,
                (aid, project_id, kind, file_name, blob_key, mime_type, now_ms()),
            )
            return {"id": aid}

    return await asyncio.to_thread(_run)


async def insert_asset_to_canvas(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    asset_id = req_str(args, "assetId", min_len=1)
    x = req_num(args, "x")
    y = req_num(args, "y")

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            asset = conn.execute(
                "SELECT * FROM assets WHERE id = ? LIMIT 1", (asset_id,)
            ).fetchone()
            if not asset or not asset["media_blob_key"]:
                raise RuntimeError("insertAssetToCanvas: asset not found or has no media")
            if asset["project_id"] != project_id:
                raise RuntimeError("insertAssetToCanvas: asset does not belong to this project")
            kind = asset["kind"]
            if kind not in MEDIA_KINDS:
                raise RuntimeError("insertAssetToCanvas: asset is not a media asset")
            proj = get_project_row(conn, project_id)
            if not proj:
                raise RuntimeError("insertAssetToCanvas: project not found")

            node_id = str(uuid.uuid4())
            w, h = (320.0, 320.0) if kind == "image" else (420.0, 236.0) if kind == "video" else (340.0, 120.0)

            src_node = get_node_row(conn, asset["source_node_id"]) if asset["source_node_id"] else None
            same_src = bool(src_node and src_node["media_blob_key"] == asset["media_blob_key"])
            gen_ratio = (
                src_node["gen_ratio"]
                if same_src and src_node and src_node["gen_ratio"]
                else ("16:9" if kind == "video" else "1:1" if kind == "image" else None)
            )
            gen_size = src_node["gen_size"] if same_src and src_node and src_node["gen_size"] else None
            poster_key = asset["poster_blob_key"] or (src_node["poster_blob_key"] if same_src and src_node else None)
            proxy_key = src_node["proxy_blob_key"] if same_src and src_node else None

            if gen_size and kind != "audio":
                fitted = measured_card_size(gen_size, kind)
                if fitted:
                    w, h = float(fitted[0]), float(fitted[1])

            file_path = (
                expand_home(asset["file_path"])
                if asset["file_path"] and is_in_project_dir(proj, asset["file_path"])
                else None
            )
            if not file_path:
                try:
                    file_path = mirror_blob_to_file(
                        asset["media_blob_key"],
                        project_dir_base(proj),
                        f"{node_id}{ext_for_mime(asset['mime_type'])}",
                        expand_home(proj["workspace_dir"]),
                    )
                except Exception:
                    file_path = None

            if file_path and kind != "audio" and not gen_size:
                try:
                    probe = probe_media_file(file_path)
                    if probe.get("width") and probe.get("height"):
                        gen_size = f"{probe['width']}x{probe['height']}"
                        gen_ratio = normalize_image_ratio(f"{probe['width']}:{probe['height']}")
                        fitted = measured_card_size(gen_size, kind)
                        if fitted:
                            w, h = float(fitted[0]), float(fitted[1])
                except Exception:
                    pass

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
                    media_blob_key, mime_type, file_path, poster_blob_key, proxy_blob_key,
                    sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 'success', 0, NULL, ?, 'idle', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    node_id,
                    project_id,
                    seq,
                    kind,
                    asset["title"],
                    x,
                    y,
                    w,
                    h,
                    asset["prompt"],
                    asset["color"],
                    gen_ratio,
                    gen_size,
                    kind,
                    asset["media_blob_key"],
                    asset["mime_type"],
                    file_path,
                    poster_key,
                    proxy_key,
                    count,
                    ts,
                    ts,
                ),
            )
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
            row = get_node_row(conn, node_id)
            assert row is not None
            return {"node": to_node(row), "filePath": file_path}

    return await asyncio.to_thread(_run)


async def remove_asset(args: dict[str, Any]) -> dict[str, Any]:
    asset_id = req_str(args, "id", min_len=1)
    project_id = req_str(args, "projectId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            conn.execute(
                "DELETE FROM assets WHERE id = ? AND project_id = ?", (asset_id, project_id)
            )
        return {"ok": True}

    return await asyncio.to_thread(_run)


async def rename_asset(args: dict[str, Any]) -> dict[str, Any]:
    asset_id = req_str(args, "id", min_len=1)
    project_id = req_str(args, "projectId", min_len=1)
    title = req_str(args, "title", min_len=1, max_len=120)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            found = conn.execute(
                "SELECT id FROM assets WHERE id = ? AND project_id = ? LIMIT 1",
                (asset_id, project_id),
            ).fetchone()
            if not found:
                raise RuntimeError("renameAsset: asset not found in this project")
            conn.execute("UPDATE assets SET title = ? WHERE id = ?", (title, asset_id))
        return {"ok": True}

    return await asyncio.to_thread(_run)


def register_asset_actions() -> None:
    register_action("listAssets", list_assets)
    register_action("addAsset", add_asset)
    register_action("uploadAsset", upload_asset)
    register_action("insertAssetToCanvas", insert_asset_to_canvas)
    register_action("removeAsset", remove_asset)
    register_action("renameAsset", rename_asset)
