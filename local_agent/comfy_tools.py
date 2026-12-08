"""ComfyUI tool definitions and executors for LocalAgent.

Covers every official Comfy Agent capability plus direct local model/node inspection:
- Node & model discovery: search_nodes, get_node_info, list_models
- Live canvas editing (via Yjs CRDT): get_canvas, add_node, connect_nodes,
  disconnect_nodes, set_widget, set_node_field, delete_nodes, clear_canvas
- Workflow execution with ask_approval / auto run-mode gating: run_workflow
- Human-in-the-loop: ask_user, delete_approval, run_approval
- Tabs & memory & saved workflows: new_tab, switch_tab, remember, forget,
  list_workflows, load_workflow
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any, Awaitable, Callable

import httpx

_OBJECT_INFO_CACHE: dict[str, Any] = {"data": None, "count": -1, "ts": 0.0}
_OBJECT_INFO_TTL_SEC = 30.0


def get_local_object_info() -> dict[str, Any]:
    """Read ComfyUI's live registered node definitions directly in-process (TTL cached)."""
    try:
        import nodes  # type: ignore

        now = time.monotonic()
        node_count = len(nodes.NODE_CLASS_MAPPINGS)
        if (
            _OBJECT_INFO_CACHE["data"] is not None
            and _OBJECT_INFO_CACHE["count"] == node_count
            and (now - _OBJECT_INFO_CACHE["ts"]) < _OBJECT_INFO_TTL_SEC
        ):
            return _OBJECT_INFO_CACHE["data"]

        out: dict[str, Any] = {}
        for name, cls in nodes.NODE_CLASS_MAPPINGS.items():
            try:
                input_types = cls.INPUT_TYPES() if hasattr(cls, "INPUT_TYPES") else {}
                out[name] = {
                    "input": input_types,
                    "output": list(getattr(cls, "RETURN_TYPES", ())),
                    "output_name": list(getattr(cls, "RETURN_NAMES", getattr(cls, "RETURN_TYPES", ()))),
                    "name": name,
                    "display_name": nodes.NODE_DISPLAY_NAME_MAPPINGS.get(name, name),
                    "description": getattr(cls, "DESCRIPTION", ""),
                    "category": getattr(cls, "CATEGORY", ""),
                    "output_node": bool(getattr(cls, "OUTPUT_NODE", False)),
                }
            except Exception:
                continue
        _OBJECT_INFO_CACHE["data"] = out
        _OBJECT_INFO_CACHE["count"] = node_count
        _OBJECT_INFO_CACHE["ts"] = now
        return out
    except Exception:
        return {}


def get_local_workflows_dir() -> str:
    try:
        import folder_paths  # type: ignore

        user_dir = folder_paths.get_user_directory()
        wf_dir = os.path.join(user_dir, "default", "workflows")
        os.makedirs(wf_dir, exist_ok=True)
        return wf_dir
    except Exception:
        return os.path.abspath("user/default/workflows")


def list_local_workflows() -> list[dict[str, Any]]:
    wf_dir = get_local_workflows_dir()
    items: list[dict[str, Any]] = []
    if not os.path.isdir(wf_dir):
        return items
    for root, _, files in os.walk(wf_dir):
        for fname in sorted(files):
            if not fname.lower().endswith(".json"):
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, wf_dir).replace("\\", "/")
            st = os.stat(full)
            items.append(
                {
                    "id": rel,
                    "name": os.path.splitext(rel)[0],
                    "path": full,
                    "mtime": st.st_mtime,
                }
            )
    return items


def _is_within_dir(base_dir: str, candidate: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(base_dir), os.path.abspath(candidate)]) == os.path.abspath(base_dir)
    except ValueError:
        return False


