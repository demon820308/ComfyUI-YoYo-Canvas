"""Configuration manager for ComfyUI-LocalAgent.

Supports multiple model profiles across OpenAI-compatible and Anthropic APIs.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import threading
from typing import Any

try:
    from ..yoyo.config import PLUGIN_ROOT as _PLUGIN_ROOT_PATH, get_data_dir

    PLUGIN_DIR = str(_PLUGIN_ROOT_PATH)
    DATA_DIR = str(get_data_dir() / "local_agent")
except Exception:
    PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    DATA_DIR = os.path.join(PLUGIN_DIR, "data", "local_agent")

CONFIG_PATH = os.path.join(DATA_DIR, "config.json")


def _migrate_legacy_local_agent_data() -> None:
    """One-time copy of config/DBs from legacy standalone ComfyUI-LocalAgent/data if present."""
    legacy_dir = os.path.join(os.path.dirname(PLUGIN_DIR), "ComfyUI-LocalAgent", "data")
    if not os.path.isdir(legacy_dir):
        return
    os.makedirs(DATA_DIR, exist_ok=True)
    for fname in ("config.json", "local_agent.db", "canvas_agent.db"):
        src = os.path.join(legacy_dir, fname)
        dst = os.path.join(DATA_DIR, fname)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass


_migrate_legacy_local_agent_data()

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")

_LEGACY_DEFAULT_SYSTEM_PROMPT = (
    "You are YoYo Agent, an expert ComfyUI workflow engineer running locally inside ComfyUI. "
    "You can inspect the user's live canvas, search installed custom nodes and local model files, "
    "build or modify workflows directly on the canvas in real time, and run workflows to verify results.\n"
    "Rules:\n"
    "1. Always inspect installed nodes (search_nodes / get_node_info) and local models (list_models) "
    "before guessing node class names or checkpoint filenames.\n"
    "2. When editing the canvas, use the canvas tools (add_node, connect_nodes, set_widget, delete_node, etc.) "
    "so changes appear live on the user's screen.\n"
    "3. If a workflow run fails, inspect the error, fix the broken node/connection/widget, and explain clearly.\n"
    "4. Workflow-intent mismatch check: If the user uploaded reference image(s) and asks to generate/edit based on them, "
    "but the current canvas is a pure text-to-image (T2I) workflow with no LoadImage/image input wired to those reference image(s), "
    "ALWAYS alert the user BEFORE running the workflow (use ask_user with clear options: e.g. 'Wire uploaded image into canvas for Image-to-Image' vs 'Keep current Text-to-Image workflow using prompt only').\n"
    "5. Reply in the same language as the user."
)


def load_prompt_md(filename: str, fallback: str) -> str:
    """Load an agent prompt markdown file from local_agent/prompts/, falling back if missing."""
    path = os.path.join(PROMPTS_DIR, filename)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read().strip()
        if text:
            return text
    except OSError:
        pass
    return fallback


DEFAULT_SYSTEM_PROMPT = load_prompt_md("comfyui_agent.md", _LEGACY_DEFAULT_SYSTEM_PROMPT)

DEFAULT_CONFIG: dict[str, Any] = {
    "active_profile": "openai-default",
    "max_tool_rounds": 20,
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "profiles": {
        "openai-default": {
            "name": "OpenAI Compatible",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o",
            "max_tokens": 16384,
            "temperature": 0.3,
            "extra_headers": {},
        },
        "anthropic-default": {
            "name": "Anthropic Claude",
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "api_key": "",
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 16384,
            "temperature": 1.0,
            "thinking_enabled": True,
            "thinking_budget": 4096,
            "extra_headers": {},
        },
    },
}

_lock = threading.RLock()


def _ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def load_config() -> dict[str, Any]:
    with _lock:
        _ensure_data_dir()
        if not os.path.exists(CONFIG_PATH):
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            return cfg
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("config root must be object")
        except Exception:
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            return cfg

        merged = copy.deepcopy(DEFAULT_CONFIG)
        merged.update({k: v for k, v in data.items() if k != "profiles"})
        # Upgrade untouched legacy default prompt to comfyui_agent.md
        if merged.get("system_prompt") == _LEGACY_DEFAULT_SYSTEM_PROMPT:
            merged["system_prompt"] = DEFAULT_SYSTEM_PROMPT
        if isinstance(data.get("profiles"), dict) and data["profiles"]:
            merged["profiles"] = data["profiles"]
        if merged["active_profile"] not in merged["profiles"]:
            merged["active_profile"] = next(iter(merged["profiles"]))
        return merged


MASKED_API_KEY = "••••••••"


def mask_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    for p in (out.get("profiles") or {}).values():
        if isinstance(p, dict) and p.get("api_key"):
            p["api_key"] = MASKED_API_KEY
    return out


def unmask_profile(profile: dict[str, Any], profile_id: str | None = None) -> dict[str, Any]:
    out = copy.deepcopy(profile)
    if out.get("api_key") == MASKED_API_KEY:
        existing = load_config().get("profiles") or {}
        src = existing.get(profile_id) if profile_id and profile_id in existing else None
        if src is None:
            # Fallback match by active_profile or sole profile
            active_id = load_config().get("active_profile", "")
            src = existing.get(active_id)
        out["api_key"] = (src or {}).get("api_key", "")
    return out


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        _ensure_data_dir()
        if not isinstance(cfg.get("profiles"), dict) or not cfg["profiles"]:
            raise ValueError("profiles must be a non-empty object")
        existing_profiles = {}
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    old = json.load(f)
                if isinstance(old, dict) and isinstance(old.get("profiles"), dict):
                    existing_profiles = old["profiles"]
            except Exception:
                pass
        for pid, p in cfg["profiles"].items():
            if isinstance(p, dict) and p.get("api_key") == MASKED_API_KEY:
                p["api_key"] = (existing_profiles.get(pid) or {}).get("api_key", "")
        if cfg.get("active_profile") not in cfg["profiles"]:
            cfg["active_profile"] = next(iter(cfg["profiles"]))
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, CONFIG_PATH)
        return cfg


def get_active_profile(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    active_id = cfg.get("active_profile", "")
    profiles = cfg.get("profiles", {})
    if active_id in profiles:
        return copy.deepcopy(profiles[active_id])
    return copy.deepcopy(next(iter(profiles.values())))


def resolve_profile_by_ref(cfg: dict[str, Any], profile_ref: str) -> dict[str, Any]:
    """Resolve a profile by `id` or `id::model_name` override."""
    ref = (profile_ref or "").strip()
    pid, sep, model_override = ref.partition("::")
    profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    profile = profiles.get(pid) if pid else None
    if not isinstance(profile, dict):
        profile = get_active_profile(cfg)
    else:
        profile = copy.deepcopy(profile)
    if sep and model_override.strip():
        profile["model"] = model_override.strip()
    return profile
