"""Content-addressed local blob storage matching local/blobs.ts layout."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .config import get_blobs_dir
from .db import now_ms


def _object_id_for(key: str) -> str:
    segments = key.split("/")
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(s in ("", ".", "..") for s in segments)
    ):
        raise ValueError("invalid blob key")
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def object_path_for(key: str, blobs_dir: Path | None = None) -> Path:
    root = (blobs_dir or get_blobs_dir()).resolve()
    obj_id = _object_id_for(key)
    return root / "objects" / obj_id[:2] / obj_id


def meta_path_for(key: str, blobs_dir: Path | None = None) -> Path:
    obj = object_path_for(key, blobs_dir)
    return obj.with_name(obj.name + ".meta.json")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def read_blob_meta(key: str, blobs_dir: Path | None = None) -> dict[str, Any] | None:
    try:
        return json.loads(meta_path_for(key, blobs_dir).read_text(encoding="utf-8"))
    except Exception:
        return None


def put_blob(
    key: str,
    data: bytes,
    content_type: str | None = None,
    blobs_dir: Path | None = None,
) -> str:
    target = object_path_for(key, blobs_dir)
    previous = read_blob_meta(key, blobs_dir)
    ts = now_ms()
    atomic_write_bytes(target, data)
    meta = {
        "key": key,
        "contentType": content_type
        or (previous.get("contentType") if previous else None)
        or "application/octet-stream",
        "size": len(data),
        "createdAtMs": previous.get("createdAtMs", ts) if previous else ts,
        "updatedAtMs": ts,
    }
    atomic_write_text(meta_path_for(key, blobs_dir), json.dumps(meta, ensure_ascii=False))
    return get_blob_url(key)


def get_blob_url(key: str) -> str:
    _object_id_for(key)
    encoded = "/".join(quote(seg, safe="") for seg in key.split("/"))
    return f"/yoyo_canvas_lite/blobs/{encoded}"


def delete_blob(key: str, blobs_dir: Path | None = None) -> None:
    for p in (object_path_for(key, blobs_dir), meta_path_for(key, blobs_dir)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def read_blob_bytes(key: str, blobs_dir: Path | None = None) -> tuple[bytes, str] | None:
    meta = read_blob_meta(key, blobs_dir)
    if not meta:
        return None
    path = object_path_for(key, blobs_dir)
    if not path.is_file():
        return None
    return path.read_bytes(), str(meta.get("contentType") or "application/octet-stream")