def read_local_workflow(workflow_id: str) -> dict[str, Any] | None:
    wf_dir = os.path.abspath(get_local_workflows_dir())
    rel = str(workflow_id or "").lstrip("/\\")
    if not rel:
        return None
    candidate = os.path.abspath(os.path.join(wf_dir, rel))
    if not os.path.isfile(candidate) and not candidate.endswith(".json"):
        candidate = candidate + ".json"
    if not _is_within_dir(wf_dir, candidate) or not os.path.isfile(candidate):
        return None
    with open(candidate, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else None


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_nodes",
        "description": "Search installed ComfyUI node classes by keyword (matches class name, display name, or category). Always use this to verify node names before adding them.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keyword, e.g. 'KSampler', 'Flux', 'Lora', 'Video', 'Upscale'"},
                "limit": {"type": "integer", "description": "Max results (default 25)", "default": 25},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_node_info",
        "description": "Get exact inputs, outputs, widget names, types, defaults, and combo options for one or more ComfyUI node classes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of exact node class names, e.g. ['CheckpointLoaderSimple', 'KSampler']",
                }
            },
            "required": ["node_types"],
        },
    },
    {
        "name": "list_models",
        "description": "List locally installed model files in ComfyUI folders (e.g. checkpoints, loras, vae, clip, text_encoders, diffusion_models, unet, controlnet, upscale_models, embeddings).",
        "input_schema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Model folder name, or 'all' to list available folder names"},
                "query": {"type": "string", "description": "Optional filename filter"},
            },
            "required": ["folder"],
        },
    },
    {
        "name": "get_canvas",
        "description": "Inspect the current workflow canvas. Pass node_ids to inspect specific nodes and their connected links in full detail (avoids truncation on large graphs), or omit node_ids for a compact overview of the whole graph.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_ids": {
                    "type": "array",
                    "items": {"type": ["integer", "string"]},
                    "description": "Optional list of specific node IDs to inspect in full detail.",
                }
            },
        },
    },
    {
        "name": "add_node",
        "description": "Add a new node to the live ComfyUI canvas via CRDT. Returns the new node_id and its input/output slots.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_type": {"type": "string", "description": "Exact ComfyUI node class name"},
                "title": {"type": "string", "description": "Optional custom node title"},
                "pos": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional [x, y] position on canvas",
                },
                "widgets": {
                    "type": "object",
                    "description": "Optional initial widget values keyed by widget name",
                },
            },
            "required": ["node_type"],
        },
    },
    {
        "name": "connect",
        "description": "Connect an output slot of one node to an input slot of another node on the live canvas.",
        "input_schema": {
            "type": "object",
            "properties": {
                "from_node_id": {"type": ["integer", "string"]},
                "from_slot": {"type": ["integer", "string"], "description": "Output slot index (0-based) or output slot name"},
                "to_node_id": {"type": ["integer", "string"]},
                "to_slot": {"type": ["integer", "string"], "description": "Input slot name or index (0-based)"},
            },
            "required": ["from_node_id", "from_slot", "to_node_id", "to_slot"],
        },
    },
    {
        "name": "disconnect",
        "description": "Remove a link by its link_id.",
        "input_schema": {
            "type": "object",
            "properties": {"link_id": {"type": ["integer", "string"]}},
            "required": ["link_id"],
        },
    },
    {
        "name": "set_widget",
        "description": "Set a widget value on an existing node on the live canvas.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": ["integer", "string"]},
                "widget_name": {"type": "string"},
                "value": {},
            },
            "required": ["node_id", "widget_name", "value"],
        },
    },
    {
        "name": "set_node_field",
        "description": "Update a node's display metadata: title, mode (0=normal, 2=mute, 4=bypass), color, bgcolor, flags.collapsed, or flags.pinned.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": ["integer", "string"]},
                "field": {"type": "string"},
                "value": {},
            },
            "required": ["node_id", "field", "value"],
        },
    },
    {
        "name": "delete_node",
        "description": "Delete one or more nodes (and their attached links) from the live canvas.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_ids": {
                    "type": "array",
                    "items": {"type": ["integer", "string"]},
                }
            },
            "required": ["node_ids"],
        },
    },
    {
        "name": "clear_canvas",
        "description": "Remove all nodes and links from the current canvas.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_workflow",
        "description": "Compile and queue the current canvas workflow on local ComfyUI. In ask_approval mode, prompts the user for approval first. Returns job_id and execution status/errors.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Brief summary of what this run will generate or test"},
                "wait_for_completion": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "ask_user",
        "description": "Ask the user a structured question with selectable options (renders an interactive card in the chat). Blocks until the user responds.",
        "input_schema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "options": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "label": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["id", "label"],
                    },
                },
                "allow_other": {"type": "boolean", "default": True},
                "min_selections": {"type": "integer", "default": 1},
                "max_selections": {"type": "integer", "default": 1},
            },
            "required": ["prompt", "options"],
        },
    },
    {
        "name": "new_tab",
        "description": "Open a new workflow tab in ComfyUI and switch focus to it.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Optional name for the new workflow tab"},
            },
        },
    },
    {
        "name": "switch_tab",
        "description": "Switch the active ComfyUI tab to another workflow_id.",
        "input_schema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string"},
                "name": {"type": "string"},
            },
            "required": ["workflow_id"],
        },
    },
    {
        "name": "remember",
        "description": "Save a persistent user preference or creation habit across conversations.",
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "forget",
        "description": "Forget a previously saved user preference by key.",
        "input_schema": {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        },
    },
    {
        "name": "list_workflows",
        "description": "List saved local workflow JSON files in user/default/workflows.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "load_workflow",
        "description": "Replace the current canvas with a saved local workflow JSON file.",
        "input_schema": {
            "type": "object",
            "properties": {"workflow_id": {"type": "string"}},
            "required": ["workflow_id"],
        },
    },
    {
        "name": "insert_workflow",
        "description": "Merge a saved local workflow JSON file into the current canvas without deleting existing nodes (auto-remaps IDs and shifts position to avoid overlap).",
        "input_schema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string"},
                "offset_x": {"type": "number", "description": "Optional X offset (auto-calculated if omitted)"},
                "offset_y": {"type": "number", "default": 0},
            },
            "required": ["workflow_id"],
        },
    },
    {
        "name": "add_group",
        "description": "Add a visual Group box on the canvas to organize related nodes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "bounding": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "[x, y, width, height]",
                },
                "color": {"type": "string", "default": "#3f789e"},
                "font_size": {"type": "integer", "default": 24},
            },
            "required": ["title", "bounding"],
        },
    },
    {
        "name": "delete_group",
        "description": "Delete a Group box by its id or title.",
        "input_schema": {
            "type": "object",
            "properties": {"group": {"type": ["integer", "string"]}},
            "required": ["group"],
        },
    },
    {
        "name": "edit_subgraph_widget",
        "description": "Edit a widget value on a node inside a Subgraph definition.",
        "input_schema": {
            "type": "object",
            "properties": {
                "subgraph_id": {"type": "string"},
                "node_id": {"type": ["integer", "string"]},
                "widget_name": {"type": "string"},
                "value": {},
            },
            "required": ["subgraph_id", "node_id", "widget_name", "value"],
        },
    },
    {
        "name": "read_asset",
        "description": "Read a UTF-8 text/JSON/Markdown/log attachment from ComfyUI's input directory (bounded to 24KB).",
        "input_schema": {
            "type": "object",
            "properties": {"filename": {"type": "string"}},
            "required": ["filename"],
        },
    },
    {
        "name": "probe_media",
        "description": "Inspect video/audio metadata (resolution, fps, duration, codecs) using ffprobe, and optionally extract a frame as an image for visual inspection.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "folder": {"type": "string", "enum": ["input", "output"], "default": "input"},
                "extract_frame_sec": {"type": "number", "description": "Optional timestamp in seconds to extract a JPEG frame to view"},
            },
            "required": ["filename"],
        },
    },
]


