"""Generation records history: record_generation_outcome & listGenerationRecords."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from typing import Any

from ..db import db_transaction, now_ms
from . import register_action
from .common import iso_from_ms, req_num, req_str, safe_blob_url


def record_generation_outcome(
    conn: sqlite3.Connection,
    node_row: sqlite3.Row,
    *,
    status: str,
    result_node_id: str | None = None,
    error: str | None = None,
    gen_engine: str | None = None,
    media_blob_key: str | None = None,
    mime_type: str | None = None,
    file_path: str | None = None,
    gen_size: str | None = None,
    started_at_ms: int | None = None,
) -> None:
    started = started_at_ms or node_row["gen_started_at"] or now_ms()
    finished = now_ms()
    existing = conn.execute(
        "SELECT id FROM generation_records WHERE node_id = ? AND started_at = ? LIMIT 1",
        (node_row["id"], started),
    ).fetchone()
    if existing:
        return
    conn.execute(
        """
        INSERT INTO generation_records (
            id, project_id, node_id, result_node_id, node_seq, node_title, node_type,
            gen_kind, gen_engine, prompt, gen_ratio, gen_size, gen_duration,
            media_blob_key, mime_type, file_path, status, error,
            started_at, finished_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            node_row["project_id"],
            node_row["id"],
            result_node_id,
            node_row["seq"],
            node_row["title"] or "",
            node_row["type"],
            node_row["gen_kind"],
            gen_engine,
            node_row["prompt"] or "",
            node_row["gen_ratio"],
            gen_size or node_row["gen_size"],
            node_row["gen_duration"],
            media_blob_key or node_row["media_blob_key"],
            mime_type or node_row["mime_type"],
            file_path or node_row["file_path"],
            status,
            error,
            started,
            finished,
            finished,
        ),
    )


async def list_generation_records(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    limit = int(req_num(args, "limit", min_val=1, max_val=200, default=100))

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM generation_records
                WHERE project_id = ?
                ORDER BY finished_at DESC
                LIMIT ?
                """,
                (project_id, limit),
            ).fetchall()
            existing_ids = {
                str(nr["id"])
                for nr in conn.execute(
                    "SELECT id FROM canvas_nodes WHERE project_id = ?",
                    (project_id,),
                ).fetchall()
            }
            return {
                "records": [
                    {
                        "id": r["id"],
                        "projectId": r["project_id"],
                        "nodeId": r["node_id"],
                        "resultNodeId": r["result_node_id"],
                        "nodeExists": bool(r["node_id"] and str(r["node_id"]) in existing_ids),
                        "resultNodeExists": bool(r["result_node_id"] and str(r["result_node_id"]) in existing_ids),
                        "seq": r["node_seq"],
                        "title": r["node_title"],
                        "nodeSeq": r["node_seq"],
                        "nodeTitle": r["node_title"],
                        "nodeType": r["node_type"],
                        "genKind": r["gen_kind"],
                        "genEngine": r["gen_engine"],
                        "prompt": r["prompt"],
                        "genRatio": r["gen_ratio"],
                        "genSize": r["gen_size"],
                        "genDuration": r["gen_duration"],
                        "mediaBlobKey": r["media_blob_key"],
                        "mediaUrl": safe_blob_url(r["media_blob_key"]),
                        "mimeType": r["mime_type"],
                        "filePath": r["file_path"],
                        "status": r["status"],
                        "error": r["error"],
                        "startedAt": iso_from_ms(r["started_at"]),
                        "finishedAt": iso_from_ms(r["finished_at"]),
                    }
                    for r in rows
                ]
            }

    return await asyncio.to_thread(_run)


def register_record_actions() -> None:
    register_action("listGenerationRecords", list_generation_records)
