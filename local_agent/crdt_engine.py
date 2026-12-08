"""Yjs CRDT workflow document engine compatible with @comfyorg/comfy-multi-player v5.

Uses pycrdt (Yjs Rust binding) so every update_b64 frame emitted over WebSocket
is natively applied by ComfyUI's liveGraphApplier.ts in real time.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from pycrdt import Array, Doc, Map

SCHEMA_VERSION = 5
DOC_PROTOCOL_VERSION = 1
OPAQUE_WIDGETS_KEY = "__widgets_opaque"
WIDGET_FORM_KEY = "__widgets_form"
NODE_INCARNATION_KEY = "__incarnation"
LEGACY_NODE_INCARNATION = "0"

NON_META_KEYS = {"nodes", "links", "definitions", "_applied_ops", "_widget_stamps"}
RESERVED_META_KEYS = {"schema_version", "catalog_version"}


def _encode_b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode_b64(data: str) -> bytes:
    return base64.b64decode(data)


def _id_str(val: Any) -> str:
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val)


def _id_val(val: Any) -> int | str:
    if isinstance(val, float) and val.is_integer():
        return int(val)
    return val


def _is_widget_input(spec: Any) -> bool:
    """Return True if a ComfyUI object_info input spec renders as a widget."""
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    first = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if opts.get("forceInput"):
        return False
    if isinstance(first, list):
        # COMBO widget
        return True
    if isinstance(first, str) and first in ("INT", "FLOAT", "STRING", "BOOLEAN", "COMBO", "COMFY_DYNAMICCOMBO_V3"):
        return True
    return False


def widget_order_from_object_info(node_type: str, object_info: dict[str, Any] | None) -> list[str] | None:
    """Derive ComfyUI's positional widgets_values order for a node class."""
    if not object_info or node_type not in object_info:
        return None
    info = object_info[node_type]
    inp = info.get("input") or {}
    order: list[str] = []
    for section in ("required", "optional"):
        sec = inp.get(section) or {}
        if not isinstance(sec, dict):
            continue
        for name, spec in sec.items():
            if not _is_widget_input(spec):
                continue
            order.append(name)
            # ComfyUI automatically appends a 'control_after_generate' widget
            # right after seed/noise_seed INT widgets (unless disabled).
            opts = spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 and isinstance(spec[1], dict) else {}
            if (
                isinstance(spec, (list, tuple))
                and spec
                and spec[0] == "INT"
                and (opts.get("control_after_generate") or name in ("seed", "noise_seed"))
            ):
                if opts.get("control_after_generate") is not False:
                    order.append("control_after_generate")
    return order


def default_widget_values_from_object_info(node_type: str, object_info: dict[str, Any] | None) -> dict[str, Any]:
    """Return default {widget_name: value} for a newly created node."""
    if not object_info or node_type not in object_info:
        return {}
    info = object_info[node_type]
    inp = info.get("input") or {}
    values: dict[str, Any] = {}
    for section in ("required", "optional"):
        sec = inp.get(section) or {}
        if not isinstance(sec, dict):
            continue
        for name, spec in sec.items():
            if not _is_widget_input(spec):
                continue
            first = spec[0]
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if isinstance(first, list):
                default_val = opts.get("default")
                values[name] = default_val if default_val is not None else (first[0] if first else "")
            elif first == "INT":
                default_val = opts.get("default")
                values[name] = int(default_val) if default_val is not None else 0
                if opts.get("control_after_generate") or name in ("seed", "noise_seed"):
                    if opts.get("control_after_generate") is not False:
                        values["control_after_generate"] = "randomize"
            elif first == "FLOAT":
                default_val = opts.get("default")
                values[name] = float(default_val) if default_val is not None else 0.0
            elif first == "BOOLEAN":
                values[name] = bool(opts.get("default", False))
            elif first == "STRING":
                default_val = opts.get("default")
                values[name] = str(default_val) if default_val is not None else ""
            else:
                default_val = opts.get("default")
                values[name] = default_val if default_val is not None else ""
    return values


