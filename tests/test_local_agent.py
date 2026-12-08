"""Self-check tests for ComfyUI-LocalAgent (CRDT v5, storage, LLM adapters, routes)."""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from pycrdt import Array, Doc, Map

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

from local_agent.agent_engine import LocalAgentEngine  # noqa: E402
from local_agent.comfy_tools import read_local_workflow  # noqa: E402
from local_agent.config import MASKED_API_KEY, mask_config  # noqa: E402
from local_agent.crdt_engine import CrdtWorkflowManager, SCHEMA_VERSION  # noqa: E402
from local_agent.llm_client import (  # noqa: E402
    _resolve_anthropic_url,
    _resolve_openai_url,
    _to_anthropic_messages,
    _to_openai_messages,
)
from local_agent.routes import _parse_github_url, parse_skill_markdown, register_routes  # noqa: E402
from local_agent.storage import AgentStorage  # noqa: E402

MOCK_OBJECT_INFO = {
    "CheckpointLoaderSimple": {
        "input": {"required": {"ckpt_name": [["model_a.safetensors", "model_b.safetensors"]]}},
        "output": ["MODEL", "CLIP", "VAE"],
        "output_name": ["MODEL", "CLIP", "VAE"],
    },
    "CLIPTextEncode": {
        "input": {"required": {"text": ["STRING", {"default": ""}], "clip": ["CLIP"]}},
        "output": ["CONDITIONING"],
        "output_name": ["CONDITIONING"],
    },
    "KSampler": {
        "input": {
            "required": {
                "model": ["MODEL"],
                "seed": ["INT", {"default": 0}],
                "steps": ["INT", {"default": 20}],
                "positive": ["CONDITIONING"],
            }
        },
        "output": ["LATENT"],
        "output_name": ["LATENT"],
    },
    "SaveImageAdvanced": {
        "input": {
            "required": {
                "images": ["IMAGE"],
                "filename_prefix": ["STRING", {"default": "ComfyUI"}],
                "format": ["COMFY_DYNAMICCOMBO_V3", {}],
            }
        },
        "output": ["IMAGE"],
        "output_name": ["images"],
    },
}


