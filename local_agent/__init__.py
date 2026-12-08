"""Embedded LocalAgent backend for ComfyUI-YoYo-Canvas."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("ComfyUI-YoYo-Canvas")


def register_local_agent(server: Any) -> bool:
    """Register /agent/* and /local_agent/* routes and enable the agent feature flag."""
    routes = getattr(server, "routes", None)
    if routes is None:
        return False

    # Avoid duplicate registration if standalone ComfyUI-LocalAgent already registered routes.
    if any(getattr(r, "path", None) == "/local_agent/config" for r in routes):
        logger.info("[ComfyUI-YoYo-Canvas] /local_agent/* routes already registered; skipping.")
        return False

    from .agent_engine import LocalAgentEngine
    from .routes import register_routes

    engine = LocalAgentEngine()
    engine.storage.seed_builtin_skills()
    register_routes(routes, engine)
    try:
        from comfy_api import feature_flags

        feature_flags.set_server_feature("agent", {"state": "ready"})
    except Exception as exc:
        logger.warning("[ComfyUI-YoYo-Canvas] Could not set agent feature flag: %s", exc)
    logger.info("[ComfyUI-YoYo-Canvas] Activated built-in YoYo Agent (OpenAI, Anthropic & Skills).")
    return True
