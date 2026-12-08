"""Prompt library actions: listPrompts, addPrompt, removePrompt."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from ..db import db_transaction, now_ms
from . import register_action
from .common import req_str


async def list_prompts(_args: dict[str, Any]) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            rows = conn.execute("SELECT id, title, content FROM prompts ORDER BY created_at DESC").fetchall()
            return {
                "prompts": [
                    {"id": r["id"], "title": r["title"], "content": r["content"]} for r in rows
                ]
            }

    return await asyncio.to_thread(_run)


async def add_prompt(args: dict[str, Any]) -> dict[str, Any]:
    title = req_str(args, "title", min_len=1, max_len=120)
    content = req_str(args, "content", min_len=1)

    def _run() -> dict[str, Any]:
        pid = str(uuid.uuid4())
        with db_transaction() as conn:
            conn.execute(
                "INSERT INTO prompts (id, title, content, created_at) VALUES (?, ?, ?, ?)",
                (pid, title, content, now_ms()),
            )
        return {"id": pid}

    return await asyncio.to_thread(_run)


async def remove_prompt(args: dict[str, Any]) -> dict[str, Any]:
    pid = req_str(args, "id", min_len=1)

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            conn.execute("DELETE FROM prompts WHERE id = ?", (pid,))
        return {"ok": True}

    return await asyncio.to_thread(_run)


def register_prompt_actions() -> None:
    register_action("listPrompts", list_prompts)
    register_action("addPrompt", add_prompt)
    register_action("removePrompt", remove_prompt)
