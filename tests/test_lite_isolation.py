"""Isolation & Muse-removal regression tests for ComfyUI-YoYo-Canvas-Lite."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nodes import NODE_CLASS_MAPPINGS
from yoyo.actions import ACTIONS, ensure_actions_registered
from yoyo.db import reset_db_cache
from yoyo.routes import handle_healthz, register_routes
from yoyo.workflow_compiler import analyze_workflow
from yoyo.workflows import parse_workflow_ports


class TestLiteIsolation(unittest.TestCase):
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

    def test_routes_isolated_and_no_muse_endpoints(self) -> None:
        routes = web.RouteTableDef()
        register_routes(routes)
        paths = [r.path for r in routes if isinstance(r, web.RouteDef)]
        self.assertTrue(len(paths) >= 10)
        for p in paths:
            self.assertTrue(
                p == "/yoyo_canvas_lite" or p.startswith("/yoyo_canvas_lite/"),
                f"Unexpected route prefix: {p}",
            )
            self.assertNotIn("bridge", p)
            self.assertNotIn("node-engines", p)

        resp = asyncio.run(handle_healthz(None))  # type: ignore[arg-type]
        body = json.loads(resp.text)
        self.assertEqual(body, {"ok": True, "app": "yoyo-comfy-canvas-lite"})

    def test_muse_actions_not_registered(self) -> None:
        for removed in (
            "generateImage",
            "generateVideo",
            "generateAudio",
            "runConfigNode",
            "enqueueGeneration",
            "completeImageGeneration",
            "completeVideoGeneration",
            "completeAudioGeneration",
            "failGeneration",
        ):
            self.assertNotIn(removed, ACTIONS)
        for kept in (
            "listGenerationRequests",
            "processQueue",
            "stopGeneration",
            "runToolNode",
            "runWorkflowNode",
            "listWorkflows",
            "importWorkflow",
        ):
            self.assertIn(kept, ACTIONS)

    def test_node_class_isolation_and_dual_marker_recognition(self) -> None:
        expected_classes = {
            "YoYoLiteInputImage",
            "YoYoLiteInputText",
            "YoYoLiteInputNumber",
            "YoYoLiteInputMedia",
            "YoYoLiteOutput",
        }
        self.assertEqual(set(NODE_CLASS_MAPPINGS.keys()), expected_classes)

        lite_api = {
            "1": {"class_type": "YoYoLiteInputText", "inputs": {"name": "提示词", "text": "cat"}},
            "2": {"class_type": "YoYoLiteOutput", "inputs": {"name": "结果"}},
        }
        ports, outputs = parse_workflow_ports(lite_api)
        self.assertEqual([p["name"] for p in ports], ["提示词"])
        self.assertEqual([o["name"] for o in outputs], ["结果"])

        analyzed = analyze_workflow(lite_api, object_info={})
        self.assertEqual(len(analyzed["ports"]), 1)
        self.assertEqual(len(analyzed["outputs"]), 1)

        # Legacy YoYoInput*/YoYoOutput markers remain recognized
        legacy_api = {
            "1": {"class_type": "YoYoInputText", "inputs": {"name": "旧提示词", "text": "dog"}},
            "2": {"class_type": "YoYoOutput", "inputs": {"name": "旧输出"}},
        }
        l_ports, l_outputs = parse_workflow_ports(legacy_api)
        self.assertEqual([p["name"] for p in l_ports], ["旧提示词"])
        self.assertEqual([o["name"] for o in l_outputs], ["旧输出"])

    def test_import_legacy_package_downgrades_config_and_preserves_prompt(self) -> None:
        manifest = {
            "format": "yoyo-canvas-project-package",
            "version": 1,
            "app": "yoyo-canvas",
            "project": {"name": "Legacy Project", "viewport": {"x": 0, "y": 0, "zoom": 1}},
            "nodes": [
                {
                    "id": "cfg-1",
                    "seq": 1,
                    "type": "config",
                    "title": "旧生成配置",
                    "x": 0,
                    "y": 0,
                    "width": 300,
                    "height": 200,
                    "content": "",
                    "prompt": "赛博朋克霓虹街道",
                    "status": "idle",
                },
                {
                    "id": "rev-1",
                    "seq": 2,
                    "type": "prompt-reverse",
                    "title": "旧逆推",
                    "x": 350,
                    "y": 0,
                    "width": 280,
                    "height": 180,
                    "content": "",
                    "prompt": "逆推结果",
                    "status": "idle",
                },
            ],
            "edges": [],
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        imp = asyncio.run(
            ACTIONS["importProjectPackage"]({"fileName": "legacy.yoyo-canvas.zip", "dataBase64": b64})
        )
        self.assertEqual(imp["nodeCount"], 2)
        graph = asyncio.run(ACTIONS["getProject"]({"id": imp["projectId"]}))
        by_title = {n["title"]: n for n in graph["nodes"]}
        self.assertEqual(by_title["旧生成配置"]["type"], "text")
        self.assertEqual(by_title["旧生成配置"]["content"], "赛博朋克霓虹街道")
        self.assertEqual(by_title["旧逆推"]["type"], "text")
        self.assertEqual(by_title["旧逆推"]["content"], "逆推结果")

    def test_video_relay_standalone_returns_workflow_guidance(self) -> None:
        proj = asyncio.run(ACTIONS["createProject"]({"name": "RelayTest"}))
        pid = proj["id"]
        asyncio.run(
            ACTIONS["saveGraph"](
                {
                    "projectId": pid,
                    "viewport": {"x": 0, "y": 0, "zoom": 1},
                    "nodes": [
                        {
                            "id": "relay-1",
                            "type": "video-relay",
                            "title": "视频接力",
                            "x": 0,
                            "y": 0,
                            "width": 280,
                            "height": 204,
                            "content": "",
                            "prompt": "",
                            "status": "idle",
                        }
                    ],
                    "edges": [],
                }
            )
        )
        res = asyncio.run(ACTIONS["runToolNode"]({"projectId": pid, "nodeId": "relay-1"}))
        self.assertEqual(res["status"], "failed")
        self.assertIn("ComfyUI 工作流", res["error"])


if __name__ == "__main__":
    unittest.main()
