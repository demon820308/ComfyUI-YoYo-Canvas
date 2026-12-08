"""ComfyUI-YoYo-Canvas: Pure local infinite visual canvas plugin for ComfyUI."""

from __future__ import annotations

import logging

if __package__:
    from .nodes import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS
else:
    NODE_CLASS_MAPPINGS = {}
    NODE_DISPLAY_NAME_MAPPINGS = {}

logger = logging.getLogger("ComfyUI-YoYo-Canvas")

WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]


def _bootstrap() -> None:
    # Silence per-request INFO logs from httpx/httpcore during /history polling.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    try:
        from server import PromptServer
    except Exception as exc:
        logger.warning("[ComfyUI-YoYo-Canvas] Skipping runtime registration outside ComfyUI: %s", exc)
        return

    server = getattr(PromptServer, "instance", None)
    if server is None:
        return

    try:
        from .yoyo.routes import setup_plugin

        setup_plugin(server)
        logger.info("[ComfyUI-YoYo-Canvas] Registered /yoyo_canvas_lite/* routes.")
    except Exception as exc:
        logger.exception("[ComfyUI-YoYo-Canvas] Failed to initialize plugin (ComfyUI unaffected): %s", exc)

    try:
        from .local_agent import register_local_agent

        register_local_agent(server)
    except Exception as exc:
        logger.exception("[ComfyUI-YoYo-Canvas] Failed to initialize built-in YoYo Agent: %s", exc)


if __package__:
    _bootstrap()
