"""Filesystem, project directory, and media probing helpers with path-traversal guards."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image

from ..blobs import object_path_for
from ..config import PLUGIN_ROOT, find_binary, get_data_dir, get_projects_dir


def _custom_dirs_path() -> Path:
    return get_data_dir() / "custom-project-dirs.json"


def _load_custom_dirs() -> list[str]:
    p = _custom_dirs_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(x) for x in raw if isinstance(x, str) and x.strip()]
    except Exception:
        pass
    return []


def register_custom_project_dir(dir_path: str) -> None:
    resolved = str(Path(dir_path).resolve())
    dirs = _load_custom_dirs()
    norm_new = os.path.normcase(resolved)
    if any(os.path.normcase(d) == norm_new for d in dirs):
        return
    dirs.append(resolved)
    p = _custom_dirs_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(dirs, indent=2, ensure_ascii=False), encoding="utf-8")


def is_allowed_project_path(target_path: str | Path) -> bool:
    """Return True iff target_path is inside projectsRoot or a registered custom project dir."""
    resolved = os.path.normcase(str(Path(target_path).resolve()))
    roots = [str(get_projects_dir().resolve())] + _load_custom_dirs()
    for r in roots:
        r_norm = os.path.normcase(str(Path(r).resolve()))
        if resolved == r_norm or resolved.startswith(r_norm + os.sep):
            return True
    return False


def assert_allowed_project_path(target_path: str | Path) -> Path:
    p = Path(target_path).resolve()
    if not is_allowed_project_path(p):
        raise ValueError(f"路径不在允许的项目目录内：{target_path}")
    return p


def _validate_custom_project_dir(target: Path) -> Path:
    resolved = target.resolve()
    if resolved == resolved.parent:
        raise ValueError("不能将磁盘根目录作为项目目录")
    norm = os.path.normcase(str(resolved))
    blocked = [PLUGIN_ROOT.resolve(), Path(sys.executable).resolve().parent]
    if sys.platform == "win32":
        for env_key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)"):
            val = os.environ.get(env_key)
            if val:
                blocked.append(Path(val).resolve())
    else:
        blocked.extend(Path(p) for p in ("/etc", "/usr", "/bin", "/sbin", "/var", "/System"))
    for b in blocked:
        bn = os.path.normcase(str(b))
        if norm == bn or norm.startswith(bn + os.sep) or bn.startswith(norm + os.sep):
            raise ValueError(f"不允许使用系统或程序目录作为项目目录：{resolved}")
    return resolved


def ensure_project_dir(dir_name: str, custom_dir: str | None = None) -> str:
    if custom_dir and custom_dir.strip():
        target = _validate_custom_project_dir(Path(custom_dir.strip()))
        target.mkdir(parents=True, exist_ok=True)
        register_custom_project_dir(str(target))
        return str(target)
    safe_name = os.path.basename(dir_name.strip()) or "project"
    target = (get_projects_dir() / safe_name).resolve()
    assert_allowed_project_path(target)
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


def move_project_dir(
    from_dir: str, to_dir: str, extra_dirs: list[str] | None = None
) -> dict[str, Any]:
    dest = _validate_custom_project_dir(Path(to_dir.strip()))
    dest.mkdir(parents=True, exist_ok=True)
    register_custom_project_dir(str(dest))
    moved = 0
    cleanup_warnings: list[str] = []
    sources = [from_dir] + list(extra_dirs or [])
    seen: set[str] = set()
    dest_norm = os.path.normcase(str(dest))
    for src_raw in sources:
        if not src_raw or not str(src_raw).strip():
            continue
        src = Path(src_raw).resolve()
        src_norm = os.path.normcase(str(src))
        if src_norm in seen or src_norm == dest_norm or not src.is_dir() or not is_allowed_project_path(src):
            continue
        seen.add(src_norm)
        for item in src.iterdir():
            target_item = dest / item.name
            if item.is_file():
                shutil.copy2(item, target_item)
                moved += 1
            elif item.is_dir():
                shutil.copytree(item, target_item, dirs_exist_ok=True)
                moved += 1
        try:
            if src != src.parent:
                shutil.rmtree(src)
        except Exception as exc:
            cleanup_warnings.append(f"原目录 {src} 清理失败：{exc}")
    return {
        "path": str(dest),
        "movedFiles": moved,
        "cleanupWarning": "; ".join(cleanup_warnings) if cleanup_warnings else None,
    }


def write_project_file(
    dir_name: str,
    file_name: str,
    data: bytes,
    project_dir: str | None = None,
) -> str:
    base = Path(ensure_project_dir(dir_name, project_dir)).resolve()
    safe_file = os.path.basename(file_name)
    if not safe_file or safe_file in (".", ".."):
        raise ValueError("invalid file name")
    target = (base / safe_file).resolve()
    if os.path.normcase(str(target.parent)) != os.path.normcase(str(base)):
        raise ValueError("path traversal rejected")
    target.write_bytes(data)
    return str(target)


def write_project_file_b64(
    dir_name: str,
    file_name: str,
    data_base64: str,
    project_dir: str | None = None,
) -> str:
    return write_project_file(dir_name, file_name, base64.b64decode("".join(data_base64.split()), validate=True), project_dir)


def mirror_blob_to_file(
    blob_key: str,
    dir_name: str,
    file_name: str,
    project_dir: str | None = None,
) -> str:
    src = object_path_for(blob_key)
    if not src.is_file():
        raise FileNotFoundError(f"blob not found: {blob_key}")
    return write_project_file(dir_name, file_name, src.read_bytes(), project_dir)


def probe_media_file(path: str | Path) -> dict[str, Any]:
    """Probe image/video/audio dimensions and duration using PIL first (images) then ffprobe."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"file not found: {path}")
    # Fast path for images via Pillow
    try:
        with Image.open(p) as im:
            w, h = im.size
            if w > 0 and h > 0:
                return {"width": int(w), "height": int(h), "duration": None, "hasAudio": False}
    except Exception:
        pass

    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        return {"width": None, "height": None, "duration": None, "hasAudio": False}

    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height:format=duration",
                "-of",
                "json",
                str(p),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            return {"width": None, "height": None, "duration": None, "hasAudio": False}
        info = json.loads(proc.stdout or "{}")
        streams = info.get("streams") or []
        width = None
        height = None
        has_audio = False
        for s in streams:
            ctype = s.get("codec_type")
            if ctype == "video" and width is None:
                width = int(s["width"]) if s.get("width") else None
                height = int(s["height"]) if s.get("height") else None
            elif ctype == "audio":
                has_audio = True
        dur_raw = (info.get("format") or {}).get("duration")
        duration = float(dur_raw) if dur_raw not in (None, "", "N/A") else None
        return {"width": width, "height": height, "duration": duration, "hasAudio": has_audio}
    except Exception:
        return {"width": None, "height": None, "duration": None, "hasAudio": False}