class ToolContext:
    def __init__(
        self,
        *,
        thread_id: str,
        message_id: str,
        workflow_id: str,
        client_id: str | None,
        comfy_base_url: str,
        crdt: Any,
        storage: Any,
        broadcast: Callable[[dict[str, Any]], Awaitable[None]],
        ask_and_wait: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
        active_prompt_ids: set[str] | None = None,
    ) -> None:
        self.thread_id = thread_id
        self.message_id = message_id
        self.workflow_id = workflow_id
        self.client_id = client_id
        self.comfy_base_url = comfy_base_url.rstrip("/")
        self.crdt = crdt
        self.storage = storage
        self.broadcast = broadcast
        self.ask_and_wait = ask_and_wait
        self.active_prompt_ids = active_prompt_ids if active_prompt_ids is not None else set()


async def execute_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute a tool and return (result_payload, correlation_meta).

    correlation_meta may include: workflow_id, op_ids, doc_seq, doc_lineage_seq,
    job_id, job_workflow_id.
    """
    meta: dict[str, Any] = {}

    if name == "search_nodes":
        query = str(args.get("query") or "").strip().lower()
        limit = max(1, min(int(args.get("limit") or 25), 80))
        info = get_local_object_info()
        matches: list[dict[str, str]] = []
        for cls_name, spec in info.items():
            hay = f"{cls_name} {spec.get('display_name', '')} {spec.get('category', '')}".lower()
            if not query or query in hay:
                matches.append(
                    {
                        "class_type": cls_name,
                        "display_name": str(spec.get("display_name") or cls_name),
                        "category": str(spec.get("category") or ""),
                    }
                )
        # Prefer exact/prefix matches
        matches.sort(key=lambda m: (0 if m["class_type"].lower().startswith(query) else 1, len(m["class_type"])))
        return {"total_matches": len(matches), "nodes": matches[:limit]}, meta

    if name == "get_node_info":
        node_types = args.get("node_types") or []
        info = get_local_object_info()
        out: dict[str, Any] = {}
        for nt in node_types[:15]:
            spec = info.get(str(nt))
            if not spec:
                out[str(nt)] = {"error": "Node class not installed"}
                continue
            # Truncate huge combo lists (e.g. 500 loras) so LLM context stays lean
            trimmed = _trim_node_spec(spec)
            out[str(nt)] = trimmed
        return out, meta

    if name == "list_models":
        folder = str(args.get("folder") or "all").strip()
        query = str(args.get("query") or "").strip().lower()
        try:
            import folder_paths  # type: ignore

            if folder == "all":
                return {"folders": sorted(folder_paths.folder_names_and_paths.keys())}, meta
            files = folder_paths.get_filename_list(folder)
            if query:
                files = [f for f in files if query in f.lower()]
            return {"folder": folder, "count": len(files), "files": files[:100]}, meta
        except Exception as e:
            return {"error": str(e)}, meta

    if name == "get_canvas":
        node_ids = args.get("node_ids")
        if isinstance(node_ids, list) and node_ids:
            return ctx.crdt.export_summary(ctx.workflow_id, node_ids=node_ids, compact=False), meta
        return ctx.crdt.export_summary(ctx.workflow_id, compact=True), meta

    if name == "add_node":
        res, frame, op_id = ctx.crdt.agent_add_node(
            ctx.workflow_id,
            str(args["node_type"]),
            pos=args.get("pos"),
            title=args.get("title"),
            widgets=args.get("widgets"),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name in ("connect", "connect_nodes"):
        res, frame, op_id = ctx.crdt.agent_connect(
            ctx.workflow_id,
            args["from_node_id"],
            args["from_slot"],
            args["to_node_id"],
            args["to_slot"],
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name in ("disconnect", "disconnect_nodes"):
        res, frame, op_id = ctx.crdt.agent_disconnect(ctx.workflow_id, args["link_id"])
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "set_widget":
        res, frame, op_id = ctx.crdt.agent_set_widget(
            ctx.workflow_id,
            args["node_id"],
            str(args["widget_name"]),
            args.get("value"),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "set_node_field":
        res, frame, op_id = ctx.crdt.agent_set_node_field(
            ctx.workflow_id,
            args["node_id"],
            str(args["field"]),
            args.get("value"),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name in ("delete_node", "delete_nodes"):
        raw_ids = args.get("node_ids")
        if raw_ids is None and args.get("node_id") is not None:
            raw_ids = [args["node_id"]]
        node_ids = list(raw_ids or [])
        run_mode = ctx.storage.get_run_mode()["mode"]
        user_nodes = ctx.crdt.get_user_created_nodes(ctx.workflow_id, node_ids)
        if run_mode == "ask_approval" and user_nodes:
            ask_payload = {
                "ask_id": f"ask_{uuid.uuid4().hex[:10]}",
                "kind": "delete_approval",
                "message_id": ctx.message_id,
                "prompt": f"Delete {len(user_nodes)} node(s) you created?",
                "allow_other": False,
                "min_selections": 1,
                "max_selections": 1,
                "options": [
                    {"id": "delete", "label": "Delete"},
                    {"id": "keep", "label": "Keep"},
                ],
                "context": {
                    "action": "delete_nodes",
                    "nodes": user_nodes[:50],
                    **({"hidden_node_count": len(user_nodes) - 50} if len(user_nodes) > 50 else {}),
                },
            }
            answer = await ctx.ask_and_wait(ask_payload)
            selected = answer.get("selected") or []
            if "delete" not in selected:
                return {"cancelled": True, "reason": "User chose to keep the nodes"}, meta

        res, frame, op_id = ctx.crdt.agent_delete_nodes(ctx.workflow_id, node_ids)
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "clear_canvas":
        run_mode = ctx.storage.get_run_mode()["mode"]
        state = ctx.crdt.get_or_create(ctx.workflow_id)
        user_nodes = ctx.crdt.get_user_created_nodes(ctx.workflow_id, list(state.user_node_ids))
        if run_mode == "ask_approval" and user_nodes:
            ask_payload = {
                "ask_id": f"ask_{uuid.uuid4().hex[:10]}",
                "kind": "delete_approval",
                "message_id": ctx.message_id,
                "prompt": f"Clear canvas and remove {len(user_nodes)} node(s) you created?",
                "allow_other": False,
                "min_selections": 1,
                "max_selections": 1,
                "options": [
                    {"id": "delete", "label": "Delete"},
                    {"id": "keep", "label": "Keep"},
                ],
                "context": {
                    "action": "clear_canvas",
                    "nodes": user_nodes[:50],
                    **({"hidden_node_count": len(user_nodes) - 50} if len(user_nodes) > 50 else {}),
                },
            }
            answer = await ctx.ask_and_wait(ask_payload)
            if "delete" not in (answer.get("selected") or []):
                return {"cancelled": True, "reason": "User chose to keep the canvas"}, meta

        res, frame, op_id = ctx.crdt.agent_clear(ctx.workflow_id)
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "run_workflow":
        run_mode = ctx.storage.get_run_mode()["mode"]
        state = ctx.crdt.get_or_create(ctx.workflow_id)
        if run_mode == "ask_approval":
            ask_payload = {
                "ask_id": f"ask_{uuid.uuid4().hex[:10]}",
                "kind": "run_approval",
                "message_id": ctx.message_id,
                "prompt": str(args.get("reason") or "Run the current workflow on local ComfyUI?"),
                "allow_other": False,
                "min_selections": 1,
                "max_selections": 1,
                "options": [
                    {"id": "run", "label": "Run"},
                    {"id": "cancel", "label": "Cancel"},
                ],
                "context": {
                    "workflow_id": ctx.workflow_id,
                    "doc_seq": max(1, state.seq),
                    "graph_binding": "sha256",
                    "graph_sha256": ctx.crdt.graph_sha256(ctx.workflow_id),
                },
            }
            answer = await ctx.ask_and_wait(ask_payload)
            selected = answer.get("selected") or []
            if "run" not in selected and "approve" not in selected:
                return {"cancelled": True, "reason": "User declined to run the workflow"}, meta

        prompt_graph = ctx.crdt.build_api_prompt(ctx.workflow_id)
        if not prompt_graph:
            return {"error": "Canvas has no executable ComfyUI nodes"}, meta

        res = await _queue_and_wait_prompt(
            ctx.comfy_base_url,
            prompt_graph,
            ctx.client_id,
            wait=bool(args.get("wait_for_completion", True)),
            active_prompt_ids=ctx.active_prompt_ids,
        )
        if res.get("prompt_id"):
            meta["job_id"] = str(res["prompt_id"])
            meta["job_workflow_id"] = ctx.workflow_id
        # Extract generated output images for frontend download badge + VLM visual self-check
        out_images = _collect_output_images(res.get("outputs") or {})
        if out_images:
            meta["download"] = out_images[0]["filename"]
            res["generated_image_urls"] = [img["view_url"] for img in out_images]
            inspect_imgs = _read_output_images_b64(out_images[:2])
            if inspect_imgs:
                meta["_inspect_images"] = inspect_imgs
        return res, meta

    if name == "ask_user":
        options = args.get("options") or [{"id": "ok", "label": "OK"}]
        ask_payload = {
            "ask_id": f"ask_{uuid.uuid4().hex[:10]}",
            "kind": "ask_user",
            "message_id": ctx.message_id,
            "prompt": str(args.get("prompt") or "Please choose an option:"),
            "allow_other": bool(args.get("allow_other", True)),
            "min_selections": int(args.get("min_selections", 1)),
            "max_selections": int(args.get("max_selections", 1)),
            "options": [
                {
                    "id": str(o.get("id") or f"opt_{i}"),
                    "label": str(o.get("label") or o.get("id") or f"Option {i + 1}"),
                    **({"description": str(o["description"])} if o.get("description") else {}),
                }
                for i, o in enumerate(options)
                if isinstance(o, dict)
            ],
        }
        answer = await ctx.ask_and_wait(ask_payload)
        return {"answer": answer}, meta

    if name == "new_tab":
        new_wf_id = f"local_{uuid.uuid4().hex[:10]}"
        tab_name = str(args.get("name") or "Untitled")
        ctx.crdt.ensure_seeded(new_wf_id)
        ctx.workflow_id = new_wf_id
        await ctx.broadcast(
            {
                "type": "agent_active_tab",
                "data": {
                    "workflow_id": new_wf_id,
                    "name": tab_name,
                    "thread_id": ctx.thread_id,
                    "message_id": ctx.message_id,
                },
            }
        )
        return {"workflow_id": new_wf_id, "name": tab_name}, meta

    if name == "switch_tab":
        target_wf = str(args["workflow_id"])
        ctx.workflow_id = target_wf
        await ctx.broadcast(
            {
                "type": "agent_active_tab",
                "data": {
                    "workflow_id": target_wf,
                    **({"name": str(args["name"])} if args.get("name") else {}),
                    "thread_id": ctx.thread_id,
                    "message_id": ctx.message_id,
                },
            }
        )
        return {"switched_to": target_wf}, meta

    if name == "remember":
        ctx.storage.set_memory(str(args["key"]), str(args["value"]))
        return {"saved": True, "key": str(args["key"])}, meta

    if name == "forget":
        removed = ctx.storage.delete_memory(str(args["key"]))
        return {"forgotten": removed, "key": str(args["key"])}, meta

    if name == "list_workflows":
        return {"workflows": list_local_workflows()}, meta

    if name == "load_workflow":
        wf_id = str(args["workflow_id"])
        wf_data = read_local_workflow(wf_id)
        if wf_data is None:
            return {"error": f"Workflow {wf_id!r} not found"}, meta
        run_mode = ctx.storage.get_run_mode()["mode"]
        cur_state = ctx.crdt.get_or_create(ctx.workflow_id)
        user_nodes = ctx.crdt.get_user_created_nodes(ctx.workflow_id, list(cur_state.user_node_ids))
        if run_mode == "ask_approval" and user_nodes:
            ask_payload = {
                "ask_id": f"ask_{uuid.uuid4().hex[:10]}",
                "kind": "delete_approval",
                "message_id": ctx.message_id,
                "prompt": f"Replace current canvas ({len(user_nodes)} node(s) you created) with '{wf_id}'?",
                "allow_other": False,
                "min_selections": 1,
                "max_selections": 1,
                "options": [
                    {"id": "delete", "label": "Delete"},
                    {"id": "keep", "label": "Keep"},
                ],
                "context": {
                    "action": "load_workflow",
                    "nodes": user_nodes[:50],
                    **({"hidden_node_count": len(user_nodes) - 50} if len(user_nodes) > 50 else {}),
                },
            }
            answer = await ctx.ask_and_wait(ask_payload)
            if "delete" not in (answer.get("selected") or []):
                return {"cancelled": True, "reason": "User chose to keep the current canvas"}, meta

        state, upd = ctx.crdt.mint_from_workflow(ctx.workflow_id, wf_data, bump_lineage=True, mark_user_nodes=False)
        import base64

        await ctx.broadcast(
            {
                "type": "doc_reset",
                "data": {
                    "v": 1,
                    "workflow_id": ctx.workflow_id,
                    "seq": state.seq,
                    "lineage_seq": state.lineage_seq,
                    "actor": "agent:local:load_workflow",
                },
            }
        )
        await ctx.broadcast(
            {
                "type": "doc_update",
                "data": {
                    "v": 1,
                    "workflow_id": ctx.workflow_id,
                    "seq": state.seq,
                    "lineage_seq": state.lineage_seq,
                    "update_b64": base64.b64encode(upd).decode("ascii"),
                    "actor": "agent:local:load_workflow",
                },
            }
        )
        return {"loaded": wf_id, "node_count": len(wf_data.get("nodes") or [])}, meta

    if name == "insert_workflow":
        wf_id = str(args["workflow_id"])
        wf_data = read_local_workflow(wf_id)
        if wf_data is None:
            return {"error": f"Workflow {wf_id!r} not found"}, meta
        res, frame, op_id = ctx.crdt.agent_insert_workflow(
            ctx.workflow_id,
            wf_data,
            offset_x=args.get("offset_x"),
            offset_y=float(args.get("offset_y") or 0.0),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "add_group":
        res, frame, op_id = ctx.crdt.agent_add_group(
            ctx.workflow_id,
            str(args["title"]),
            list(args["bounding"]),
            color=str(args.get("color") or "#3f789e"),
            font_size=int(args.get("font_size") or 24),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "delete_group":
        res, frame, op_id = ctx.crdt.agent_delete_group(ctx.workflow_id, args["group"])
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "edit_subgraph_widget":
        res, frame, op_id = ctx.crdt.agent_edit_subgraph_widget(
            ctx.workflow_id,
            str(args["subgraph_id"]),
            args["node_id"],
            str(args["widget_name"]),
            args.get("value"),
        )
        await ctx.broadcast(frame)
        meta.update(_frame_meta(frame, [op_id]))
        return res, meta

    if name == "read_asset":
        return _read_text_asset(str(args["filename"])), meta

    if name == "probe_media":
        res, inspect_img = await _probe_media_asset(
            str(args["filename"]),
            folder=str(args.get("folder") or "input"),
            extract_frame_sec=args.get("extract_frame_sec"),
        )
        if inspect_img:
            meta["_inspect_images"] = [inspect_img]
        return res, meta

    return {"error": f"Unknown tool: {name}"}, meta


def _frame_meta(frame: dict[str, Any], op_ids: list[str]) -> dict[str, Any]:
    d = frame["data"]
    return {
        "workflow_id": d["workflow_id"],
        "op_ids": op_ids,
        "doc_seq": d["seq"],
        "doc_lineage_seq": d["lineage_seq"],
    }


def _trim_node_spec(spec: dict[str, Any]) -> dict[str, Any]:
    inp_out: dict[str, Any] = {}
    for sec_name in ("required", "optional"):
        sec = (spec.get("input") or {}).get(sec_name)
        if not isinstance(sec, dict):
            continue
        sec_out: dict[str, Any] = {}
        for k, v in sec.items():
            if isinstance(v, (list, tuple)) and v and isinstance(v[0], list) and len(v[0]) > 40:
                sec_out[k] = [v[0][:40] + [f"... (+{len(v[0]) - 40} more)"], *(v[1:] if len(v) > 1 else [])]
            else:
                sec_out[k] = v
        inp_out[sec_name] = sec_out
    return {
        "name": spec.get("name"),
        "display_name": spec.get("display_name"),
        "category": spec.get("category"),
        "description": spec.get("description"),
        "input": inp_out,
        "output": spec.get("output"),
        "output_name": spec.get("output_name"),
    }


async def _queue_and_wait_prompt(
    base_url: str,
    prompt_graph: dict[str, Any],
    client_id: str | None,
    *,
    wait: bool = True,
    active_prompt_ids: set[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"prompt": prompt_graph}
    if client_id:
        payload["client_id"] = client_id
    # trust_env=False: never route local 127.0.0.1 ComfyUI calls through Windows system proxy (avoids 502)
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        r = await client.post(f"{base_url}/prompt", json=payload)
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:500]}
        if r.status_code >= 400:
            return {"ok": False, "status": r.status_code, "error": body}

        prompt_id = body.get("prompt_id")
        if not wait or not prompt_id:
            return {"ok": True, "prompt_id": prompt_id, "queued": True}

        pid_str = str(prompt_id)
        if active_prompt_ids is not None:
            active_prompt_ids.add(pid_str)
        try:
            # Poll /history/{prompt_id} until finished (up to 180s)
            for _ in range(180):
                await asyncio.sleep(1.0)
                hr = await client.get(f"{base_url}/history/{pid_str}")
                if hr.status_code == 200:
                    hdata = hr.json()
                    if pid_str in hdata:
                        item = hdata[pid_str]
                        status = item.get("status") or {}
                        outputs = item.get("outputs") or {}
                        return {
                            "ok": status.get("status_str") != "error",
                            "prompt_id": pid_str,
                            "status": status,
                            "outputs": outputs,
                        }
            return {"ok": True, "prompt_id": pid_str, "status": "still_running"}
        finally:
            if active_prompt_ids is not None:
                active_prompt_ids.discard(pid_str)


def _get_comfy_dir(kind: str) -> str:
    try:
        import folder_paths  # type: ignore

        if kind == "output":
            return os.path.abspath(folder_paths.get_output_directory())
        if kind == "temp":
            return os.path.abspath(folder_paths.get_temp_directory())
        return os.path.abspath(folder_paths.get_input_directory())
    except Exception:
        return os.path.abspath(kind)


def _safe_asset_path(folder: str, filename: str, subfolder: str = "") -> str | None:
    base = _get_comfy_dir(folder)
    parts = [p for p in (subfolder.strip("/\\"), filename.lstrip("/\\")) if p]
    if not parts:
        return None
    full = os.path.abspath(os.path.join(base, *parts))
    if not _is_within_dir(base, full) or not os.path.isfile(full):
        return None
    return full


def _collect_output_images(outputs: dict[str, Any]) -> list[dict[str, str]]:
    from urllib.parse import urlencode

    found: list[dict[str, str]] = []
    if not isinstance(outputs, dict):
        return found
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        for key in ("images", "gifs"):
            for item in node_out.get(key) or []:
                if not isinstance(item, dict) or not item.get("filename"):
                    continue
                fname = str(item["filename"])
                sub = str(item.get("subfolder") or "")
                ftype = str(item.get("type") or "output")
                qs = urlencode({"filename": fname, "subfolder": sub, "type": ftype})
                found.append(
                    {
                        "filename": fname,
                        "subfolder": sub,
                        "type": ftype,
                        "view_url": f"/view?{qs}",
                    }
                )
    return found


def _read_output_images_b64(images: list[dict[str, str]]) -> list[dict[str, str]]:
    import base64
    import mimetypes

    out: list[dict[str, str]] = []
    for img in images:
        path = _safe_asset_path(img.get("type") or "output", img["filename"], img.get("subfolder") or "")
        if not path:
            continue
        try:
            if os.path.getsize(path) > 4 * 1024 * 1024:
                continue
            with open(path, "rb") as f:
                raw = f.read()
            mtype = mimetypes.guess_type(path)[0] or "image/png"
            if not mtype.startswith("image/"):
                continue
            out.append({"media_type": mtype, "data": base64.b64encode(raw).decode("ascii")})
        except Exception:
            continue
    return out


def _read_text_asset(filename: str) -> dict[str, Any]:
    path = _safe_asset_path("input", filename)
    if not path:
        return {"error": f"File {filename!r} not found in input directory"}
    try:
        max_bytes = 24 * 1024
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            raw = f.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        return {
            "filename": filename,
            "size_bytes": size,
            "truncated": size > max_bytes,
            "content": text,
        }
    except Exception as e:
        return {"error": str(e)}


async def _probe_media_asset(
    filename: str,
    *,
    folder: str = "input",
    extract_frame_sec: float | None = None,
) -> tuple[dict[str, Any], dict[str, str] | None]:
    import base64
    import shutil

    path = _safe_asset_path(folder, filename)
    if not path:
        return {"error": f"Media file {filename!r} not found in {folder} directory"}, None

    info: dict[str, Any] = {"filename": filename, "size_bytes": os.path.getsize(path)}
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            proc = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            if proc.returncode == 0 and stdout:
                pdata = json.loads(stdout.decode("utf-8", errors="replace"))
                fmt = pdata.get("format") or {}
                info["duration_sec"] = fmt.get("duration")
                info["format_name"] = fmt.get("format_name")
                info["streams"] = [
                    {
                        "codec_type": s.get("codec_type"),
                        "codec_name": s.get("codec_name"),
                        "width": s.get("width"),
                        "height": s.get("height"),
                        "r_frame_rate": s.get("r_frame_rate"),
                    }
                    for s in (pdata.get("streams") or [])
                ]
        except Exception as e:
            info["ffprobe_warning"] = str(e)
    else:
        info["ffprobe_warning"] = "ffprobe not found in PATH"

    inspect_img: dict[str, str] | None = None
    if extract_frame_sec is not None:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            try:
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg,
                    "-ss", str(max(0.0, float(extract_frame_sec))),
                    "-i", path,
                    "-frames:v", "1",
                    "-f", "image2pipe",
                    "-vcodec", "mjpeg",
                    "-",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
                if proc.returncode == 0 and stdout and len(stdout) <= 4 * 1024 * 1024:
                    inspect_img = {
                        "media_type": "image/jpeg",
                        "data": base64.b64encode(stdout).decode("ascii"),
                    }
                    info["frame_extracted"] = True
            except Exception as e:
                info["frame_error"] = str(e)
        else:
            info["frame_error"] = "ffmpeg not found in PATH"

    return info, inspect_img
