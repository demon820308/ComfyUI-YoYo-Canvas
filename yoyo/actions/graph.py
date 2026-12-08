"""Graph actions: saveGraph, addNode, unhideAllNodes, reconcileNodeRatioLabel, reconcileNodeMediaPointers."""

from __future__ import annotations

import asyncio
from typing import Any

from ..db import db_transaction, now_ms
from ..media.files import probe_media_file
from . import ValidationError, register_action
from .common import (
    assign_node_seqs,
    frame_fits_measured_size,
    get_node_row,
    measured_card_size,
    normalize_image_ratio,
    opt_str,
    parse_gen_size,
    parse_node_input,
    plan_edge_deletions,
    plan_node_deletions,
    req_num,
    req_str,
    to_node,
)


def _find_server_media_restore(conn: Any, project_id: str, node_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM assets
        WHERE source_node_id = ? AND project_id = ? AND media_blob_key IS NOT NULL
        LIMIT 1
        """,
        (node_id, project_id),
    ).fetchone()
    if not row:
        return None
    gen_size = None
    if row["file_path"] and row["kind"] != "audio":
        try:
            probe = probe_media_file(row["file_path"])
            if probe.get("width") and probe.get("height"):
                gen_size = f"{probe['width']}x{probe['height']}"
        except Exception:
            pass
    return {
        "mediaBlobKey": row["media_blob_key"],
        "mimeType": row["mime_type"],
        "filePath": row["file_path"],
        "posterBlobKey": row["poster_blob_key"],
        "genSize": gen_size,
    }


async def save_graph(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    vp = args.get("viewport")
    if not isinstance(vp, dict):
        raise ValidationError("viewport 必须是对象")
    vx = req_num(vp, "x")
    vy = req_num(vp, "y")
    vzoom = req_num(vp, "zoom")

    raw_nodes = args.get("nodes")
    if not isinstance(raw_nodes, list):
        raise ValidationError("nodes 必须是数组")
    nodes = [parse_node_input(n) for n in raw_nodes]

    raw_edges = args.get("edges")
    if raw_edges is None:
        raw_edges = []
    if not isinstance(raw_edges, list):
        raise ValidationError("edges 必须是数组")
    edges: list[dict[str, str]] = []
    for e in raw_edges:
        if not isinstance(e, dict):
            raise ValidationError("edge 必须是对象")
        edges.append(
            {
                "id": req_str(e, "id"),
                "fromNodeId": req_str(e, "fromNodeId"),
                "toNodeId": req_str(e, "toNodeId"),
            }
        )

    explicit_clear = bool(args.get("explicitClear", False))
    raw_known = args.get("knownNodeIds")
    known_ids = set(raw_known) if isinstance(raw_known, list) else None

    def _run() -> dict[str, Any]:
        ts = now_ms()
        with db_transaction() as conn:
            existing = conn.execute(
                "SELECT id, seq, gen_status, gen_size, media_blob_key FROM canvas_nodes WHERE project_id = ?",
                (project_id,),
            ).fetchall()
            if len(nodes) == 0 and len(existing) > 0 and not explicit_clear:
                raise RuntimeError(
                    "saveGraph: refused an empty graph that would delete existing nodes without an explicit clear"
                )
            existing_by_id = {r["id"]: r for r in existing}
            seq_by_id = assign_node_seqs(conn, project_id, [(n["id"], n["seq"]) for n in nodes])
            keep = {n["id"] for n in nodes}

            restore_by_id: dict[str, dict[str, Any]] = {}
            for n in nodes:
                if n["id"] in existing_by_id:
                    continue
                if n["type"] in ("image", "video", "audio"):
                    r = _find_server_media_restore(conn, project_id, n["id"])
                    if r:
                        restore_by_id[n["id"]] = r

            conn.execute(
                """
                UPDATE projects
                SET viewport_x = ?, viewport_y = ?, viewport_zoom = ?, updated_at = ?
                WHERE id = ?
                """,
                (vx, vy, vzoom, ts, project_id),
            )

            for idx, n in enumerate(nodes):
                prev = existing_by_id.get(n["id"])
                save_w = n["width"]
                save_h = n["height"]
                if (
                    prev
                    and prev["gen_status"] == "done"
                    and prev["media_blob_key"]
                    and prev["gen_size"]
                    and not n["freeResize"]
                    and n["type"] in ("image", "video")
                    and not frame_fits_measured_size(n["width"], n["height"], prev["gen_size"])
                ):
                    fitted = measured_card_size(prev["gen_size"], n["type"])
                    if fitted:
                        save_w, save_h = float(fitted[0]), float(fitted[1])

                restore = restore_by_id.get(n["id"])
                restore_kind = (
                    n["type"] if restore and n["type"] in ("image", "video", "audio") else None
                )
                gen_ratio = (
                    normalize_image_ratio(restore["genSize"].replace("x", ":"))
                    if restore_kind == "image" and restore and restore.get("genSize")
                    else n["genRatio"]
                )

                conn.execute(
                    """
                    INSERT INTO canvas_nodes (
                        id, project_id, seq, type, title, x, y, width, height, content, prompt,
                        status, hidden, group_id, color, free_resize, font_size,
                        gen_ratio, gen_duration, gen_mode,
                        gen_size, gen_kind, media_blob_key, mime_type, file_path, poster_blob_key,
                        sort_order, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        type = excluded.type,
                        title = excluded.title,
                        x = excluded.x,
                        y = excluded.y,
                        width = excluded.width,
                        height = excluded.height,
                        content = excluded.content,
                        prompt = excluded.prompt,
                        status = excluded.status,
                        hidden = excluded.hidden,
                        group_id = excluded.group_id,
                        color = excluded.color,
                        free_resize = excluded.free_resize,
                        font_size = excluded.font_size,
                        gen_ratio = excluded.gen_ratio,
                        gen_duration = excluded.gen_duration,
                        gen_mode = excluded.gen_mode,
                        sort_order = excluded.sort_order,
                        updated_at = excluded.updated_at
                    """,
                    (
                        n["id"],
                        project_id,
                        seq_by_id.get(n["id"]),
                        n["type"],
                        n["title"],
                        n["x"],
                        n["y"],
                        save_w,
                        save_h,
                        n["content"],
                        n["prompt"],
                        n["status"],
                        1 if n["hidden"] else 0,
                        n["groupId"],
                        n["color"],
                        1 if n["freeResize"] else 0,
                        n["fontSize"],
                        gen_ratio,
                        n["genDuration"],
                        n["genMode"],
                        restore["genSize"] if restore and restore_kind else None,
                        restore_kind,
                        restore["mediaBlobKey"] if restore and restore_kind else None,
                        restore["mimeType"] if restore and restore_kind else None,
                        restore["filePath"] if restore and restore_kind else None,
                        restore["posterBlobKey"] if restore and restore_kind else None,
                        idx,
                        ts,
                        ts,
                    ),
                )

            for del_id in plan_node_deletions([r["id"] for r in existing], keep, known_ids):
                conn.execute("DELETE FROM canvas_nodes WHERE id = ?", (del_id,))

            kept_edges = [e for e in edges if e["fromNodeId"] in keep and e["toNodeId"] in keep]
            keep_edge_ids = {e["id"] for e in kept_edges}
            existing_edges = conn.execute(
                "SELECT id, from_node_id, to_node_id FROM canvas_edges WHERE project_id = ?",
                (project_id,),
            ).fetchall()

            for idx, e in enumerate(kept_edges):
                conn.execute(
                    """
                    INSERT INTO canvas_edges (id, project_id, from_node_id, to_node_id, sort_order, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        from_node_id = excluded.from_node_id,
                        to_node_id = excluded.to_node_id,
                        sort_order = excluded.sort_order
                    """,
                    (e["id"], project_id, e["fromNodeId"], e["toNodeId"], idx, ts),
                )

            for del_eid in plan_edge_deletions(existing_edges, keep_edge_ids, keep, known_ids):
                conn.execute("DELETE FROM canvas_edges WHERE id = ?", (del_eid,))

            return {
                "ok": True,
                "seqs": [{"id": n["id"], "seq": seq_by_id.get(n["id"])} for n in nodes],
            }

    return await asyncio.to_thread(_run)


async def add_node(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    node = parse_node_input(args.get("node"))

    def _run() -> dict[str, Any]:
        ts = now_ms()
        with db_transaction() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM canvas_nodes WHERE project_id = ?", (project_id,)
            ).fetchone()["c"]
            seq_by_id = assign_node_seqs(conn, project_id, [(node["id"], node["seq"])])
            seq = seq_by_id.get(node["id"])
            conn.execute(
                """
                INSERT INTO canvas_nodes (
                    id, project_id, seq, type, title, x, y, width, height, content, prompt,
                    status, hidden, group_id, color, free_resize, font_size,
                    gen_ratio, gen_duration, gen_mode, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    node["id"],
                    project_id,
                    seq,
                    node["type"],
                    node["title"],
                    node["x"],
                    node["y"],
                    node["width"],
                    node["height"],
                    node["content"],
                    node["prompt"],
                    node["status"],
                    1 if node["hidden"] else 0,
                    node["groupId"],
                    node["color"],
                    1 if node["freeResize"] else 0,
                    node["fontSize"],
                    node["genRatio"],
                    node["genDuration"],
                    node["genMode"],
                    count,
                    ts,
                    ts,
                ),
            )
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
            row = get_node_row(conn, node["id"])
            assert row is not None
            return {"node": to_node(row)}

    return await asyncio.to_thread(_run)


async def unhide_all_nodes(_args: dict[str, Any]) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            cur = conn.execute(
                "UPDATE canvas_nodes SET hidden = 0, updated_at = ? WHERE hidden = 1",
                (now_ms(),),
            )
            return {"ok": True, "unhidden": cur.rowcount}

    return await asyncio.to_thread(_run)


async def reconcile_node_ratio_label(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    node_id = req_str(args, "nodeId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            row = get_node_row(conn, node_id)
            if not row or row["project_id"] != project_id:
                raise RuntimeError("reconcileNodeRatioLabel: node not found in project")
            if row["gen_status"] in ("queued", "working"):
                raise RuntimeError("reconcileNodeRatioLabel: node has a generation run in flight")
            measured = parse_gen_size(row["gen_size"])
            if not measured:
                raise RuntimeError(
                    "reconcileNodeRatioLabel: node has no measured size to derive a label from"
                )
            derived = normalize_image_ratio(f"{measured[0]}:{measured[1]}")
            if row["gen_ratio"] == derived:
                return {
                    "ok": True,
                    "nodeId": row["id"],
                    "previousRatio": row["gen_ratio"],
                    "genRatio": derived,
                    "changed": False,
                }
            ts = now_ms()
            conn.execute(
                "UPDATE canvas_nodes SET gen_ratio = ?, updated_at = ? WHERE id = ?",
                (derived, ts, row["id"]),
            )
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, project_id))
            return {
                "ok": True,
                "nodeId": row["id"],
                "previousRatio": row["gen_ratio"],
                "genRatio": derived,
                "changed": True,
            }

    return await asyncio.to_thread(_run)


async def reconcile_node_media_pointers(args: dict[str, Any]) -> dict[str, Any]:
    project_id = opt_str(args, "projectId")

    def _run() -> dict[str, Any]:
        repaired: list[dict[str, Any]] = []
        with db_transaction() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM canvas_nodes WHERE project_id = ? AND media_blob_key IS NULL",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM canvas_nodes WHERE media_blob_key IS NULL"
                ).fetchall()
            for row in rows:
                if row["type"] not in ("image", "video", "audio"):
                    continue
                restore = _find_server_media_restore(conn, row["project_id"], row["id"])
                if not restore:
                    continue
                new_ratio = (
                    normalize_image_ratio(restore["genSize"].replace("x", ":"))
                    if row["type"] == "image" and restore.get("genSize")
                    else row["gen_ratio"]
                )
                conn.execute(
                    """
                    UPDATE canvas_nodes SET
                        media_blob_key = ?, mime_type = ?, file_path = ?, poster_blob_key = ?,
                        gen_size = COALESCE(?, gen_size), gen_kind = COALESCE(gen_kind, ?),
                        gen_ratio = ?, updated_at = ?
                    WHERE id = ? AND media_blob_key IS NULL
                    """,
                    (
                        restore["mediaBlobKey"],
                        restore["mimeType"],
                        restore["filePath"],
                        restore["posterBlobKey"],
                        restore["genSize"],
                        row["type"],
                        new_ratio,
                        now_ms(),
                        row["id"],
                    ),
                )
                repaired.append(
                    {
                        "nodeId": row["id"],
                        "projectId": row["project_id"],
                        "seq": row["seq"],
                        "mediaBlobKey": restore["mediaBlobKey"],
                    }
                )
        return {"ok": True, "repaired": repaired}

    return await asyncio.to_thread(_run)


def register_graph_actions() -> None:
    register_action("saveGraph", save_graph)
    register_action("addNode", add_node)
    register_action("unhideAllNodes", unhide_all_nodes)
    register_action("reconcileNodeRatioLabel", reconcile_node_ratio_label)
    register_action("reconcileNodeMediaPointers", reconcile_node_media_pointers)