class TestCrdtAndStorage(unittest.TestCase):
    def test_crdt_v5_roundtrip_and_api_prompt(self) -> None:
        crdt = CrdtWorkflowManager(lambda: MOCK_OBJECT_INFO)
        wf_id = "wf_test_1"

        sub_frames = crdt.handle_subscribe({"v": 1, "workflow_id": wf_id, "known_lineage_seq": 0})
        self.assertEqual(len(sub_frames), 2)
        self.assertEqual(sub_frames[0]["type"], "doc_subscribed")
        self.assertEqual(sub_frames[0]["data"]["seq"], 1)
        self.assertEqual(sub_frames[1]["type"], "doc_update")

        r1, _, _ = crdt.agent_add_node(wf_id, "CheckpointLoaderSimple", widgets={"ckpt_name": "model_b.safetensors"})
        r2, _, _ = crdt.agent_add_node(wf_id, "CLIPTextEncode", widgets={"text": "a cat"})
        crdt.agent_connect(wf_id, r1["node_id"], "CLIP", r2["node_id"], "clip")
        crdt.agent_set_widget(wf_id, r2["node_id"], "text", "a cyber cat")

        sub2 = crdt.handle_subscribe({"v": 1, "workflow_id": wf_id, "known_lineage_seq": 0})
        self.assertEqual(len(sub2), 2)
        self.assertEqual(sub2[1]["type"], "doc_update")
        client_doc = Doc()
        client_doc.apply_update(base64.b64decode(sub2[1]["data"]["update_b64"]))
        meta = client_doc.get("meta", type=Map)
        nodes = client_doc.get("nodes", type=Map)
        self.assertEqual(meta["schema_version"], SCHEMA_VERSION)
        self.assertEqual(len(nodes), 2)

        api_prompt = crdt.build_api_prompt(wf_id)
        clip_node = api_prompt[str(r2["node_id"])]
        self.assertEqual(clip_node["class_type"], "CLIPTextEncode")
        self.assertEqual(clip_node["inputs"]["text"], "a cyber cat")
        self.assertEqual(clip_node["inputs"]["clip"], [str(r1["node_id"]), 1])

        # Group add/delete
        grp, _, _ = crdt.agent_add_group(wf_id, "Prompting", [0, 0, 500, 400])
        self.assertEqual(grp["title"], "Prompting")
        self.assertEqual(len(crdt.export_summary(wf_id)["groups"]), 1)
        del_g, _, _ = crdt.agent_delete_group(wf_id, "Prompting")
        self.assertEqual(del_g["removed_groups"], 1)

        # insert_workflow (non-destructive merge + ID remapping)
        frag = {
            "nodes": [{"id": 1, "type": "CLIPTextEncode", "pos": [0, 0], "widgets_values": ["extra"]}],
            "links": [],
        }
        ins, _, _ = crdt.agent_insert_workflow(wf_id, frag)
        self.assertEqual(len(ins["inserted_nodes"]), 1)
        self.assertEqual(crdt.export_summary(wf_id)["total_nodes"], 3)

        # Subgraph mint & widget edit
        wf_sg = {
            "nodes": [],
            "links": [],
            "definitions": {
                "subgraphs": [
                    {
                        "id": "sg_1",
                        "name": "MySubgraph",
                        "nodes": [{"id": 10, "type": "CLIPTextEncode", "widgets_values": ["old"]}],
                        "links": [],
                    }
                ]
            },
        }
        crdt.mint_from_workflow("wf_sg", wf_sg)
        res_sg, _, _ = crdt.agent_edit_subgraph_widget("wf_sg", "sg_1", 10, "text", "new")
        self.assertEqual(res_sg["value"], "new")
        self.assertEqual(crdt.export_summary("wf_sg")["subgraphs"][0]["id"], "sg_1")

        # V3 COMFY_DYNAMICCOMBO_V3 node (SaveImageAdvanced) preserves format & sub-widgets
        wf_v3 = {
            "nodes": [
                {
                    "id": 501,
                    "type": "SaveImageAdvanced",
                    "inputs": [
                        {"name": "images", "type": "IMAGE", "link": None},
                        {"name": "filename_prefix", "type": "STRING", "widget": {"name": "filename_prefix"}, "link": None},
                        {"name": "format", "type": "COMFY_DYNAMICCOMBO_V3", "widget": {"name": "format"}, "link": None},
                        {"name": "format.bit_depth", "type": "COMBO", "widget": {"name": "format.bit_depth"}, "link": None},
                    ],
                    "widgets_values": ["Qwen_image_2.1", "png", "8-bit"],
                    "widgets_values_named": {"filename_prefix": "Qwen_image_2.1", "format": "png", "format.bit_depth": "8-bit"},
                }
            ],
            "links": [],
        }
        crdt.mint_from_workflow("wf_v3", wf_v3)
        v3_prompt = crdt.build_api_prompt("wf_v3")
        self.assertEqual(v3_prompt["501"]["inputs"]["format"], "png")
        self.assertEqual(v3_prompt["501"]["inputs"]["format.bit_depth"], "8-bit")

    def test_storage_threads_messages_and_run_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = AgentStorage(os.path.join(tmp, "test.db"))
            self.assertEqual(st.get_run_mode()["mode"], "ask_approval")
            st.set_run_mode("auto", None)
            self.assertEqual(st.get_run_mode()["mode"], "auto")

            st.ensure_thread("t1", workflow_id="w1", title="Test")
            st.add_message(thread_id="t1", role="user", turn_id="turn1", content={"text": "hello"})
            msgs = st.get_messages("t1")
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["content"]["text"], "hello")

            listing = st.list_threads()
            self.assertEqual(len(listing["threads"]), 1)
            self.assertEqual(listing["threads"][0]["message_count"], 1)
            pag = listing["pagination"]
            self.assertEqual(pag["limit"], 50)
            self.assertEqual(pag["offset"], 0)
            self.assertEqual(pag["total"], 1)
            self.assertNotIn("next_cursor", pag)

            st.set_memory("style", "anime")
            self.assertEqual(st.list_memories()["style"], "anime")
            self.assertTrue(st.delete_memory("style"))

    def test_llm_message_adapters(self) -> None:
        msgs = [
            {"role": "user", "text": "hi", "images": [{"media_type": "image/png", "data": "AAAA"}]},
            {"role": "assistant", "text": "checking", "tool_calls": [{"id": "c1", "name": "get_canvas", "arguments": {}}]},
            {"role": "tool", "tool_call_id": "c1", "text": "{}"},
        ]
        oai = _to_openai_messages("sys", msgs)
        self.assertEqual(oai[0]["role"], "system")
        self.assertIsInstance(oai[1]["content"], list)
        self.assertEqual(oai[2]["tool_calls"][0]["function"]["name"], "get_canvas")

        ant = _to_anthropic_messages(msgs)
        self.assertEqual(ant[0]["content"][0]["type"], "image")
        self.assertEqual(ant[1]["content"][1]["type"], "tool_use")
        self.assertEqual(ant[2]["content"][0]["type"], "tool_result")

        self.assertEqual(
            _resolve_anthropic_url("https://api.minimaxi.com/anthropic/v1", "messages"),
            "https://api.minimaxi.com/anthropic/v1/messages",
        )
        self.assertEqual(
            _resolve_anthropic_url("https://api.minimaxi.com/anthropic", "messages"),
            "https://api.minimaxi.com/anthropic/v1/messages",
        )
        self.assertEqual(
            _resolve_openai_url("https://api.openai.com", "chat"),
            "https://api.openai.com/v1/chat/completions",
        )
        self.assertEqual(
            _resolve_openai_url("http://127.0.0.1:11434", "chat"),
            "http://127.0.0.1:11434/v1/chat/completions",
        )
        self.assertEqual(
            _resolve_openai_url("https://open.bigmodel.cn/api/paas/v4", "chat"),
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        )

        # Anthropic thinking_blocks (with signature) must precede tool_use, and consecutive user messages merge
        ant_thinking = _to_anthropic_messages(
            [
                {"role": "user", "text": "a"},
                {"role": "user", "text": "b"},
                {
                    "role": "assistant",
                    "text": "",
                    "thinking_blocks": [{"type": "thinking", "thinking": "plan", "signature": "sig123"}],
                    "tool_calls": [{"id": "t1", "name": "get_canvas", "arguments": {}}],
                },
                {"role": "tool", "tool_call_id": "t1", "text": "{}"},
            ]
        )
        self.assertEqual(len(ant_thinking), 3)
        self.assertEqual(ant_thinking[0]["role"], "user")
        self.assertEqual(len(ant_thinking[0]["content"]), 2)
        self.assertEqual(ant_thinking[1]["content"][0]["type"], "thinking")
        self.assertEqual(ant_thinking[1]["content"][0]["signature"], "sig123")
        self.assertEqual(ant_thinking[1]["content"][1]["type"], "tool_use")

    def test_security_path_traversal_and_config_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = os.path.join(tmp, "workflows")
            sibling_dir = os.path.join(tmp, "workflows_secret")
            os.makedirs(wf_dir)
            os.makedirs(sibling_dir)
            with open(os.path.join(wf_dir, "ok.json"), "w", encoding="utf-8") as f:
                f.write('{"nodes": []}')
            with open(os.path.join(sibling_dir, "leak.json"), "w", encoding="utf-8") as f:
                f.write('{"secret": true}')
            with open(os.path.join(tmp, "outside.json"), "w", encoding="utf-8") as f:
                f.write('{"outside": true}')

            with mock.patch("local_agent.comfy_tools.get_local_workflows_dir", return_value=wf_dir):
                self.assertIsNotNone(read_local_workflow("ok"))
                self.assertIsNotNone(read_local_workflow("ok.json"))
                # Traversal without .json suffix and sibling-prefix bypass must both be rejected
                self.assertIsNone(read_local_workflow("../outside"))
                self.assertIsNone(read_local_workflow("../outside.json"))
                self.assertIsNone(read_local_workflow("../workflows_secret/leak"))
                self.assertIsNone(read_local_workflow("../workflows_secret/leak.json"))

        masked = mask_config({"profiles": {"p1": {"api_key": "sk-real-secret"}}})
        self.assertEqual(masked["profiles"]["p1"]["api_key"], MASKED_API_KEY)

    def test_crdt_client_connect_op_and_virtual_node_prompt_compile(self) -> None:
        crdt = CrdtWorkflowManager(lambda: MOCK_OBJECT_INFO)
        wf_id = "wf_ops_test"
        crdt.handle_subscribe({"v": 1, "workflow_id": wf_id, "known_lineage_seq": 0})
        r1, _, _ = crdt.agent_add_node(wf_id, "CheckpointLoaderSimple")
        r2, _, _ = crdt.agent_add_node(wf_id, "CLIPTextEncode")

        # Official ComfyUI wire format for client connect op (no 'link' array key)
        res, upd = crdt.handle_doc_ops(
            {
                "v": 1,
                "workflow_id": wf_id,
                "ops": [
                    {
                        "op": "connect",
                        "op_id": "op_user_conn_1",
                        "actor": "human:local-user:tab1",
                        "link_id": 99,
                        "from_node": r1["node_id"],
                        "from_slot": 1,
                        "to_node": r2["node_id"],
                        "to_slot": 0,
                        "link_type": "CLIP",
                    }
                ],
            }
        )
        self.assertTrue(res["data"]["ok"])
        self.assertIsNotNone(upd)
        state = crdt.get_or_create(wf_id)
        self.assertIn("99", state.links)
        self.assertIsInstance(state.nodes[str(r1["node_id"])]["outputs"][1]["links"], Array)

        # Prompt compiler resolves Reroute and PrimitiveNode
        wf_virtual = {
            "nodes": [
                {
                    "id": 1,
                    "type": "CheckpointLoaderSimple",
                    "outputs": [{"name": "MODEL", "type": "MODEL", "links": []}, {"name": "CLIP", "type": "CLIP", "links": [10]}],
                    "widgets_values": ["model_a.safetensors"],
                },
                {
                    "id": 2,
                    "type": "Reroute",
                    "inputs": [{"name": "", "type": "CLIP", "link": 10}],
                    "outputs": [{"name": "", "type": "CLIP", "links": [11]}],
                },
                {
                    "id": 3,
                    "type": "PrimitiveNode",
                    "outputs": [{"name": "STRING", "type": "STRING", "links": [12]}],
                    "widgets_values": ["hello from primitive"],
                },
                {
                    "id": 4,
                    "type": "CLIPTextEncode",
                    "inputs": [
                        {"name": "clip", "type": "CLIP", "link": 11},
                        {"name": "text", "type": "STRING", "link": 12},
                    ],
                    "widgets_values": ["fallback"],
                },
            ],
            "links": [
                [10, 1, 1, 2, 0, "CLIP"],
                [11, 2, 0, 4, 0, "CLIP"],
                [12, 3, 0, 4, 1, "STRING"],
            ],
        }
        crdt.mint_from_workflow("wf_virtual", wf_virtual)
        prompt = crdt.build_api_prompt("wf_virtual")
        self.assertNotIn("2", prompt)
        self.assertNotIn("3", prompt)
        self.assertEqual(prompt["4"]["inputs"]["clip"], ["1", 1])
        self.assertEqual(prompt["4"]["inputs"]["text"], "hello from primitive")

        # GitHub SKILL.md parser & URL resolver
        sname, sdesc, sbody = parse_skill_markdown(
            "---\nname: comfy-flux\ndescription: Flux workflow helper\n---\n# Guide\nUse Flux.",
            "fallback",
        )
        self.assertEqual(sname, "comfy-flux")
        self.assertEqual(sdesc, "Flux workflow helper")
        self.assertIn("Use Flux.", sbody)

        gh_blob = _parse_github_url("https://github.com/org/repo/blob/main/skills/my-skill/SKILL.md")
        self.assertEqual(gh_blob["kind"], "raw")
        self.assertEqual(gh_blob["url"], "https://raw.githubusercontent.com/org/repo/main/skills/my-skill/SKILL.md")
        gh_tree = _parse_github_url("https://github.com/org/repo/tree/main/skills/my-skill")
        self.assertEqual(gh_tree["kind"], "tree")
        self.assertEqual(gh_tree["subpath"], "skills/my-skill")


