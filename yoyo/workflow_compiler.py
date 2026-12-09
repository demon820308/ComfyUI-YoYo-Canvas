"""Pure-Python ComfyUI UI-JSON -> API Prompt compiler & semantic port/output analyzer."""

from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

_OBJECT_INFO_CACHE: dict[str, Any] = {"data": None, "count": -1, "ts": 0.0}
_OBJECT_INFO_TTL_SEC = 30.0

_SEED_MODES = frozenset({"fixed", "increment", "decrement", "randomize"})
_UI_ONLY_WIDGET_KEYS = frozenset(
    {
        "videopreview",
        "upload",
        "choose file to upload",
        "choose video to upload",
        "choose audio to upload",
        "choose image to upload",
        "audioUI",
        "control_after_generate",
        "Update inputs",
    }
)
_REROUTE_CLASSES = frozenset({"Reroute", "Reroute (rgthree)"})
_EXTRA_VIRTUAL_CLASSES = frozenset(
    {
        "Fast Groups Bypasser (rgthree)",
        "Fast Groups Muter (rgthree)",
        "Fast Actions Button (rgthree)",
        "Bookmark (rgthree)",
        "VHS_SelectLatest",
    }
)
_FRONTEND_IMPLICIT_CLASSES = frozenset(
    {"Anything Everywhere", "Anything Everywhere3", "Anything Everywhere?", "Prompts Everywhere", "Seed Everywhere"}
)
_SET_NODE_CLASSES = frozenset({"SetNode", "easy setNode"})
_GET_NODE_CLASSES = frozenset({"GetNode", "easy getNode"})
_WIDGET_IO_TYPES = frozenset(
    {
        "INT",
        "FLOAT",
        "STRING",
        "BOOLEAN",
        "COMBO",
        "COMFY_DYNAMICCOMBO_V3",
        "COMFY_DYNAMICGROUP_V3",
        "COLOR",
        "COLORS",
        "BOUNDING_BOX",
        "BOUNDING_BOXES",
        "CURVE",
        "RANGE",
        "VIDEO_EDIT",
        "RESOLUTION_PREVIEW",
        "IMAGECOMPARE",
        "ARRAY",
        "DICT",
        "HISTOGRAM",
        "CHART",
        "PAINTER",
        "COMPOSITOR",
        "MARKDOWN",
        "TEXTAREA",
        "GALLERIA",
        "LIGHT_INFO_PREVIEW",
    }
)
_SYSTEM_HIDDEN_TYPES = frozenset(
    {
        "PROMPT",
        "DYNPROMPT",
        "EXTRA_PNGINFO",
        "UNIQUE_ID",
        "AUTH_TOKEN_COMFY_ORG",
        "API_KEY_COMFY_ORG",
        "COMFY_USAGE_SOURCE",
        "EXECUTION_LIST",
    }
)
_PURE_VALUE_CLASSES = frozenset(
    {
        "PrimitiveNode",
        "PrimitiveString",
        "PrimitiveStringMultiline",
        "PrimitiveInt",
        "PrimitiveFloat",
        "PrimitiveBoolean",
        "TextInput_",
        "DF_Text_Box",
        "CR Prompt Text",
        "CR Text",
        "Float",
        "easy seed",
    }
)
_COMMENT_NODE_CLASSES = frozenset(
    {"Note", "MarkdownNote", "孤海注释", "AUSBOSS_NODES_WorkflowNote", "Note (rgthree)"}
)
_SAVE_IMAGE_CLASSES = frozenset({"SaveImage", "SaveImageAdvanced", "AUSBOSS_NODES_SaveImage", "SaveAnimatedWEBP", "SaveAnimatedPNG"})
_PREVIEW_IMAGE_CLASSES = frozenset({"PreviewImage", "ImageCompare", "Image Comparer (rgthree)"})
_SAVE_VIDEO_CLASSES = frozenset({"SaveVideo", "VHS_VideoCombine"})
_SAVE_AUDIO_CLASSES = frozenset({"SaveAudio", "SaveAudioMP3", "SaveAudioOpus"})
_PREVIEW_AUDIO_CLASSES = frozenset({"PreviewAudio"})
_PREVIEW_TEXT_CLASSES = frozenset({"PreviewAny", "easy showAnything", "GoohaiDisplayAny"})

_IMAGE_UPLOAD_CLASSES = frozenset({"LoadImage", "LoadImageGoohai", "LoadImageMask"})
_VIDEO_UPLOAD_CLASSES = frozenset({"LoadVideo", "VHS_LoadVideo"})
_AUDIO_UPLOAD_CLASSES = frozenset({"LoadAudio"})


def get_local_object_info() -> dict[str, Any]:
    """Read ComfyUI's live registered node definitions directly in-process (TTL cached)."""
    try:
        import nodes  # type: ignore

        # Guard against test environments where custom_nodes/ComfyUI-YoYo-Canvas/nodes.py is imported as `nodes`
        if not hasattr(nodes, "NODE_CLASS_MAPPINGS") or "KSampler" not in nodes.NODE_CLASS_MAPPINGS:
            return {}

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
                if hasattr(cls, "GET_NODE_INFO_V1"):
                    out[name] = cls.GET_NODE_INFO_V1()
                    continue
                input_types = cls.INPUT_TYPES() if hasattr(cls, "INPUT_TYPES") else {}
                ret_types = list(getattr(cls, "RETURN_TYPES", ()))
                out[name] = {
                    "input": input_types,
                    "input_order": {
                        k: list(v.keys()) for k, v in input_types.items() if isinstance(v, dict)
                    }
                    if isinstance(input_types, dict)
                    else {},
                    "is_input_list": bool(getattr(cls, "INPUT_IS_LIST", False)),
                    "output": ret_types,
                    "output_is_list": list(getattr(cls, "OUTPUT_IS_LIST", [False] * len(ret_types))),
                    "output_name": list(getattr(cls, "RETURN_NAMES", ret_types)),
                    "name": name,
                    "display_name": nodes.NODE_DISPLAY_NAME_MAPPINGS.get(name, name),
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


def is_api_prompt(data: Any) -> bool:
    if not isinstance(data, dict) or not data:
        return False
    if "nodes" in data and isinstance(data["nodes"], list):
        return False
    return all(isinstance(v, dict) and isinstance(v.get("class_type"), str) for v in data.values())


def is_ui_workflow(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("nodes"), list)


def _spec_opts(spec: Any) -> dict[str, Any]:
    if isinstance(spec, (list, tuple)) and len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1]
    return {}


def _is_widget_input(spec: Any) -> bool:
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    first = spec[0]
    opts = _spec_opts(spec)
    if opts.get("forceInput") or opts.get("defaultInput"):
        return False
    if isinstance(first, list):
        return True
    if isinstance(opts.get("widgetType"), str):
        return True
    return isinstance(first, str) and first in _WIDGET_IO_TYPES


def _iter_ordered_specs(
    node_info: dict[str, Any],
    raw_input: dict[str, Any] | None = None,
) -> list[tuple[str, Any, str]]:
    """Return [(name, spec, category)] following ComfyUI input_order when available."""
    inp = raw_input if raw_input is not None else (node_info.get("input") or {})
    if not isinstance(inp, dict):
        return []
    order_map = node_info.get("input_order") if raw_input is None else None
    out: list[tuple[str, Any, str]] = []
    for sec_name in ("required", "optional"):
        sec = inp.get(sec_name)
        if not isinstance(sec, dict):
            continue
        seen: set[str] = set()
        if isinstance(order_map, dict) and isinstance(order_map.get(sec_name), list):
            for k in order_map[sec_name]:
                if k in sec and k not in seen:
                    out.append((str(k), sec[k], sec_name))
                    seen.add(str(k))
        for k, v in sec.items():
            if str(k) not in seen:
                out.append((str(k), v, sec_name))
    return out


