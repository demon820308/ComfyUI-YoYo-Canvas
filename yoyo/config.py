"""Path & runtime configuration for ComfyUI-YoYo-Canvas."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DRIZZLE_DIR = PLUGIN_ROOT / "drizzle"
CANVAS_DIST_DIR = PLUGIN_ROOT / "canvas_dist"


def get_data_dir() -> Path:
    override = os.environ.get("YOYO_CANVAS_LITE_DATA_DIR", "").strip()
    if override:
        return Path(override).resolve()
    try:
        import folder_paths  # type: ignore

        return (Path(folder_paths.get_user_directory()) / "yoyo_canvas_lite").resolve()
    except Exception:
        return (PLUGIN_ROOT / "data").resolve()


def get_db_path() -> Path:
    return get_data_dir() / "app.db"


def get_blobs_dir() -> Path:
    return get_data_dir() / "blobs"


def get_projects_dir() -> Path:
    return get_data_dir() / "yoyo-canvas-projects"


def get_workflows_dir() -> Path:
    return get_data_dir() / "workflows"


def get_exports_dir() -> Path:
    return get_data_dir() / "exports"


def get_imports_dir() -> Path:
    return get_data_dir() / "imports"


def get_comfy_port() -> int:
    try:
        from comfy.cli_args import args  # type: ignore

        return int(getattr(args, "port", 8188))
    except Exception:
        return int(os.environ.get("COMFYUI_PORT", "8188"))


def get_comfy_base_url() -> str:
    return f"http://127.0.0.1:{get_comfy_port()}"


def find_binary(name: str) -> str | None:
    env_key = f"YOYO_{name.upper()}_BIN"
    if os.environ.get(env_key):
        p = Path(os.environ[env_key])
        if p.is_file():
            return str(p)
    found = shutil.which(name)
    if found:
        return found
    for candidate in (
        Path(r"D:\ffmpeg\bin") / f"{name}.exe",
        Path(r"C:\ffmpeg\bin") / f"{name}.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return None
