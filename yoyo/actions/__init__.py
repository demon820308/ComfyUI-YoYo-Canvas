"""Action registry and validation error types."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

ActionHandler = Callable[[dict[str, Any]], Awaitable[Any]]


class ValidationError(ValueError):
    """Raised when action request arguments fail validation (HTTP 400)."""


ACTIONS: dict[str, ActionHandler] = {}
_INITIALIZED = False


def register_action(name: str, handler: ActionHandler) -> None:
    ACTIONS[name] = handler


def ensure_actions_registered() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    from .assets import register_asset_actions
    from .generation import register_generation_actions
    from .graph import register_graph_actions
    from .media_edit import register_media_edit_actions
    from .package import register_package_actions
    from .projects import register_project_actions
    from .prompts import register_prompt_actions
    from .records import register_record_actions
    from .tools import register_tool_actions
    from .workflow import register_workflow_actions

    register_project_actions()
    register_graph_actions()
    register_asset_actions()
    register_prompt_actions()
    register_record_actions()
    register_media_edit_actions()
    register_tool_actions()
    register_workflow_actions()
    register_generation_actions()
    register_package_actions()
    _INITIALIZED = True