def slots_from_object_info(node_type: str, object_info: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build default LiteGraph inputs & outputs arrays from object_info."""
    if not object_info or node_type not in object_info:
        return [], []
    info = object_info[node_type]
    inputs: list[dict[str, Any]] = []
    inp = info.get("input") or {}
    for section in ("required", "optional"):
        sec = inp.get(section) or {}
        if not isinstance(sec, dict):
            continue
        for name, spec in sec.items():
            if not isinstance(spec, (list, tuple)) or not spec:
                continue
            if _is_widget_input(spec):
                continue
            slot_type = spec[0] if isinstance(spec[0], str) else "*"
            inputs.append({"name": name, "type": slot_type, "link": None})

    outputs: list[dict[str, Any]] = []
    out_types = info.get("output") or []
    out_names = info.get("output_name") or out_types
    for idx, otype in enumerate(out_types):
        oname = out_names[idx] if idx < len(out_names) else str(otype)
        outputs.append({"name": str(oname), "type": str(otype), "links": []})
    return inputs, outputs


def _to_plain(val: Any) -> Any:
    if isinstance(val, Map):
        return {k: _to_plain(v) for k, v in val.items()}
    if isinstance(val, Array):
        return [_to_plain(v) for v in val]
    return copy.deepcopy(val)


def _create_node_ymap(node: dict[str, Any], object_info: dict[str, Any] | None) -> Map:
    data: dict[str, Any] = {}
    node_type = str(node.get("type", ""))
    widget_order = widget_order_from_object_info(node_type, object_info)

    # Prefer explicit widgets_values_named (ComfyUI >=0.37 includes exact V3 / dynamic-combo keys)
    named_widgets = node.get("widgets_values_named")
    if isinstance(named_widgets, dict) and named_widgets:
        data["widgets"] = Map({str(wk): copy.deepcopy(wv) for wk, wv in named_widgets.items()})

    # Derive fallback widget order from node.inputs[].widget.name (handles COMFY_DYNAMICCOMBO_V3 & custom nodes)
    slot_widget_order: list[str] = []
    if isinstance(node.get("inputs"), list):
        for slot in node["inputs"]:
            if isinstance(slot, dict) and isinstance(slot.get("widget"), dict) and slot["widget"].get("name"):
                slot_widget_order.append(str(slot["widget"]["name"]))
    effective_order = slot_widget_order if (slot_widget_order and (not widget_order or len(slot_widget_order) > len(widget_order))) else widget_order

    # Preserve explicit widgets_values_form (schema v5 Amendment A24)
    wform = node.get("widgets_values_form")
    if isinstance(wform, dict) and isinstance(wform.get("order"), list) and wform["order"]:
        data[WIDGET_FORM_KEY] = {
            "shape": "object" if isinstance(node.get("widgets_values"), dict) else "array",
            "order": [str(x) for x in wform["order"]],
        }
        if not effective_order:
            effective_order = [str(x) for x in wform["order"]]

    for k, v in node.items():
        if k in (OPAQUE_WIDGETS_KEY, "widgets", NODE_INCARNATION_KEY, WIDGET_FORM_KEY, "widgets_values_form", "widgets_values_named"):
            continue
        if k == "widgets_values":
            if "widgets" in data:
                continue
            if isinstance(v, dict):
                data["widgets"] = Map({str(wk): copy.deepcopy(wv) for wk, wv in v.items()})
            elif isinstance(v, list):
                if effective_order is None:
                    if v:
                        data[OPAQUE_WIDGETS_KEY] = copy.deepcopy(v)
                    else:
                        data["widgets"] = Map()
                else:
                    wdict = {
                        (effective_order[idx] if idx < len(effective_order) else f"_extra_{idx}"): copy.deepcopy(wv)
                        for idx, wv in enumerate(v)
                    }
                    data["widgets"] = Map(wdict)
        elif k == "flags" and isinstance(v, dict):
            data["flags"] = Map({str(fk): copy.deepcopy(fv) for fk, fv in v.items()})
        elif k in ("inputs", "outputs") and isinstance(v, list):
            slot_maps = []
            for slot in v:
                if not isinstance(slot, dict):
                    continue
                sdata: dict[str, Any] = {}
                for sk, sv in slot.items():
                    if sk == "links" and isinstance(sv, list):
                        sdata["links"] = Array(copy.deepcopy(sv))
                    else:
                        sdata[str(sk)] = copy.deepcopy(sv)
                slot_maps.append(Map(sdata))
            data[k] = Array(slot_maps)
        else:
            data[k] = copy.deepcopy(v)

    if "widgets" not in data and OPAQUE_WIDGETS_KEY not in data:
        data["widgets"] = Map()
    if "flags" not in data:
        data["flags"] = Map()
    data[NODE_INCARNATION_KEY] = LEGACY_NODE_INCARNATION
    return Map(data)


@dataclass
class DocState:
    workflow_id: str
    doc: Doc = field(default_factory=Doc)
    seq: int = 0
    lineage_seq: int = 1
    seeded: bool = False
    user_node_ids: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._init_roots()

    def _init_roots(self) -> None:
        self.meta: Map = self.doc.get("meta", type=Map)
        self.nodes: Map = self.doc.get("nodes", type=Map)
        self.links: Map = self.doc.get("links", type=Map)
        self.definitions: Map = self.doc.get("definitions", type=Map)
        self.applied: Map = self.doc.get("__applied", type=Map)
        self.stamps: Map = self.doc.get("__stamps", type=Map)
        self.link_state: Map = self.doc.get("__link_state", type=Map)

    def reset_doc(self, bump_lineage: bool = True) -> None:
        self.doc = Doc()
        self._init_roots()
        if bump_lineage:
            self.lineage_seq += 1
        self.seq = 0
        self.seeded = False


class CrdtWorkflowManager:
    """Manages Y.Docs for all active workflows and produces wire-compatible doc frames."""

    def __init__(self, object_info_provider: Callable[[], dict[str, Any]]) -> None:
        self._get_object_info = object_info_provider
        self._docs: dict[str, DocState] = {}
        self._lock = threading.RLock()

    def get_or_create(self, workflow_id: str) -> DocState:
        with self._lock:
            state = self._docs.get(workflow_id)
            if state is None:
                state = DocState(workflow_id=workflow_id)
                self._docs[workflow_id] = state
            return state

    def mint_from_workflow(
        self,
        workflow_id: str,
        workflow: dict[str, Any],
        *,
        bump_lineage: bool = False,
        mark_user_nodes: bool = True,
    ) -> tuple[DocState, bytes]:
        with self._lock:
            state = self.get_or_create(workflow_id)
            if state.seeded and bump_lineage:
                state.reset_doc(bump_lineage=True)
            else:
                state.reset_doc(bump_lineage=False)

            object_info = self._get_object_info()
            with state.doc.transaction():
                state.meta["schema_version"] = SCHEMA_VERSION
                state.meta["catalog_version"] = ""
                for k, v in workflow.items():
                    if k in NON_META_KEYS or k in RESERVED_META_KEYS or k.startswith("__"):
                        continue
                    state.meta[k] = copy.deepcopy(v)

                max_nid = int(workflow.get("last_node_id") or 0)
                max_lid = int(workflow.get("last_link_id") or 0)

                user_ids: set[str] = set()
                for node in workflow.get("nodes") or []:
                    if not isinstance(node, dict) or "id" not in node:
                        continue
                    nid_str = str(node["id"])
                    if isinstance(node["id"], int) and node["id"] > max_nid:
                        max_nid = node["id"]
                    state.nodes[nid_str] = _create_node_ymap(node, object_info)
                    if mark_user_nodes:
                        user_ids.add(nid_str)

                for ln in workflow.get("links") or []:
                    if not isinstance(ln, list) or len(ln) < 6:
                        continue
                    lid = ln[0]
                    if isinstance(lid, int) and lid > max_lid:
                        max_lid = lid
                    state.links[str(lid)] = copy.deepcopy(ln)

                state.meta["last_node_id"] = max_nid
                state.meta["last_link_id"] = max_lid
                if mark_user_nodes:
                    state.user_node_ids = user_ids

                # Import subgraph definitions if present
                defs_in = workflow.get("definitions")
                if isinstance(defs_in, dict) and isinstance(defs_in.get("subgraphs"), list):
                    for sg in defs_in["subgraphs"]:
                        if not isinstance(sg, dict) or not sg.get("id"):
                            continue
                        sg_nodes_map: dict[str, Any] = {}
                        for sn in sg.get("nodes") or []:
                            if isinstance(sn, dict) and "id" in sn:
                                sg_nodes_map[_id_str(sn["id"])] = _create_node_ymap(sn, object_info)
                        sg_links_map: dict[str, Any] = {}
                        for sl in sg.get("links") or []:
                            if isinstance(sl, list) and len(sl) >= 6:
                                sg_links_map[_id_str(sl[0])] = copy.deepcopy(sl)
                        sg_data = {
                            k: copy.deepcopy(v)
                            for k, v in sg.items()
                            if k not in ("nodes", "links")
                        }
                        sg_data["nodes"] = Map(sg_nodes_map)
                        sg_data["links"] = Map(sg_links_map)
                        state.definitions[str(sg["id"])] = Map(sg_data)

            state.seq = max(1, state.seq + 1)
            state.seeded = True
            return state, state.doc.get_update()

    def ensure_seeded(self, workflow_id: str, draft_workflow: dict[str, Any] | None = None) -> tuple[DocState, bytes | None]:
        with self._lock:
            state = self.get_or_create(workflow_id)
            if state.seeded:
                return state, None
            wf = draft_workflow if isinstance(draft_workflow, dict) else {"nodes": [], "links": [], "last_node_id": 0, "last_link_id": 0}
            state, upd = self.mint_from_workflow(workflow_id, wf, bump_lineage=False, mark_user_nodes=True)
            return state, upd

    # ------------------------------------------------------------------
    # Client -> Server CRDT frame handlers
    # ------------------------------------------------------------------
    def handle_subscribe(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        workflow_id = str(data.get("workflow_id") or "")
        if not workflow_id:
            return []
        known_lineage = int(data.get("known_lineage_seq") or 0)
        sv_b64 = data.get("state_vector_b64")

        with self._lock:
            state = self.get_or_create(workflow_id)
            if not state.seeded:
                # Immediately mint a valid schema v5 baseline so the frontend never stalls
                # waiting for a catch-up doc_update frame (avoids "此工作流无法同步" timeout).
                state, upd = self.mint_from_workflow(
                    workflow_id,
                    {"nodes": [], "links": [], "last_node_id": 0, "last_link_id": 0},
                    bump_lineage=False,
                    mark_user_nodes=False,
                )
                return [
                    {
                        "type": "doc_subscribed",
                        "data": {
                            "v": DOC_PROTOCOL_VERSION,
                            "workflow_id": workflow_id,
                            "ok": True,
                            "seq": state.seq,
                            "lineage_seq": state.lineage_seq,
                        },
                    },
                    {
                        "type": "doc_update",
                        "data": {
                            "v": DOC_PROTOCOL_VERSION,
                            "workflow_id": workflow_id,
                            "seq": state.seq,
                            "lineage_seq": state.lineage_seq,
                            "update_b64": _encode_b64(upd),
                        },
                    },
                ]

            frames: list[dict[str, Any]] = [
                {
                    "type": "doc_subscribed",
                    "data": {
                        "v": DOC_PROTOCOL_VERSION,
                        "workflow_id": workflow_id,
                        "ok": True,
                        "seq": state.seq,
                        "lineage_seq": state.lineage_seq,
                    },
                }
            ]
            if known_lineage != state.lineage_seq or not sv_b64:
                upd = state.doc.get_update()
            else:
                try:
                    upd = state.doc.get_update(_decode_b64(str(sv_b64)))
                except Exception:
                    upd = state.doc.get_update()

            if upd:
                frames.append(
                    {
                        "type": "doc_update",
                        "data": {
                            "v": DOC_PROTOCOL_VERSION,
                            "workflow_id": workflow_id,
                            "seq": state.seq,
                            "lineage_seq": state.lineage_seq,
                            "update_b64": _encode_b64(upd),
                        },
                    }
                )
            return frames

    def handle_reseed(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        workflow_id = str(data.get("workflow_id") or "")
        workflow = data.get("workflow")
        if not workflow_id or not isinstance(workflow, dict):
            return [
                {
                    "type": "doc_reseed_result",
                    "data": {
                        "v": DOC_PROTOCOL_VERSION,
                        "workflow_id": workflow_id or "unknown",
                        "ok": False,
                        "code": "invalid_payload",
                        "message": "workflow payload must be an object",
                    },
                }
            ]

        state, upd = self.mint_from_workflow(workflow_id, workflow, bump_lineage=True, mark_user_nodes=True)
        return [
            {
                "type": "doc_reseed_result",
                "data": {
                    "v": DOC_PROTOCOL_VERSION,
                    "workflow_id": workflow_id,
                    "ok": True,
                    "seq": state.seq,
                    "lineage_seq": state.lineage_seq,
                    "outcome": "seeded",
                },
            },
            {
                "type": "doc_update",
                "data": {
                    "v": DOC_PROTOCOL_VERSION,
                    "workflow_id": workflow_id,
                    "seq": state.seq,
                    "lineage_seq": state.lineage_seq,
                    "update_b64": _encode_b64(upd),
                    "actor": "system:mint",
                },
            },
        ]

    def handle_doc_ops(self, data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Apply client-submitted doc_ops (user edits on canvas) to the server Y.Doc."""
        workflow_id = str(data.get("workflow_id") or "")
        ops = data.get("ops") or []
        if not workflow_id or not isinstance(ops, list):
            return (
                {
                    "type": "doc_ops_result",
                    "data": {
                        "v": DOC_PROTOCOL_VERSION,
                        "workflow_id": workflow_id or "unknown",
                        "ok": False,
                        "applied": [],
                        "skipped": [],
                        "code": "invalid_payload",
                        "message": "invalid doc_ops payload",
                    },
                },
                None,
            )

        with self._lock:
            state, _ = self.ensure_seeded(workflow_id)
            before_sv = state.doc.get_state()
            applied: list[str] = []
            skipped: list[str] = []
            actor = "human:local-user:canvas"

            for op in ops:
                if not isinstance(op, dict):
                    continue
                op_id = str(op.get("op_id") or uuid.uuid4())
                if op.get("actor"):
                    actor = str(op["actor"])
                if op_id in state.applied:
                    skipped.append(op_id)
                    continue
                try:
                    self._apply_single_op_unlocked(state, op, op_id, mark_user=True)
                    applied.append(op_id)
                except Exception:
                    # Best-effort: skip incompatible client op without breaking sync
                    skipped.append(op_id)

            update_frame: dict[str, Any] | None = None
            if applied:
                state.seq += 1
                upd = state.doc.get_update(before_sv)
                if upd:
                    update_frame = {
                        "type": "doc_update",
                        "data": {
                            "v": DOC_PROTOCOL_VERSION,
                            "workflow_id": workflow_id,
                            "seq": state.seq,
                            "lineage_seq": state.lineage_seq,
                            "update_b64": _encode_b64(upd),
                            "actor": actor,
                            "op_ids": applied,
                        },
                    }

            result_frame = {
                "type": "doc_ops_result",
                "data": {
                    "v": DOC_PROTOCOL_VERSION,
                    "workflow_id": workflow_id,
                    "ok": True,
                    "seq": state.seq,
                    "applied": applied,
                    "skipped": skipped,
                },
            }
            return result_frame, update_frame

    def _apply_single_op_unlocked(self, state: DocState, op: dict[str, Any], op_id: str, *, mark_user: bool) -> None:
        kind = op.get("op") or op.get("kind") or ""
        # Only load object_info when actually needed (avoids scanning all ComfyUI nodes on every edit)
        object_info = self._get_object_info() if kind == "add_node" else None
        with state.doc.transaction():
            if kind == "add_node":
                node = op.get("node") or {}
                if isinstance(node, dict) and "id" in node:
                    nid = str(node["id"])
                    state.nodes[nid] = _create_node_ymap(node, object_info)
                    if isinstance(node["id"], int) and node["id"] > int(state.meta.get("last_node_id") or 0):
                        state.meta["last_node_id"] = node["id"]
                    if mark_user:
                        state.user_node_ids.add(nid)
            elif kind == "delete_node":
                nid = str(op.get("node_id") or "")
                if nid in state.nodes:
                    del state.nodes[nid]
                state.user_node_ids.discard(nid)
                for lid in list(state.links.keys()):
                    ln = state.links[lid]
                    if isinstance(ln, list) and len(ln) >= 5 and (_id_str(ln[1]) == nid or _id_str(ln[3]) == nid):
                        self._remove_link_unlocked(state, lid)
            elif kind == "set_widget":
                nid = str(op.get("node_id") or "")
                wname = str(op.get("widget") or op.get("name") or "")
                if nid in state.nodes and wname:
                    nmap = state.nodes[nid]
                    wmap = nmap.get("widgets")
                    if not isinstance(wmap, Map):
                        wmap = Map()
                        nmap["widgets"] = wmap
                    wmap[wname] = copy.deepcopy(op.get("value"))
            elif kind == "set_node_field":
                nid = str(op.get("node_id") or "")
                fld = str(op.get("field") or "")
                val = op.get("value")
                if nid in state.nodes and fld:
                    nmap = state.nodes[nid]
                    if fld.startswith("flags."):
                        fmap = nmap.get("flags")
                        if not isinstance(fmap, Map):
                            fmap = Map()
                            nmap["flags"] = fmap
                        fmap[fld.split(".", 1)[1]] = copy.deepcopy(val)
                    else:
                        nmap[fld] = copy.deepcopy(val)
            elif kind == "connect":
                link = op.get("link")
                if not (isinstance(link, list) and len(link) >= 6):
                    # Official @comfyorg/comfy-multi-player wire format:
                    # {op: "connect", link_id, from_node, from_slot, to_node, to_slot, link_type, grow?}
                    lid = op.get("link_id")
                    f_node = op.get("from_node")
                    f_slot = op.get("from_slot")
                    t_node = op.get("to_node")
                    t_slot = op.get("to_slot")
                    ltype = op.get("link_type") or "*"
                    grow = op.get("grow")
                    if t_slot is None and isinstance(grow, dict) and t_node is not None and str(t_node) in state.nodes:
                        tnmap = state.nodes[str(t_node)]
                        ins = tnmap.get("inputs")
                        if not isinstance(ins, Array):
                            ins = Array()
                            tnmap["inputs"] = ins
                        gname = str(grow.get("name") or "input")
                        gtype = str(grow.get("type") or ltype)
                        found_idx = None
                        for i, sm in enumerate(ins):
                            if isinstance(sm, Map) and str(sm.get("name") or "") == gname:
                                found_idx = i
                                break
                        if found_idx is None:
                            sdata: dict[str, Any] = {"name": gname, "type": gtype, "link": None}
                            if grow.get("widget"):
                                sdata["widget"] = {"name": str(grow["widget"])}
                            ins.append(Map(sdata))
                            found_idx = len(ins) - 1
                        t_slot = found_idx
                    if lid is not None and f_node is not None and f_slot is not None and t_node is not None and t_slot is not None:
                        link = [lid, f_node, int(f_slot), t_node, int(t_slot), ltype]
                if isinstance(link, list) and len(link) >= 6:
                    self._add_link_unlocked(state, link)
            elif kind == "disconnect":
                lid = str(op.get("link_id") or "")
                if lid and lid in state.links:
                    self._remove_link_unlocked(state, lid)
                elif op.get("to_node") is not None and op.get("to_slot") is not None:
                    t_str = _id_str(op["to_node"])
                    t_slot_i = int(op["to_slot"])
                    for existing_lid in list(state.links.keys()):
                        ex = state.links[existing_lid]
                        if isinstance(ex, list) and len(ex) >= 5 and _id_str(ex[3]) == t_str and int(ex[4]) == t_slot_i:
                            self._remove_link_unlocked(state, existing_lid)
            elif kind == "clear":
                for k in list(state.nodes.keys()):
                    del state.nodes[k]
                for k in list(state.links.keys()):
                    del state.links[k]
                if "groups" in state.meta:
                    state.meta["groups"] = []
                state.user_node_ids.clear()

            state.applied[op_id] = "1"

    def _add_link_unlocked(self, state: DocState, link: list[Any]) -> None:
        lid, from_id, from_slot, to_id, to_slot, slot_type = link[:6]
        lid_val = _id_val(lid)
        from_val = _id_val(from_id)
        to_val = _id_val(to_id)
        from_slot_i = int(from_slot)
        to_slot_i = int(to_slot)
        lid_str = _id_str(lid_val)
        from_str, to_str = _id_str(from_val), _id_str(to_val)

        # Remove any existing link into the same destination input slot
        for existing_lid in list(state.links.keys()):
            ex = state.links[existing_lid]
            if isinstance(ex, list) and len(ex) >= 5 and _id_str(ex[3]) == to_str and int(ex[4]) == to_slot_i:
                self._remove_link_unlocked(state, existing_lid)

        state.links[lid_str] = [lid_val, from_val, from_slot_i, to_val, to_slot_i, slot_type]
        if isinstance(lid_val, int) and lid_val > int(state.meta.get("last_link_id") or 0):
            state.meta["last_link_id"] = lid_val

        if from_str in state.nodes:
            outs = state.nodes[from_str].get("outputs")
            if isinstance(outs, Array) and 0 <= from_slot_i < len(outs):
                smap = outs[from_slot_i]
                if isinstance(smap, Map):
                    raw_links = _to_plain(smap.get("links")) or []
                    cur_links = [_id_val(x) for x in raw_links]
                    if lid_val not in cur_links:
                        cur_links.append(lid_val)
                        smap["links"] = Array(cur_links)

        if to_str in state.nodes:
            ins = state.nodes[to_str].get("inputs")
            if isinstance(ins, Array) and 0 <= to_slot_i < len(ins):
                smap = ins[to_slot_i]
                if isinstance(smap, Map):
                    smap["link"] = lid_val

    def _remove_link_unlocked(self, state: DocState, lid_str: str) -> None:
        if lid_str not in state.links:
            return
        ln = state.links[lid_str]
        del state.links[lid_str]
        if not isinstance(ln, list) or len(ln) < 5:
            return
        _, from_id, from_slot, to_id, to_slot = ln[:5]
        from_str, to_str = _id_str(from_id), _id_str(to_id)
        if from_str in state.nodes:
            outs = state.nodes[from_str].get("outputs")
            if isinstance(outs, Array) and 0 <= int(from_slot) < len(outs):
                smap = outs[int(from_slot)]
                if isinstance(smap, Map):
                    raw_links = _to_plain(smap.get("links")) or []
                    cur_links = [_id_val(x) for x in raw_links if _id_str(x) != lid_str]
                    smap["links"] = Array(cur_links)
        if to_str in state.nodes:
            ins = state.nodes[to_str].get("inputs")
            if isinstance(ins, Array) and 0 <= int(to_slot) < len(ins):
                smap = ins[int(to_slot)]
                if isinstance(smap, Map) and _id_str(smap.get("link")) == lid_str:
                    smap["link"] = None

    # ------------------------------------------------------------------
    # High-level Agent Graph Mutation APIs (return doc_update wire frame)
    # ------------------------------------------------------------------
    def _wrap_agent_mutation(
        self,
        workflow_id: str,
        fn: Callable[[DocState, dict[str, Any]], Any],
        *,
        need_object_info: bool = True,
        actor: str = "agent:local:turn",
    ) -> tuple[Any, dict[str, Any], str]:
        with self._lock:
            state, _ = self.ensure_seeded(workflow_id)
            before_sv = state.doc.get_state()
            op_id = f"op_{uuid.uuid4().hex[:12]}"
            object_info = self._get_object_info() if need_object_info else {}
            with state.doc.transaction():
                result = fn(state, object_info)
                state.applied[op_id] = "1"
            state.seq += 1
            upd = state.doc.get_update(before_sv)
            frame = {
                "type": "doc_update",
                "data": {
                    "v": DOC_PROTOCOL_VERSION,
                    "workflow_id": workflow_id,
                    "seq": state.seq,
                    "lineage_seq": state.lineage_seq,
                    "update_b64": _encode_b64(upd),
                    "actor": actor,
                    "op_ids": [op_id],
                },
            }
            return result, frame, op_id

    def agent_add_node(
        self,
        workflow_id: str,
        node_type: str,
        *,
        pos: list[float] | None = None,
        title: str | None = None,
        widgets: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, object_info: dict[str, Any]) -> dict[str, Any]:
            next_id = int(state.meta.get("last_node_id") or 0) + 1
            while str(next_id) in state.nodes:
                next_id += 1
            state.meta["last_node_id"] = next_id

            inputs, outputs = slots_from_object_info(node_type, object_info)
            defaults = default_widget_values_from_object_info(node_type, object_info)
            if widgets:
                defaults.update(widgets)

            if isinstance(pos, (list, tuple)) and len(pos) >= 2:
                pos_xy = [float(pos[0]), float(pos[1])]
            else:
                # Auto-place to the right of existing nodes
                count = len(state.nodes)
                pos_xy = [100 + (count % 4) * 340, 100 + (count // 4) * 280]

            node_payload: dict[str, Any] = {
                "id": next_id,
                "type": node_type,
                "pos": pos_xy,
                "size": [300, 160],
                "flags": {},
                "order": len(state.nodes),
                "mode": 0,
                "inputs": inputs,
                "outputs": outputs,
                "properties": {"Node name for S&R": node_type},
                "widgets_values": defaults,
            }
            if title:
                node_payload["title"] = title
            state.nodes[str(next_id)] = _create_node_ymap(node_payload, object_info)
            return {
                "node_id": next_id,
                "type": node_type,
                "inputs": [s["name"] for s in inputs],
                "outputs": [f"{i}:{s['name']}({s['type']})" for i, s in enumerate(outputs)],
                "widgets": defaults,
            }

        return self._wrap_agent_mutation(workflow_id, _do)

    def agent_connect(
        self,
        workflow_id: str,
        from_node_id: int | str,
        from_slot: int | str,
        to_node_id: int | str,
        to_slot: int | str,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, object_info: dict[str, Any]) -> dict[str, Any]:
            f_str, t_str = str(from_node_id), str(to_node_id)
            if f_str not in state.nodes:
                raise ValueError(f"source node {f_str} not found")
            if t_str not in state.nodes:
                raise ValueError(f"target node {t_str} not found")

            f_node = state.nodes[f_str]
            t_node = state.nodes[t_str]
            f_outs = f_node.get("outputs")
            t_ins = t_node.get("inputs")

            # Resolve output slot by index or name
            f_idx = self._resolve_slot_index(f_outs, from_slot)
            if f_idx is None:
                raise ValueError(f"output slot {from_slot!r} not found on node {f_str}")
            t_idx = self._resolve_slot_index(t_ins, to_slot)
            if t_idx is None:
                # Allow connecting into a widget input by converting it into an input slot if present in object_info
                t_type = str(t_node.get("type") or "")
                t_idx = self._ensure_input_slot(t_node, str(to_slot), t_type, object_info)
                if t_idx is None:
                    raise ValueError(f"input slot {to_slot!r} not found on node {t_str}")
                t_ins = t_node.get("inputs")

            slot_type = str(f_outs[f_idx].get("type") or "*")
            next_lid = int(state.meta.get("last_link_id") or 0) + 1
            while str(next_lid) in state.links:
                next_lid += 1
            state.meta["last_link_id"] = next_lid

            f_id_val = _id_val(f_node.get("id", from_node_id))
            t_id_val = _id_val(t_node.get("id", to_node_id))
            link = [next_lid, f_id_val, f_idx, t_id_val, t_idx, slot_type]
            self._add_link_unlocked(state, link)
            return {"link_id": next_lid, "link": link}

        return self._wrap_agent_mutation(workflow_id, _do)

    @staticmethod
    def _resolve_slot_index(slots: Any, ref: int | str) -> int | None:
        if not isinstance(slots, Array):
            return None
        if isinstance(ref, int):
            return ref if 0 <= ref < len(slots) else None
        if isinstance(ref, str) and ref.isdigit():
            idx = int(ref)
            if 0 <= idx < len(slots):
                return idx
        ref_lower = str(ref).lower()
        for i, smap in enumerate(slots):
            if isinstance(smap, Map) and str(smap.get("name") or "").lower() == ref_lower:
                return i
        return None

    @staticmethod
    def _ensure_input_slot(t_node: Map, slot_name: str, node_type: str, object_info: dict[str, Any]) -> int | None:
        info = object_info.get(node_type) or {}
        inp = info.get("input") or {}
        for section in ("required", "optional"):
            sec = inp.get(section) or {}
            if slot_name in sec:
                spec = sec[slot_name]
                stype = spec[0] if isinstance(spec, (list, tuple)) and spec and isinstance(spec[0], str) else "*"
                ins = t_node.get("inputs")
                if not isinstance(ins, Array):
                    ins = Array()
                    t_node["inputs"] = ins
                smap = Map({
                    "name": slot_name,
                    "type": stype,
                    "link": None,
                    "widget": {"name": slot_name},
                })
                ins.append(smap)
                return len(ins) - 1
        return None

    def agent_disconnect(self, workflow_id: str, link_id: int | str) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            lid_str = str(link_id)
            if lid_str not in state.links:
                raise ValueError(f"link {lid_str} not found")
            self._remove_link_unlocked(state, lid_str)
            return {"removed_link_id": lid_str}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_set_widget(
        self,
        workflow_id: str,
        node_id: int | str,
        widget_name: str,
        value: Any,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            nid = str(node_id)
            if nid not in state.nodes:
                raise ValueError(f"node {nid} not found")
            nmap = state.nodes[nid]
            wmap = nmap.get("widgets")
            if not isinstance(wmap, Map):
                wmap = Map()
                nmap["widgets"] = wmap
            wmap[widget_name] = copy.deepcopy(value)
            return {"node_id": nid, "widget": widget_name, "value": value}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_set_node_field(
        self,
        workflow_id: str,
        node_id: int | str,
        field_name: str,
        value: Any,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        allowed = {"title", "mode", "color", "bgcolor", "flags.collapsed", "flags.pinned"}
        if field_name not in allowed:
            raise ValueError(f"field {field_name!r} not in allowed fields {sorted(allowed)}")

        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            nid = str(node_id)
            if nid not in state.nodes:
                raise ValueError(f"node {nid} not found")
            nmap = state.nodes[nid]
            if field_name.startswith("flags."):
                fmap = nmap.get("flags")
                if not isinstance(fmap, Map):
                    fmap = Map()
                    nmap["flags"] = fmap
                fmap[field_name.split(".", 1)[1]] = copy.deepcopy(value)
            else:
                nmap[field_name] = copy.deepcopy(value)
            return {"node_id": nid, "field": field_name, "value": value}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_delete_nodes(self, workflow_id: str, node_ids: list[int | str]) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            removed: list[str] = []
            for raw_id in node_ids:
                nid = str(raw_id)
                if nid in state.nodes:
                    del state.nodes[nid]
                    removed.append(nid)
                state.user_node_ids.discard(nid)
                for lid in list(state.links.keys()):
                    ln = state.links[lid]
                    if isinstance(ln, list) and len(ln) >= 5 and (_id_str(ln[1]) == nid or _id_str(ln[3]) == nid):
                        self._remove_link_unlocked(state, lid)
            return {"removed_nodes": removed}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_clear(self, workflow_id: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            for k in list(state.nodes.keys()):
                del state.nodes[k]
            for k in list(state.links.keys()):
                del state.links[k]
            if "groups" in state.meta:
                state.meta["groups"] = []
            state.user_node_ids.clear()
            return {"cleared": True}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_add_group(
        self,
        workflow_id: str,
        title: str,
        bounding: list[float],
        *,
        color: str = "#3f789e",
        font_size: int = 24,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        if not isinstance(bounding, list) or len(bounding) != 4:
            raise ValueError("bounding must be [x, y, width, height]")

        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            groups = _to_plain(state.meta.get("groups")) if "groups" in state.meta else []
            if not isinstance(groups, list):
                groups = []
            gid = max((int(g.get("id") or 0) for g in groups if isinstance(g, dict)), default=0) + 1
            grp = {
                "id": gid,
                "title": title,
                "bounding": [float(x) for x in bounding],
                "color": color,
                "font_size": int(font_size),
                "flags": {},
            }
            groups.append(grp)
            state.meta["groups"] = groups
            return grp

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_delete_group(self, workflow_id: str, group_id_or_title: int | str) -> tuple[dict[str, Any], dict[str, Any], str]:
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            groups = _to_plain(state.meta.get("groups")) if "groups" in state.meta else []
            if not isinstance(groups, list):
                groups = []
            target = str(group_id_or_title)
            kept = [
                g for g in groups
                if not (isinstance(g, dict) and (_id_str(g.get("id")) == target or str(g.get("title") or "") == target))
            ]
            removed = len(groups) - len(kept)
            state.meta["groups"] = kept
            return {"removed_groups": removed}

        return self._wrap_agent_mutation(workflow_id, _do, need_object_info=False)

    def agent_insert_workflow(
        self,
        workflow_id: str,
        workflow_fragment: dict[str, Any],
        *,
        offset_x: float | None = None,
        offset_y: float = 0.0,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """Merge a workflow JSON fragment into the current canvas with remapped IDs (non-destructive)."""
        def _do(state: DocState, object_info: dict[str, Any]) -> dict[str, Any]:
            # Compute non-overlapping horizontal offset if not specified
            dx = offset_x
            if dx is None:
                max_right = 0.0
                for nmap in state.nodes.values():
                    if isinstance(nmap, Map):
                        pos = _to_plain(nmap.get("pos")) or [0, 0]
                        size = _to_plain(nmap.get("size")) or [300, 160]
                        if isinstance(pos, list) and len(pos) >= 2:
                            w = float(size[0]) if isinstance(size, list) and size else 300.0
                            max_right = max(max_right, float(pos[0]) + w)
                dx = max_right + 120.0 if state.nodes else 0.0

            node_id_map: dict[str, int] = {}
            link_id_map: dict[str, int] = {}
            next_nid = int(state.meta.get("last_node_id") or 0)
            next_lid = int(state.meta.get("last_link_id") or 0)

            src_nodes = workflow_fragment.get("nodes") or []
            src_links = workflow_fragment.get("links") or []

            for n in src_nodes:
                if not isinstance(n, dict) or "id" not in n:
                    continue
                next_nid += 1
                while str(next_nid) in state.nodes:
                    next_nid += 1
                node_id_map[_id_str(n["id"])] = next_nid

            for ln in src_links:
                if not isinstance(ln, list) or len(ln) < 6:
                    continue
                next_lid += 1
                while str(next_lid) in state.links:
                    next_lid += 1
                link_id_map[_id_str(ln[0])] = next_lid

            added_nodes: list[int] = []
            for n in src_nodes:
                if not isinstance(n, dict) or "id" not in n:
                    continue
                cloned = copy.deepcopy(n)
                new_id = node_id_map[_id_str(n["id"])]
                cloned["id"] = new_id
                pos = cloned.get("pos")
                if isinstance(pos, list) and len(pos) >= 2:
                    cloned["pos"] = [float(pos[0]) + dx, float(pos[1]) + offset_y]
                for slot in cloned.get("inputs") or []:
                    if isinstance(slot, dict) and slot.get("link") is not None:
                        slot["link"] = link_id_map.get(_id_str(slot["link"]))
                for slot in cloned.get("outputs") or []:
                    if isinstance(slot, dict) and isinstance(slot.get("links"), list):
                        slot["links"] = [
                            link_id_map[_id_str(lref)]
                            for lref in slot["links"]
                            if _id_str(lref) in link_id_map
                        ]
                state.nodes[str(new_id)] = _create_node_ymap(cloned, object_info)
                added_nodes.append(new_id)

            added_links = 0
            for ln in src_links:
                if not isinstance(ln, list) or len(ln) < 6:
                    continue
                new_lid = link_id_map.get(_id_str(ln[0]))
                new_from = node_id_map.get(_id_str(ln[1]))
                new_to = node_id_map.get(_id_str(ln[3]))
                if new_lid is not None and new_from is not None and new_to is not None:
                    state.links[str(new_lid)] = [new_lid, new_from, int(ln[2]), new_to, int(ln[4]), ln[5]]
                    added_links += 1

            state.meta["last_node_id"] = next_nid
            state.meta["last_link_id"] = next_lid
            return {"inserted_nodes": added_nodes, "inserted_links": added_links}

        return self._wrap_agent_mutation(workflow_id, _do)

    def agent_edit_subgraph_widget(
        self,
        workflow_id: str,
        subgraph_id: str,
        node_id: int | str,
        widget_name: str,
        value: Any,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """Edit a widget value on a node inside a subgraph definition."""
        def _do(state: DocState, _: dict[str, Any]) -> dict[str, Any]:
            if subgraph_id not in state.definitions:
                raise ValueError(f"subgraph definition {subgraph_id!r} not found")
            sg = state.definitions[subgraph_id]
            if not isinstance(sg, Map):
                raise ValueError(f"subgraph {subgraph_id!r} is malformed")
            sg_nodes = sg.get("nodes")
            nid = _id_str(node_id)
            if not isinstance(sg_nodes, Map) or nid not in sg_nodes:
                raise ValueError(f"node {nid} not found inside subgraph {subgraph_id!r}")
            nmap = sg_nodes[nid]
            wmap = nmap.get("widgets")
            if not isinstance(wmap, Map):
                wmap = Map()
                nmap["widgets"] = wmap
            wmap[widget_name] = copy.deepcopy(value)
            return {"subgraph_id": subgraph_id, "node_id": nid, "widget": widget_name, "value": value}

        return self._wrap_agent_mutation(workflow_id, _do)

    # ------------------------------------------------------------------
    # Inspection & Prompt Compilation
    # ------------------------------------------------------------------
    def get_user_created_nodes(self, workflow_id: str, node_ids: list[int | str]) -> list[dict[str, str]]:
        with self._lock:
            state = self.get_or_create(workflow_id)
            out: list[dict[str, str]] = []
            for raw_id in node_ids:
                nid = str(raw_id)
                if nid in state.user_node_ids and nid in state.nodes:
                    nmap = state.nodes[nid]
                    entry: dict[str, str] = {"id": nid}
                    if nmap.get("type"):
                        entry["type"] = str(nmap["type"])
                    if nmap.get("title"):
                        entry["title"] = str(nmap["title"])
                    out.append(entry)
            return out

    def export_summary(
        self,
        workflow_id: str,
        *,
        node_ids: list[int | str] | None = None,
        compact: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            state = self.get_or_create(workflow_id)
            filter_set = {_id_str(x) for x in node_ids} if node_ids else None
            nodes_out: list[dict[str, Any]] = []
            for nid, nmap in state.nodes.items():
                if not isinstance(nmap, Map):
                    continue
                if filter_set is not None and nid not in filter_set:
                    continue
                widgets = _to_plain(nmap["widgets"]) if "widgets" in nmap else _to_plain(nmap.get(OPAQUE_WIDGETS_KEY))
                if compact and isinstance(widgets, dict):
                    widgets = {
                        wk: (f"{wv[:300]}... ({len(wv)} chars)" if isinstance(wv, str) and len(wv) > 300 else wv)
                        for wk, wv in widgets.items()
                    }
                raw_ins = _to_plain(nmap.get("inputs")) if "inputs" in nmap else []
                raw_outs = _to_plain(nmap.get("outputs")) if "outputs" in nmap else []
                slim_ins = [
                    {k: s[k] for k in ("name", "type", "link") if k in s and s[k] is not None}
                    for s in raw_ins
                    if isinstance(s, dict)
                ]
                slim_outs = [
                    {k: s[k] for k in ("name", "type", "links") if k in s and s[k]}
                    for s in raw_outs
                    if isinstance(s, dict)
                ]
                entry: dict[str, Any] = {
                    "id": _id_val(nmap.get("id", nid)),
                    "type": nmap.get("type"),
                }
                if nmap.get("title"):
                    entry["title"] = nmap.get("title")
                mode = int(nmap.get("mode") or 0)
                if mode:
                    entry["mode"] = mode
                if widgets:
                    entry["widgets"] = widgets
                if slim_ins:
                    entry["inputs"] = slim_ins
                if slim_outs:
                    entry["outputs"] = slim_outs
                nodes_out.append(entry)

            links_out: list[Any] = []
            for v in state.links.values():
                ln = _to_plain(v)
                if filter_set is not None and isinstance(ln, list) and len(ln) >= 5:
                    if _id_str(ln[1]) not in filter_set and _id_str(ln[3]) not in filter_set:
                        continue
                links_out.append(ln)

            out_summary: dict[str, Any] = {
                "workflow_id": workflow_id,
                "seq": state.seq,
                "total_nodes": len(state.nodes),
                "returned_nodes": len(nodes_out),
                "nodes": nodes_out,
                "links": links_out,
            }
            if "groups" in state.meta:
                groups = _to_plain(state.meta.get("groups"))
                if isinstance(groups, list) and groups:
                    out_summary["groups"] = groups
            if len(state.definitions) > 0:
                sg_list = []
                for sg_id, sg_map in state.definitions.items():
                    if isinstance(sg_map, Map):
                        sg_nodes = sg_map.get("nodes")
                        sg_list.append(
                            {
                                "id": sg_id,
                                "name": sg_map.get("name"),
                                "node_count": len(sg_nodes) if isinstance(sg_nodes, Map) else 0,
                            }
                        )
                if sg_list:
                    out_summary["subgraphs"] = sg_list
            return out_summary

    def graph_sha256(self, workflow_id: str) -> str:
        summary = self.export_summary(workflow_id)
        canonical = json.dumps(summary, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def build_api_prompt(self, workflow_id: str) -> dict[str, Any]:
        """Compile the current Y.Doc workflow graph into ComfyUI /prompt API format."""
        with self._lock:
            state = self.get_or_create(workflow_id)
            object_info = self._get_object_info()
            link_by_id: dict[str, list[Any]] = {}
            for lid, ln in state.links.items():
                if isinstance(ln, list) and len(ln) >= 5:
                    link_by_id[str(lid)] = ln

            def _resolve_upstream(origin_id: str, origin_slot: int, expected_type: str | None = None, visited: set[str] | None = None) -> tuple[bool, Any]:
                """Resolve virtual/bypassed nodes (Reroute, PrimitiveNode, mode==4) to a real [node_id, slot] or literal value."""
                seen = visited if visited is not None else set()
                if origin_id in seen or origin_id not in state.nodes:
                    return False, None
                seen.add(origin_id)
                onode = state.nodes[origin_id]
                if not isinstance(onode, Map):
                    return False, None
                otype = str(onode.get("type") or "")
                omode = int(onode.get("mode") or 0)
                if omode == 2:  # Muted
                    return False, None
                if otype == "PrimitiveNode":
                    wmap = onode.get("widgets")
                    if isinstance(wmap, Map) and len(wmap) > 0:
                        for wk, wv in wmap.items():
                            if wk != "control_after_generate":
                                return True, _to_plain(wv)
                    opaque = onode.get(OPAQUE_WIDGETS_KEY)
                    if isinstance(opaque, list) and opaque:
                        return True, _to_plain(opaque[0])
                    return False, None
                if otype == "Reroute" or omode == 4:
                    # Bypass / Reroute: forward matching input slot upstream
                    target_type = expected_type
                    if not target_type:
                        outs = onode.get("outputs")
                        if isinstance(outs, Array) and 0 <= origin_slot < len(outs) and isinstance(outs[origin_slot], Map):
                            target_type = str(outs[origin_slot].get("type") or "")
                    ins_arr = onode.get("inputs")
                    if isinstance(ins_arr, Array):
                        chosen_lid = None
                        first_lid = None
                        for sm in ins_arr:
                            if not isinstance(sm, Map) or sm.get("link") is None:
                                continue
                            lid_s = _id_str(sm.get("link"))
                            if lid_s not in link_by_id:
                                continue
                            if first_lid is None:
                                first_lid = lid_s
                            if target_type and str(sm.get("type") or "") == target_type:
                                chosen_lid = lid_s
                                break
                        chosen_lid = chosen_lid or first_lid
                        if chosen_lid:
                            up_ln = link_by_id[chosen_lid]
                            return _resolve_upstream(_id_str(up_ln[1]), int(up_ln[2]), target_type, seen)
                    return False, None
                if not otype or otype not in object_info:
                    return False, None
                return True, [origin_id, origin_slot]

            prompt: dict[str, Any] = {}
            for nid, nmap in state.nodes.items():
                if not isinstance(nmap, Map):
                    continue
                # mode 2 = NEVER (muted), mode 4 = BYPASS
                mode = int(nmap.get("mode") or 0)
                if mode in (2, 4):
                    continue
                node_type = str(nmap.get("type") or "")
                if not node_type or node_type not in object_info:
                    continue

                inputs_dict: dict[str, Any] = {}
                # 1. Start from widgets map
                wmap = nmap.get("widgets")
                if isinstance(wmap, Map):
                    for wk, wv in wmap.items():
                        if wk == "control_after_generate" or wk.startswith("_extra_"):
                            continue
                        inputs_dict[str(wk)] = _to_plain(wv)

                # 2. Override with connected links (resolving Reroute, PrimitiveNode, and Bypassed nodes)
                ins = nmap.get("inputs")
                if isinstance(ins, Array):
                    for smap in ins:
                        if not isinstance(smap, Map):
                            continue
                        lid = smap.get("link")
                        sname = str(smap.get("name") or "")
                        stype = str(smap.get("type") or "") or None
                        if lid is not None and sname and _id_str(lid) in link_by_id:
                            ln = link_by_id[_id_str(lid)]
                            ok_up, resolved = _resolve_upstream(_id_str(ln[1]), int(ln[2]), stype)
                            if ok_up:
                                inputs_dict[sname] = resolved

                prompt[str(nid)] = {
                    "class_type": node_type,
                    "inputs": inputs_dict,
                }
            return prompt
