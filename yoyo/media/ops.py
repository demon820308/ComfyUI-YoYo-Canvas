"""Image & video processing operations using Pillow (images) and FFmpeg (video/audio)."""

from __future__ import annotations

import math
import os
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import find_binary
from .files import probe_media_file


def _require_ffmpeg() -> str:
    ff = find_binary("ffmpeg")
    if not ff:
        raise RuntimeError(
            "未找到 ffmpeg，无法执行视频/音频处理（请安装 ffmpeg 并加入 PATH 或设置 YOYO_FFMPEG_BIN）"
        )
    return ff


def _run_ffmpeg(args: list[str], timeout: int = 180) -> None:
    ff = _require_ffmpeg()
    proc = subprocess.run(
        [ff, "-y", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"ffmpeg 执行失败：{err[:300]}")


def crop_image(
    input_path: str,
    output_dir: str,
    file_name: str,
    x: int,
    y: int,
    width: int,
    height: int,
) -> str:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(file_name)
    with Image.open(input_path) as im:
        cropped = im.crop((x, y, x + width, y + height))
        cropped.save(out_path, format="PNG")
    return str(out_path)


def split_image(
    input_path: str,
    output_dir: str,
    tiles: list[dict[str, Any]],
) -> list[str]:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    with Image.open(input_path) as im:
        for t in tiles:
            x, y, w, h = int(t["x"]), int(t["y"]), int(t["width"]), int(t["height"])
            out_path = out_dir / os.path.basename(str(t["fileName"]))
            im.crop((x, y, x + w, y + h)).save(out_path, format="PNG")
            paths.append(str(out_path))
    return paths


def upscale_image(
    input_path: str,
    output_dir: str,
    file_name: str,
    width: int,
    height: int,
    algorithm: str = "high",
) -> str:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(file_name)
    resample = {
        "high": Image.Resampling.LANCZOS,
        "bilinear": Image.Resampling.BILINEAR,
        "nearest": Image.Resampling.NEAREST,
    }.get(algorithm, Image.Resampling.LANCZOS)
    with Image.open(input_path) as im:
        resized = im.resize((width, height), resample=resample)
        resized.save(out_path, format="PNG")
    return str(out_path)


def extract_frames(
    input_path: str,
    output_dir: str,
    base_name: str,
    mode: str = "all",
    first_offset_sec: float = 0.0,
    last_offset_sec: float = 0.05,
    grid_cols: int = 3,
    grid_rows: int = 2,
    grid_auto: bool = False,
) -> dict[str, str | None]:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_base = os.path.basename(base_name)
    probe = probe_media_file(input_path)
    duration = float(probe.get("duration") or 0.0)

    first_path: str | None = None
    last_path: str | None = None
    grid_path: str | None = None

    if mode in ("all", "first"):
        fp = out_dir / f"{safe_base}-first.png"
        fp.unlink(missing_ok=True)
        ss = max(0.0, float(first_offset_sec))
        _run_ffmpeg(["-ss", f"{ss:.3f}", "-i", input_path, "-frames:v", "1", str(fp)])
        if fp.is_file() and fp.stat().st_size > 0:
            first_path = str(fp)

    if mode in ("all", "last"):
        lp = out_dir / f"{safe_base}-last.png"
        lp.unlink(missing_ok=True)
        seek = max(0.0, duration - max(0.01, float(last_offset_sec))) if duration > 0 else 0.0
        try:
            _run_ffmpeg(["-ss", f"{seek:.3f}", "-i", input_path, "-frames:v", "1", str(lp)])
        except Exception as exc:
            if "未找到 ffmpeg" in str(exc):
                raise
        if not lp.is_file() or lp.stat().st_size == 0:
            eof_seek = max(0.1, float(last_offset_sec))
            for fallback_eof in (eof_seek, 0.5):
                try:
                    _run_ffmpeg(["-sseof", f"-{fallback_eof:.3f}", "-i", input_path, "-frames:v", "1", str(lp)])
                except Exception as exc:
                    if "未找到 ffmpeg" in str(exc):
                        raise
                    continue
                if lp.is_file() and lp.stat().st_size > 0:
                    break
        if lp.is_file() and lp.stat().st_size > 0:
            last_path = str(lp)

    if mode in ("all", "grid"):
        gp = out_dir / f"{safe_base}-grid.png"
        gp.unlink(missing_ok=True)
        cols, rows = max(1, grid_cols), max(1, grid_rows)
        if grid_auto:
            count = max(1, min(36, round(duration))) if duration > 0 else 6
            cols = min(6, math.ceil(math.sqrt(count)))
            rows = max(1, math.ceil(count / cols))
        total = cols * rows
        fps = total / max(duration, 0.05) if duration > 0 else 1.0
        vf = f"fps={fps:.4f},scale='min(480,iw)':-2,tile={cols}x{rows}:nb_frames=0"
        _run_ffmpeg(["-i", input_path, "-vf", vf, "-frames:v", "1", str(gp)])
        if not gp.is_file() or gp.stat().st_size == 0:
            _run_ffmpeg(["-i", input_path, "-vf", "scale='min(480,iw)':-2", "-frames:v", "1", str(gp)])
        if gp.is_file() and gp.stat().st_size > 0:
            grid_path = str(gp)

    return {"firstPath": first_path, "lastPath": last_path, "gridPath": grid_path}


def extract_audio(input_path: str, output_dir: str, file_name: str) -> str:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(file_name)
    _run_ffmpeg(["-i", input_path, "-vn", "-acodec", "libmp3lame", "-q:a", "2", str(out_path)])
    return str(out_path)


def compose_video(
    video_input: str,
    audio_input: str,
    output_dir: str,
    file_name: str,
    loop_audio: bool = True,
) -> str:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(file_name)
    args: list[str] = ["-i", video_input]
    if loop_audio:
        args.extend(["-stream_loop", "-1"])
    args.extend(
        [
            "-i",
            audio_input,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
    )
    _run_ffmpeg(args)
    return str(out_path)


def merge_videos(
    inputs: list[str],
    output_dir: str,
    file_name: str,
    trim_seam_frames: int = 0,
) -> str:
    if len(inputs) < 2:
        raise ValueError("至少需要 2 个视频才能合并")
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(file_name)

    first_probe = probe_media_file(inputs[0])
    w = int(first_probe.get("width") or 1280)
    h = int(first_probe.get("height") or 720)
    w = max(2, (w // 2) * 2)
    h = max(2, (h // 2) * 2)

    args: list[str] = []
    filters: list[str] = []
    concat_inputs: list[str] = []
    any_audio = any(probe_media_file(p).get("hasAudio") for p in inputs)
    seam_trim = max(0, int(trim_seam_frames))

    for idx, p in enumerate(inputs):
        args.extend(["-i", p])
        v_chain = (
            f"[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24"
        )
        if seam_trim > 0 and idx > 0:
            v_chain += f",trim=start_frame={seam_trim},setpts=PTS-STARTPTS"
        filters.append(f"{v_chain}[v{idx}]")
        if any_audio:
            has_a = probe_media_file(p).get("hasAudio")
            if has_a:
                a_chain = f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo"
                if seam_trim > 0 and idx > 0:
                    a_chain += f",atrim=start={seam_trim / 24.0:.4f},asetpts=PTS-STARTPTS"
                filters.append(f"{a_chain}[a{idx}]")
            else:
                dur = max(0.1, float(probe_media_file(p).get("duration") or 1.0))
                if seam_trim > 0 and idx > 0:
                    dur = max(0.05, dur - seam_trim / 24.0)
                filters.append(
                    f"anullsrc=channel_layout=stereo:sample_rate=44100:d={dur:.3f}[a{idx}]"
                )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        else:
            concat_inputs.append(f"[v{idx}]")

    if any_audio:
        filters.append(f"{''.join(concat_inputs)}concat=n={len(inputs)}:v=1:a=1[outv][outa]")
        map_args = ["-map", "[outv]", "-map", "[outa]", "-c:a", "aac"]
    else:
        filters.append(f"{''.join(concat_inputs)}concat=n={len(inputs)}:v=1:a=0[outv]")
        map_args = ["-map", "[outv]"]

    args.extend(
        [
            "-filter_complex",
            ";".join(filters),
            *map_args,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
    )
    _run_ffmpeg(args, timeout=300)
    return str(out_path)


def make_poster(video_path: str, output_dir: str, poster_name: str) -> str | None:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(poster_name)
    _run_ffmpeg(
        [
            "-ss",
            "0",
            "-i",
            video_path,
            "-frames:v",
            "1",
            "-vf",
            "scale='min(720,iw)':-2",
            "-q:v",
            "3",
            str(out_path),
        ],
        timeout=30,
    )
    return str(out_path) if out_path.is_file() else None


def make_playback_proxy(video_path: str, output_dir: str, proxy_name: str) -> str | None:
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(proxy_name)
    _run_ffmpeg(
        [
            "-i",
            video_path,
            "-vf",
            "scale='min(960,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(out_path),
        ],
        timeout=180,
    )
    return str(out_path) if out_path.is_file() else None
