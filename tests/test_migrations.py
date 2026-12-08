"""P0 tests: SQLite migrations 0001-0015, idempotency, and blob roundtrip."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yoyo.blobs import delete_blob, get_blob_url, put_blob, read_blob_bytes
from yoyo.db import open_db, reset_db_cache, run_migrations


class TestP0Skeleton(unittest.TestCase):
    def test_migrations_0001_to_0015_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "app.db"
            conn = open_db(db_path)
            try:
                rows = [
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM _local_migrations ORDER BY name"
                    ).fetchall()
                ]
                self.assertEqual(len(rows), 15, f"Expected 15 migrations, got {rows}")
                self.assertEqual(rows[0], "0001_initial.sql")
                self.assertEqual(rows[-1], "0015_add_generation_record_engine.sql")

                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                for expected in (
                    "projects",
                    "canvas_nodes",
                    "canvas_edges",
                    "assets",
                    "prompts",
                    "generation_records",
                ):
                    self.assertIn(expected, tables)
                self.assertNotIn("local_bridge_jobs", tables)

                # Re-running migrations is a no-op
                second = run_migrations(conn)
                self.assertEqual(second, [])
            finally:
                conn.close()

    def test_blob_roundtrip_and_path_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blobs_dir = Path(tmp) / "blobs"
            url = put_blob("proj1/test.png", b"\x89PNG\r\n\x1a\n", "image/png", blobs_dir)
            self.assertEqual(url, "/yoyo_canvas_lite/blobs/proj1/test.png")
            loaded = read_blob_bytes("proj1/test.png", blobs_dir)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded[0], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(loaded[1], "image/png")

            delete_blob("proj1/test.png", blobs_dir)
            self.assertIsNone(read_blob_bytes("proj1/test.png", blobs_dir))

            for bad in ("../escape", "/leading", "a\\b", "a//b", ""):
                with self.assertRaises(ValueError):
                    get_blob_url(bad)


if __name__ == "__main__":
    unittest.main()
