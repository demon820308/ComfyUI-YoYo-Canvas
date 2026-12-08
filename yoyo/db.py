"""SQLite data layer + migration runner compatible with Drizzle 0001-0015."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DRIZZLE_DIR, get_data_dir, get_db_path

_DB_LOCK = threading.RLock()
_CONN: sqlite3.Connection | None = None
_CONN_PATH: Path | None = None


def now_ms() -> int:
    return int(time.time() * 1000)


def run_migrations(conn: sqlite3.Connection, drizzle_dir: Path | None = None) -> list[str]:
    mig_dir = drizzle_dir or DRIZZLE_DIR
    conn.execute(
        "CREATE TABLE IF NOT EXISTS _local_migrations (name TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)"
    )
    conn.commit()
    applied = {
        row[0] for row in conn.execute("SELECT name FROM _local_migrations").fetchall()
    }
    sql_files = sorted(p for p in mig_dir.iterdir() if p.is_file() and p.suffix == ".sql")
    newly_applied: list[str] = []
    for path in sql_files:
        if path.name in applied:
            continue
        sql_text = path.read_text(encoding="utf-8")
        try:
            # executescript auto-commits any pending txn; run explicit BEGIN inside script via statement split
            # Use isolation_level=None on a dedicated transaction block
            prev_iso = conn.isolation_level
            conn.isolation_level = None
            try:
                conn.execute("BEGIN")
                # Split Drizzle statement-breakpoint or execute full script safely without implicit commit
                _exec_sql_batch(conn, sql_text)
                conn.execute(
                    "INSERT INTO _local_migrations (name, applied_at) VALUES (?, ?)",
                    (path.name, now_ms()),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.isolation_level = prev_iso
            newly_applied.append(path.name)
        except Exception as exc:
            raise RuntimeError(f"本地迁移 {path.name} 执行失败：{exc}") from exc
    return newly_applied


def _exec_sql_batch(conn: sqlite3.Connection, sql_text: str) -> None:
    """Execute multi-statement SQL inside an active transaction without executescript's implicit COMMIT."""
    buf: list[str] = []
    for line in sql_text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("--> statement-breakpoint"):
            stmt = "".join(buf).strip()
            if stmt:
                conn.execute(stmt)
            buf = []
            continue
        buf.append(line)
        joined = "".join(buf)
        if sqlite3.complete_statement(joined):
            stmt = joined.strip()
            if stmt and not _is_comment_only(stmt):
                conn.execute(stmt)
            buf = []
    rem = "".join(buf).strip()
    if rem and not _is_comment_only(rem):
        conn.execute(rem)


def _is_comment_only(sql: str) -> bool:
    for line in sql.splitlines():
        s = line.strip()
        if s and not s.startswith("--"):
            return False
    return True


def open_db(db_path: Path | None = None, drizzle_dir: Path | None = None) -> sqlite3.Connection:
    path = (db_path or get_db_path()).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    run_migrations(conn, drizzle_dir)
    return conn


def get_db() -> sqlite3.Connection:
    global _CONN, _CONN_PATH
    with _DB_LOCK:
        target = get_db_path().resolve()
        if _CONN is None or _CONN_PATH != target:
            if _CONN is not None:
                try:
                    _CONN.close()
                except Exception:
                    pass
            get_data_dir().mkdir(parents=True, exist_ok=True)
            _CONN = open_db(target)
            _CONN_PATH = target
        return _CONN


def reset_db_cache() -> None:
    """Used in tests when YOYO_CANVAS_LITE_DATA_DIR changes."""
    global _CONN, _CONN_PATH
    with _DB_LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        _CONN = None
        _CONN_PATH = None


@contextmanager
def db_transaction() -> Iterator[sqlite3.Connection]:
    """Serialized transaction helper matching Drizzle db.batch atomicity."""
    with _DB_LOCK:
        conn = get_db()
        with conn:
            yield conn
