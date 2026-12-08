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
        from yoyo.actions.generation import build_video_relay_effective_prompt

        relay_txt = build_video_relay_effective_prompt(
            "少女微笑挥手",
            "女孩在舞台上托马斯旋转，温柔甜美女声，轻快钢琴背景音乐",
        )
        self.assertIn("温柔甜美女声", relay_txt)
        self.assertIn("轻快钢琴背景音乐", relay_txt)
        self.assertNotIn("托马斯旋转", relay_txt)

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


if __name__ == "__main__":
    unittest.main()
