"""P1 Golden contract replay test: replays tests/golden/crud.json against Python actions."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yoyo.actions import ACTIONS, ensure_actions_registered
from yoyo.db import reset_db_cache


def _shape(val: Any) -> Any:
    """Reduce a JSON value to its structural type tree for contract comparison."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, (int, float)):
        return "number"
    if isinstance(val, str):
        return "string"
    if isinstance(val, list):
        return [_shape(val[0])] if val else []
    if isinstance(val, dict):
        return {k: _shape(v) for k, v in sorted(val.items())}
    return type(val).__name__


class TestGoldenCrud(unittest.TestCase):
    def test_replay_crud_golden(self) -> None:
        golden_path = Path(__file__).resolve().parent / "golden" / "crud.json"
        if not golden_path.is_file():
            self.skipTest("tests/golden/crud.json not found; run bun tests/record_golden.ts")
        golden = json.loads(golden_path.read_text(encoding="utf-8"))
        steps = golden["steps"]
        ensure_actions_registered()

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("YOYO_CANVAS_LITE_DATA_DIR")
            os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = tmp
            reset_db_cache()
            try:
                id_map: dict[str, str] = {}

                def remap(obj: Any) -> Any:
                    if isinstance(obj, str):
                        return id_map.get(obj, obj)
                    if isinstance(obj, list):
                        return [remap(x) for x in obj]
                    if isinstance(obj, dict):
                        return {k: remap(v) for k, v in obj.items()}
                    return obj

                for step in steps:
                    if step["status"] != 200:
                        continue
                    action = step["action"]
                    args = remap(step["args"])
                    handler = ACTIONS.get(action)
                    self.assertIsNotNone(handler, f"Missing Python handler for {action}")
                    assert handler is not None
                    actual = asyncio.run(handler(args))
                    expected = step["response"]

                    # Capture dynamic IDs for subsequent steps
                    if action == "createProject":
                        id_map[expected["id"]] = actual["id"]
                    elif action == "uploadMedia":
                        id_map[expected["node"]["id"]] = actual["node"]["id"]
                    elif action == "addPrompt":
                        id_map[expected["id"]] = actual["id"]
                    elif action == "uploadAsset":
                        id_map[expected["id"]] = actual["id"]

                    self.assertEqual(
                        _shape(actual),
                        _shape(expected),
                        f"Shape mismatch on step '{step['name']}' ({action}):\nactual={actual}\nexpected={expected}",
                    )
            finally:
                reset_db_cache()
                if old_env is None:
                    os.environ.pop("YOYO_CANVAS_LITE_DATA_DIR", None)
                else:
                    os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = old_env

    def test_list_generation_requests_resolves_gen_engine(self) -> None:
        ensure_actions_registered()
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("YOYO_CANVAS_LITE_DATA_DIR")
            os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = tmp
            reset_db_cache()
            try:
                proj = asyncio.run(ACTIONS["createProject"]({"name": "P"}))
                pid = proj["id"]
                asyncio.run(
                    ACTIONS["saveGraph"](
                        {
                            "projectId": pid,
                            "viewport": {"x": 0, "y": 0, "zoom": 1},
                            "nodes": [
                                {
                                    "id": "n-img",
                                    "type": "image",
                                    "title": "Img",
                                    "x": 0,
                                    "y": 0,
                                    "width": 240,
                                    "height": 160,
                                    "content": "",
                                    "prompt": "a cat",
                                    "status": "idle",
                                },
                                {
                                    "id": "n-wf",
                                    "type": "workflow",
                                    "title": "WF",
                                    "x": 0,
                                    "y": 200,
                                    "width": 240,
                                    "height": 160,
                                    "content": "",
                                    "prompt": "",
                                    "status": "loading",
                                },
                            ],
                            "edges": [],
                        }
                    )
                )
                from yoyo.db import db_transaction

                with db_transaction() as conn:
                    conn.execute(
                        "UPDATE canvas_nodes SET gen_status='queued', gen_kind='image' WHERE id='n-img'"
                    )
                    conn.execute(
                        "UPDATE canvas_nodes SET gen_status='working', gen_kind='tool' WHERE id='n-wf'"
                    )
                res = asyncio.run(ACTIONS["listGenerationRequests"]({}))
                by_id = {r["nodeId"]: r for r in res["requests"]}
                self.assertEqual(by_id["n-img"]["genEngine"], "local")
                self.assertEqual(by_id["n-wf"]["genEngine"], "workflow")
            finally:
                reset_db_cache()
                if old_env is None:
                    os.environ.pop("YOYO_CANVAS_LITE_DATA_DIR", None)
                else:
                    os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = old_env


if __name__ == "__main__":
    unittest.main()
