"""Project CRUD actions (listProjects, createProject, getProject, etc.)."""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from typing import Any

from ..db import db_transaction, now_ms
from ..media.files import ensure_project_dir, move_project_dir
from . import register_action
from .common import (
    expand_home,
    get_project_row,
    iso_from_ms,
    opt_str,
    project_dir_base,
    project_dir_name,
    req_str,
    to_edge,
    to_node,
)


def _rewrite_path_prefix(file_path: str | None, old_dir: str, new_dir: str) -> str | None:
    if not file_path:
        return file_path
    expanded = expand_home(file_path)
    norm_file = re.sub(r"[\\/]+", "/", expanded)
    norm_old = re.sub(r"[\\/]+", "/", old_dir).rstrip("/")
    norm_new = re.sub(r"[\\/]+", "/", new_dir).rstrip("/")
    cmp_file = os.path.normcase(norm_file)
    cmp_old = os.path.normcase(norm_old)
    if cmp_file != cmp_old and not cmp_file.startswith(cmp_old + "/"):
        return file_path
    rest = norm_file[len(norm_old) :]
    sep = "\\" if "\\" in new_dir else "/"
    return f"{norm_new}{rest}".replace("/", sep)


async def list_projects(_args: dict[str, Any]) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
            counts = {
                r["project_id"]: int(r["c"])
                for r in conn.execute(
                    "SELECT project_id, COUNT(*) AS c FROM canvas_nodes GROUP BY project_id"
                ).fetchall()
            }
            return {
                "projects": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "nodeCount": counts.get(r["id"], 0),
                        "workspaceDir": r["workspace_dir"],
                        "updatedAt": iso_from_ms(r["updated_at"]),
                    }
                    for r in rows
                ]
            }

    return await asyncio.to_thread(_run)


async def pick_project_directory(_args: dict[str, Any]) -> dict[str, Any]:
    # Server-side plugin: native dialog is meaningless for remote browsers
    return {"path": None}


