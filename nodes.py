"""ComfyUI marker nodes for YoYo Canvas workflows (category: YoYo画布).

IMPORTANT: No execute() method here may ever call /prompt or wait on YoYo Canvas Lite.
"""

from __future__ import annotations

import hashlib
import os
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps


def _get_input_dir() -> Path:
    try:
        import folder_paths  # type: ignore

        return Path(folder_paths.get_input_directory())
    except Exception:
        return Path.cwd() / "input"


def _get_output_dir() -> Path:
    try:
        import folder_paths  # type: ignore

        return Path(folder_paths.get_output_directory())
    except Exception:
        return Path.cwd() / "output"


def _list_input_images() -> list[str]:
    input_dir = _get_input_dir()
    if not input_dir.is_dir():
        return []
    files: list[str] = []
    for root, _dirs, names in os.walk(input_dir):
        for n in names:
            if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")):
                rel = os.path.relpath(os.path.join(root, n), input_dir).replace("\\", "/")
                files.append(rel)
    return sorted(files) or [""]


def _resolve_input_file(image: str) -> Path:
    try:
        import folder_paths  # type: ignore

        return Path(folder_paths.get_annotated_filepath(image))
    except Exception:
        return _get_input_dir() / image


class YoYoLiteInputImage:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ("IMAGE", "MASK")
    RETURN_NAMES = ("IMAGE", "MASK")
    FUNCTION = "load"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "参考图", "multiline": False}),
                "image": (_list_input_images(), {"image_upload": True}),
            }
        }

    @classmethod
    def IS_CHANGED(cls, name: str, image: str) -> str:
        p = _resolve_input_file(image)
        if p.is_file():
            st = p.stat()
            return hashlib.sha256(f"{name}:{p}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()
        return hashlib.sha256(f"{name}:{image}".encode()).hexdigest()

    def load(self, name: str, image: str) -> tuple[Any, Any]:
        import torch  # type: ignore

        p = _resolve_input_file(image)
        if not p.is_file():
            raise FileNotFoundError(f"YoYoLiteInputImage「{name}」找不到图片文件：{p}")
        with Image.open(p) as img:
            img = ImageOps.exif_transpose(img)
            rgb = img.convert("RGB")
            arr = np.array(rgb).astype(np.float32) / 255.0
            tensor = torch.from_numpy(arr)[None,]
            if "A" in img.getbands():
                alpha = np.array(img.getchannel("A")).astype(np.float32) / 255.0
                mask = 1.0 - torch.from_numpy(alpha)
            else:
                mask = torch.zeros((arr.shape[0], arr.shape[1]), dtype=torch.float32)
            return (tensor, mask.unsqueeze(0))


class YoYoLiteInputText:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("STRING",)
    FUNCTION = "run"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "提示词", "multiline": False}),
                "text": ("STRING", {"default": "", "multiline": True}),
            }
        }

    @classmethod
    def IS_CHANGED(cls, name: str, text: str) -> str:
        return hashlib.sha256(f"{name}:{text}".encode("utf-8")).hexdigest()

    def run(self, name: str, text: str) -> tuple[str]:
        return (text,)


class YoYoLiteInputNumber:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ("FLOAT", "INT")
    RETURN_NAMES = ("FLOAT", "INT")
    FUNCTION = "run"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "数值", "multiline": False}),
                "value": ("FLOAT", {"default": 1.0, "min": -1e9, "max": 1e9, "step": 0.01}),
            }
        }

    @classmethod
    def IS_CHANGED(cls, name: str, value: float) -> str:
        return hashlib.sha256(f"{name}:{value}".encode("utf-8")).hexdigest()

    def run(self, name: str, value: float) -> tuple[float, int]:
        return (float(value), int(round(value)))


class YoYoLiteInputMedia:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("STRING",)
    FUNCTION = "run"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "媒体文件", "multiline": False}),
                "path": ("STRING", {"default": "", "multiline": False}),
            }
        }

    @classmethod
    def IS_CHANGED(cls, name: str, path: str) -> str:
        p = Path(path)
        if path and p.is_file():
            st = p.stat()
            return hashlib.sha256(f"{name}:{p}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()
        return hashlib.sha256(f"{name}:{path}".encode("utf-8")).hexdigest()

    def run(self, name: str, path: str) -> tuple[str]:
        return (path,)


class YoYoLiteOutput:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ()
    FUNCTION = "emit"
    OUTPUT_NODE = True

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "输出", "multiline": False}),
            },
            "optional": {
                "images": ("IMAGE",),
                "file_path": ("STRING", {"forceInput": True}),
                "text": ("STRING", {"forceInput": True}),
            },
        }

    def emit(
        self,
        name: str,
        images: Any = None,
        file_path: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        out_dir = _get_output_dir() / "yoyo_canvas_lite"
        out_dir.mkdir(parents=True, exist_ok=True)

        if images is not None:
            for idx, img_tensor in enumerate(images):
                arr = img_tensor.cpu().numpy() if hasattr(img_tensor, "cpu") else np.asarray(img_tensor)
                arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
                if arr.ndim == 3 and arr.shape[2] == 1:
                    arr = arr[:, :, 0]
                fname = f"yoyo_lite_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}_{idx}.png"
                target = out_dir / fname
                Image.fromarray(arr).save(target, format="PNG")
                items.append({"name": name, "kind": "image", "path": str(target.resolve())})

        if file_path and str(file_path).strip():
            fp = str(file_path).strip()
            ext = Path(fp).suffix.lower()
            kind = (
                "video"
                if ext in (".mp4", ".webm", ".mov", ".mkv")
                else "audio"
                if ext in (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac")
                else "image"
            )
            items.append({"name": name, "kind": kind, "path": fp})

        if text is not None and str(text) != "":
            items.append({"name": name, "kind": "text", "text": str(text)})

        return {"ui": {"yoyo": items}}


NODE_CLASS_MAPPINGS = {
    "YoYoLiteInputImage": YoYoLiteInputImage,
    "YoYoLiteInputText": YoYoLiteInputText,
    "YoYoLiteInputNumber": YoYoLiteInputNumber,
    "YoYoLiteInputMedia": YoYoLiteInputMedia,
    "YoYoLiteOutput": YoYoLiteOutput,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "YoYoLiteInputImage": "YoYo Lite 输入图片",
    "YoYoLiteInputText": "YoYo Lite 输入文本",
    "YoYoLiteInputNumber": "YoYo Lite 输入数值",
    "YoYoLiteInputMedia": "YoYo Lite 输入媒体路径",
    "YoYoLiteOutput": "YoYo Lite 画布输出",
}
