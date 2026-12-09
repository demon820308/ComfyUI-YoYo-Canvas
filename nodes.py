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

    DESCRIPTION = "YoYo 画布图片输入标记节点（支持自动接收画布图片与 Alpha 遮罩）"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "参考图", "multiline": False}),
                "image": (_list_input_images(), {"image_upload": True}),
            }
        }

    @classmethod
    def VALIDATE_INPUTS(cls, name: str, image: str) -> bool | str:
        if not image:
            return "请选择或上传图片"
        try:
            import folder_paths  # type: ignore

            if folder_paths.exists_annotated_filepath(image):
                return True
        except Exception:
            pass
        if _resolve_input_file(image).is_file():
            return True
        return f"找不到图片文件：{image}"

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
        with Image.open(p) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode == "P" and "transparency" in img.info:
                img = img.convert("RGBA")
            if img.mode == "I" or img.mode.startswith("I;"):
                img = img.point(lambda i: i * (1 / 255))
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

    DESCRIPTION = "YoYo 画布文本输入标记节点（支持提示词/反向提示词/普通文本角色）"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "提示词", "multiline": False}),
                "text": ("STRING", {"default": "", "multiline": True, "dynamicPrompts": False}),
            },
            "optional": {
                "role": (["prompt", "negative", "text"], {"default": "prompt"}),
            },
        }

    @classmethod
    def IS_CHANGED(cls, name: str, text: str, role: str = "prompt") -> str:
        return hashlib.sha256(f"{name}:{role}:{text}".encode("utf-8")).hexdigest()

    def run(self, name: str, text: str, role: str = "prompt") -> tuple[str]:
        return (text,)


class YoYoLiteInputNumber:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ("FLOAT", "INT")
    RETURN_NAMES = ("FLOAT", "INT")
    FUNCTION = "run"
    DESCRIPTION = "YoYo 画布数值输入标记节点（同时输出 FLOAT 与四舍五入 INT）"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "数值", "multiline": False}),
                "value": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": -1e15,
                        "max": 1e15,
                        "step": 0.01,
                        "control_after_generate": True,
                    },
                ),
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
    DESCRIPTION = "YoYo 画布媒体路径输入标记节点（支持视频/音频绝对路径或 input 相对路径）"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "name": ("STRING", {"default": "媒体文件", "multiline": False}),
                "path": ("STRING", {"default": "", "multiline": False}),
            }
        }

    @staticmethod
    def _resolve_media_path(path: str) -> Path | None:
        raw = str(path or "").strip()
        if not raw:
            return None
        p = Path(raw)
        if p.is_file():
            return p
        rel = _resolve_input_file(raw)
        if rel.is_file():
            return rel
        return None

    @classmethod
    def IS_CHANGED(cls, name: str, path: str) -> str:
        p = cls._resolve_media_path(path)
        if p is not None:
            st = p.stat()
            return hashlib.sha256(f"{name}:{p}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()
        return hashlib.sha256(f"{name}:{path}".encode("utf-8")).hexdigest()

    def run(self, name: str, path: str) -> tuple[str]:
        resolved = self._resolve_media_path(path)
        return (str(resolved.resolve()) if resolved is not None else path,)


class YoYoLiteOutput:
    CATEGORY = "YoYo画布"
    RETURN_TYPES = ()
    FUNCTION = "emit"
    OUTPUT_NODE = True

    DESCRIPTION = "YoYo 画布输出标记节点（同时兼容画布回传与 ComfyUI 原生预览）"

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
        ui_images: list[dict[str, str]] = []
        ui_texts: list[str] = []
        out_dir = _get_output_dir() / "yoyo_canvas_lite"
        out_dir.mkdir(parents=True, exist_ok=True)

        if images is not None:
            for idx, img_tensor in enumerate(images):
                if hasattr(img_tensor, "detach"):
                    arr = img_tensor.detach().cpu().float().numpy()
                elif hasattr(img_tensor, "cpu"):
                    arr = img_tensor.cpu().numpy()
                else:
                    arr = np.asarray(img_tensor)
                arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=0.0)
                arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
                if arr.ndim == 3 and arr.shape[2] == 1:
                    arr = arr[:, :, 0]
                fname = f"yoyo_lite_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}_{idx}.png"
                target = out_dir / fname
                Image.fromarray(arr).save(target, format="PNG")
                items.append({"name": name, "kind": "image", "path": str(target.resolve())})
                ui_images.append({"filename": fname, "subfolder": "yoyo_canvas_lite", "type": "output"})

        if file_path and str(file_path).strip():
            fp = str(file_path).strip()
            ext = Path(fp).suffix.lower()
            kind = (
                "video"
                if ext in (".mp4", ".webm", ".mov", ".mkv", ".avi")
                else "audio"
                if ext in (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac")
                else "image"
            )
            items.append({"name": name, "kind": kind, "path": fp})

        if text is not None and str(text) != "":
            items.append({"name": name, "kind": "text", "text": str(text)})
            ui_texts.append(str(text))

        ui_payload: dict[str, Any] = {"yoyo": items}
        if ui_images:
            ui_payload["images"] = ui_images
        if ui_texts:
            ui_payload["text"] = ui_texts
        return {"ui": ui_payload}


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