def _expand_class_inputs(
    raw_input: dict[str, Any],
    live_inputs: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Pure-Python equivalent of comfy_api.latest._io.get_finalized_class_inputs."""
    req_out: dict[str, Any] = {}
    opt_out: dict[str, Any] = {}
    hidden_raw = raw_input.get("hidden") if isinstance(raw_input.get("hidden"), dict) else {}

    def _walk(curr: dict[str, Any], prefix: str) -> None:
        for sec_name in ("required", "optional"):
            sec = curr.get(sec_name)
            if not isinstance(sec, dict):
                continue
            target_sec = req_out if sec_name == "required" else opt_out
            for k, spec in sec.items():
                if not isinstance(spec, (list, tuple)) or not spec:
                    continue
                io_type = spec[0]
                opts = _spec_opts(spec)
                full_id = f"{prefix}.{k}" if prefix else str(k)
                if io_type == "COMFY_DYNAMICCOMBO_V3":
                    target_sec[full_id] = spec
                    sel_key = live_inputs.get(full_id)
                    for opt in opts.get("options") or []:
                        if isinstance(opt, dict) and opt.get("key") == sel_key:
                            if isinstance(opt.get("inputs"), dict):
                                _walk(opt["inputs"], full_id)
                            break
                elif io_type == "COMFY_AUTOGROW_V3":
                    tpl = opts.get("template") or {}
                    tpl_inp = tpl.get("input") or {}
                    tpl_spec = None
                    tpl_req = True
                    for t_sec in ("required", "optional"):
                        d = tpl_inp.get(t_sec)
                        if isinstance(d, dict) and d:
                            tpl_spec = next(iter(d.values()))
                            tpl_req = t_sec == "required"
                            break
                    if tpl_spec is None:
                        continue
                    min_cnt = int(tpl.get("min") or 0)
                    if "names" in tpl and isinstance(tpl["names"], list):
                        names = tpl["names"][:100]
                    else:
                        pfx = str(tpl.get("prefix") or "")
                        max_cnt = int(tpl.get("max") or 10)
                        names = [f"{pfx}{i}" for i in range(max_cnt)]
                    for i, cname in enumerate(names):
                        cid = f"{full_id}.{cname}"
                        if i < min_cnt and tpl_req:
                            req_out[cid] = tpl_spec
                        else:
                            opt_out[cid] = tpl_spec
                elif io_type == "COMFY_DYNAMICSLOT_V3":
                    target_sec[full_id] = spec
                    if full_id in live_inputs and isinstance(opts.get("inputs"), dict):
                        _walk(opts["inputs"], full_id)
                elif io_type == "COMFY_DYNAMICGROUP_V3":
                    tpl = opts.get("template") or {}
                    field_specs: dict[str, tuple[Any, str]] = {}
                    for cat in ("required", "optional"):
                        for fid, fspec in (tpl.get(cat) or {}).items():
                            field_specs[str(fid)] = (fspec, cat)
                    grp_pfx = full_id + "."
                    rows: set[int] = set()
                    for lk in live_inputs:
                        if lk.startswith(grp_pfx):
                            idx_s, sep, fid = lk[len(grp_pfx) :].partition(".")
                            if sep and idx_s.isascii() and idx_s.isdecimal() and fid in field_specs:
                                rows.add(int(idx_s))
                    for row in rows:
                        for fid, (fspec, cat) in field_specs.items():
                            (req_out if cat == "required" else opt_out)[f"{full_id}.{row}.{fid}"] = fspec
                else:
                    target_sec[full_id] = spec

    _walk(raw_input, "")
    return req_out, opt_out, hidden_raw


def _is_system_hidden_spec(spec: Any) -> bool:
    if isinstance(spec, (list, tuple)) and spec and isinstance(spec[0], str):
        return spec[0].upper() in _SYSTEM_HIDDEN_TYPES
    if isinstance(spec, str):
        return spec.upper() in _SYSTEM_HIDDEN_TYPES
    return False


def _widget_order_from_object_info(node_type: str, object_info: dict[str, Any]) -> list[str] | None:
    info = object_info.get(node_type)
    if not isinstance(info, dict):
        return None
    order: list[str] = []
    for name, spec, _ in _iter_ordered_specs(info):
        if not _is_widget_input(spec):
            continue
        order.append(name)
        opts = _spec_opts(spec)
        if (
            isinstance(spec, (list, tuple))
            and spec
            and (opts.get("control_after_generate") or (spec[0] == "INT" and name in ("seed", "noise_seed")))
            and opts.get("control_after_generate") is not False
        ):
            order.append("control_after_generate")
    return order


def _normalize_links_map(raw_links: Any) -> dict[str, tuple[str, int, str, int, str]]:
    """Return {link_id_str: (origin_id_str, origin_slot, target_id_str, target_slot, link_type)}."""
    out: dict[str, tuple[str, int, str, int, str]] = {}
    if not isinstance(raw_links, list):
        return out
    for ln in raw_links:
        if isinstance(ln, list) and len(ln) >= 5:
            lid = str(ln[0])
            out[lid] = (str(ln[1]), int(ln[2]), str(ln[3]), int(ln[4]), str(ln[5]) if len(ln) > 5 else "")
        elif isinstance(ln, dict) and "id" in ln:
            lid = str(ln["id"])
            out[lid] = (
                str(ln.get("origin_id", "")),
                int(ln.get("origin_slot", 0)),
                str(ln.get("target_id", "")),
                int(ln.get("target_slot", 0)),
                str(ln.get("type") or ""),
            )
    return out


def _has_control_after_generate(name: str, spec: Any) -> bool:
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    opts = _spec_opts(spec)
    if opts.get("control_after_generate") is False:
        return False
    return bool(opts.get("control_after_generate") or (spec[0] == "INT" and name in ("seed", "noise_seed", "种子值")))


def _has_upload_widget(spec: Any) -> bool:
    opts = _spec_opts(spec)
    return any(
        bool(opts.get(k))
        for k in ("image_upload", "video_upload", "audio_upload", "mesh_upload", "animated_image_upload", "file_upload")
    )


def _extract_widgets_for_node(node: dict[str, Any], object_info: dict[str, Any]) -> dict[str, Any]:
    named = node.get("widgets_values_named")
    if isinstance(named, dict) and named:
        out: dict[str, Any] = {}
        ctrl = named.get("control_after_generate")
        if isinstance(ctrl, str) and ctrl in _SEED_MODES:
            out["_seed_control"] = ctrl
        for k, v in named.items():
            ks = str(k)
            if ks not in _UI_ONLY_WIDGET_KEYS:
                out[ks] = copy.deepcopy(v)
        return out

    wv = node.get("widgets_values")
    if isinstance(wv, dict):
        out = {}
        ctrl = wv.get("control_after_generate")
        if isinstance(ctrl, str) and ctrl in _SEED_MODES:
            out["_seed_control"] = ctrl
        for k, v in wv.items():
            ks = str(k)
            if ks not in _UI_ONLY_WIDGET_KEYS:
                out[ks] = copy.deepcopy(v)
        return out

    if not isinstance(wv, list) or not wv:
        return {}

    ctype = str(node.get("type") or "")
    info = object_info.get(ctype) if object_info else None
    if isinstance(info, dict):
        result: dict[str, Any] = {}
        idx = 0

        def _consume_from_input_dict(raw_inp: dict[str, Any], prefix: str, use_order: bool) -> None:
            nonlocal idx
            ordered = _iter_ordered_specs(info, raw_inp) if use_order else _iter_ordered_specs({}, raw_inp)
            for name, spec, _ in ordered:
                if idx >= len(wv):
                    break
                if not isinstance(spec, (list, tuple)) or not spec:
                    continue
                io_type = spec[0]
                opts = _spec_opts(spec)
                full_name = f"{prefix}{name}"
                if io_type == "COMFY_DYNAMICCOMBO_V3":
                    val = copy.deepcopy(wv[idx])
                    idx += 1
                    dyn_opts = opts.get("options") or []
                    if isinstance(val, int) and not isinstance(val, bool) and 0 <= val < len(dyn_opts):
                        val = dyn_opts[val].get("key", val)
                    elif val is None and dyn_opts:
                        val = dyn_opts[0].get("key")
                    result[full_name] = val
                    for opt in dyn_opts:
                        if isinstance(opt, dict) and opt.get("key") == val and isinstance(opt.get("inputs"), dict):
                            _consume_from_input_dict(opt["inputs"], f"{full_name}.", False)
                            break
                elif io_type == "COMFY_DYNAMICGROUP_V3":
                    row_count = wv[idx] if isinstance(wv[idx], int) and not isinstance(wv[idx], bool) else 0
                    idx += 1
                    tpl = opts.get("template") or {}
                    for r in range(max(0, row_count)):
                        _consume_from_input_dict(tpl, f"{full_name}.{r}.", False)
                elif _is_widget_input(spec):
                    # Frontend sets widget.serialize = false on IMAGECOMPARE; it is not stored in wv
                    if io_type == "IMAGECOMPARE":
                        continue
                    result[full_name] = copy.deepcopy(wv[idx])
                    idx += 1
                    if _has_control_after_generate(name, spec) and idx < len(wv) and wv[idx] in _SEED_MODES:
                        result["_seed_control"] = wv[idx]
                        idx += 1
                    if _has_upload_widget(spec) and idx < len(wv) and isinstance(wv[idx], str) and wv[idx] in ("image", "audio", "video", "mesh", "file"):
                        idx += 1

        _consume_from_input_dict(info.get("input") or {}, "", True)
        return result

    # Fallback when node is absent from object_info (e.g. PrimitiveNode or offline object_info={})
    slot_widgets: list[str] = []
    for slot in node.get("inputs") or []:
        if isinstance(slot, dict) and isinstance(slot.get("widget"), dict) and slot["widget"].get("name"):
            slot_widgets.append(str(slot["widget"]["name"]))

    result = {}
    if slot_widgets:
        idx = 0
        for wname in slot_widgets:
            if idx >= len(wv):
                break
            if wname in ("upload", "choose file to upload", "choose video to upload", "choose audio to upload") and isinstance(wv[idx], str) and wv[idx] in ("image", "audio", "video", "mesh", "file"):
                idx += 1
                continue
            result[wname] = copy.deepcopy(wv[idx])
            idx += 1
            if wname in ("seed", "noise_seed", "种子值") and idx < len(wv) and wv[idx] in _SEED_MODES:
                result["_seed_control"] = wv[idx]
                idx += 1
        return result

    for i, val in enumerate(wv):
        if i == 1 and ctype == "PrimitiveNode" and isinstance(val, str) and val in _SEED_MODES:
            result["_seed_control"] = val
            continue
        result[f"_pos_{i}"] = copy.deepcopy(val)
    return result


def _is_slot_type_compatible(source_type: str, target_type: str) -> bool:
    """Match ComfyUI validation semantics for bypass slot routing."""
    if not source_type or not target_type:
        return True
    if source_type in ("*", "COMFY_MATCHTYPE_V3") or target_type in ("*", "COMFY_MATCHTYPE_V3"):
        return True
    if source_type == target_type:
        return True
    src_parts = {s.strip() for s in source_type.split(",") if s.strip()}
    tgt_parts = {t.strip() for t in target_type.split(",") if t.strip()}
    return bool(src_parts & tgt_parts)


def _flatten_ui_graph(
    ui_graph: dict[str, Any],
    object_info: dict[str, Any],
    *,
    unbypass_ids: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Flatten subgraphs into a single flat node dict {node_id: normalized_node} with resolved links."""
    subgraphs_by_id: dict[str, dict[str, Any]] = {}

    def _collect_subgraphs(root_obj: dict[str, Any]) -> None:
        sgs = (root_obj.get("definitions") or {}).get("subgraphs") or []
        for sg in sgs:
            if isinstance(sg, dict) and sg.get("id"):
                sid = str(sg["id"])
                if sid not in subgraphs_by_id:
                    subgraphs_by_id[sid] = sg
                    _collect_subgraphs(sg)

    _collect_subgraphs(ui_graph)

    flat_nodes: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    unbypass = set(unbypass_ids) if unbypass_ids else set()

    def _expand_graph(
        graph_obj: dict[str, Any],
        prefix: str,
        outer_input_sources: dict[int, tuple[str, int]],
        outer_widget_overrides: dict[str, Any],
        inherited_mode: int,
    ) -> dict[int, tuple[str, int]]:
        """Expand graph_obj recursively and return {output_slot_idx: (flat_node_id, slot_idx)}."""
        links_map = _normalize_links_map(graph_obj.get("links"))
        nodes_list = graph_obj.get("nodes") or []

        local_nodes_by_id: dict[str, dict[str, Any]] = {}
        for raw_n in nodes_list:
            if not isinstance(raw_n, dict) or raw_n.get("id") is None:
                continue
            raw_nid = str(raw_n["id"])
            local_nodes_by_id[raw_nid] = raw_n

        # When a bypassed input node is explicitly unbypassed, also unbypass its downstream mode=4 chain (e.g. Resize)
        if unbypass:
            queue = [nid for nid in local_nodes_by_id if f"{prefix}{nid}" in unbypass]
            while queue:
                cur_id = queue.pop()
                for src_id, _ss, dst_id, _ds, _lt in links_map.values():
                    if src_id != cur_id or dst_id not in local_nodes_by_id:
                        continue
                    dst_flat = f"{prefix}{dst_id}"
                    if dst_flat not in unbypass and int(local_nodes_by_id[dst_id].get("mode") or 0) == 4:
                        unbypass.add(dst_flat)
                        queue.append(dst_id)

        def _resolve_local_source(orig_id: str, orig_slot: int) -> tuple[str, int] | None:
            if orig_id == "-10":
                return outer_input_sources.get(orig_slot)
            if orig_id in local_nodes_by_id:
                return (f"{prefix}{orig_id}", orig_slot)
            return None

        sg_outputs_cache: dict[str, dict[int, tuple[str, int]]] = {}
        expanding_stack: set[str] = set()

        def _ensure_node_expanded(raw_nid: str) -> None:
            if raw_nid in sg_outputs_cache or f"{prefix}{raw_nid}" in flat_nodes or raw_nid in expanding_stack:
                return
            raw_n = local_nodes_by_id.get(raw_nid)
            if not raw_n:
                return
            expanding_stack.add(raw_nid)
            ctype = str(raw_n.get("type") or "")
            flat_id = f"{prefix}{raw_nid}"
            node_mode = int(raw_n.get("mode") or 0)
            if inherited_mode in (2, 4) and node_mode == 0:
                node_mode = inherited_mode
            if flat_id in unbypass:
                node_mode = 0

            # Resolve all incoming links for this node's inputs
            resolved_inputs: list[dict[str, Any]] = []
            for slot in raw_n.get("inputs") or []:
                if not isinstance(slot, dict):
                    continue
                s_copy = copy.deepcopy(slot)
                lid = slot.get("link")
                up_ref: tuple[str, int] | None = None
                if lid is not None and str(lid) in links_map:
                    o_id, o_slot, _, _, _ = links_map[str(lid)]
                    if o_id in local_nodes_by_id and str(local_nodes_by_id[o_id].get("type") or "") in subgraphs_by_id:
                        _ensure_node_expanded(o_id)
                        up_ref = sg_outputs_cache.get(o_id, {}).get(o_slot)
                    else:
                        up_ref = _resolve_local_source(o_id, o_slot)
                s_copy["_resolved_source"] = up_ref
                resolved_inputs.append(s_copy)

            widgets = _extract_widgets_for_node(raw_n, object_info)
            # Apply outer subgraph widget overrides if this node is driven by subgraph inputNode (-10)
            sg_in_list = graph_obj.get("inputs") or []
            for slot_idx, s_copy in enumerate(resolved_inputs):
                wname = (s_copy.get("widget") or {}).get("name")
                if not wname or s_copy.get("_resolved_source") is not None:
                    continue
                link_id = s_copy.get("link")
                link_info = links_map.get(str(link_id)) if link_id is not None else None
                if not link_info:
                    continue
                o_id, o_slot, tgt_id, tgt_slot, _ = link_info
                if tgt_id == raw_nid and tgt_slot == slot_idx and o_id == "-10":
                    if 0 <= o_slot < len(sg_in_list):
                        sg_in_name = str(sg_in_list[o_slot].get("name") or "")
                        if sg_in_name in outer_widget_overrides and outer_widget_overrides[sg_in_name] is not None:
                            widgets[str(wname)] = copy.deepcopy(outer_widget_overrides[sg_in_name])

            if ctype in subgraphs_by_id:
                if node_mode == 4:
                    # Bypassed SubgraphNode passes through on its outer boundary slots
                    raw_outs = copy.deepcopy(raw_n.get("outputs") or [])
                    flat_nodes[flat_id] = {
                        "id": flat_id,
                        "class_type": ctype,
                        "title": str(raw_n.get("title") or ""),
                        "mode": node_mode,
                        "scope": prefix,
                        "inputs": resolved_inputs,
                        "outputs": raw_outs,
                        "widgets": widgets,
                    }
                    sg_outputs_cache[raw_nid] = {idx: (flat_id, idx) for idx in range(len(raw_outs))}
                else:
                    sg_def = subgraphs_by_id[ctype]
                    inner_in_sources: dict[int, tuple[str, int]] = {}
                    for s_idx, s_copy in enumerate(resolved_inputs):
                        if s_copy.get("_resolved_source") is not None:
                            inner_in_sources[s_idx] = s_copy["_resolved_source"]
                    sg_out = _expand_graph(
                        sg_def,
                        f"{flat_id}:",
                        inner_in_sources,
                        widgets,
                        node_mode,
                    )
                    sg_outputs_cache[raw_nid] = sg_out
            else:
                if ctype in _FRONTEND_IMPLICIT_CLASSES:
                    warnings.append(f"工作流包含前端隐式连线节点「{ctype}」")
                flat_nodes[flat_id] = {
                    "id": flat_id,
                    "class_type": ctype,
                    "title": str(raw_n.get("title") or ""),
                    "mode": node_mode,
                    "scope": prefix,
                    "inputs": resolved_inputs,
                    "outputs": copy.deepcopy(raw_n.get("outputs") or []),
                    "widgets": widgets,
                }
            expanding_stack.discard(raw_nid)

        for nid in list(local_nodes_by_id.keys()):
            _ensure_node_expanded(nid)

        # Resolve subgraph's outputNode (-20)
        out_map: dict[int, tuple[str, int]] = {}
        for lid, (orig_id, orig_slot, tgt_id, tgt_slot, _) in links_map.items():
            if tgt_id == "-20":
                if orig_id in sg_outputs_cache:
                    resolved = sg_outputs_cache[orig_id].get(orig_slot)
                else:
                    resolved = _resolve_local_source(orig_id, orig_slot)
                if resolved:
                    out_map[tgt_slot] = resolved
        return out_map

    _expand_graph(ui_graph, "", {}, {}, 0)
    return flat_nodes, warnings


def _allowed_widget_keys(
    req_spec: dict[str, Any],
    opt_spec: dict[str, Any],
    hidden_spec: dict[str, Any],
) -> set[str]:
    allowed: set[str] = set(req_spec.keys()) | set(opt_spec.keys())
    for hk, hspec in hidden_spec.items():
        if not _is_system_hidden_spec(hspec):
            allowed.add(str(hk))
    for spec in (*req_spec.values(), *opt_spec.values()):
        opts = _spec_opts(spec)
        formats = opts.get("formats")
        if isinstance(formats, dict):
            for entries in formats.values():
                if isinstance(entries, list):
                    for item in entries:
                        if isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
                            allowed.add(item[0])
    return allowed


def _normalize_combo_value(val: Any, spec: Any) -> Any:
    if not isinstance(spec, (list, tuple)) or not spec:
        return val
    opts = _spec_opts(spec)
    io_type = spec[0]
    combo_opts: list[Any] | None = None
    if isinstance(io_type, list):
        combo_opts = io_type
    elif io_type == "COMBO" and isinstance(opts.get("options"), list):
        combo_opts = opts["options"]
    elif io_type == "COMFY_DYNAMICCOMBO_V3" and isinstance(opts.get("options"), list):
        combo_opts = [o.get("key") for o in opts["options"] if isinstance(o, dict) and "key" in o]

    if val is None and "default" in opts:
        return copy.deepcopy(opts["default"])
    if combo_opts is not None:
        if isinstance(val, int) and not isinstance(val, bool) and val not in combo_opts:
            if "default" in opts and val == 0:
                return copy.deepcopy(opts["default"])
            if 0 <= val < len(combo_opts):
                return copy.deepcopy(combo_opts[val])
        elif isinstance(val, str) and val not in combo_opts:
            for sep in (" — ", " - "):
                if sep in val:
                    prefix_opt = val.split(sep, 1)[0].strip()
                    if prefix_opt in combo_opts:
                        return prefix_opt
    return val


def compile_ui_to_api(
    ui_graph: dict[str, Any],
    object_info: dict[str, Any] | None = None,
    *,
    unbypass_ids: set[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Compile a LiteGraph UI workflow JSON into ComfyUI /prompt API format."""
    if is_api_prompt(ui_graph):
        return copy.deepcopy(ui_graph), []
    if not is_ui_workflow(ui_graph):
        raise ValueError("无效的工作流 JSON：既不是 UI 格式也不是 API 格式")

    obj_info = object_info if object_info is not None else get_local_object_info()
    flat_nodes, warnings = _flatten_ui_graph(ui_graph, obj_info, unbypass_ids=unbypass_ids)

    # Index SetNode / easy setNode wireless variables per lexical subgraph scope
    set_sources: dict[tuple[str, str], tuple[str, int]] = {}
    for nid, node in flat_nodes.items():
        if node["class_type"] in _SET_NODE_CLASSES and node["mode"] != 2:
            var_name = ""
            for wk, v in node["widgets"].items():
                if (not wk.startswith("_") or wk == "_pos_0") and isinstance(v, str) and v.strip():
                    var_name = v.strip()
                    break
            if not var_name and node["title"]:
                var_name = node["title"].replace("Set_", "", 1).strip()
            for slot in node["inputs"]:
                if slot.get("_resolved_source") is not None and var_name:
                    set_sources[(str(node.get("scope") or ""), var_name)] = slot["_resolved_source"]
                    break

    def _lookup_set_source(scope: str, var_name: str) -> tuple[str, int] | None:
        cur = scope
        while True:
            if (cur, var_name) in set_sources:
                return set_sources[(cur, var_name)]
            if not cur:
                break
            cur = cur.rstrip(":").rpartition(":")[0]
            if cur:
                cur += ":"
        return None

    def _resolve_upstream(
        origin_id: str,
        origin_slot: int,
        expected_type: str | None = None,
        visited: set[str] | None = None,
    ) -> tuple[bool, Any]:
        seen = visited if visited is not None else set()
        if origin_id in seen or origin_id not in flat_nodes:
            return False, None
        seen = seen | {origin_id}
        onode = flat_nodes[origin_id]
        otype = onode["class_type"]
        omode = onode["mode"]
        if omode == 2:
            return False, None
        if otype == "PrimitiveNode":
            for wk, wv in onode["widgets"].items():
                if not wk.startswith("_") or wk == "_pos_0":
                    val = copy.deepcopy(wv)
                    return True, {"__value__": val} if isinstance(val, list) else val
            return False, None
        if otype in _SET_NODE_CLASSES:
            for slot in onode["inputs"]:
                src = slot.get("_resolved_source")
                if src is not None:
                    return _resolve_upstream(src[0], src[1], expected_type, seen)
            return False, None
        if otype in _GET_NODE_CLASSES:
            var_name = ""
            for wk, v in onode["widgets"].items():
                if (not wk.startswith("_") or wk == "_pos_0") and isinstance(v, str) and v.strip():
                    var_name = v.strip()
                    break
            if not var_name and onode["title"]:
                var_name = onode["title"].replace("Get_", "", 1).strip()
            src_ref = _lookup_set_source(str(onode.get("scope") or ""), var_name)
            if src_ref is not None:
                return _resolve_upstream(src_ref[0], src_ref[1], expected_type, seen)
            return False, None
        if otype in _REROUTE_CLASSES:
            for slot in onode["inputs"]:
                src = slot.get("_resolved_source")
                if src is not None:
                    return _resolve_upstream(src[0], src[1], expected_type, seen)
            return False, None
        if omode == 4:
            target_type = expected_type or ""
            if not target_type and 0 <= origin_slot < len(onode["outputs"]):
                target_type = str(onode["outputs"][origin_slot].get("type") or "")
            chosen: tuple[str, int] | None = None
            in_slots = onode["inputs"]
            if 0 <= origin_slot < len(in_slots):
                same_slot = in_slots[origin_slot]
                if same_slot.get("_resolved_source") is not None and _is_slot_type_compatible(
                    str(same_slot.get("type") or ""), target_type
                ):
                    chosen = same_slot["_resolved_source"]
            if chosen is None:
                for slot in in_slots:
                    src = slot.get("_resolved_source")
                    if src is not None and _is_slot_type_compatible(str(slot.get("type") or ""), target_type):
                        chosen = src
                        break
            if chosen:
                return _resolve_upstream(chosen[0], chosen[1], target_type or expected_type, seen)
            return False, None

        if obj_info and otype not in obj_info:
            return False, None
        return True, [origin_id, origin_slot]

    api_prompt: dict[str, Any] = {}
    virtual_types = _SET_NODE_CLASSES | _GET_NODE_CLASSES | _REROUTE_CLASSES | _COMMENT_NODE_CLASSES | _EXTRA_VIRTUAL_CLASSES | {"PrimitiveNode"}
    for nid, node in flat_nodes.items():
        if node["mode"] in (2, 4):
            continue
        ctype = node["class_type"]
        if ctype in virtual_types or ctype in _FRONTEND_IMPLICIT_CLASSES:
            continue
        if obj_info and ctype not in obj_info:
            warnings.append(f"节点「{ctype}」({nid}) 未在当前 ComfyUI 中注册，已跳过")
            continue

        node_input_spec = ((obj_info.get(ctype) or {}).get("input") or {}) if obj_info else {}
        # Normalize DynamicCombo selectors before expanding dynamic sub-inputs
        raw_widgets = {
            wk: wv
            for wk, wv in node["widgets"].items()
            if not wk.startswith("_") and wk not in _UI_ONLY_WIDGET_KEYS
        }
        if node_input_spec:
            for sec_name in ("required", "optional"):
                sec = node_input_spec.get(sec_name)
                if isinstance(sec, dict):
                    for dk, dspec in sec.items():
                        if isinstance(dspec, (list, tuple)) and dspec and dspec[0] == "COMFY_DYNAMICCOMBO_V3" and dk in raw_widgets:
                            raw_widgets[dk] = _normalize_combo_value(raw_widgets[dk], dspec)
            req_spec, opt_spec, hidden_spec = _expand_class_inputs(node_input_spec, raw_widgets)
            allowed_keys = _allowed_widget_keys(req_spec, opt_spec, hidden_spec)
        else:
            req_spec, opt_spec, hidden_spec = {}, {}, {}
            allowed_keys = None

        inputs_dict: dict[str, Any] = {}
        for wk, wv in raw_widgets.items():
            if allowed_keys is not None and wk not in allowed_keys:
                continue
            val = copy.deepcopy(wv)
            spec = req_spec.get(wk) or opt_spec.get(wk)
            val = _normalize_combo_value(val, spec)
            if isinstance(spec, (list, tuple)) and spec and spec[0] == "CURVE":
                if not (isinstance(val, dict) and "__type__" in val):
                    val = {"__type__": "CURVE", "__value__": val}
            elif isinstance(val, list):
                # ComfyUI reserves bare lists in API inputs for [node_id, slot_index] links;
                # list widget values (e.g. V3 io.Array / BranchNode.branch_names) must be wrapped.
                val = {"__value__": val}
            inputs_dict[wk] = val

        for slot in node["inputs"]:
            sname = str(slot.get("name") or "")
            stype = str(slot.get("type") or "") or None
            src = slot.get("_resolved_source")
            if src is not None and sname:
                ok_up, resolved = _resolve_upstream(src[0], src[1], stype)
                if ok_up:
                    inputs_dict[sname] = resolved

        # Synthesize required non-serialized UI widgets (e.g. IMAGECOMPARE) when omitted from widgets_values
        for rk, rspec in req_spec.items():
            if rk not in inputs_dict and isinstance(rspec, (list, tuple)) and rspec and rspec[0] == "IMAGECOMPARE":
                inputs_dict[rk] = {"__value__": ["", ""]}

        # Preserve seed randomization intent if UI explicitly set randomize
        seed_ctrl = node["widgets"].get("_seed_control")
        if seed_ctrl == "randomize":
            for skey in ("seed", "noise_seed", "种子值"):
                if skey in inputs_dict and not isinstance(inputs_dict[skey], list):
                    inputs_dict[f"__yoyo_randomize_{skey}"] = True

        api_prompt[nid] = {
            "class_type": ctype,
            "inputs": inputs_dict,
        }

    return api_prompt, warnings


def _check_input_file_exists(filename: Any) -> bool:
    if not isinstance(filename, str) or not filename.strip():
        return False
    clean = filename.strip()
    if clean.endswith(" [input]"):
        clean = clean[:-8].strip()
    try:
        import folder_paths  # type: ignore

        p = Path(folder_paths.get_annotated_filepath(clean))
        return p.is_file()
    except Exception:
        return (Path.cwd() / "input" / clean).is_file()


_DEFAULT_ASPECT_RATIOS = [
    "16:9 (Widescreen)",
    "9:16 (Portrait)",
    "1:1 (Square)",
    "4:3 (Standard)",
    "3:4 (Portrait Standard)",
    "3:2 (Photography)",
    "2:3 (Portrait Photo)",
    "21:9 (Ultrawide)",
]


def _trace_downstream_slots(api_prompt: dict[str, Any], start_nid: str, max_depth: int = 4) -> list[tuple[str, str, str]]:
    """Return [(target_nid, target_class, target_input_name)] reachable downstream from start_nid."""
    # Build reverse edge index: origin_nid -> [(target_nid, target_class, input_name)]
    adj: dict[str, list[tuple[str, str, str]]] = {}
    for tid, tnode in api_prompt.items():
        tcls = str(tnode.get("class_type") or "")
        for iname, ival in (tnode.get("inputs") or {}).items():
            if isinstance(ival, list) and len(ival) >= 2:
                adj.setdefault(str(ival[0]), []).append((tid, tcls, str(iname)))

    hits: list[tuple[str, str, str]] = []
    visited: set[str] = {start_nid}
    frontier = [start_nid]
    for _ in range(max_depth):
        next_frontier: list[str] = []
        for cur in frontier:
            for tid, tcls, iname in adj.get(cur, []):
                hits.append((tid, tcls, iname))
                if tid not in visited:
                    visited.add(tid)
                    next_frontier.append(tid)
        if not next_frontier:
            break
        frontier = next_frontier
    return hits


def _is_media_loader(ctype: str, inputs: dict[str, Any], object_info: dict[str, Any]) -> str | None:
    if ctype in _IMAGE_UPLOAD_CLASSES or ctype in ("YoYoLiteInputImage", "YoYoInputImage"):
        return "image"
    if ctype in _VIDEO_UPLOAD_CLASSES:
        return "video"
    if ctype in _AUDIO_UPLOAD_CLASSES:
        return "audio"
    if ctype in ("YoYoLiteInputMedia", "YoYoInputMedia"):
        return "media"
    spec = object_info.get(ctype) or {}
    inp_spec = spec.get("input") or {}
    for sec in ("required", "optional"):
        for k, v in (inp_spec.get(sec) or {}).items():
            opts = v[1] if isinstance(v, (list, tuple)) and len(v) > 1 and isinstance(v[1], dict) else {}
            if opts.get("image_upload"):
                return "image"
            if opts.get("video_upload"):
                return "video"
            if opts.get("audio_upload"):
                return "audio"
    if "LoadImage" in ctype and "image" in inputs:
        return "image"
    if "LoadVideo" in ctype and ("file" in inputs or "video" in inputs):
        return "video"
    if "LoadAudio" in ctype and "audio" in inputs:
        return "audio"
    return None


def _media_widget_key(ctype: str, inputs: dict[str, Any], media_kind: str) -> str:
    if media_kind == "image":
        return "image"
    if media_kind == "video":
        if "file" in inputs:
            return "file"
        if "video" in inputs:
            return "video"
        return "file"
    if media_kind == "audio":
        return "audio"
    return "path"


def _classify_text_role(nid: str, ctype: str, iname: str, title: str, api_prompt: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (role, default_label, advanced)."""
    lower_in = iname.lower()
    lower_title = title.lower()
    short_title = title if title and len(title) <= 18 and not title.lower().startswith("text encode") else ""
    if "system" in lower_in or "system" in lower_title or "系统" in title:
        return "system_prompt", short_title or "系统提示词", True
    if "negative" in lower_in or "neg" in lower_in or "负向" in title or "负面" in title or "反向" in title:
        return "negative_prompt", "负向提示词", False
    if lower_in in ("tags",):
        return "prompt", "风格标签 (tags)", False
    if lower_in in ("lyrics",):
        return "lyrics", "歌词 (lyrics)", False

    downstream = _trace_downstream_slots(api_prompt, nid, max_depth=4)
    for _tid, _tcls, tin in downstream:
        tin_l = tin.lower()
        if "negative" in tin_l:
            return "negative_prompt", "负向提示词", False
        if "system" in tin_l:
            return "system_prompt", short_title or "系统提示词", True
        if "positive" in tin_l or tin_l in ("prompt", "text", "user_prompt"):
            return "prompt", short_title or "正向提示词", False
    if "prompt" in lower_in or "positive" in lower_in or "提示" in title:
        return "prompt", short_title or "正向提示词", False
    return "text", short_title or iname, False


def _make_unique_name(base: str, used: set[str]) -> str:
    clean = base.strip() or "参数"
    if clean not in used:
        used.add(clean)
        return clean
    idx = 2
    while f"{clean} {idx}" in used:
        idx += 1
    cand = f"{clean} {idx}"
    used.add(cand)
    return cand


def _clean_numeric_value(val: Any) -> Any:
    """Eliminate IEEE-754 slider drift (e.g. 5.9999999999999964 -> 6, 0.30000000000000004 -> 0.3)."""
    if isinstance(val, bool) or not isinstance(val, float):
        return val
    if val != val or val in (float("inf"), float("-inf")):
        return val
    nearest_int = round(val)
    if abs(val - nearest_int) < 1e-6:
        return int(nearest_int)
    return round(val, 4)


def _extract_numeric_constraints(
    ctype: str, iname: str, obj_info: dict[str, Any], live_inputs: dict[str, Any] | None = None
) -> dict[str, int | float]:
    spec = obj_info.get(ctype) or {}
    inp_spec = spec.get("input") or {}
    req_spec, opt_spec, _ = _expand_class_inputs(inp_spec, live_inputs or {})
    for sec_map in (req_spec, opt_spec):
        field = sec_map.get(iname)
        if isinstance(field, (list, tuple)) and len(field) > 1 and isinstance(field[1], dict):
            opts = field[1]
            out: dict[str, int | float] = {}
            for key in ("step", "min", "max"):
                raw = opts.get(key)
                if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                    cleaned = _clean_numeric_value(raw)
                    # Ignore ComfyUI sentinel bounds (e.g. +/- 1e18)
                    if key in ("min", "max") and abs(float(cleaned)) >= 1e12:
                        continue
                    if key == "step" and float(cleaned) <= 0:
                        continue
                    out[key] = cleaned
            return out
    return {}


def validate_compiled_prompt(
    api_prompt: dict[str, Any],
    object_info: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Lightweight structural validator for compiled API prompts (reachable from output nodes)."""
    obj_info = object_info if object_info is not None else get_local_object_info()
    if not obj_info or not api_prompt:
        return []

    roots: list[str] = []
    for nid, node in api_prompt.items():
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "")
        if (obj_info.get(ctype) or {}).get("output_node"):
            roots.append(str(nid))
    if not roots:
        roots = [str(nid) for nid, n in api_prompt.items() if isinstance(n, dict)]

    reachable: set[str] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur in reachable or cur not in api_prompt:
            continue
        reachable.add(cur)
        node = api_prompt[cur]
        if not isinstance(node, dict):
            continue
        for val in (node.get("inputs") or {}).values():
            if isinstance(val, list) and len(val) == 2 and str(val[0]) in api_prompt:
                stack.append(str(val[0]))

    errors: list[dict[str, Any]] = []
    for nid in sorted(reachable, key=lambda x: (len(x), x)):
        node = api_prompt[nid]
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "")
        if ctype not in obj_info:
            errors.append({"node_id": nid, "class_type": ctype, "kind": "missing_node_type", "message": f"节点类型「{ctype}」({nid}) 未注册"})
            continue
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        req_spec, opt_spec, _ = _expand_class_inputs((obj_info[ctype] or {}).get("input") or {}, inputs)

        for rk in req_spec:
            if rk not in inputs:
                errors.append({"node_id": nid, "class_type": ctype, "kind": "missing_required_input", "input": rk, "message": f"节点「{ctype}」({nid}) 缺少必填输入「{rk}」"})

        for k, v in inputs.items():
            if str(k).startswith("__yoyo_"):
                continue
            spec = req_spec.get(k) or opt_spec.get(k)
            if isinstance(v, list) and len(v) == 2:
                src_id = str(v[0])
                src_slot = v[1]
                if src_id not in api_prompt:
                    errors.append({"node_id": nid, "class_type": ctype, "kind": "broken_link", "input": k, "message": f"节点「{ctype}」({nid}) 输入「{k}」上游节点 {src_id} 不存在"})
                    continue
                src_ctype = str((api_prompt[src_id] or {}).get("class_type") or "")
                src_outs = (obj_info.get(src_ctype) or {}).get("output") or []
                if isinstance(src_slot, int) and 0 <= src_slot < len(src_outs) and isinstance(spec, (list, tuple)) and spec:
                    tgt_type = spec[0] if isinstance(spec[0], str) else "COMBO"
                    src_type = str(src_outs[src_slot] or "")
                    if not _is_slot_type_compatible(src_type, tgt_type):
                        errors.append({"node_id": nid, "class_type": ctype, "kind": "type_mismatch", "input": k, "message": f"节点「{ctype}」({nid}) 输入「{k}」类型不匹配 ({src_type} -> {tgt_type})"})
    return errors


def analyze_workflow(
    workflow_json: dict[str, Any],
    object_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile (if UI format) and infer semantic input ports + output nodes."""
    obj_info = object_info if object_info is not None else get_local_object_info()
    if is_api_prompt(workflow_json):
        api_prompt = copy.deepcopy(workflow_json)
        flat_nodes = {
            str(nid): {
                "id": str(nid),
                "class_type": str(n.get("class_type") or ""),
                "title": str((n.get("_meta") or {}).get("title") or ""),
                "mode": 0,
                "inputs": [],
                "outputs": [],
                "widgets": copy.deepcopy(n.get("inputs") or {}),
            }
            for nid, n in api_prompt.items()
            if isinstance(n, dict)
        }
        warnings: list[str] = []
    elif is_ui_workflow(workflow_json):
        flat_nodes, warnings = _flatten_ui_graph(workflow_json, obj_info)
        api_prompt, compile_warnings = compile_ui_to_api(workflow_json, obj_info)
        for w in compile_warnings:
            if w not in warnings:
                warnings.append(w)
    else:
        raise ValueError("不支持的工作流格式")

    # Also build an unbypassed view of bypassed media loaders so optional slots are discovered
    bypassed_loader_ids = {
        nid
        for nid, fn in flat_nodes.items()
        if fn["mode"] == 4 and _is_media_loader(fn["class_type"], fn["widgets"], obj_info) is not None
    }
    if bypassed_loader_ids and is_ui_workflow(workflow_json):
        extended_api, _ = compile_ui_to_api(workflow_json, obj_info, unbypass_ids=bypassed_loader_ids)
    else:
        extended_api = api_prompt

    ports: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    used_names: set[str] = set()

    # Check if explicit YoYoLiteInput* / YoYoLiteOutput or legacy YoYoInput* / YoYoOutput marker nodes exist
    has_yoyo_markers = any(
        isinstance(n, dict)
        and (
            str(n.get("class_type") or "").startswith(("YoYoLiteInput", "YoYoInput"))
            or str(n.get("class_type") or "") in ("YoYoLiteOutput", "YoYoOutput")
        )
        for n in api_prompt.values()
    )
    if has_yoyo_markers:
        from .workflows import OUTPUT_MARKER_CLASSES, PORT_KIND_BY_CLASS

        used_out_names: set[str] = set()
        for node_id in sorted(api_prompt.keys(), key=lambda x: (len(str(x)), str(x))):
            node = api_prompt.get(node_id)
            if not isinstance(node, dict):
                continue
            ctype = str(node.get("class_type") or "")
            inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            if ctype in PORT_KIND_BY_CLASS:
                pkind = PORT_KIND_BY_CLASS[ctype]
                default_label = "参考图" if pkind == "image" else "媒体文件" if pkind == "media" else "提示词" if pkind == "text" else "数值"
                raw_name = str(inputs.get("name") or default_label).strip() or default_label
                pname = _make_unique_name(raw_name, used_names)
                tkey = "image" if pkind == "image" else "path" if pkind == "media" else "text" if pkind == "text" else "value"
                if pkind == "text":
                    raw_role = str(inputs.get("role") or "").strip().lower()
                    if raw_role in ("prompt", "negative", "text"):
                        prole = raw_role
                    elif any(tok in raw_name.lower() for tok in ("负", "反向", "neg")):
                        prole = "negative"
                    else:
                        prole = "prompt"
                else:
                    prole = pkind
                port_entry: dict[str, Any] = {
                    "name": pname,
                    "key": pname,
                    "kind": pkind,
                    "role": prole,
                    "nodeId": str(node_id),
                    "targets": [{"nodeId": str(node_id), "input": tkey}],
                }
                if tkey in inputs and inputs[tkey] is not None and inputs[tkey] != "":
                    port_entry["defaultValue"] = inputs[tkey]
                ports.append(port_entry)
            elif ctype in OUTPUT_MARKER_CLASSES:
                raw_name = str(inputs.get("name") or "输出").strip() or "输出"
                oname = _make_unique_name(raw_name, used_out_names)
                outputs.append(
                    {
                        "nodeId": str(node_id),
                        "name": oname,
                        "classType": ctype or "YoYoLiteOutput",
                        "kind": "any",
                        "isSaveNode": True,
                        "defaultEnabled": True,
                    }
                )
        return {
            "api": api_prompt,
            "ports": ports,
            "outputs": outputs,
            "warnings": warnings,
            "hasMarkers": True,
        }

    # --- 1. Discover semantic inputs from extended_api ---
    # Track which pure value nodes drive downstream parameters so we don't duplicate
    param_buckets: dict[str, dict[str, Any]] = {}

    def _add_param_port(
        role: str,
        label: str,
        kind: str,
        nid: str,
        iname: str,
        val: Any,
        *,
        advanced: bool = False,
        unit: str | None = None,
        options: list[Any] | None = None,
    ) -> None:
        # Group common singleton params (width/height/steps/cfg/denoise/seed/fps/duration) when same role
        bucket_key = role if role in ("width", "height", "steps", "cfg", "denoise", "seed", "fps", "duration") else f"{nid}.{iname}"
        if bucket_key in param_buckets:
            param_buckets[bucket_key]["targets"].append({"nodeId": nid, "input": iname})
            return
        pname = _make_unique_name(label, used_names)
        clean_val = _clean_numeric_value(val) if kind == "number" else val
        entry: dict[str, Any] = {
            "key": f"{nid}.{iname}",
            "name": pname,
            "kind": kind,
            "role": role,
            "nodeId": nid,
            "targets": [{"nodeId": nid, "input": iname}],
            "defaultValue": clean_val,
            "optional": True,
            "bypassed": False,
            "advanced": advanced,
        }
        if kind == "number":
            node_ctype = str((extended_api.get(nid) or {}).get("class_type") or "")
            node_inputs = (extended_api.get(nid) or {}).get("inputs") or {}
            for ck, cv in _extract_numeric_constraints(node_ctype, iname, obj_info, node_inputs).items():
                entry[ck] = cv
        if unit:
            entry["unit"] = unit
        if options is not None:
            entry["options"] = options
        param_buckets[bucket_key] = entry

    ref_img_idx = 0
    for nid in sorted(extended_api.keys(), key=lambda x: (len(str(x)), str(x))):
        node = extended_api[nid]
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "")
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        fmeta = flat_nodes.get(nid, {})
        title = str(fmeta.get("title") or "").strip()
        is_bypassed = nid in bypassed_loader_ids

        # A. Media loaders
        media_kind = _is_media_loader(ctype, inputs, obj_info)
        if media_kind:
            # Skip dangling bypassed loaders that do not feed any active node in api_prompt
            if is_bypassed:
                active_ids = set(api_prompt.keys())
                seen_fwd: set[str] = {nid}
                fwd_queue = [nid]
                reaches_active = False
                while fwd_queue and not reaches_active:
                    cur = fwd_queue.pop()
                    for cand_id, cand_node in extended_api.items():
                        if cand_id in seen_fwd or not isinstance(cand_node, dict):
                            continue
                        cand_inps = cand_node.get("inputs")
                        if not isinstance(cand_inps, dict):
                            continue
                        if any(isinstance(v, list) and len(v) >= 2 and str(v[0]) == cur for v in cand_inps.values()):
                            if cand_id in active_ids:
                                reaches_active = True
                                break
                            seen_fwd.add(cand_id)
                            fwd_queue.append(cand_id)
                if not reaches_active:
                    continue

            wkey = _media_widget_key(ctype, inputs, media_kind)
            default_file = inputs.get(wkey, "")
            default_str = str(default_file or "").strip()
            is_empty_sentinel = default_str.lower() in ("", "无", "none", "null", "空")
            missing = False if is_empty_sentinel else not _check_input_file_exists(default_str)

            role = media_kind
            label = title
            if media_kind == "image":
                downstream = _trace_downstream_slots(extended_api, nid, max_depth=3)
                d_slots = {tin.lower() for _, _, tin in downstream}
                is_ref_slot = any(
                    s.startswith("ref_image") or s.startswith("images.image") or s.startswith("image_")
                    for s in d_slots
                )
                is_first = any(s in ("first_frame", "start_image", "image_start") for s in d_slots)
                is_last = any(s in ("last_frame", "end_image", "image_end") for s in d_slots)
                if is_ref_slot and not is_first and not is_last:
                    ref_img_idx += 1
                    role = "reference_image"
                    label = f"参考图 {ref_img_idx}"
                elif is_first:
                    role = "first_frame"
                    label = "首帧输入"
                elif is_last:
                    role = "last_frame"
                    label = "尾帧输入"
                elif "mask" in d_slots:
                    role = "mask"
                    label = title or "蒙版图"
                else:
                    ref_img_idx += 1
                    role = "reference_image"
                    clean_title = title if title and title.lower() not in ("load image", "加载图像") and "首帧" not in title and "尾帧" not in title else ""
                    label = clean_title or f"参考图 {ref_img_idx}"
            elif media_kind == "video":
                label = title or "输入视频"
            elif media_kind == "audio":
                label = title or "输入音频"

            pname = _make_unique_name(label, used_names)
            ports.append(
                {
                    "key": f"{nid}.{wkey}",
                    "name": pname,
                    "kind": media_kind,
                    "role": role,
                    "nodeId": nid,
                    "targets": [{"nodeId": nid, "input": wkey}],
                    "defaultValue": default_file,
                    "optional": is_bypassed,
                    "bypassed": is_bypassed,
                    "missingFile": missing,
                    "advanced": False,
                }
            )
            continue

        # A2. Interactive Layout Studio nodes (expose high_level_description, preserve boxes)
        if ctype in ("IdeogramLayoutStudio", "MOSSImageLayoutStudio") and "state_json" in inputs:
            high_level = ""
            raw_state = inputs.get("state_json")
            if isinstance(raw_state, str) and raw_state.strip():
                try:
                    parsed_state = json.loads(raw_state)
                    if isinstance(parsed_state, dict):
                        high_level = str(parsed_state.get("high_level_description") or "")
                except Exception:
                    pass
            elif isinstance(raw_state, dict):
                high_level = str(raw_state.get("high_level_description") or "")
            pname = _make_unique_name("编辑描述 (布局工作台)", used_names)
            ports.append(
                {
                    "key": f"{nid}.state_json#high_level_description",
                    "name": pname,
                    "kind": "text",
                    "role": "prompt",
                    "nodeId": nid,
                    "targets": [{"nodeId": nid, "input": "state_json", "jsonPath": "high_level_description"}],
                    "defaultValue": high_level,
                    "optional": True,
                    "bypassed": is_bypassed,
                    "advanced": False,
                }
            )
            warnings.append("工作流包含交互式布局工作台节点，如需拖拽布局框可点 ⚙ 在 ComfyUI 中编辑")

        # B. ResolutionSelector (aspect_ratio + megapixels)
        if ctype == "ResolutionSelector":
            ar_val = inputs.get("aspect_ratio", "16:9 (Widescreen)")
            mp_val = inputs.get("megapixels", 1.0)
            spec = obj_info.get("ResolutionSelector") or {}
            req_spec = (spec.get("input") or {}).get("required") or {}
            ar_opts = req_spec.get("aspect_ratio", [_DEFAULT_ASPECT_RATIOS])[0]
            if not isinstance(ar_opts, list) or not ar_opts:
                ar_opts = list(_DEFAULT_ASPECT_RATIOS)
            if isinstance(ar_val, str) and ar_val not in ar_opts:
                ar_opts = [ar_val, *ar_opts]
            _add_param_port("aspect_ratio", "宽高比", "select", nid, "aspect_ratio", ar_val, options=ar_opts)
            _add_param_port("megapixels", "分辨率 (MP)", "number", nid, "megapixels", mp_val)
            continue

        # C. Text / Numeric / Param widgets (not driven by an upstream link)
        for iname, ival in inputs.items():
            if iname.startswith("__yoyo_"):
                continue
            if isinstance(ival, list):  # linked to upstream node
                continue
            lower_in = iname.lower()

            # Text inputs
            if isinstance(ival, str) and (
                ctype in _PURE_VALUE_CLASSES
                or lower_in in ("prompt", "negative_prompt", "text", "value", "tags", "lyrics", "system_prompt", "user_prompt")
            ):
                # Skip non-prompt technical strings
                if lower_in in ("filename_prefix", "exact_name", "output_dir", "trigger_separator", "loras") or ctype.endswith("Loader"):
                    continue
                if "regex" in ctype.lower() or "format" in ctype.lower() or "replace" in ctype.lower():
                    continue
                if lower_in == "value" and ctype not in ("PrimitiveString", "PrimitiveStringMultiline"):
                    continue
                # Skip disconnected orphan text/note nodes that don't feed anything downstream
                if not _trace_downstream_slots(extended_api, nid, max_depth=1):
                    continue
                role, label, adv = _classify_text_role(nid, ctype, iname, title, extended_api)
                pname = _make_unique_name(label, used_names)
                ports.append(
                    {
                        "key": f"{nid}.{iname}",
                        "name": pname,
                        "kind": "text",
                        "role": role,
                        "nodeId": nid,
                        "targets": [{"nodeId": nid, "input": iname}],
                        "defaultValue": ival,
                        "optional": True,
                        "bypassed": False,
                        "advanced": adv,
                    }
                )
                continue

            # Numeric key parameters
            if isinstance(ival, (int, float)) and not isinstance(ival, bool):
                is_internal_mask_size = ctype in ("SolidMask", "EmptyImage", "ImagePadForOutpaint") or (
                    "mask" in ctype.lower() and ctype not in ("ImageAndMaskPreview",)
                )
                if lower_in in ("width", "latent_width", "resize_width", "width_1"):
                    if not is_internal_mask_size:
                        _add_param_port("width", "宽度", "number", nid, iname, ival)
                elif lower_in in ("height", "latent_height", "resize_height", "height_1"):
                    if not is_internal_mask_size:
                        _add_param_port("height", "高度", "number", nid, iname, ival)
                elif lower_in in ("seed", "noise_seed", "seed_1", "种子值"):
                    _add_param_port("seed", "随机种子", "number", nid, iname, ival)
                elif lower_in in ("steps",):
                    _add_param_port("steps", "步数", "number", nid, iname, ival)
                elif lower_in in ("cfg", "cfg_scale"):
                    _add_param_port("cfg", "CFG 引导", "number", nid, iname, ival, advanced=True)
                elif lower_in in ("denoise", "detail"):
                    _add_param_port("denoise", "重绘幅度", "number", nid, iname, ival)
                elif lower_in in ("duration", "length"):
                    unit = "sec" if lower_in == "duration" else "frames"
                    _add_param_port("duration", "时长" if unit == "sec" else "总帧数", "number", nid, iname, ival, unit=unit)
                elif lower_in in ("fps", "frame_rate", "preview_fps"):
                    _add_param_port("fps", "帧率 (FPS)", "number", nid, iname, ival, advanced=True)
                elif ctype in ("PrimitiveInt", "PrimitiveFloat", "Float") and lower_in == "value":
                    # Trace downstream (including through ComfyMathExpression) to infer real role
                    ds_slots = _trace_downstream_slots(extended_api, nid, max_depth=3)
                    ds_names = {tin.lower() for _, _, tin in ds_slots}
                    t_l = title.lower()
                    if "duration" in t_l or "时长" in title or "length" in ds_names or "duration" in ds_names:
                        _add_param_port("duration", "时长（秒）", "number", nid, iname, ival, unit="sec")
                    elif "width" in t_l or "宽" in title or "width" in ds_names:
                        _add_param_port("width", "宽度", "number", nid, iname, ival)
                    elif "height" in t_l or "高" in title or "height" in ds_names:
                        _add_param_port("height", "高度", "number", nid, iname, ival)
                    elif "steps" in t_l or "步数" in title or "steps" in ds_names:
                        _add_param_port("steps", "步数", "number", nid, iname, ival)
                    elif "fps" in t_l or "fps" in ds_names or "frame_rate" in ds_names:
                        _add_param_port("fps", "帧率 (FPS)", "number", nid, iname, ival, advanced=True)
                    else:
                        _add_param_port("param", title or f"{ctype} ({nid})", "number", nid, iname, ival, advanced=True)

    # Sort ports cleanly: media first (first_frame, last_frame, reference_image, video, audio), then prompt/negative, then core numbers, then advanced
    role_priority = {
        "first_frame": 10,
        "last_frame": 11,
        "mask": 12,
        "reference_image": 13,
        "video": 14,
        "audio": 15,
        "prompt": 20,
        "lyrics": 21,
        "negative_prompt": 22,
        "text": 23,
        "aspect_ratio": 28,
        "megapixels": 29,
        "width": 30,
        "height": 31,
        "steps": 32,
        "denoise": 33,
        "duration": 34,
        "seed": 35,
        "cfg": 36,
        "fps": 37,
        "system_prompt": 80,
        "param": 90,
    }
    ports.extend(param_buckets.values())
    ports.sort(key=lambda p: (1 if p.get("advanced") else 0, role_priority.get(p.get("role", "param"), 50), p["name"]))

    # --- 2. Discover Output Nodes ---
    raw_outputs: list[dict[str, Any]] = []
    for nid in sorted(api_prompt.keys(), key=lambda x: (len(str(x)), str(x))):
        node = api_prompt[nid]
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "")
        fmeta = flat_nodes.get(nid, {})
        title = str(fmeta.get("title") or "").strip()
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        spec = obj_info.get(ctype) or {}
        is_output_node = bool(spec.get("output_node"))

        if ctype in _SAVE_IMAGE_CLASSES:
            raw_outputs.append({"nodeId": nid, "name": title or "保存图片", "classType": ctype, "kind": "image", "isSaveNode": True})
        elif ctype in _PREVIEW_IMAGE_CLASSES:
            raw_outputs.append({"nodeId": nid, "name": title or "预览图片", "classType": ctype, "kind": "image", "isSaveNode": False})
        elif ctype in _SAVE_VIDEO_CLASSES:
            is_save = ctype == "SaveVideo" or bool(inputs.get("save_output", True))
            raw_outputs.append({"nodeId": nid, "name": title or "输出视频", "classType": ctype, "kind": "video", "isSaveNode": is_save})
        elif ctype in _SAVE_AUDIO_CLASSES:
            raw_outputs.append({"nodeId": nid, "name": title or "保存音频", "classType": ctype, "kind": "audio", "isSaveNode": True})
        elif ctype in _PREVIEW_AUDIO_CLASSES:
            raw_outputs.append({"nodeId": nid, "name": title or "预览音频", "classType": ctype, "kind": "audio", "isSaveNode": False})
        elif ctype in _PREVIEW_TEXT_CLASSES:
            raw_outputs.append({"nodeId": nid, "name": title or "文本输出", "classType": ctype, "kind": "text", "isSaveNode": False})
        elif is_output_node and ctype not in _SET_NODE_CLASSES and ctype not in _FRONTEND_IMPLICIT_CLASSES:
            is_save = "save" in ctype.lower()
            raw_outputs.append({"nodeId": nid, "name": title or ctype, "classType": ctype, "kind": "any", "isSaveNode": is_save})

    has_save = any(o["isSaveNode"] for o in raw_outputs)
    for o in raw_outputs:
        o["defaultEnabled"] = o["isSaveNode"] if has_save else True
        outputs.append(o)

    if not outputs:
        warnings.append("未检测到输出节点（请确认工作流包含 SaveImage/SaveVideo/PreviewImage 或 YoYoLiteOutput）")

    for verr in validate_compiled_prompt(api_prompt, obj_info):
        msg = verr.get("message")
        if msg and msg not in warnings:
            warnings.append(msg)

    return {
        "api": api_prompt,
        "ports": ports,
        "outputs": outputs,
        "warnings": warnings,
        "hasMarkers": False,
    }
