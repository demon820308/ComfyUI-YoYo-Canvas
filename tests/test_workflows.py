"""P3 tests: ComfyUI marker nodes, workflow publish/port parsing, and input injection."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import nodes as yoyo_nodes
from yoyo.db import reset_db_cache
from yoyo.workflow_compiler import analyze_workflow, compile_ui_to_api, validate_compiled_prompt
from yoyo.workflows import (
    _extract_history_outputs,
    get_comfy_progress,
    get_workflow_by_id,
    import_workflow,
    list_workflows_summary,
    parse_workflow_ports,
    prepare_api_prompt,
    prepare_workflow_execution,
    publish_workflow,
    record_comfy_progress_event,
)


SAMPLE_API = {
    "1": {"class_type": "YoYoInputImage", "inputs": {"name": "参考图", "image": "a.png"}},
    "2": {"class_type": "YoYoInputText", "inputs": {"name": "提示词", "text": "hello"}},
    "3": {"class_type": "YoYoInputNumber", "inputs": {"name": "步数", "value": 20.0}},
    "4": {"class_type": "YoYoOutput", "inputs": {"name": "成图"}},
}


class TestWorkflowsP3(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._local_wf_tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("YOYO_CANVAS_LITE_DATA_DIR")
        self._old_local_env = os.environ.get("YOYO_LITE_LOCAL_WORKFLOWS_DIR")
        os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = self._tmp.name
        os.environ["YOYO_LITE_LOCAL_WORKFLOWS_DIR"] = self._local_wf_tmp.name
        reset_db_cache()

    def tearDown(self) -> None:
        reset_db_cache()
        if self._old_env is None:
            os.environ.pop("YOYO_CANVAS_LITE_DATA_DIR", None)
        else:
            os.environ["YOYO_CANVAS_LITE_DATA_DIR"] = self._old_env
        if self._old_local_env is None:
            os.environ.pop("YOYO_LITE_LOCAL_WORKFLOWS_DIR", None)
        else:
            os.environ["YOYO_LITE_LOCAL_WORKFLOWS_DIR"] = self._old_local_env
        self._tmp.cleanup()
        self._local_wf_tmp.cleanup()

    def test_port_parsing_and_duplicate_rejection(self) -> None:
        ports, outputs = parse_workflow_ports(SAMPLE_API)
        self.assertEqual([p["name"] for p in ports], ["参考图", "提示词", "步数"])
        self.assertEqual([p["kind"] for p in ports], ["image", "text", "number"])
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["name"], "成图")

        dup_api = {
            "1": {"class_type": "YoYoInputText", "inputs": {"name": "提示词", "text": "a"}},
            "2": {"class_type": "YoYoInputText", "inputs": {"name": "提示词", "text": "b"}},
        }
        with self.assertRaises(ValueError) as ctx:
            parse_workflow_ports(dup_api)
        self.assertIn("重复", str(ctx.exception))

        with self.assertRaises(ValueError):
            parse_workflow_ports({"1": {"class_type": "KSampler", "inputs": {}}})

    def test_publish_overwrite_and_summary(self) -> None:
        r1 = publish_workflow("图生图V1", {"nodes": []}, SAMPLE_API)
        r2 = publish_workflow("图生图V1", {"nodes": [1]}, SAMPLE_API)
        self.assertEqual(r1["id"], r2["id"])

        summary = list_workflows_summary()
        self.assertEqual(len(summary), 1)
        self.assertNotIn("ui", summary[0])
        self.assertNotIn("api", summary[0])

        full = get_workflow_by_id(r1["id"])
        self.assertIsNotNone(full)
        assert full is not None
        self.assertEqual(full["ui"], {"nodes": [1]})

    def test_prepare_api_prompt_injection_and_missing_port(self) -> None:
        wf = get_workflow_by_id(publish_workflow("InjectTest", {}, SAMPLE_API)["id"])
        assert wf is not None

        # Missing image binding -> human-readable error
        with self.assertRaises(ValueError) as ctx:
            prepare_api_prompt(wf, "node-wf-1", {}, {"提示词": "cat", "步数": 15}, {})
        self.assertIn("参考图", str(ctx.exception))

        # Valid bindings + values
        img_file = Path(self._tmp.name) / "src.png"
        Image.new("RGB", (64, 64), color=(10, 20, 30)).save(img_file)
        injected = prepare_api_prompt(
            wf,
            "node-wf-1",
            {"参考图": "up-img"},
            {"提示词": "一只橘猫", "步数": 25},
            {"up-img": {"id": "up-img", "filePath": str(img_file)}},
        )
        self.assertTrue(injected["1"]["inputs"]["image"].startswith("yoyo_canvas_lite/"))
        self.assertEqual(injected["2"]["inputs"]["text"], "一只橘猫")
        self.assertEqual(injected["3"]["inputs"]["value"], 25.0)

    def test_marker_nodes_execution(self) -> None:
        self.assertEqual(yoyo_nodes.YoYoLiteInputText().run("p", "abc"), ("abc",))
        self.assertEqual(yoyo_nodes.YoYoLiteInputNumber().run("n", 3.6), (3.6, 4))
        self.assertEqual(yoyo_nodes.YoYoLiteInputMedia().run("m", "/tmp/a.mp4"), ("/tmp/a.mp4",))

        out_node = yoyo_nodes.YoYoLiteOutput()
        fake_batch = np.zeros((1, 16, 16, 3), dtype=np.float32)
        res = out_node.emit("成图", images=fake_batch, text="done")
        items = res["ui"]["yoyo"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["kind"], "image")
        self.assertTrue(Path(items[0]["path"]).is_file())
        self.assertEqual(items[1], {"name": "成图", "kind": "text", "text": "done"})
        Path(items[0]["path"]).unlink(missing_ok=True)

    def test_ui_compile_subgraph_setget_and_ports(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 1,
                    "type": "LoadImage",
                    "title": "主图",
                    "mode": 0,
                    "inputs": [{"name": "image", "type": "COMBO", "link": None, "widget": {"name": "image"}}],
                    "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [1]}],
                    "widgets_values": ["preset.png", "image"],
                },
                {
                    "id": 2,
                    "type": "SetNode",
                    "mode": 0,
                    "inputs": [{"name": "IMAGE", "type": "IMAGE", "link": 1}],
                    "outputs": [],
                    "widgets_values": ["main_img"],
                },
                {
                    "id": 3,
                    "type": "GetNode",
                    "mode": 0,
                    "inputs": [],
                    "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [2]}],
                    "widgets_values": ["main_img"],
                },
                {
                    "id": 4,
                    "type": "PrimitiveStringMultiline",
                    "title": "正向提示词",
                    "mode": 0,
                    "inputs": [{"name": "value", "type": "STRING", "link": None, "widget": {"name": "value"}}],
                    "outputs": [{"name": "STRING", "type": "STRING", "links": [3]}],
                    "widgets_values": ["默认描述"],
                },
                {
                    "id": 10,
                    "type": "sg-uuid-1",
                    "mode": 0,
                    "inputs": [
                        {"name": "img", "type": "IMAGE", "link": 2},
                        {"name": "prompt", "type": "STRING", "link": 3, "widget": {"name": "prompt"}},
                    ],
                    "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [4]}],
                    "widgets_values": [""],
                },
                {
                    "id": 20,
                    "type": "SaveImage",
                    "mode": 0,
                    "inputs": [
                        {"name": "images", "type": "IMAGE", "link": 4},
                        {"name": "filename_prefix", "type": "STRING", "link": None, "widget": {"name": "filename_prefix"}},
                    ],
                    "outputs": [],
                    "widgets_values": ["ComfyUI"],
                },
                {
                    "id": 30,
                    "type": "PreviewAny",
                    "mode": 0,
                    "inputs": [{"name": "source", "type": "*", "link": 3}],
                    "outputs": [],
                    "widgets_values": [],
                },
            ],
            "links": [
                [1, 1, 0, 2, 0, "IMAGE"],
                [2, 3, 0, 10, 0, "IMAGE"],
                [3, 4, 0, 10, 1, "STRING"],
                [4, 10, 0, 20, 0, "IMAGE"],
            ],
            "definitions": {
                "subgraphs": [
                    {
                        "id": "sg-uuid-1",
                        "name": "Sub",
                        "inputs": [{"name": "img", "type": "IMAGE"}, {"name": "prompt", "type": "STRING"}],
                        "outputs": [{"name": "IMAGE", "type": "IMAGE"}],
                        "nodes": [
                            {
                                "id": 101,
                                "type": "TextEncodeQwenImage21",
                                "mode": 0,
                                "inputs": [
                                    {"name": "images.image_1", "type": "IMAGE", "link": 100},
                                    {"name": "prompt", "type": "STRING", "link": 101, "widget": {"name": "prompt"}},
                                ],
                                "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [102]}],
                                "widgets_values": [""],
                            }
                        ],
                        "links": [
                            {"id": 100, "origin_id": -10, "origin_slot": 0, "target_id": 101, "target_slot": 0, "type": "IMAGE"},
                            {"id": 101, "origin_id": -10, "origin_slot": 1, "target_id": 101, "target_slot": 1, "type": "STRING"},
                            {"id": 102, "origin_id": 101, "origin_slot": 0, "target_id": -20, "target_slot": 0, "type": "IMAGE"},
                        ],
                    }
                ]
            },
        }
        api, warnings = compile_ui_to_api(ui_wf, object_info={})
        self.assertEqual(warnings, [])
        self.assertIn("10:101", api)
        self.assertEqual(api["10:101"]["inputs"]["images.image_1"], ["1", 0])
        self.assertEqual(api["10:101"]["inputs"]["prompt"], ["4", 0])
        self.assertEqual(api["20"]["inputs"]["images"], ["10:101", 0])

        # Write to local workflows dir and verify discovery + execution prep
        wf_path = Path(self._local_wf_tmp.name) / "sub_test.json"
        import json as _json
        wf_path.write_text(_json.dumps(ui_wf), encoding="utf-8")

        summaries = list_workflows_summary()
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["id"], "local:sub_test.json")
        # SaveImage defaultEnabled=True, PreviewAny defaultEnabled=False
        outs = {o["nodeId"]: o for o in summaries[0]["outputs"]}
        self.assertTrue(outs["20"]["defaultEnabled"])
        self.assertFalse(outs["30"]["defaultEnabled"])

        wf = get_workflow_by_id("local:sub_test.json")
        assert wf is not None
        img_file = Path(self._tmp.name) / "ref.png"
        Image.new("RGB", (32, 32), color=(1, 2, 3)).save(img_file)
        port_img = next(p for p in wf["ports"] if p["kind"] == "image")
        port_txt = next(p for p in wf["ports"] if p["kind"] == "text")
        api_out, eff_prompt = prepare_workflow_execution(
            wf,
            "canvas-wf-1",
            {port_img["key"]: "up-img", port_txt["key"]: "up-txt"},
            {},
            {
                "up-img": {"id": "up-img", "title": "角色图", "filePath": str(img_file)},
                "up-txt": {"id": "up-txt", "title": "描述", "prompt": "参考 @[node:up-img] 画一只猫", "content": ""},
            },
        )
        self.assertTrue(api_out["1"]["inputs"]["image"].startswith("yoyo_canvas_lite/"))
        self.assertEqual(api_out["4"]["inputs"]["value"], "参考 @角色图 画一只猫")
        self.assertEqual(eff_prompt, "参考 @角色图 画一只猫")

        # Also verify import_workflow
        imp = import_workflow("外部导入", ui_wf)
        self.assertEqual(imp["source"], "saved")
        self.assertIsNotNone(get_workflow_by_id(imp["id"]))

    def test_extract_history_outputs_for_mixed_nodes(self) -> None:
        out_dir = Path(self._tmp.name) / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        img_p = out_dir / "a.png"
        vid_p = out_dir / "b.mp4"
        aud_p = out_dir / "c.mp3"
        img_p.write_bytes(b"png")
        vid_p.write_bytes(b"mp4")
        aud_p.write_bytes(b"mp3")

        from unittest.mock import patch
        with patch("yoyo.workflows._get_comfy_dir", return_value=out_dir):
            items = _extract_history_outputs(
                {
                    "10": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]},
                    "11": {"images": [{"filename": "b.mp4", "subfolder": "", "type": "output"}], "animated": [True]},
                    "12": {"audio": [{"filename": "c.mp3", "subfolder": "", "type": "output"}]},
                    "13": {"text": ["hello world"]},
                },
                {
                    "10": {"name": "成图"},
                    "11": {"name": "视频"},
                    "12": {"name": "音频"},
                    "13": {"name": "文本"},
                },
                {"10", "11", "12"},
            )
        self.assertEqual([i["kind"] for i in items], ["image", "video", "audio"])
        self.assertEqual(items[1]["path"], str(vid_p.resolve()))

    def test_ref_image_vs_first_last_resolution_duration_and_progress(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 1,
                    "type": "LoadImage",
                    "title": "首帧输入",
                    "mode": 0,
                    "inputs": [{"name": "image", "type": "COMBO", "link": None, "widget": {"name": "image"}}],
                    "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [1]}],
                    "widgets_values": ["a.png", "image"],
                },
                {
                    "id": 2,
                    "type": "ResolutionSelector",
                    "mode": 0,
                    "inputs": [
                        {"name": "aspect_ratio", "type": "COMBO", "link": None, "widget": {"name": "aspect_ratio"}},
                        {"name": "megapixels", "type": "FLOAT", "link": None, "widget": {"name": "megapixels"}},
                        {"name": "multiple", "type": "INT", "link": None, "widget": {"name": "multiple"}},
                    ],
                    "outputs": [{"name": "width", "type": "INT", "links": [2]}, {"name": "height", "type": "INT", "links": [3]}],
                    "widgets_values": ["16:9 (Widescreen)", 0.6, 32],
                },
                {
                    "id": 3,
                    "type": "PrimitiveFloat",
                    "mode": 0,
                    "inputs": [{"name": "value", "type": "FLOAT", "link": None, "widget": {"name": "value"}}],
                    "outputs": [{"name": "FLOAT", "type": "FLOAT", "links": [4]}],
                    "widgets_values": [5],
                },
                {
                    "id": 4,
                    "type": "ComfyMathExpression",
                    "mode": 0,
                    "inputs": [
                        {"name": "values.a", "type": "FLOAT", "link": 4},
                        {"name": "expression", "type": "STRING", "link": None, "widget": {"name": "expression"}},
                    ],
                    "outputs": [{"name": "INT", "type": "INT", "links": [5]}],
                    "widgets_values": ["round(a * 24)"],
                },
                {
                    "id": 5,
                    "type": "MiniMaxH3ReferenceToVideo",
                    "mode": 0,
                    "inputs": [
                        {"name": "ref_images.ref_image_0", "type": "IMAGE", "link": 1},
                        {"name": "width", "type": "INT", "link": 2, "widget": {"name": "width"}},
                        {"name": "height", "type": "INT", "link": 3, "widget": {"name": "height"}},
                        {"name": "length", "type": "INT", "link": 5, "widget": {"name": "length"}},
                    ],
                    "outputs": [],
                    "widgets_values": ["", 1344, 768, 124, "match"],
                },
            ],
            "links": [
                [1, 1, 0, 5, 0, "IMAGE"],
                [2, 2, 0, 5, 1, "INT"],
                [3, 2, 1, 5, 2, "INT"],
                [4, 3, 0, 4, 0, "FLOAT"],
                [5, 4, 0, 5, 3, "INT"],
            ],
        }
        analyzed = analyze_workflow(ui_wf, object_info={})
        names = {p["role"]: p["name"] for p in analyzed["ports"]}
        self.assertEqual(names["reference_image"], "参考图 1")
        self.assertEqual(names["aspect_ratio"], "宽高比")
        self.assertEqual(names["megapixels"], "分辨率 (MP)")
        self.assertEqual(names["duration"], "时长（秒）")

        record_comfy_progress_event("execution_start", {"prompt_id": "p-1"})
        record_comfy_progress_event("progress", {"prompt_id": "p-1", "value": 5, "max": 20})
        prog = get_comfy_progress("p-1")
        self.assertIsNotNone(prog)
        assert prog is not None
        self.assertEqual(prog["percent"], 25)

        record_comfy_progress_event(
            "progress_state",
            {
                "prompt_id": "p-2",
                "nodes": {
                    "3": {"state": "finished", "value": 1, "max": 1, "display_node_id": "3"},
                    "8": {"state": "running", "value": 6, "max": 12, "display_node_id": "8"},
                },
            },
        )
        prog2 = get_comfy_progress("p-2")
        self.assertIsNotNone(prog2)
        assert prog2 is not None
        self.assertEqual(prog2["percent"], 50)
        self.assertEqual(prog2["node"], "8")

    def test_subgraph_slot_override_and_layout_studio_json_path(self) -> None:
        sg_id = "sg-1234"
        ui_wf = {
            "nodes": [
                {
                    "id": 91,
                    "type": "IdeogramLayoutStudio",
                    "mode": 0,
                    "inputs": [
                        {"name": "width", "type": "INT", "link": None, "widget": {"name": "width"}},
                        {"name": "height", "type": "INT", "link": None, "widget": {"name": "height"}},
                        {"name": "state_json", "type": "STRING", "link": None, "widget": {"name": "state_json"}},
                    ],
                    "outputs": [{"name": "ming_caption", "type": "STRING", "links": [1]}],
                    "widgets_values": [
                        896,
                        1152,
                        json.dumps(
                            {
                                "high_level_description": "old desc",
                                "boxes": [{"id": "01", "x": 10}],
                            },
                            ensure_ascii=False,
                        ),
                    ],
                },
                {
                    "id": 80,
                    "type": sg_id,
                    "mode": 0,
                    "inputs": [
                        {"name": "prompt", "type": "STRING", "link": 1},
                        {"name": "steps", "type": "INT", "link": None, "widget": {"name": "steps"}},
                    ],
                    "outputs": [],
                    "widgets_values": [12],
                },
            ],
            "links": [[1, 91, 0, 80, 0, "STRING"]],
            "definitions": {
                "subgraphs": [
                    {
                        "id": sg_id,
                        "inputs": [
                            {"name": "prompt", "type": "STRING"},
                            {"name": "steps", "type": "INT"},
                        ],
                        "outputs": [],
                        "nodes": [
                            {
                                "id": 21,
                                "type": "BasicScheduler",
                                "mode": 0,
                                "inputs": [
                                    {"name": "scheduler", "type": "COMBO", "link": None, "widget": {"name": "scheduler"}},
                                    {"name": "steps", "type": "INT", "link": 2, "widget": {"name": "steps"}},
                                    {"name": "denoise", "type": "FLOAT", "link": None, "widget": {"name": "denoise"}},
                                ],
                                "outputs": [],
                                "widgets_values": ["simple", 20, 1.0],
                            }
                        ],
                        "links": [[2, -10, 1, 21, 1, "INT"]],
                    }
                ]
            },
        }
        analyzed = analyze_workflow(ui_wf, object_info={})
        sched_inputs = analyzed["api"]["80:21"]["inputs"]
        self.assertEqual(sched_inputs["scheduler"], "simple")
        self.assertEqual(sched_inputs["steps"], 12)
        self.assertEqual(sched_inputs["denoise"], 1.0)

        studio_ports = [p for p in analyzed["ports"] if p.get("nodeId") == "91" and p.get("kind") == "text"]
        self.assertEqual(len(studio_ports), 1)
        sport = studio_ports[0]
        self.assertEqual(sport["defaultValue"], "old desc")
        self.assertEqual(sport["targets"][0]["jsonPath"], "high_level_description")
        self.assertTrue(any("交互式布局工作台" in w for w in analyzed["warnings"]))

        wf_record = {
            "id": "wf-studio",
            "name": "studio",
            "api": analyzed["api"],
            "ports": analyzed["ports"],
            "outputs": analyzed["outputs"],
        }
        prepared, effective_prompt = prepare_workflow_execution(
            wf_record,
            canvas_node_id="cn-1",
            bindings={},
            values={sport["key"]: "new desc"},
            upstream_by_id={},
        )
        self.assertEqual(effective_prompt, "new desc")
        injected_state = json.loads(prepared["91"]["inputs"]["state_json"])
        self.assertEqual(injected_state["high_level_description"], "new desc")
        self.assertEqual(injected_state["boxes"], [{"id": "01", "x": 10}])

    def test_none_widget_and_combo_index_filled_from_object_info(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 42,
                    "type": "BlockSparseAttention",
                    "mode": 0,
                    "inputs": [
                        {"name": "start_percent", "type": "FLOAT", "link": None, "widget": {"name": "start_percent"}},
                        {"name": "sink_conditioning", "type": "COMBO", "link": None, "widget": {"name": "sink_conditioning"}},
                    ],
                    "outputs": [],
                    "widgets_values": [None, 0],
                }
            ],
            "links": [],
        }
        obj_info = {
            "BlockSparseAttention": {
                "input": {
                    "required": {
                        "start_percent": ["FLOAT", {"default": 0.2}],
                        "sink_conditioning": ["COMBO", {"options": ["exact_kv", "exact_kv_and_rows", "off"], "default": "exact_kv_and_rows"}],
                    }
                }
            }
        }
        res = analyze_workflow(ui_wf, object_info=obj_info)
        inp = res["api"]["42"]["inputs"]
        self.assertEqual(inp["start_percent"], 0.2)
        self.assertEqual(inp["sink_conditioning"], "exact_kv_and_rows")

    def test_float_drift_cleaning_and_numeric_constraints(self) -> None:
        api_wf = {
            "1": {
                "class_type": "PrimitiveFloat",
                "_meta": {"title": "视频时长"},
                "inputs": {"value": 5.9999999999999964},
            },
            "2": {
                "class_type": "KSampler",
                "inputs": {"denoise": 0.30000000000000004, "steps": 4, "duration": ["1", 0]},
            },
            "3": {"class_type": "SaveVideo", "inputs": {"video": ["2", 0]}},
        }
        obj_info = {
            "PrimitiveFloat": {
                "input": {
                    "required": {
                        "value": ["FLOAT", {"default": 5.0, "min": 1.0, "max": 30.0, "step": 0.5}],
                    }
                }
            },
            "KSampler": {
                "input": {
                    "required": {
                        "denoise": ["FLOAT", {"default": 1.0, "min": 0.0, "max": 1.0, "step": 0.05}],
                        "steps": ["INT", {"default": 20, "min": 1, "max": 100, "step": 1}],
                    }
                }
            },
        }
        res = analyze_workflow(api_wf, object_info=obj_info)
        by_role = {p["role"]: p for p in res["ports"]}
        self.assertEqual(by_role["duration"]["defaultValue"], 6)
        self.assertEqual(by_role["duration"]["step"], 0.5)
        self.assertEqual(by_role["duration"]["min"], 1)
        self.assertEqual(by_role["duration"]["max"], 30)
        self.assertEqual(by_role["denoise"]["defaultValue"], 0.3)
        self.assertEqual(by_role["denoise"]["step"], 0.05)

    def test_list_widget_values_wrapped_for_comfy_v3_array(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 88,
                    "type": "BranchNode",
                    "mode": 0,
                    "inputs": [
                        {"name": "branch", "type": "STRING", "widget": {"name": "branch"}, "link": None},
                    ],
                    "outputs": [{"name": "output", "type": "STRING", "links": []}],
                    "widgets_values": ["IMAGINE", ["REFINE", "EXPAND", "IMAGINE"]],
                    "widgets_values_named": {
                        "branch": "IMAGINE",
                        "branch_names": ["REFINE", "EXPAND", "IMAGINE"],
                    },
                }
            ],
            "links": [],
        }
        res = analyze_workflow(ui_wf, object_info={})
        inp = res["api"]["88"]["inputs"]
        self.assertEqual(inp["branch"], "IMAGINE")
        self.assertEqual(inp["branch_names"], {"__value__": ["REFINE", "EXPAND", "IMAGINE"]})

    def test_named_seed_control_and_whitelist_filtering(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 1,
                    "type": "KSampler",
                    "mode": 0,
                    "inputs": [],
                    "outputs": [],
                    "widgets_values": [123, "randomize", 20, 7.0, "euler", "simple", 1.0],
                    "widgets_values_named": {
                        "seed": 123,
                        "control_after_generate": "randomize",
                        "steps": 20,
                        "cfg": 7.0,
                        "sampler_name": "euler",
                        "scheduler": "simple",
                        "denoise": 1.0,
                        "extra_ui_only": "ignore_me",
                    },
                },
                {
                    "id": 2,
                    "type": "GoohaiUniversalSlider",
                    "mode": 0,
                    "inputs": [],
                    "outputs": [],
                    "widgets_values": [4, "int"],
                    "widgets_values_named": {
                        "value": 4,
                        "output_type": "int",
                        "Update inputs": None,
                    },
                },
                {
                    "id": 3,
                    "type": "MiniMaxH3AudioConditioningT8",
                    "mode": 0,
                    "inputs": [],
                    "outputs": [],
                    "widgets_values": ["auto — 自动判断"],
                },
            ],
            "links": [],
        }
        obj_info = {
            "KSampler": {
                "input": {
                    "required": {
                        "seed": ["INT", {"default": 0, "control_after_generate": True}],
                        "steps": ["INT", {"default": 20}],
                        "cfg": ["FLOAT", {"default": 7.0}],
                        "sampler_name": [["euler"], {}],
                        "scheduler": [["simple"], {}],
                        "denoise": ["FLOAT", {"default": 1.0}],
                    }
                }
            },
            "GoohaiUniversalSlider": {
                "input": {
                    "required": {"value": ["FLOAT", {"default": 1.0}]},
                    "hidden": {"output_type": "STRING", "unique_id": "UNIQUE_ID"},
                }
            },
            "MiniMaxH3AudioConditioningT8": {
                "input": {
                    "required": {
                        "mode": ["COMBO", {"options": ["auto", "manual"], "default": "auto"}]
                    }
                }
            },
        }
        api, _ = compile_ui_to_api(ui_wf, object_info=obj_info)
        self.assertTrue(api["1"]["inputs"].get("__yoyo_randomize_seed"))
        self.assertNotIn("control_after_generate", api["1"]["inputs"])
        self.assertNotIn("extra_ui_only", api["1"]["inputs"])
        self.assertEqual(api["2"]["inputs"]["output_type"], "int")
        self.assertNotIn("Update inputs", api["2"]["inputs"])
        self.assertEqual(api["3"]["inputs"]["mode"], "auto")

    def test_set_node_direct_link_and_subgraph_lexical_scoping(self) -> None:
        sg_id = "sub-1"
        ui_wf = {
            "nodes": [
                {"id": 1, "type": "PrimitiveString", "mode": 0, "inputs": [], "outputs": [{"name": "STRING", "type": "STRING", "links": [1]}], "widgets_values": ["root_val"]},
                {"id": 2, "type": "SetNode", "mode": 0, "inputs": [{"name": "STRING", "type": "STRING", "link": 1}], "outputs": [{"name": "STRING", "type": "STRING", "links": [2]}], "widgets_values": ["x"]},
                {"id": 3, "type": "SaveText", "mode": 0, "inputs": [{"name": "text", "type": "STRING", "link": 2}], "outputs": []},
                {"id": 4, "type": sg_id, "mode": 0, "inputs": [], "outputs": [{"name": "out", "type": "STRING", "links": [3]}], "widgets_values": []},
                {"id": 5, "type": "SaveText", "mode": 0, "inputs": [{"name": "text", "type": "STRING", "link": 3}], "outputs": []},
            ],
            "links": [
                [1, 1, 0, 2, 0, "STRING"],
                [2, 2, 0, 3, 0, "STRING"],
                [3, 4, 0, 5, 0, "STRING"],
            ],
            "definitions": {
                "subgraphs": [
                    {
                        "id": sg_id,
                        "inputs": [],
                        "outputs": [{"name": "out", "type": "STRING"}],
                        "nodes": [
                            {"id": 10, "type": "PrimitiveString", "mode": 0, "inputs": [], "outputs": [{"name": "STRING", "type": "STRING", "links": [10]}], "widgets_values": ["inner_val"]},
                            {"id": 11, "type": "SetNode", "mode": 0, "inputs": [{"name": "STRING", "type": "STRING", "link": 10}], "outputs": [], "widgets_values": ["x"]},
                            {"id": 12, "type": "GetNode", "mode": 0, "inputs": [], "outputs": [{"name": "STRING", "type": "STRING", "links": [11]}], "widgets_values": ["x"]},
                        ],
                        "links": [
                            [10, 10, 0, 11, 0, "STRING"],
                            [11, 12, 0, -20, 0, "STRING"],
                        ],
                    }
                ]
            },
        }
        api, _ = compile_ui_to_api(ui_wf, object_info={})
        self.assertEqual(api["3"]["inputs"]["text"], ["1", 0])
        self.assertEqual(api["5"]["inputs"]["text"], ["4:10", 0])

    def test_imagecompare_synthesis_and_curve_wrapping(self) -> None:
        ui_wf = {
            "nodes": [
                {"id": 1, "type": "ImageCompare", "mode": 0, "inputs": [], "outputs": [], "widgets_values": []},
                {"id": 2, "type": "CurveNode", "mode": 0, "inputs": [], "outputs": [], "widgets_values": [[[0, 0], [1, 1]]]},
            ],
            "links": [],
        }
        obj_info = {
            "ImageCompare": {"input": {"required": {"images": ["IMAGECOMPARE", {}]}}, "output_node": True},
            "CurveNode": {"input": {"required": {"curve": ["CURVE", {}]}}},
        }
        api, _ = compile_ui_to_api(ui_wf, object_info=obj_info)
        self.assertEqual(api["1"]["inputs"]["images"], {"__value__": ["", ""]})
        self.assertEqual(api["2"]["inputs"]["curve"], {"__type__": "CURVE", "__value__": [[0, 0], [1, 1]]})

    def test_dynamic_combo_and_dynamic_group_extraction(self) -> None:
        ui_wf = {
            "nodes": [
                {
                    "id": 1,
                    "type": "DynSampler",
                    "mode": 0,
                    "inputs": [{"name": "mode", "type": "COMFY_DYNAMICCOMBO_V3", "widget": {"name": "mode"}, "link": None}],
                    "outputs": [],
                    "widgets_values": ["target", 1024, 512],
                },
                {
                    "id": 2,
                    "type": "DynLoras",
                    "mode": 0,
                    "inputs": [],
                    "outputs": [],
                    "widgets_values": [1, "a.safetensors", 0.8],
                },
            ],
            "links": [],
        }
        obj_info = {
            "DynSampler": {
                "input": {
                    "required": {
                        "mode": [
                            "COMFY_DYNAMICCOMBO_V3",
                            {
                                "options": [
                                    {"key": "scale", "inputs": {"required": {"factor": ["FLOAT", {"default": 1.0}]}}},
                                    {"key": "target", "inputs": {"required": {"width": ["INT", {"default": 512}], "height": ["INT", {"default": 512}]}}},
                                ]
                            },
                        ]
                    }
                }
            },
            "DynLoras": {
                "input": {
                    "optional": {
                        "loras": [
                            "COMFY_DYNAMICGROUP_V3",
                            {
                                "template": {
                                    "required": {
                                        "lora_name": [["a.safetensors", "b.safetensors"], {}],
                                        "strength": ["FLOAT", {"default": 1.0}],
                                    }
                                }
                            },
                        ]
                    }
                }
            },
        }
        api, _ = compile_ui_to_api(ui_wf, object_info=obj_info)
        self.assertEqual(api["1"]["inputs"], {"mode": "target", "mode.width": 1024, "mode.height": 512})
        self.assertEqual(api["2"]["inputs"], {"loras.0.lora_name": "a.safetensors", "loras.0.strength": 0.8})

    def test_bypass_type_safety_and_bypassed_subgraph_node(self) -> None:
        sg_id = "sub-bypass"
        ui_wf = {
            "nodes": [
                {"id": 1, "type": "LoadImage", "mode": 0, "inputs": [], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [1]}, {"name": "MASK", "type": "MASK", "links": [2]}], "widgets_values": ["a.png"]},
                # Bypassed multi-type node: slot 0 is MODEL, slot 1 is IMAGE
                {"id": 2, "type": "DualPass", "mode": 4, "inputs": [{"name": "model", "type": "MODEL", "link": None}, {"name": "image", "type": "IMAGE", "link": 1}], "outputs": [{"name": "MODEL", "type": "MODEL", "links": [3]}, {"name": "IMAGE", "type": "IMAGE", "links": [4]}]},
                {"id": 3, "type": "SaveImage", "mode": 0, "inputs": [{"name": "images", "type": "IMAGE", "link": 4}], "outputs": []},
                {"id": 4, "type": "KSampler", "mode": 0, "inputs": [{"name": "model", "type": "MODEL", "link": 3}], "outputs": []},
                # Bypassed SubgraphNode passing IMAGE through
                {"id": 5, "type": sg_id, "mode": 4, "inputs": [{"name": "img", "type": "IMAGE", "link": 1}], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [5]}], "widgets_values": []},
                {"id": 6, "type": "SaveImage", "mode": 0, "inputs": [{"name": "images", "type": "IMAGE", "link": 5}], "outputs": []},
            ],
            "links": [
                [1, 1, 0, 2, 1, "IMAGE"],
                [3, 2, 0, 4, 0, "MODEL"],
                [4, 2, 1, 3, 0, "IMAGE"],
                [5, 5, 0, 6, 0, "IMAGE"],
            ],
            "definitions": {"subgraphs": [{"id": sg_id, "inputs": [], "outputs": [], "nodes": [], "links": []}]},
        }
        api, _ = compile_ui_to_api(ui_wf, object_info={})
        self.assertEqual(api["3"]["inputs"]["images"], ["1", 0])
        self.assertNotIn("model", api["4"]["inputs"])  # IMAGE cannot bypass into MODEL
        self.assertEqual(api["6"]["inputs"]["images"], ["1", 0])

    def test_validate_compiled_prompt_and_int_combo_override(self) -> None:
        obj_info = {
            "KSampler": {
                "input": {
                    "required": {
                        "model": ["MODEL", {}],
                        "steps": ["INT", {"default": 20}],
                    }
                },
                "output": ["LATENT"],
            },
            "SaveImage": {
                "input": {"required": {"images": ["IMAGE", {}]}},
                "output": [],
                "output_node": True,
            },
        }
        bad_api = {
            "1": {"class_type": "KSampler", "inputs": {"steps": 20}},
            "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
        }
        errs = validate_compiled_prompt(bad_api, object_info=obj_info)
        kinds = {e["kind"] for e in errs}
        self.assertIn("missing_required_input", kinds)
        self.assertIn("type_mismatch", kinds)

        wf_doc = {
            "id": "wf-int-combo",
            "api": {"10": {"class_type": "ResolutionPick", "inputs": {"width": 720}}},
            "ports": [
                {
                    "key": "10.width",
                    "name": "width",
                    "kind": "select",
                    "options": [720, 1080],
                    "targets": [{"nodeId": "10", "input": "width"}],
                }
            ],
            "outputs": [],
        }
        prepared, _ = prepare_workflow_execution(wf_doc, "canvas-1", {}, {"width": 1080}, {})
        self.assertEqual(prepared["10"]["inputs"]["width"], 1080)
        self.assertIsInstance(prepared["10"]["inputs"]["width"], int)

    def test_solid_mask_width_height_not_exposed_as_resolution(self) -> None:
        api_wf = {
            "20": {
                "class_type": "ResolutionSelector",
                "inputs": {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 0.44, "multiple": 32},
            },
            "251": {
                "class_type": "SolidMask",
                "inputs": {"value": 0, "width": 32, "height": 32},
            },
            "252": {
                "class_type": "SetLatentNoiseMask",
                "inputs": {"mask": ["251", 0]},
            },
            "15": {"class_type": "SaveVideo", "inputs": {"video": ["252", 0]}},
        }
        res = analyze_workflow(api_wf, object_info={})
        roles = [p["role"] for p in res["ports"]]
        self.assertIn("aspect_ratio", roles)
        self.assertIn("megapixels", roles)
        self.assertNotIn("width", roles)
        self.assertNotIn("height", roles)

    def test_content_hash_input_media_reuses_path_for_comfy_cache(self) -> None:
        wf_doc = {
            "id": "wf-cache",
            "api": {
                "1": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
                "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
            },
            "ports": [
                {
                    "key": "1.image",
                    "name": "image",
                    "kind": "image",
                    "targets": [{"nodeId": "1", "input": "image"}],
                }
            ],
            "outputs": [{"nodeId": "2", "name": "out", "defaultEnabled": True}],
        }
        img_file = Path(self._tmp.name) / "same.png"
        Image.new("RGB", (16, 16), color=(10, 20, 30)).save(img_file)
        up = {"up-1": {"id": "up-1", "title": "图", "filePath": str(img_file)}}
        api1, _ = prepare_workflow_execution(wf_doc, "c1", {"1.image": "up-1"}, {}, up)
        api2, _ = prepare_workflow_execution(wf_doc, "c1", {"1.image": "up-1"}, {}, up)
        self.assertEqual(api1["1"]["inputs"]["image"], api2["1"]["inputs"]["image"])
        self.assertTrue(api1["1"]["inputs"]["image"].startswith("yoyo_canvas_lite/media_"))

        # Mutating file content produces a new hashed path so ComfyUI invalidates cache
        Image.new("RGB", (16, 16), color=(99, 88, 77)).save(img_file)
        api3, _ = prepare_workflow_execution(wf_doc, "c1", {"1.image": "up-1"}, {}, up)
        self.assertNotEqual(api1["1"]["inputs"]["image"], api3["1"]["inputs"]["image"])

    def test_prune_disabled_outputs_keeps_referenced_and_enabled(self) -> None:
        wf_doc = {
            "id": "wf-prune",
            "api": {
                "1": {"class_type": "KSampler", "inputs": {}},
                "10": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
                "11": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["1", 0]}},
                "12": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}},
                "13": {"class_type": "SaveImage", "inputs": {"images": ["12", 0]}},
            },
            "ports": [],
            "outputs": [
                {"nodeId": "10", "name": "enabled", "defaultEnabled": True},
                {"nodeId": "11", "name": "disabled_leaf", "defaultEnabled": False},
                {"nodeId": "12", "name": "disabled_but_referenced", "defaultEnabled": False},
                {"nodeId": "13", "name": "enabled_consumer", "defaultEnabled": True},
            ],
        }
        prepared, _ = prepare_workflow_execution(
            wf_doc, "c1", {}, {}, {}, enabled_output_ids={"10", "13"}
        )
        self.assertIn("10", prepared)
        self.assertNotIn("11", prepared)
        # 12 is referenced by enabled node 13 so it must stay
        self.assertIn("12", prepared)
        self.assertIn("13", prepared)

    def test_unbypass_propagates_to_downstream_bypassed_chain(self) -> None:
        ui_wf = {
            "nodes": [
                {"id": 1, "type": "LoadImage", "mode": 4, "inputs": [], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [10]}], "widgets_values": ["a.png", "image"]},
                {"id": 2, "type": "ImageScale", "mode": 4, "inputs": [{"name": "image", "type": "IMAGE", "link": 10}], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [11]}], "widgets_values": ["area", 512, 512, "disabled"]},
                {"id": 3, "type": "SaveImage", "mode": 0, "inputs": [{"name": "images", "type": "IMAGE", "link": 11}], "outputs": [], "widgets_values": ["out"]},
            ],
            "links": [
                [10, 1, 0, 2, 0, "IMAGE"],
                [11, 2, 0, 3, 0, "IMAGE"],
            ],
        }
        api_graph, _ = compile_ui_to_api(ui_wf, object_info={}, unbypass_ids={"1"})
        self.assertIn("1", api_graph)
        self.assertIn("2", api_graph)
        self.assertEqual(api_graph["3"]["inputs"]["images"], ["2", 0])

    def test_dangling_bypassed_loader_is_hidden_while_connected_is_exposed(self) -> None:
        ui_wf = {
            "nodes": [
                {"id": 1, "type": "LoadImage", "mode": 0, "inputs": [], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [10]}], "widgets_values": ["a.png", "image"]},
                {"id": 2, "type": "LoadImage", "mode": 4, "inputs": [], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [11]}], "widgets_values": ["b.png", "image"]},
                {"id": 3, "type": "LoadImage", "mode": 4, "inputs": [], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [12]}], "widgets_values": ["dead.png", "image"]},
                {"id": 4, "type": "ImageScale", "mode": 4, "inputs": [{"name": "image", "type": "IMAGE", "link": 12}], "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": []}], "widgets_values": ["area", 512, 512, "disabled"]},
                {"id": 5, "type": "SaveImage", "mode": 0, "inputs": [{"name": "images", "type": "IMAGE", "link": 10}, {"name": "extra", "type": "IMAGE", "link": 11}], "outputs": [], "widgets_values": ["out"]},
            ],
            "links": [
                [10, 1, 0, 5, 0, "IMAGE"],
                [11, 2, 0, 5, 1, "IMAGE"],
                [12, 3, 0, 4, 0, "IMAGE"],
            ],
        }
        res = analyze_workflow(ui_wf, object_info={})
        img_node_ids = [p["nodeId"] for p in res["ports"] if p["kind"] == "image"]
        self.assertIn("1", img_node_ids)
        self.assertIn("2", img_node_ids)
        self.assertNotIn("3", img_node_ids)

    def test_stop_comfy_prompt_interrupts_in_process_and_cancels_poll(self) -> None:
        import asyncio
        import types
        from unittest.mock import patch
        from yoyo.workflows import _ACTIVE_POLL_TASKS, stop_comfy_prompt

        interrupted = []
        deleted = []

        class FakePQ:
            def delete_queue_item(self, fn):
                deleted.append(fn((0, "pid-123")))

            def get_current_queue(self):
                return ([(0, "pid-123")], [])

        fake_server = types.SimpleNamespace(
            PromptServer=types.SimpleNamespace(instance=types.SimpleNamespace(prompt_queue=FakePQ()))
        )
        fake_nodes = types.SimpleNamespace(interrupt_processing=lambda: interrupted.append(True))

        async def _run():
            t = asyncio.create_task(asyncio.sleep(10))
            _ACTIVE_POLL_TASKS["node-stop-1"] = t
            with patch.dict(sys.modules, {"server": fake_server, "nodes": fake_nodes}):
                await stop_comfy_prompt("pid-123", node_id="node-stop-1")
            await asyncio.sleep(0)
            self.assertTrue(t.cancelled())

        asyncio.run(_run())
        self.assertEqual(deleted, [True])
        self.assertEqual(interrupted, [True])

    def test_lite_markers_reuse_defaults_and_output_preview(self) -> None:
        from yoyo.workflow_compiler import analyze_workflow
        from yoyo.workflows import _extract_history_outputs, prepare_workflow_execution

        # 1. Duplicate default marker names are auto-deduped in analyze_workflow, with defaults & roles
        dup_lite = {
            "1": {"class_type": "YoYoLiteInputText", "inputs": {"name": "提示词", "text": "a cat"}},
            "2": {"class_type": "YoYoLiteInputText", "inputs": {"name": "提示词", "text": "bad", "role": "negative"}},
            "3": {"class_type": "YoYoLiteInputNumber", "inputs": {"name": "数值", "value": 20}},
            "4": {"class_type": "YoYoLiteOutput", "inputs": {"name": "输出"}},
            "5": {"class_type": "YoYoLiteOutput", "inputs": {"name": "输出"}},
        }
        analyzed = analyze_workflow(dup_lite, object_info={})
        self.assertEqual([p["name"] for p in analyzed["ports"]], ["提示词", "提示词 2", "数值"])
        self.assertEqual([p["role"] for p in analyzed["ports"]], ["prompt", "negative", "number"])
        self.assertEqual(analyzed["ports"][0]["defaultValue"], "a cat")
        self.assertEqual([o["name"] for o in analyzed["outputs"]], ["输出", "输出 2"])

        # 2. prepare_workflow_execution falls back to defaultValue & records effective_prompt
        wf = {
            "api": dup_lite,
            "ports": analyzed["ports"],
            "outputs": analyzed["outputs"],
        }
        api_graph, eff_prompt = prepare_workflow_execution(wf, "node-1", {}, {}, {})
        self.assertEqual(api_graph["1"]["inputs"]["text"], "a cat")
        self.assertEqual(api_graph["3"]["inputs"]["value"], 20)
        self.assertEqual(eff_prompt, "a cat")

        # 3. YoYoLiteInputImage VALIDATE_INPUTS + P-mode transparency + YoYoLiteOutput dual UI without duplication
        p_img = Path(self._tmp.name) / "palette_alpha.png"
        rgba = Image.new("RGBA", (8, 8), (255, 0, 0, 0))
        rgba.convert("P").save(p_img)
        self.assertEqual(yoyo_nodes.YoYoLiteInputImage.VALIDATE_INPUTS("图", str(p_img)), True)
        self.assertNotEqual(yoyo_nodes.YoYoLiteInputImage.VALIDATE_INPUTS("图", "nonexistent_xyz.png"), True)
        _t, mask = yoyo_nodes.YoYoLiteInputImage().load("图", str(p_img))
        self.assertEqual(float(mask.max()), 1.0)

        out_res = yoyo_nodes.YoYoLiteOutput().emit("成图", images=np.zeros((1, 8, 8, 3), dtype=np.float32), text="ok")
        self.assertIn("images", out_res["ui"])
        self.assertEqual(out_res["ui"]["text"], ["ok"])
        extracted = _extract_history_outputs({"4": out_res["ui"]}, {"4": {"name": "成图"}}, None)
        self.assertEqual(len(extracted), 2)
        for item in out_res["ui"]["yoyo"]:
            if item.get("path"):
                Path(item["path"]).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