class TestRoutesAndWebSocket(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        app = web.Application()
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = LocalAgentEngine()
        self.engine.storage = AgentStorage(os.path.join(self.tmp.name, "routes.db"))
        # Isolate tests from real data/config.json API keys and live ComfyUI ports
        self._cfg_patch = mock.patch(
            "local_agent.agent_engine.load_config",
            return_value={
                "active_profile": "test",
                "max_tool_rounds": 1,
                "system_prompt": "",
                "profiles": {
                    "test": {
                        "name": "Test",
                        "provider": "openai",
                        "base_url": "http://127.0.0.1:1",
                        "api_key": "",
                        "model": "test",
                    }
                },
            },
        )
        self._cfg_patch.start()
        routes = web.RouteTableDef()
        register_routes(routes, self.engine)
        app.add_routes(routes)
        return app

    async def tearDownAsync(self) -> None:
        self._cfg_patch.stop()
        await super().tearDownAsync()
        self.tmp.cleanup()

    async def test_rest_and_ws_protocol(self) -> None:
        r = await self.client.get("/agent/identity")
        self.assertEqual(r.status, 200)
        ident = await r.json()
        self.assertEqual(ident["user_id"], "local-user")

        # Invalid limit query param must not 500
        r = await self.client.get("/agent/threads?limit=notanumber")
        self.assertEqual(r.status, 200)

        r = await self.client.put("/agent/run-mode", json={"mode": "auto", "credit_limit": None})
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["mode"], "auto")

        # Skills CRUD
        r = await self.client.post(
            "/agent/skills",
            json={"name": "flux-pro", "description": "Flux guide", "body": "Use Flux", "always": True},
        )
        self.assertEqual(r.status, 201)
        r = await self.client.get("/agent/skills")
        skills = (await r.json())["skills"]
        self.assertEqual(len(skills), 1)
        self.assertEqual(skills[0]["name"], "flux-pro")
        r = await self.client.delete("/agent/skills/flux-pro")
        self.assertTrue((await r.json())["deleted"])

        # Local directory skill import (with references/ inlining)
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            local_skills_root = Path(td) / "local_skills"
            s1 = local_skills_root / "h3-prompt-writing"
            (s1 / "references").mkdir(parents=True)
            (s1 / "SKILL.md").write_text("---\nname: h3-prompt-writing\ndescription: H3 guide\n---\n\nMain body", encoding="utf-8")
            (s1 / "references" / "base-en.txt").write_text("Base reference guide", encoding="utf-8")
            s2 = local_skills_root / "style-a"
            s2.mkdir(parents=True)
            (s2 / "SKILL.md").write_text("# Style A\n\nStyle body", encoding="utf-8")

            r = await self.client.post("/local_agent/skills/import_local", json={"path": str(local_skills_root)})
            self.assertEqual(r.status, 200)
            imp = await r.json()
            self.assertTrue(imp["ok"])
            self.assertEqual(imp["count"], 2)
            imported_map = {item["name"]: item for item in imp["imported"]}
            self.assertIn("Base reference guide", imported_map["h3-prompt-writing"]["body"])
            self.assertIn("style-a", imported_map)

            r = await self.client.post("/local_agent/skills/import_local", json={"path": str(local_skills_root / "missing")})
            self.assertEqual(r.status, 400)
        for name in ("h3-prompt-writing", "style-a"):
            await self.client.delete(f"/agent/skills/{name}")

        # Memories CRUD
        r = await self.client.put("/local_agent/memories", json={"key": "res", "value": "1024x1024"})
        self.assertEqual(r.status, 200)
        r = await self.client.get("/local_agent/memories")
        self.assertEqual((await r.json())["memories"]["res"], "1024x1024")
        r = await self.client.delete("/local_agent/memories/res")
        self.assertTrue((await r.json())["deleted"])

        # Image-only user turn (empty text) must still be included in LLM history
        self.engine.storage.ensure_thread("t_img", workflow_id="wf_img")
        self.engine.storage.add_message(
            thread_id="t_img",
            role="user",
            turn_id="turn_img",
            content={"text": "", "attachments": ["sample.png"]},
        )
        hist = self.engine._build_llm_history("t_img", {"attachments": ["sample.png"]})
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["role"], "user")

        # Posting to /agent/threads/new/messages must mint a unique UUID thread_id (not literal "new")
        async def _fake_stream(**kwargs):
            if False:
                yield None

        with mock.patch("local_agent.agent_engine.stream_llm", side_effect=_fake_stream):
            s1, p1 = self.engine.start_turn("new", {"content": "first chat"})
            self.assertEqual(s1, 202)
            self.assertNotEqual(p1["thread_id"], "new")
            s2, p2 = self.engine.start_turn("new", {"content": "second chat"})
            self.assertEqual(s2, 202)
            self.assertNotEqual(p2["thread_id"], "new")
            self.assertNotEqual(p1["thread_id"], p2["thread_id"])
            await self.engine.cancel_turn(p1["thread_id"], p1["message_id"])
            await self.engine.cancel_turn(p2["thread_id"], p2["message_id"])

        async with self.client.ws_connect("/agent/events") as ws:
            await ws.send_json({"type": "doc_subscribe", "data": {"v": 1, "workflow_id": "wf_ws", "known_lineage_seq": 0}})
            resp = await ws.receive_json()
            self.assertEqual(resp["type"], "doc_subscribed")
            self.assertTrue(resp["data"]["ok"])
            init_upd = await ws.receive_json()
            self.assertEqual(init_upd["type"], "doc_update")

            await ws.send_json(
                {
                    "type": "doc_reseed",
                    "data": {
                        "v": 1,
                        "workflow_id": "wf_ws",
                        "expected_seq": 0,
                        "workflow": {"nodes": [], "links": [], "last_node_id": 0, "last_link_id": 0},
                    },
                }
            )
            reseed_ack = await ws.receive_json()
            self.assertEqual(reseed_ack["type"], "doc_reseed_result")
            self.assertTrue(reseed_ack["data"]["ok"])
            reseed_upd = await ws.receive_json()
            self.assertEqual(reseed_upd["type"], "doc_update")
            self.assertGreater(reseed_upd["data"]["lineage_seq"], init_upd["data"]["lineage_seq"])

    async def test_anthropic_thinking_toggle_payload(self) -> None:
        from local_agent.llm_client import _stream_anthropic

        captured: list[dict] = []

        class _FakeResp:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_lines(self):
                yield 'data: {"type":"message_stop"}'

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method, url, headers=None, json=None):
                captured.append(json)
                return _FakeResp()

        base_profile = {
            "provider": "anthropic",
            "base_url": "https://api.minimaxi.com/anthropic",
            "api_key": "k",
            "model": "MiniMax-M4",
            "max_tokens": 8192,
            "temperature": 0.4,
            "thinking_budget": 4096,
        }
        with unittest.mock.patch("local_agent.llm_client.httpx.AsyncClient", _FakeClient):
            async for _ in _stream_anthropic({**base_profile, "thinking_enabled": True}, "", [{"role": "user", "text": "hi"}], [], None):
                pass
            async for _ in _stream_anthropic({**base_profile, "thinking_enabled": False}, "", [{"role": "user", "text": "hi"}], [], None):
                pass

        self.assertEqual(captured[0]["thinking"], {"type": "enabled", "budget_tokens": 4096})
        self.assertEqual(captured[0]["temperature"], 1.0)
        self.assertEqual(captured[1]["thinking"], {"type": "disabled"})
        self.assertEqual(captured[1]["temperature"], 0.4)

    def test_builtin_prompts_and_scoped_skills(self) -> None:
        from local_agent.canvas_agent import CANVAS_SYSTEM_PROMPT
        from local_agent.config import DEFAULT_SYSTEM_PROMPT

        self.assertIn("ComfyUI", DEFAULT_SYSTEM_PROMPT)
        self.assertIn("connect", DEFAULT_SYSTEM_PROMPT)
        self.assertIn("canvas_get_state", CANVAS_SYSTEM_PROMPT)
        self.assertIn("canvas_list_workflows", CANVAS_SYSTEM_PROMPT)

        with tempfile.TemporaryDirectory() as td:
            st = AgentStorage(os.path.join(td, "skills.db"))
            added = st.seed_builtin_skills()
            self.assertGreaterEqual(added, 5)

            comfy_names = {s["name"] for s in st.list_skills(scope="comfyui")}
            canvas_names = {s["name"] for s in st.list_skills(scope="canvas")}
            self.assertIn("fix-workflow", comfy_names)
            self.assertNotIn("storyboard", comfy_names)
            self.assertIn("storyboard", canvas_names)
            self.assertNotIn("fix-workflow", canvas_names)

            # Shared skill is visible in both scopes
            st.upsert_skill(name="shared-style", description="Shared", body="Body", scope="shared")
            self.assertIn("shared-style", {s["name"] for s in st.list_skills(scope="comfyui")})
            self.assertIn("shared-style", {s["name"] for s in st.list_skills(scope="canvas")})

            # Deleting a built-in skill must not be resurrected by a subsequent seed
            self.assertTrue(st.delete_skill("storyboard"))
            self.assertEqual(st.seed_builtin_skills(), 0)
            self.assertNotIn("storyboard", {s["name"] for s in st.list_skills(scope="canvas")})


if __name__ == "__main__":
    unittest.main()
