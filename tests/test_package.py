"""P6 tests: Project package (.yoyo-canvas.zip) export and import roundtrip."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yoyo.actions import ACTIONS, ensure_actions_registered
from yoyo.blobs import read_blob_bytes
from yoyo.db import reset_db_cache


def _png_b64(w: int = 160, h: int = 90) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=(90, 120, 240)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestPackageP6(unittest.TestCase):
    def setUp(self) -> None:
        ensure_actions_registered()
        self._tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("YOYO_CANVAS_LITE_DATA_DIR")
        os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = self._tmp.name
        reset_db_cache()

    def tearDown(self) -> None:
        reset_db_cache()
        if self._old_env is None:
            os.environ.pop("YOYO_CANVAS_LITE_DATA_DIR", None)
        else:
            os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = self._old_env
        self._tmp.cleanup()

    def test_export_and_import_roundtrip(self) -> None:
        proj = asyncio.run(ACTIONS["createProject"]({"name": "导出测试项目"}))
        pid = proj["id"]

        t_node = asyncio.run(
            ACTIONS["addNode"](
                {
                    "projectId": pid,
                    "node": {
                        "id": "n-text-1",
                        "type": "text",
                        "title": "分镜脚本",
                        "x": 10,
                        "y": 20,
                        "width": 240,
                        "height": 180,
                        "content": "镜头一：清晨阳光",
                        "prompt": "镜头一：清晨阳光",
                        "status": "idle",
                        "hidden": False,
                        "groupId": None,
                        "color": None,
                    },
                }
            )
        )["node"]

        img_node = asyncio.run(
            ACTIONS["uploadMedia"](
                {
                    "projectId": pid,
                    "kind": "image",
                    "fileName": "shot1.png",
                    "mimeType": "image/png",
                    "dataBase64": _png_b64(160, 90),
                    "x": 300,
                    "y": 20,
                    "width": 320,
                    "height": 180,
                }
            )
        )["node"]

        asyncio.run(
            ACTIONS["saveGraph"](
                {
                    "projectId": pid,
                    "viewport": {"x": 5, "y": 15, "zoom": 1.1},
                    "nodes": [
                        {
                            "id": t_node["id"],
                            "type": "text",
                            "title": "分镜脚本",
                            "x": 10,
                            "y": 20,
                            "width": 240,
                            "height": 180,
                            "content": "镜头一：清晨阳光",
                            "prompt": "镜头一：清晨阳光",
                            "status": "idle",
                            "hidden": False,
                            "groupId": None,
                            "color": None,
                        },
                        {
                            "id": img_node["id"],
                            "type": "image",
                            "title": "shot1.png",
                            "x": 300,
                            "y": 20,
                            "width": 320,
                            "height": 180,
                            "content": "",
                            "prompt": "",
                            "status": "success",
                            "hidden": False,
                            "groupId": None,
                            "color": None,
                        },
                    ],
                    "edges": [{"id": "e1", "fromNodeId": t_node["id"], "toNodeId": img_node["id"]}],
                }
            )
        )

        exp = asyncio.run(ACTIONS["exportProjectPackage"]({"projectId": pid}))
        self.assertTrue(exp["fileName"].endswith(".yoyo-canvas.zip"))
        self.assertEqual(exp["mediaCount"], 1)
        self.assertEqual(exp["missing"], [])

        # Read exported zip bytes from blob store and import as brand-new project
        blob_key = exp["url"].split("/yoyo_canvas_lite/blobs/", 1)[1]
        zip_bytes, _ctype = read_blob_bytes(blob_key)  # type: ignore[misc]
        imp = asyncio.run(
            ACTIONS["importProjectPackage"](
                {
                    "fileName": exp["fileName"],
                    "dataBase64": base64.b64encode(zip_bytes).decode("ascii"),
                }
            )
        )
        self.assertNotEqual(imp["projectId"], pid)
        self.assertEqual(imp["nodeCount"], 2)
        self.assertEqual(imp["edgeCount"], 1)
        self.assertEqual(imp["mediaImported"], 1)
        self.assertEqual(imp["mediaMissing"], [])

        imported_graph = asyncio.run(ACTIONS["getProject"]({"id": imp["projectId"]}))
        self.assertEqual(len(imported_graph["nodes"]), 2)
        self.assertEqual(len(imported_graph["edges"]), 1)
        imp_img = next(n for n in imported_graph["nodes"] if n["type"] == "image")
        self.assertEqual(imp_img["genSize"], "160x90")
        self.assertTrue(Path(imp_img["filePath"]).is_file())


if __name__ == "__main__":
    unittest.main()