async def create_project(args: dict[str, Any]) -> dict[str, Any]:
    name = req_str(args, "name", min_len=1, max_len=80)
    custom_dir = opt_str(args, "workspaceDir", max_len=500)
    custom_dir = custom_dir.strip() if custom_dir and custom_dir.strip() else None

    def _run() -> dict[str, Any]:
        proj_id = str(uuid.uuid4())
        dir_name = project_dir_name(name, proj_id)
        workspace_dir = ensure_project_dir(dir_name, custom_dir)
        ts = now_ms()
        with db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    id, name, workspace_dir, viewport_x, viewport_y, viewport_zoom,
                    node_seq_counter, created_at, updated_at
                ) VALUES (?, ?, ?, 0, 0, 1, 0, ?, ?)
                """,
                (proj_id, name, workspace_dir, ts, ts),
            )
        return {"id": proj_id, "workspaceDir": workspace_dir}

    return await asyncio.to_thread(_run)


async def ensure_project_workspace(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            proj = get_project_row(conn, project_id)
            if not proj:
                raise RuntimeError("ensureProjectWorkspace: project not found")
            ws = ensure_project_dir(project_dir_base(proj))
            if ws != proj["workspace_dir"]:
                conn.execute(
                    "UPDATE projects SET workspace_dir = ?, updated_at = ? WHERE id = ?",
                    (ws, now_ms(), proj["id"]),
                )
            return {"workspaceDir": ws}

    return await asyncio.to_thread(_run)


async def rename_project(args: dict[str, Any]) -> dict[str, Any]:
    proj_id = req_str(args, "id", min_len=1)
    name = req_str(args, "name", min_len=1, max_len=80)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            conn.execute(
                "UPDATE projects SET name = ?, updated_at = ? WHERE id = ?",
                (name, now_ms(), proj_id),
            )
        return {"ok": True}

    return await asyncio.to_thread(_run)


async def change_project_directory(args: dict[str, Any]) -> dict[str, Any]:
    project_id = req_str(args, "projectId", min_len=1)
    target_dir = req_str(args, "workspaceDir", min_len=1, max_len=500).strip()

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            proj = get_project_row(conn, project_id)
            if not proj:
                raise RuntimeError("项目不存在")
            nodes = conn.execute(
                "SELECT id, gen_status, file_path FROM canvas_nodes WHERE project_id = ?",
                (project_id,),
            ).fetchall()
            if any(n["gen_status"] in ("queued", "working") for n in nodes):
                raise RuntimeError("当前项目有正在生成或排队中的任务，请等待完成后再更改目录")
            old_dir = expand_home(proj["workspace_dir"])
            default_dir = ensure_project_dir(project_dir_name(proj["name"], proj["id"]))
            extra_dirs = (
                [default_dir]
                if os.path.normcase(default_dir) != os.path.normcase(old_dir)
                else []
            )
        moved = move_project_dir(old_dir, target_dir, extra_dirs)
        new_dir = moved["path"]
        ts = now_ms()
        with db_transaction() as conn:
            nodes = conn.execute(
                "SELECT id, file_path FROM canvas_nodes WHERE project_id = ?",
                (project_id,),
            ).fetchall()
            conn.execute(
                "UPDATE projects SET workspace_dir = ?, updated_at = ? WHERE id = ?",
                (new_dir, ts, project_id),
            )

            def rewrite_any(p: str | None) -> str | None:
                for src in [old_dir, *extra_dirs]:
                    nxt = _rewrite_path_prefix(p, src, new_dir)
                    if nxt != p:
                        return nxt
                return p

            for n in nodes:
                nxt = rewrite_any(n["file_path"])
                if nxt != n["file_path"]:
                    conn.execute(
                        "UPDATE canvas_nodes SET file_path = ?, updated_at = ? WHERE id = ?",
                        (nxt, ts, n["id"]),
                    )
            for a in conn.execute(
                "SELECT id, file_path FROM assets WHERE project_id = ?", (project_id,)
            ).fetchall():
                nxt = rewrite_any(a["file_path"])
                if nxt != a["file_path"]:
                    conn.execute("UPDATE assets SET file_path = ? WHERE id = ?", (nxt, a["id"]))
            for r in conn.execute(
                "SELECT id, file_path FROM generation_records WHERE project_id = ?", (project_id,)
            ).fetchall():
                nxt = rewrite_any(r["file_path"])
                if nxt != r["file_path"]:
                    conn.execute(
                        "UPDATE generation_records SET file_path = ? WHERE id = ?",
                        (nxt, r["id"]),
                    )
            return {
                "workspaceDir": new_dir,
                "movedFiles": moved["movedFiles"],
                "cleanupWarning": moved["cleanupWarning"],
            }

    return await asyncio.to_thread(_run)


async def delete_project(args: dict[str, Any]) -> dict[str, Any]:
    proj_id = req_str(args, "id", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            conn.execute("DELETE FROM assets WHERE project_id = ?", (proj_id,))
            conn.execute("DELETE FROM generation_records WHERE project_id = ?", (proj_id,))
            conn.execute("DELETE FROM canvas_nodes WHERE project_id = ?", (proj_id,))
            conn.execute("DELETE FROM canvas_edges WHERE project_id = ?", (proj_id,))
            conn.execute("DELETE FROM projects WHERE id = ?", (proj_id,))
        return {"ok": True}

    return await asyncio.to_thread(_run)


async def get_project(args: dict[str, Any]) -> dict[str, Any]:
    proj_id = req_str(args, "id", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            proj = get_project_row(conn, proj_id)
            if not proj:
                return {"project": None, "nodes": [], "edges": []}
            node_rows = conn.execute(
                "SELECT * FROM canvas_nodes WHERE project_id = ? ORDER BY sort_order ASC, created_at ASC",
                (proj_id,),
            ).fetchall()
            edge_rows = conn.execute(
                "SELECT * FROM canvas_edges WHERE project_id = ? ORDER BY sort_order ASC, created_at ASC",
                (proj_id,),
            ).fetchall()
            return {
                "project": {
                    "id": proj["id"],
                    "name": proj["name"],
                    "workspaceDir": proj["workspace_dir"],
                    "viewport": {
                        "x": proj["viewport_x"],
                        "y": proj["viewport_y"],
                        "zoom": proj["viewport_zoom"],
                    },
                },
                "nodes": [to_node(r) for r in node_rows],
                "edges": [to_edge(r) for r in edge_rows],
            }

    return await asyncio.to_thread(_run)


def register_project_actions() -> None:
    register_action("listProjects", list_projects)
    register_action("pickProjectDirectory", pick_project_directory)
    register_action("createProject", create_project)
    register_action("ensureProjectWorkspace", ensure_project_workspace)
    register_action("renameProject", rename_project)
    register_action("changeProjectDirectory", change_project_directory)
    register_action("deleteProject", delete_project)
    register_action("getProject", get_project)
