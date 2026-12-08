"""Project package export/import (.yoyo-canvas.zip) using Python stdlib zipfile."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

from ..blobs import get_blob_url, object_path_for, put_blob, read_blob_bytes
from ..db import db_transaction, now_ms
from ..media.files import ensure_project_dir, probe_media_file, write_project_file
from . import ValidationError, register_action
from .common import (
    NODE_TYPES,
    decode_b64_bytes,
    expand_home,
    ext_for_mime,
    get_node_row,
    get_project_row,
    is_in_project_dir,
    iso_from_ms,
    project_dir_name,
    record_media_asset,
    req_str,
)
from .tools import ensure_poster, guess_mime


async def export_project_package(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            proj = get_project_row(conn, project_id)
            if not proj:
                raise RuntimeError("exportProjectPackage: project not found")
            node_rows = conn.execute(
                "SELECT * FROM canvas_nodes WHERE project_id = ? ORDER BY sort_order ASC, created_at ASC",
                (project_id,),
            ).fetchall()
            edge_rows = conn.execute(
                "SELECT * FROM canvas_edges WHERE project_id = ? ORDER BY sort_order ASC, created_at ASC",
                (project_id,),
            ).fetchall()

        sources: list[dict[str, Any]] = []
        files_meta: list[dict[str, Any]] = []
        title_by_entry: dict[str, str] = {}
        manifest_nodes: list[dict[str, Any]] = []

        for n in node_rows:
            media_entry: str | None = None
            poster_entry: str | None = None
            if n["media_blob_key"]:
                fp = n["file_path"] or ""
                ext_from_path = Path(fp).suffix.lower() if fp else ""
                ext = (
                    ext_from_path
                    if ext_from_path and len(ext_from_path) <= 6
                    else ext_for_mime(n["mime_type"], ".bin")
                )
                media_entry = f"media/{n['id']}{ext}"
                sources.append(
                    {
                        "entry": media_entry,
                        "blobKey": n["media_blob_key"],
                        "absPath": (
                            expand_home(fp) if fp and is_in_project_dir(proj, fp) else None
                        ),
                    }
                )
                files_meta.append({"entry": media_entry, "nodeId": n["id"], "role": "media", "bytes": 0})
                title_by_entry[media_entry] = n["title"]
            if n["poster_blob_key"]:
                poster_entry = f"media/{n['id']}-poster.jpg"
                sources.append(
                    {"entry": poster_entry, "blobKey": n["poster_blob_key"], "absPath": None}
                )
                files_meta.append({"entry": poster_entry, "nodeId": n["id"], "role": "poster", "bytes": 0})
                title_by_entry[poster_entry] = n["title"]

            manifest_nodes.append(
                {
                    "id": n["id"],
                    "seq": n["seq"],
                    "type": n["type"],
                    "title": n["title"],
                    "x": n["x"],
                    "y": n["y"],
                    "width": n["width"],
                    "height": n["height"],
                    "content": n["content"],
                    "prompt": n["prompt"],
                    "status": n["status"],
                    "hidden": bool(n["hidden"]),
                    "groupId": n["group_id"],
                    "color": n["color"],
                    "freeResize": bool(n["free_resize"]),
                    "fontSize": n["font_size"],
                    "genStatus": n["gen_status"],
                    "genError": n["gen_error"],
                    "genRatio": n["gen_ratio"],
                    "genSize": n["gen_size"],
                    "genDuration": n["gen_duration"],
                    "genKind": n["gen_kind"],
                    "genMode": n["gen_mode"],
                    "mimeType": n["mime_type"],
                    "mediaEntry": media_entry,
                    "posterEntry": poster_entry,
                }
            )

        included: list[str] = []
        missing: list[str] = []
        entry_bytes: dict[str, int] = {}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src in sources:
                data: bytes | None = None
                if src["blobKey"]:
                    found = read_blob_bytes(src["blobKey"])
                    if found:
                        data = found[0]
                if data is None and src["absPath"]:
                    p = Path(src["absPath"])
                    if p.is_file():
                        data = p.read_bytes()
                if data is not None:
                    zf.writestr(src["entry"], data)
                    included.append(src["entry"])
                    entry_bytes[src["entry"]] = len(data)
                else:
                    missing.append(src["entry"])

            for fmeta in files_meta:
                fmeta["bytes"] = entry_bytes.get(fmeta["entry"], 0)

            manifest = {
                "app": "yoyo-canvas",
                "version": 1,
                "exportedAt": iso_from_ms(now_ms()),
                "project": {
                    "name": proj["name"],
                    "viewport": {
                        "x": proj["viewport_x"],
                        "y": proj["viewport_y"],
                        "zoom": proj["viewport_zoom"],
                    },
                },
                "nodes": manifest_nodes,
                "edges": [
                    {
                        "id": e["id"],
                        "fromNodeId": e["from_node_id"],
                        "toNodeId": e["to_node_id"],
                    }
                    for e in edge_rows
                ],
                "files": files_meta,
            }
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

        zip_bytes = buf.getvalue()
        blob_key = f"exports/{proj['id']}/{now_ms()}.zip"
        put_blob(blob_key, zip_bytes, "application/zip")
        url = get_blob_url(blob_key)
        safe_name = re.sub(r'[\\/:*?"<>|]+', "_", proj["name"]).strip() or "YoYo画布项目"
        return {
            "url": url,
            "fileName": f"{safe_name}.yoyo-canvas.zip",
            "sizeBytes": len(zip_bytes),
            "mediaCount": len(included),
            "missing": [title_by_entry.get(e, e) for e in missing],
        }

    return await asyncio.to_thread(_run)


async def import_project_package(args: dict[str, Any]) -> dict[str, Any]:
    file_name = req_str(args, "fileName", max_len=300, default="")
    data_b64 = req_str(args, "dataBase64", min_len=4, max_len=100_000_000)

    def _run() -> dict[str, Any]:
        raw = decode_b64_bytes(data_b64)
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            infos = zf.infolist()
            if len(infos) > 2000:
                raise ValidationError("项目包内文件条目过多，已拒绝导入")
            total_uncompressed = 0
            for info in infos:
                if info.file_size < 0 or info.file_size > 128 * 1024 * 1024:
                    raise ValidationError(f"项目包内单文件过大：{info.filename}")
                total_uncompressed += info.file_size
                if total_uncompressed > 256 * 1024 * 1024:
                    raise ValidationError("项目包解压总体积超过 256MB 限制，已拒绝导入")
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise RuntimeError("项目包无效：缺少 manifest.json")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("app") not in ("yoyo-canvas", "yoyo-canvas-lite"):
                raise RuntimeError("项目包无效：不是 YoYo画布项目包")

            proj_meta = manifest.get("project") or {}
            base_name = str(proj_meta.get("name") or Path(file_name).stem or "导入项目").strip()[:80]
            vp = proj_meta.get("viewport") or {}
            vx = float(vp.get("x") or 0)
            vy = float(vp.get("y") or 0)
            try:
                vzoom = float(vp.get("zoom") or 1)
            except (TypeError, ValueError):
                vzoom = 1.0
            if not (0.05 <= vzoom <= 10.0):
                vzoom = 1.0

            new_proj_id = str(uuid.uuid4())
            dir_name = project_dir_name(base_name, new_proj_id)
            ws_dir = ensure_project_dir(dir_name)

            raw_nodes = manifest.get("nodes") if isinstance(manifest.get("nodes"), list) else []
            raw_edges = manifest.get("edges") if isinstance(manifest.get("edges"), list) else []

            id_map: dict[str, str] = {}
            max_seq = 0
            for n in raw_nodes:
                if isinstance(n, dict) and n.get("id"):
                    id_map[str(n["id"])] = str(uuid.uuid4())
                    if isinstance(n.get("seq"), int) and n["seq"] > max_seq:
                        max_seq = n["seq"]

            ts = now_ms()
            media_imported = 0
            media_missing: list[dict[str, str]] = []

            with db_transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO projects (
                        id, name, workspace_dir, viewport_x, viewport_y, viewport_zoom,
                        node_seq_counter, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (new_proj_id, base_name, ws_dir, vx, vy, vzoom, max_seq, ts, ts),
                )

                for idx, n in enumerate(raw_nodes):
                    if not isinstance(n, dict) or not n.get("id"):
                        continue
                    old_id = str(n["id"])
                    new_id = id_map[old_id]
                    raw_ntype = str(n.get("type") or "text")
                    ntype = raw_ntype if raw_ntype in NODE_TYPES else "text"
                    content_val = str(n.get("content") or "")
                    prompt_val = str(n.get("prompt") or "")
                    # Preserve original config / prompt-reverse prompt text when downgrading to text node
                    if raw_ntype != ntype and not content_val and prompt_val:
                        content_val = prompt_val
                    title = str(n.get("title") or "未命名")
                    old_gid = n.get("groupId")
                    new_gid = id_map.get(str(old_gid)) if old_gid else None

                    media_blob_key: str | None = None
                    mime_type: str | None = n.get("mimeType")
                    file_path: str | None = None
                    poster_blob_key: str | None = None
                    gen_size: str | None = n.get("genSize")
                    status = str(n.get("status") or "idle")
                    gen_status = str(n.get("genStatus") or "idle")
                    gen_error: str | None = n.get("genError")

                    media_entry = n.get("mediaEntry")
                    if isinstance(media_entry, str) and media_entry:
                        safe_entry = media_entry.lstrip("/")
                        if ".." in safe_entry.split("/") or safe_entry not in names:
                            media_missing.append({"title": title, "reason": "包内缺少媒体文件"})
                            status = "error"
                            gen_status = "failed"
                            gen_error = "导入时包内缺少媒体文件"
                        else:
                            mbytes = zf.read(safe_entry)
                            ext = Path(safe_entry).suffix.lower() or ext_for_mime(mime_type, ".bin")
                            mime_type = mime_type or guess_mime(safe_entry)
                            media_blob_key = f"media/{new_proj_id}/{new_id}"
                            put_blob(media_blob_key, mbytes, mime_type)
                            file_path = write_project_file(dir_name, f"{new_id}{ext}", mbytes, ws_dir)
                            media_imported += 1
                            if ntype != "audio":
                                try:
                                    probe = probe_media_file(file_path)
                                    if probe.get("width") and probe.get("height"):
                                        gen_size = f"{probe['width']}x{probe['height']}"
                                except Exception:
                                    pass

                    poster_entry = n.get("posterEntry")
                    if isinstance(poster_entry, str) and poster_entry and poster_entry in names:
                        pbytes = zf.read(poster_entry)
                        poster_blob_key = f"media/{new_proj_id}/{new_id}-poster"
                        put_blob(poster_blob_key, pbytes, "image/jpeg")

                    conn.execute(
                        """
                        INSERT INTO canvas_nodes (
                            id, project_id, seq, type, title, x, y, width, height, content, prompt,
                            status, hidden, group_id, color, free_resize, font_size,
                            gen_status, gen_error, gen_ratio, gen_size, gen_duration, gen_kind, gen_mode,
                            media_blob_key, mime_type, file_path, poster_blob_key,
                            sort_order, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id,
                            new_proj_id,
                            n.get("seq"),
                            ntype,
                            title,
                            float(n.get("x") or 0),
                            float(n.get("y") or 0),
                            float(n.get("width") or 240),
                            float(n.get("height") or 160),
                            content_val,
                            prompt_val,
                            status,
                            1 if n.get("hidden") else 0,
                            new_gid,
                            n.get("color"),
                            1 if n.get("freeResize") else 0,
                            n.get("fontSize"),
                            gen_status,
                            gen_error,
                            n.get("genRatio"),
                            gen_size,
                            n.get("genDuration"),
                            n.get("genKind"),
                            n.get("genMode"),
                            media_blob_key,
                            mime_type,
                            file_path,
                            poster_blob_key,
                            idx,
                            ts,
                            ts,
                        ),
                    )
                    inserted_row = get_node_row(conn, new_id)
                    if inserted_row:
                        if ntype == "video" and file_path and not poster_blob_key:
                            try:
                                ensure_poster(conn, inserted_row)
                            except Exception:
                                pass
                        record_media_asset(conn, inserted_row, title=title, prompt=str(n.get("prompt") or ""))

                edge_count = 0
                for idx, e in enumerate(raw_edges):
                    if not isinstance(e, dict):
                        continue
                    f_id = id_map.get(str(e.get("fromNodeId") or ""))
                    t_id = id_map.get(str(e.get("toNodeId") or ""))
                    if not f_id or not t_id:
                        continue
                    conn.execute(
                        """
                        INSERT INTO canvas_edges (id, project_id, from_node_id, to_node_id, sort_order, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (str(uuid.uuid4()), new_proj_id, f_id, t_id, idx, ts),
                    )
                    edge_count += 1

            return {
                "projectId": new_proj_id,
                "name": base_name,
                "nodeCount": len(id_map),
                "edgeCount": edge_count,
                "mediaImported": media_imported,
                "mediaMissing": media_missing,
            }

    return await asyncio.to_thread(_run)


def register_package_actions() -> None:
    register_action("exportProjectPackage", export_project_package)
    register_action("importProjectPackage", import_project_package)
