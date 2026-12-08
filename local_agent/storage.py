"""SQLite persistence for threads, messages, run-mode, memories, and skills."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import DATA_DIR

DB_PATH = os.path.join(DATA_DIR, "local_agent.db")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class AgentStorage:
    def __init__(self, db_path: str = DB_PATH) -> None:
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    preview TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_message_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_threads_updated ON threads(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_threads_workflow ON threads(workflow_id);

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'complete',
                    turn_id TEXT NOT NULL,
                    workflow_id TEXT,
                    content_json TEXT NOT NULL DEFAULT '{}',
                    pending_ask_json TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_thread_seq ON messages(thread_id, seq);

                CREATE TABLE IF NOT EXISTS kv_store (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memories (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS skills (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT NOT NULL,
                    body TEXT NOT NULL,
                    body_hash TEXT NOT NULL,
                    always INTEGER NOT NULL DEFAULT 0,
                    scope TEXT NOT NULL DEFAULT 'shared',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(skills)").fetchall()}
            if "scope" not in cols:
                conn.execute("ALTER TABLE skills ADD COLUMN scope TEXT NOT NULL DEFAULT 'shared'")
            # Clean up any orphaned 'streaming' rows left behind by a previous crash/restart
            conn.execute(
                "UPDATE messages SET status = 'interrupted', pending_ask_json = NULL WHERE status = 'streaming'"
            )

    # ------------------------------------------------------------------
    # Run mode & KV
    # ------------------------------------------------------------------
    def get_run_mode(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM kv_store WHERE key = 'run_mode'").fetchone()
            if row:
                data = json.loads(row["value_json"])
                if isinstance(data, dict) and data.get("mode") in ("ask_approval", "auto", "auto_limited"):
                    return {
                        "mode": data["mode"],
                        "credit_limit": data.get("credit_limit") if data["mode"] == "auto_limited" else None,
                    }
        return {"mode": "ask_approval", "credit_limit": None}

    def set_run_mode(self, mode: str, credit_limit: int | None) -> dict[str, Any]:
        if mode not in ("ask_approval", "auto", "auto_limited"):
            raise ValueError(f"invalid run mode: {mode}")
        val = {"mode": mode, "credit_limit": credit_limit if mode == "auto_limited" else None}
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO kv_store(key, value_json, updated_at) VALUES('run_mode', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (json.dumps(val), now),
            )
        return val

    # ------------------------------------------------------------------
    # Memories (remember / forget)
    # ------------------------------------------------------------------
    def list_memories(self) -> dict[str, str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM memories ORDER BY updated_at DESC").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def set_memory(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO memories(key, value, updated_at) VALUES(?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, now),
            )

    def delete_memory(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE key = ?", (key,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Threads
    # ------------------------------------------------------------------
    def ensure_thread(self, thread_id: str, workflow_id: str = "", title: str = "") -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO threads(id, workflow_id, title, preview, status, created_at, updated_at, last_message_at) "
                    "VALUES(?, ?, ?, '', 'active', ?, ?, ?)",
                    (thread_id, workflow_id or "", title or "", now, now, now),
                )
            elif workflow_id and not row["workflow_id"]:
                conn.execute(
                    "UPDATE threads SET workflow_id = ?, updated_at = ? WHERE id = ?",
                    (workflow_id, now, thread_id),
                )
        return self.get_thread(thread_id)  # type: ignore[return-value]

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                return None
            cnt = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE thread_id = ?", (thread_id,)).fetchone()["c"]
            return self._row_to_thread(row, cnt)

    def list_threads(
        self,
        workflow_id: str | None = None,
        limit: int = 50,
        after: str | None = None,
    ) -> dict[str, Any]:
        limit = max(1, min(limit, 100))
        with self._lock, self._connect() as conn:
            params: list[Any] = []
            where = ["status != 'deleted'"]
            if workflow_id:
                where.append("workflow_id = ?")
                params.append(workflow_id)
            offset = 0
            if after and after.isdigit():
                offset = int(after)
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS c FROM threads t WHERE {' AND '.join(where)}",
                    params,
                ).fetchone()["c"]
            )
            sql = (
                f"SELECT t.*, (SELECT COUNT(*) FROM messages m WHERE m.thread_id = t.id) AS message_count "
                f"FROM threads t WHERE {' AND '.join(where)} "
                f"ORDER BY t.last_message_at DESC, t.id DESC LIMIT ? OFFSET ?"
            )
            params.extend([limit + 1, offset])
            rows = conn.execute(sql, params).fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            threads = [self._row_to_thread(r, r["message_count"]) for r in rows]
            pagination: dict[str, Any] = {
                "has_more": has_more,
                "limit": limit,
                "offset": offset,
                "total": total,
            }
            if has_more:
                pagination["next_cursor"] = str(offset + limit)
            return {
                "threads": threads,
                "pagination": pagination,
            }

    def update_thread_meta(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        preview: str | None = None,
        workflow_id: str | None = None,
    ) -> None:
        now = utc_now_iso()
        sets = ["updated_at = ?", "last_message_at = ?"]
        params: list[Any] = [now, now]
        if title is not None:
            sets.append("title = ?")
            params.append(title[:120])
        if preview is not None:
            sets.append("preview = ?")
            params.append(preview[:200])
        if workflow_id is not None:
            sets.append("workflow_id = ?")
            params.append(workflow_id)
        params.append(thread_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE threads SET {', '.join(sets)} WHERE id = ?", params)

    @staticmethod
    def _row_to_thread(row: sqlite3.Row, message_count: int) -> dict[str, Any]:
        return {
            "id": row["id"],
            "workflow_id": row["workflow_id"] or "",
            "title": row["title"] or "",
            "preview": row["preview"] or "",
            "status": row["status"] if row["status"] in ("active", "archived") else "active",
            "message_count": int(message_count),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_message_at": row["last_message_at"],
        }

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    def next_seq(self, thread_id: str) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE thread_id = ?", (thread_id,)).fetchone()
            return int(row["m"]) + 1

    def add_message(
        self,
        *,
        thread_id: str,
        role: str,
        turn_id: str,
        content: dict[str, Any],
        status: str = "complete",
        workflow_id: str | None = None,
        message_id: str | None = None,
        pending_ask: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        msg_id = message_id or str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            seq = int(row["m"]) + 1
            conn.execute(
                "INSERT INTO messages(id, thread_id, seq, role, status, turn_id, workflow_id, content_json, pending_ask_json, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    msg_id,
                    thread_id,
                    seq,
                    role,
                    status,
                    turn_id,
                    workflow_id,
                    json.dumps(content, ensure_ascii=False),
                    json.dumps(pending_ask, ensure_ascii=False) if pending_ask is not None else None,
                    now,
                ),
            )
            inserted = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            return self._row_to_message(inserted)

    def update_message(
        self,
        message_id: str,
        *,
        status: str | None = None,
        content: dict[str, Any] | None = None,
        pending_ask: dict[str, Any] | None = ...,  # type: ignore[assignment]
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if content is not None:
            sets.append("content_json = ?")
            params.append(json.dumps(content, ensure_ascii=False))
        if pending_ask is not ...:
            sets.append("pending_ask_json = ?")
            params.append(json.dumps(pending_ask, ensure_ascii=False) if pending_ask is not None else None)
        if not sets:
            return
        params.append(message_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id = ?", params)

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            return self._row_to_message(row) if row else None

    def get_messages(self, thread_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE thread_id = ? ORDER BY seq ASC",
                (thread_id,),
            ).fetchall()
            return [self._row_to_message(r) for r in rows]

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        msg: dict[str, Any] = {
            "id": row["id"],
            "thread_id": row["thread_id"],
            "seq": int(row["seq"]),
            "role": row["role"],
            "status": row["status"],
            "turn_id": row["turn_id"],
            "content": json.loads(row["content_json"]) if row["content_json"] else {},
        }
        if row["workflow_id"]:
            msg["workflow_id"] = row["workflow_id"]
        if row["pending_ask_json"]:
            msg["pending_ask"] = json.loads(row["pending_ask_json"])
        return msg

    # ------------------------------------------------------------------
    # Skills
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_scope(scope: str | None) -> str:
        s = (scope or "").strip().lower()
        return s if s in ("comfyui", "canvas", "shared") else "shared"

    def list_skills(self, scope: str | None = None) -> list[dict[str, Any]]:
        norm = (scope or "").strip().lower()
        with self._lock, self._connect() as conn:
            if norm in ("comfyui", "canvas"):
                rows = conn.execute(
                    "SELECT * FROM skills WHERE scope IN (?, 'shared') ORDER BY name ASC",
                    (norm,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM skills ORDER BY name ASC").fetchall()
            return [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "description": r["description"],
                    "body": r["body"],
                    "body_hash": r["body_hash"],
                    "always": bool(r["always"]),
                    "scope": r["scope"] or "shared",
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]

    def upsert_skill(
        self,
        *,
        name: str,
        description: str,
        body: str,
        always: bool = False,
        scope: str = "shared",
    ) -> dict[str, Any]:
        import hashlib

        clean_name = name.strip()
        if not clean_name:
            raise ValueError("skill name cannot be empty")
        clean_scope = self._normalize_scope(scope)
        now = utc_now_iso()
        body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id, created_at FROM skills WHERE name = ?", (clean_name,)).fetchone()
            if row:
                sid = row["id"]
                created_at = row["created_at"]
                conn.execute(
                    "UPDATE skills SET description = ?, body = ?, body_hash = ?, always = ?, scope = ?, updated_at = ? WHERE id = ?",
                    (description, body, body_hash, int(bool(always)), clean_scope, now, sid),
                )
            else:
                sid = f"skill_{uuid.uuid4().hex[:10]}"
                created_at = now
                conn.execute(
                    "INSERT INTO skills(id, name, description, body, body_hash, always, scope, created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (sid, clean_name, description, body, body_hash, int(bool(always)), clean_scope, created_at, now),
                )
        return {
            "id": sid,
            "name": clean_name,
            "description": description,
            "body": body,
            "body_hash": body_hash,
            "always": bool(always),
            "scope": clean_scope,
            "created_at": created_at,
            "updated_at": now,
        }

    def delete_skill(self, name_or_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM skills WHERE id = ? OR name = ?", (name_or_id, name_or_id))
            return cur.rowcount > 0

    def seed_builtin_skills(self, skills_dir: str | None = None) -> int:
        """Seed built-in SKILL.md files once per skill name without overwriting user edits/deletions."""
        import re
        from pathlib import Path

        root = Path(skills_dir) if skills_dir else (Path(__file__).resolve().parent / "skills")
        if not root.is_dir():
            return 0

        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM kv_store WHERE key = 'builtin_skills_seeded'").fetchone()
            seeded_raw = json.loads(row["value_json"]) if row else []
        seeded: set[str] = set(seeded_raw) if isinstance(seeded_raw, list) else set()
        existing = {s["name"] for s in self.list_skills()}
        added = 0

        for md_file in sorted(root.rglob("SKILL.md")):
            try:
                raw = md_file.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if not raw:
                continue
            name = md_file.parent.name
            description = ""
            scope = "shared"
            always = False
            body = raw
            if raw.startswith("---"):
                parts = raw.split("---", 2)
                if len(parts) == 3:
                    fm, body = parts[1], parts[2].strip()
                    for line in fm.splitlines():
                        if ":" not in line:
                            continue
                        k, _, v = line.partition(":")
                        k = k.strip().lower()
                        v = v.strip().strip('"').strip("'")
                        if k == "name" and v:
                            name = v
                        elif k == "description" and v:
                            description = v
                        elif k == "scope" and v:
                            scope = v
                        elif k == "always":
                            always = v.lower() in ("true", "1", "yes")
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")[:64]
            if not safe_name or safe_name in seeded:
                continue
            if safe_name not in existing:
                self.upsert_skill(
                    name=safe_name,
                    description=description[:512],
                    body=body,
                    always=always,
                    scope=scope,
                )
                added += 1
            seeded.add(safe_name)

        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO kv_store(key, value_json, updated_at) VALUES('builtin_skills_seeded', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (json.dumps(sorted(seeded), ensure_ascii=False), utc_now_iso()),
            )
        return added
