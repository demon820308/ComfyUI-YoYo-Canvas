"""P2 tests: crop, split, upscale, video frame extraction, merge, audio extract, compose, poster."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yoyo.actions import ACTIONS, ensure_actions_registered
from yoyo.config import find_binary
from yoyo.db import db_transaction, reset_db_cache
from yoyo.media.files import probe_media_file


def _make_png_b64(w: int = 200, h: int = 100) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=(220, 60, 40)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_test_mp4(path: Path, dur: float = 1.0) -> bool:
    ff = find_binary("ffmpeg")
    if not ff:
        return False
    proc = subprocess.run(
        [
            ff,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s=320x240:d={dur}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={dur}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0 and path.is_file()


class TestMediaTools(unittest.TestCase):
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

    def test_image_crop_split_upscale(self) -> None:
        proj = asyncio.run(ACTIONS["createProject"]({"name": "MediaTest"}))
        pid = proj["id"]
        up = asyncio.run(
            ACTIONS["uploadMedia"](
                {
                    "projectId": pid,
                    "kind": "image",
                    "fileName": "base.png",
                    "mimeType": "image/png",
                    "dataBase64": _make_png_b64(200, 100),
                    "x": 0,
                    "y": 0,
                    "width": 320,
                    "height": 160,
                }
            )
        )
        nid = up["node"]["id"]
        self.assertEqual(up["node"]["genSize"], "200x100")

        # Crop right half (100x100)
        crop = asyncio.run(
            ACTIONS["cropNodeImage"](
                {"nodeId": nid, "rect": {"x": 0.5, "y": 0.0, "width": 0.5, "height": 1.0}}
            )
        )
        self.assertEqual(crop["status"], "done")
        self.assertIsNotNone(crop["resultNodeId"])

        # Split 2x2
        split = asyncio.run(
            ACTIONS["splitNodeImage"](
                {
                    "nodeId": nid,
                    "rows": 2,
                    "columns": 2,
                    "horizontalLines": [0.5],
                    "verticalLines": [0.5],
                }
            )
        )
        self.assertEqual(split["status"], "done")
        self.assertEqual(len(split["resultNodeIds"]), 4)

        # Upscale to 400px long edge -> 400x200
        up_res = asyncio.run(
            ACTIONS["upscaleNodeImage"](
                {"nodeId": nid, "targetLongEdge": 400, "algorithm": "high"}
            )
        )
        self.assertEqual(up_res["status"], "done")
        g = asyncio.run(ACTIONS["getProject"]({"id": pid}))
        by_id = {n["id"]: n for n in g["nodes"]}
        self.assertEqual(by_id[crop["resultNodeId"]]["genSize"], "100x100")
        self.assertEqual(by_id[up_res["resultNodeId"]]["genSize"], "400x200")

    def test_video_frame_merge_extract_audio_and_missing_ffmpeg(self) -> None:
        v1 = Path(self._tmp.name) / "v1.mp4"
        if not _make_test_mp4(v1, dur=1.0):
            self.skipTest("ffmpeg not available")
        v1_b64 = base64.b64encode(v1.read_bytes()).decode("ascii")

        proj = asyncio.run(ACTIONS["createProject"]({"name": "VideoTest"}))
        pid = proj["id"]
        u1 = asyncio.run(
            ACTIONS["uploadMedia"](
                {
                    "projectId": pid,
                    "kind": "video",
                    "fileName": "clip1.mp4",
                    "mimeType": "video/mp4",
                    "dataBase64": v1_b64,
                    "x": 0,
                    "y": 0,
                    "width": 420,
                    "height": 236,
                }
            )
        )
        u2 = asyncio.run(
            ACTIONS["uploadMedia"](
                {
                    "projectId": pid,
                    "kind": "video",
                    "fileName": "clip2.mp4",
                    "mimeType": "video/mp4",
                    "dataBase64": v1_b64,
                    "x": 0,
                    "y": 300,
                    "width": 420,
                    "height": 236,
                }
            )
        )
        n1, n2 = u1["node"]["id"], u2["node"]["id"]

        # Poster
        poster = asyncio.run(ACTIONS["preparePoster"]({"nodeId": n1}))
        self.assertIsNotNone(poster["posterUrl"])

        # Extract first frame
        ef = asyncio.run(ACTIONS["extractVideoFrame"]({"nodeId": n1, "mode": "first"}))
        self.assertEqual(ef["status"], "done")

        # Merge two videos -> ~2s video
        mg = asyncio.run(ACTIONS["mergeVideos"]({"projectId": pid, "nodeIds": [n1, n2]}))
        self.assertEqual(mg["status"], "done")
        g = asyncio.run(ACTIONS["getProject"]({"id": pid}))
        merged_node = next(n for n in g["nodes"] if n["id"] == mg["resultNodeId"])
        probe = probe_media_file(merged_node["filePath"])
        self.assertEqual(probe["width"], 320)
        self.assertEqual(probe["height"], 240)
        self.assertGreaterEqual(probe["duration"], 1.5)

        # Tool node: audio-extract
        tool_node = asyncio.run(
            ACTIONS["addNode"](
                {
                    "projectId": pid,
                    "node": {
                        "id": "tool-audio-1",
                        "type": "audio-extract",
                        "title": "提取音频",
                        "x": 500,
                        "y": 0,
                        "width": 260,
                        "height": 140,
                        "content": "",
                        "prompt": "",
                        "status": "idle",
                        "status": "idle",
                        "hidden": False,
                        "groupId": None,
                        "color": None,
                    },
                }
            )
        )
        with db_transaction() as conn:
            conn.execute(
                "INSERT INTO canvas_edges (id, project_id, from_node_id, to_node_id, sort_order, created_at) VALUES ('e1', ?, ?, ?, 0, 1)",
                (pid, n1, tool_node["node"]["id"]),
            )
        ae = asyncio.run(ACTIONS["runToolNode"]({"nodeId": tool_node["node"]["id"]}))
        self.assertEqual(ae["status"], "done")

        # Missing ffmpeg returns human-readable error without crashing
        with mock.patch("yoyo.media.ops.find_binary", return_value=None):
            ef_err = asyncio.run(ACTIONS["extractVideoFrame"]({"nodeId": n1, "mode": "last"}))
            self.assertEqual(ef_err["status"], "failed")
            self.assertIn("ffmpeg", ef_err["error"])

    def test_svg_rejected_and_nested_options_and_regen_fork(self) -> None:
        from yoyo.actions import ACTIONS, ValidationError
        from yoyo.db import db_transaction

        proj = asyncio.run(ACTIONS["createProject"]({"name": "ToolForkSec"}))
        pid = proj["id"]

        # SVG upload must be rejected (XSS prevention)
        with self.assertRaises(ValidationError):
            asyncio.run(
                ACTIONS["uploadAsset"](
                    {
                        "projectId": pid,
                        "kind": "image",
                        "fileName": "x.svg",
                        "mimeType": "image/svg+xml",
                        "dataBase64": base64.b64encode(b"<svg/>").decode(),
                    }
                )
            )

        # Pure-local Lite mode does not register Muse generateImage action
        self.assertNotIn("generateImage", ACTIONS)

        # find_free_spot ignores group nodes and stays bounded near source
        from yoyo.actions.common import find_free_spot, get_node_row

        with db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO canvas_nodes (
                    id, project_id, type, title, x, y, width, height, content, prompt,
                    status, hidden, sort_order, created_at, updated_at
                ) VALUES ('grp-1', ?, 'group', 'G', 0, 0, 2000, 2000, '', '', 'idle', 0, 9, 1, 1)
                """,
                (pid,),
            )
            sx, sy = find_free_spot(conn, pid, 420.0, 100.0, 320.0, 240.0)
            self.assertEqual((sx, sy), (420.0, 100.0))

        # Audio cue extraction preserves voice/BGM without copying visual actions
        from yoyo.actions.generation import (
            build_video_relay_effective_prompt,
            parse_video_relay_config,
        )

        relay_txt = build_video_relay_effective_prompt(
            "少女微笑挥手",
            "女孩在舞台上托马斯旋转，温柔甜美女声，轻快钢琴背景音乐",
        )
        self.assertIn("少女微笑挥手", relay_txt)
        self.assertIn("温柔甜美女声", relay_txt)
        self.assertIn("轻快钢琴背景音乐", relay_txt)
        self.assertNotIn("托马斯旋转", relay_txt)
        self.assertNotIn("紧接参考图", relay_txt)

        wrapped_txt = build_video_relay_effective_prompt(
            "少女微笑挥手",
            "女孩在舞台上托马斯旋转，温柔甜美女声",
            wrap_prompt=True,
        )
        self.assertTrue(wrapped_txt.startswith("紧接参考图"))

        # no_dialogue filters vocal cues and appends silent clause (or injects into H3 overall_soundscape)
        silent_plain = build_video_relay_effective_prompt(
            "Women raise their weapons.",
            "Soft female voice, steady rain",
            no_dialogue=True,
        )
        self.assertIn("no dialogue, no speech, characters remain silent.", silent_plain)
        self.assertNotIn("Soft female voice", silent_plain)

        h3_src = (
            "integrated_multimodal_description: [Shot 1] Rain falls.\n\n"
            "overall_soundscape: Steady rain patters.\n\n"
            "non_diegetic_music: Gentle piano."
        )
        silent_h3 = build_video_relay_effective_prompt(h3_src, "", no_dialogue=True)
        self.assertIn(
            "overall_soundscape: Steady rain patters. No dialogue, no spoken voice, characters remain silent.",
            silent_h3,
        )
        self.assertTrue(silent_h3.endswith("non_diegetic_music: Gentle piano."))

        # Relay config parses JSON lastOffsetSec/wrapPrompt and preserves legacy plain-text fallback
        self.assertEqual(parse_video_relay_config('{"lastOffsetSec": 0.25, "wrapPrompt": true}'), (0.25, True, ""))
        self.assertEqual(parse_video_relay_config('{"lastOffsetSec": -1}'), (0.05, False, ""))
        self.assertEqual(parse_video_relay_config("旧版续接词"), (0.05, False, "旧版续接词"))

    def test_upload_media_fits_card_size_to_portrait_aspect_ratio(self) -> None:
        from PIL import Image
        from yoyo.actions import ACTIONS

        proj = asyncio.run(ACTIONS["createProject"]({"name": "RatioTest"}))
        pid = proj["id"]
        buf = io.BytesIO()
        Image.new("RGB", (300, 400), color=(40, 80, 120)).save(buf, format="PNG")
        res = asyncio.run(
            ACTIONS["uploadMedia"](
                {
                    "projectId": pid,
                    "kind": "image",
                    "fileName": "portrait.png",
                    "mimeType": "image/png",
                    "dataBase64": base64.b64encode(buf.getvalue()).decode(),
                    "x": 0,
                    "y": 0,
                    "width": 240,
                    "height": 190,
                }
            )
        )
        node = res["node"]
        self.assertEqual(node["genSize"], "300x400")
        self.assertEqual(node["genRatio"], "3:4")
        self.assertGreater(node["height"], node["width"])

    def test_llm_prompt_modes_and_multi_split(self) -> None:
        import json
        from unittest.mock import patch
        from yoyo.actions import ACTIONS
        from yoyo.db import db_transaction

        proj = asyncio.run(ACTIONS["createProject"]({"name": "LlmPromptTest"}))
        pid = proj["id"]
        n_custom = asyncio.run(
            ACTIONS["addNode"](
                {
                    "projectId": pid,
                    "node": {
                        "id": "llm-custom-1",
                        "type": "llm-prompt",
                        "title": "AI 提示词",
                        "x": 0,
                        "y": 0,
                        "width": 320,
                        "height": 230,
                        "content": json.dumps({"mode": "custom", "skillNames": ["video-3"]}),
                        "prompt": "生成3个分镜视频提示词",
                        "status": "idle",
                    },
                }
            )
        )
        n_ghost = asyncio.run(
            ACTIONS["addNode"](
                {
                    "projectId": pid,
                    "node": {
                        "id": "llm-ghost-1",
                        "type": "llm-prompt",
                        "title": "三视图幽灵",
                        "x": 0,
                        "y": 300,
                        "width": 320,
                        "height": 230,
                        "content": json.dumps({"mode": "three-view", "threeViewPreset": "ghost", "skillNames": ["video-3"]}),
                        "prompt": "",
                        "status": "idle",
                    },
                }
            )
        )

        captured: list[dict] = []

        class _FakeResp:
            status_code = 200
            content = b"{}"

            def __init__(self, text: str) -> None:
                self._text = text

            def json(self) -> dict:
                return {"ok": True, "text": self._text}

        class _FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                pass

            def post(self, url: str, json: dict):
                captured.append(json)
                if len(captured) == 1:
                    return _FakeResp("视频1提示词\n<<<SPLIT>>>\n视频2提示词\n<<<SPLIT>>>\n视频3提示词")
                return _FakeResp("幽灵三视图 16:9 提示词")

        with patch("yoyo.actions.tools.httpx.Client", _FakeClient):
            res1 = asyncio.run(ACTIONS["runToolNode"]({"projectId": pid, "nodeId": "llm-custom-1"}))
            res2 = asyncio.run(ACTIONS["runToolNode"]({"projectId": pid, "nodeId": "llm-ghost-1"}))

        self.assertEqual(res1["status"], "done")
        self.assertEqual(res2["status"], "done")
        self.assertEqual(captured[0]["skill_names"], ["video-3"])
        self.assertNotIn("三视图", captured[0]["system_prompt"])
        self.assertEqual(captured[1]["skill_names"], [])
        self.assertIn("yoyo-lira-nohead", captured[1]["system_prompt"])
        self.assertIn("16:9", captured[1]["system_prompt"])

        with db_transaction() as conn:
            custom_outs = conn.execute(
                "SELECT n.title, n.content FROM canvas_edges e JOIN canvas_nodes n ON n.id = e.to_node_id WHERE e.from_node_id = ? ORDER BY n.seq",
                ("llm-custom-1",),
            ).fetchall()
            ghost_outs = conn.execute(
                "SELECT n.title, n.content FROM canvas_edges e JOIN canvas_nodes n ON n.id = e.to_node_id WHERE e.from_node_id = ?",
                ("llm-ghost-1",),
            ).fetchall()

        self.assertEqual([r["content"] for r in custom_outs], ["视频1提示词", "视频2提示词", "视频3提示词"])
        self.assertEqual([r["title"] for r in custom_outs], ["AI 提示词 · 1", "AI 提示词 · 2", "AI 提示词 · 3"])
        self.assertEqual(len(ghost_outs), 1)
        self.assertEqual(ghost_outs[0]["content"], "幽灵三视图 16:9 提示词")


if __name__ == "__main__":
    unittest.main()
