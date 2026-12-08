"""Local generation queue inspection, stale recovery, cancellation, and video-relay prompt helpers."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
from typing import Any

from ..db import db_transaction, now_ms
from ..workflows import get_comfy_progress, stop_comfy_prompt
from . import register_action
from .common import get_node_row, iso_from_ms, opt_str, req_str
from .records import record_generation_outcome
from .tools import collect_inputs, mark_node_failed

_AUDIO_CUE_RE = re.compile(
    r"(?:声音|音色|嗓音|女声|男声|童声|口音|语调|语速|旁白|配音|台词|说话|音乐|配乐|BGM|背景音|环境音|音效|voice|vocal|tone|timbre|accent|music|bgm|sound|audio|sfx|dialogue|narrator)",
    re.IGNORECASE,
)
_VOCAL_CUE_RE = re.compile(
    r"(?:嗓音|女声|男声|童声|口音|语调|语速|旁白|配音|台词|说话|人声|对白|voice|vocal|timbre|accent|dialogue|narrator|speech|spoken)",
    re.IGNORECASE,
)
_NO_DIALOGUE_PRESENT_RE = re.compile(
    r"(?:no\s+dialogue|no\s+speech|no\s+spoken|remain\s+silent|无对白|无人声)",
    re.IGNORECASE,
)
_H3_SOUNDSCAPE_RE = re.compile(
    r"(overall_soundscape:\s*[^\n]*(?:\n(?!(?:integrated_multimodal_description|non_diegetic_music):)[^\n]*)*)",
    re.IGNORECASE,
)

_STRUCTURED_KEY_RE = re.compile(
    r'^(?:[-*•]\s*)?["\']?[a-zA-Z][a-zA-Z0-9_-]{1,32}["\']?\s*[:=]\s*'
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _truncate_at_boundary(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    cut = text[:max_len]
    for sep in ("。", "；", ". ", "; ", " "):
        idx = cut.rfind(sep)
        if idx >= max_len // 2:
            return cut[: idx + (1 if sep in ("。", "；") else 0)].rstrip(" ,;；，")
    return cut.rstrip(" ,;；，")


def _is_english_dominant(text: str) -> bool:
    return bool(text) and bool(_LATIN_RE.search(text)) and not bool(_CJK_RE.search(text))


def extract_audio_cues(prev_prompt: str, max_len: int = 480, *, exclude_vocal: bool = False) -> str:
    """Extract only voice/audio/BGM segments from the preceding video prompt without cutting mid-word."""
    raw = (prev_prompt or "").strip()
    if not raw:
        return ""
    parts = [p.strip() for p in re.split(r"[\n。；;，]+", raw) if p.strip()]
    picked: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if not _AUDIO_CUE_RE.search(p):
            continue
        if exclude_vocal and _VOCAL_CUE_RE.search(p):
            continue
        cleaned = _STRUCTURED_KEY_RE.sub("", p).strip(" \"'`")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            picked.append(cleaned)
    if not picked:
        return ""
    joiner = "; " if _is_english_dominant(raw) else "；"
    out = ""
    for seg in picked:
        cand = f"{out}{joiner}{seg}" if out else seg
        if len(cand) <= max_len:
            out = cand
        elif not out:
            out = _truncate_at_boundary(seg, max_len)
            break
        else:
            break
    return out


def collect_video_source_prompt(conn: sqlite3.Connection, video_node: sqlite3.Row) -> str:
    direct = (video_node["prompt"] or "").strip()
    if direct:
        return direct
    ups = collect_inputs(conn, video_node)
    parts: list[str] = []
    for u in ups:
        if u["type"] in ("text", "sticky-note"):
            txt = (u["prompt"] or u["content"] or "").strip()
            if txt:
                parts.append(txt)
    return "\n".join(parts).strip()


DEFAULT_RELAY_LAST_OFFSET_SEC = 0.05


def parse_video_relay_config(raw_content: str | None) -> tuple[float, bool, str]:
    """Parse video-relay node content JSON -> (last_offset_sec, wrap_prompt, legacy_prompt)."""
    raw = (raw_content or "").strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except Exception:
            obj = None
        if isinstance(obj, dict):
            val = obj.get("lastOffsetSec")
            try:
                sec = float(val) if val is not None and not isinstance(val, bool) else DEFAULT_RELAY_LAST_OFFSET_SEC
            except (TypeError, ValueError):
                sec = DEFAULT_RELAY_LAST_OFFSET_SEC
            if not math.isfinite(sec) or sec < 0:
                sec = DEFAULT_RELAY_LAST_OFFSET_SEC
            wrap_prompt = bool(obj.get("wrapPrompt", False))
            return sec, wrap_prompt, ""
    return DEFAULT_RELAY_LAST_OFFSET_SEC, False, raw


def _inject_no_dialogue(text: str) -> str:
    if not text or _NO_DIALOGUE_PRESENT_RE.search(text):
        return text
    is_h3 = "integrated_multimodal_description:" in text or "overall_soundscape:" in text
    if is_h3:
        clause = "No dialogue, no spoken voice, characters remain silent."
        if _H3_SOUNDSCAPE_RE.search(text):
            def _append_soundscape(m: re.Match[str]) -> str:
                seg = m.group(1).rstrip()
                sep = "" if seg.endswith((".", "!", "?", "。", "！", "？")) else "."
                return f"{seg}{sep} {clause}"
            return _H3_SOUNDSCAPE_RE.sub(_append_soundscape, text, count=1)
        return f"{text.rstrip()}\n\noverall_soundscape: {clause}"
    sep = "" if text.endswith((".", "!", "?", "。", "！", "？")) else ("。" if _CJK_RE.search(text) and not _LATIN_RE.search(text) else ".")
    return f"{text}{sep} no dialogue, no speech, characters remain silent."


def build_video_relay_effective_prompt(
    own_prompt: str,
    prev_video_prompt: str = "",
    *,
    wrap_prompt: bool = False,
    no_dialogue: bool = False,
) -> str:
    own = (own_prompt or "").strip()
    audio_cues = extract_audio_cues(prev_video_prompt, exclude_vocal=no_dialogue)
    use_en = _is_english_dominant(own or prev_video_prompt)

    def _finish(out: str) -> str:
        return _inject_no_dialogue(out) if no_dialogue else out

    if own and not wrap_prompt:
        if (
            audio_cues
            and audio_cues not in own
            and "overall_soundscape:" not in own
            and "non_diegetic_music:" not in own
        ):
            if use_en:
                sep = "" if own.endswith((".", "!", "?", "。", "！", "？")) else "."
                return _finish(f"{own}{sep} Audio continuity: {audio_cues}.")
            sep = "" if own.endswith(("。", "！", "？", ".", "!", "?")) else "。"
            return _finish(f"{own}{sep}声音延续：{audio_cues}。")
        return _finish(own)
    if use_en:
        audio_clause = (
            f"Audio continuity: {audio_cues}. "
            if audio_cues and audio_cues not in own
            else ""
        )
        if own:
            sep = "" if own.endswith((".", "!", "?", "。", "！", "？")) else "."
            return _finish(
                f"Continue seamlessly from the reference last frame: {own}{sep} "
                f"{audio_clause}Maintain consistent character appearance, lighting, and visual style without abrupt cuts."
            )
        return _finish(
            f"Continue seamlessly from the reference last frame, preserving composition, character appearance, lighting, and scene. "
            f"{audio_clause}Evolve subtle motion and camera movement naturally without repeating completed actions or abrupt cuts."
        )
    audio_clause = f"声音延续：{audio_cues}。" if audio_cues and audio_cues not in own else ""
    if own:
        sep = "" if own.endswith(("。", "！", "？", ".", "!", "?")) else "。"
        return _finish(f"紧接参考图（原视频尾帧）画面自然续接：{own}{sep}{audio_clause}保持人物外观、画风、光影与场景连贯一致。")
    return _finish(
        f"紧接参考图（原视频尾帧）的画面构图、人物外观、光影色调与场景，{audio_clause}"
        "顺畅自然地延续当前状态并继续演绎后续细微动作与镜头运动，"
        "保持画面连贯、节奏自然，不要重复前段已完成的动作，也不要突兀跳切。"
    )


def _resolve_gen_engine(r: sqlite3.Row) -> str:
    if r["type"] == "workflow":
        return "workflow"
    return "local"


async def list_generation_requests(args: dict[str, Any]) -> dict[str, Any]:
    project_id = opt_str(args, "projectId")

    def _run() -> dict[str, Any]:
        with db_transaction() as conn:
            if project_id:
                rows = conn.execute(
                    """
                    SELECT n.*, p.name AS project_name
                    FROM canvas_nodes n
                    LEFT JOIN projects p ON p.id = n.project_id
                    WHERE n.project_id = ? AND n.gen_status IN ('queued', 'working')
                    ORDER BY n.updated_at DESC
                    """,
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT n.*, p.name AS project_name
                    FROM canvas_nodes n
                    LEFT JOIN projects p ON p.id = n.project_id
                    WHERE n.gen_status IN ('queued', 'working')
                    ORDER BY n.updated_at DESC
                    """
                ).fetchall()
            def _row_prompt(r: sqlite3.Row) -> str:
                p = (r["prompt"] or "").strip()
                if p:
                    return p
                if r["type"] in ("workflow", "video-relay", "llm-prompt"):
                    return ""
                return (r["content"] or "").strip()

            def _row_progress(r: sqlite3.Row) -> dict[str, Any] | None:
                if r["type"] != "workflow":
                    return None
                prog = get_comfy_progress(str(r["gen_task_id"] or ""), str(r["id"]))
                if not prog:
                    return None
                return {
                    "state": str(prog.get("state") or "queued"),
                    "value": int(prog.get("value") or 0),
                    "max": int(prog.get("max") or 0),
                    "percent": int(prog.get("percent") or 0),
                    "node": prog.get("node"),
                }

            return {
                "requests": [
                    {
                        "projectId": r["project_id"],
                        "projectName": r["project_name"] or "",
                        "nodeId": r["id"],
                        "nodeSeq": r["seq"],
                        "nodeTitle": r["title"],
                        "nodeType": r["type"],
                        "seq": r["seq"],
                        "title": r["title"],
                        "type": r["type"],
                        "genKind": r["gen_kind"],
                        "genEngine": _resolve_gen_engine(r),
                        "genRatio": r["gen_ratio"],
                        "genSize": r["gen_size"],
                        "genDuration": r["gen_duration"],
                        "prompt": _row_prompt(r),
                        "genStatus": r["gen_status"],
                        "genError": r["gen_error"],
                        "genStartedAt": iso_from_ms(r["gen_started_at"]),
                        "progress": _row_progress(r),
                    }
                    for r in rows
                ]
            }

    return await asyncio.to_thread(_run)


async def process_queue(args: dict[str, Any]) -> dict[str, Any]:
    project_id = opt_str(args, "projectId")

    def _run() -> dict[str, Any]:
        from ..workflows import is_workflow_polling

        recovered = 0
        with db_transaction() as conn:
            cutoff = now_ms() - 20 * 60 * 1000
            if project_id:
                stale = conn.execute(
                    """
                    SELECT id, type FROM canvas_nodes
                    WHERE project_id = ? AND gen_status = 'working'
                      AND gen_started_at IS NOT NULL AND gen_started_at < ?
                    """,
                    (project_id, cutoff),
                ).fetchall()
            else:
                stale = conn.execute(
                    """
                    SELECT id, type FROM canvas_nodes
                    WHERE gen_status = 'working'
                      AND gen_started_at IS NOT NULL AND gen_started_at < ?
                    """,
                    (cutoff,),
                ).fetchall()
            for s in stale:
                if s["type"] == "workflow" and is_workflow_polling(s["id"]):
                    continue
                mark_node_failed(
                    conn,
                    s["id"],
                    "任务长时间无响应，已自动结束",
                    engine="workflow" if s["type"] == "workflow" else "local",
                )
                recovered += 1

            if project_id:
                remaining = conn.execute(
                    "SELECT COUNT(*) AS c FROM canvas_nodes WHERE project_id = ? AND gen_status = 'queued'",
                    (project_id,),
                ).fetchone()["c"]
            else:
                remaining = conn.execute(
                    "SELECT COUNT(*) AS c FROM canvas_nodes WHERE gen_status = 'queued'"
                ).fetchone()["c"]

        return {
            "ok": True,
            "dispatched": 0,
            "processed": 0,
            "recovered": recovered,
            "mirrored": 0,
            "pendingMirrors": 0,
            "remaining": int(remaining),
            "framesRepaired": 0,
        }

    return await asyncio.to_thread(_run)


async def stop_generation(args: dict[str, Any]) -> dict[str, Any]:
    node_id = req_str(args, "nodeId", min_len=1)

    def _cancel_db() -> tuple[str | None, str | None]:
        with db_transaction() as conn:
            node = get_node_row(conn, node_id)
            if not node:
                return None, None
            ntype = node["type"]
            task_id = node["gen_task_id"]
            if not task_id and ntype == "workflow" and node["content"]:
                try:
                    import json as _json

                    cfg = _json.loads(node["content"])
                    if isinstance(cfg, dict) and cfg.get("lastPromptId"):
                        task_id = str(cfg["lastPromptId"])
                except Exception:
                    pass
            conn.execute(
                """
                UPDATE canvas_nodes SET
                    status='idle', gen_status='idle', gen_error=NULL,
                    gen_started_at=NULL, gen_task_id=NULL, gen_claim_token=NULL, updated_at=?
                WHERE id=?
                """,
                (now_ms(), node_id),
            )
            record_generation_outcome(
                conn,
                node,
                status="stopped",
                error="用户已停止",
                gen_engine="workflow" if ntype == "workflow" else "local",
            )
            return ntype, task_id

    ntype, task_id = await asyncio.to_thread(_cancel_db)
    if ntype == "workflow" and task_id:
        await stop_comfy_prompt(task_id, node_id=node_id)
    return {"ok": True}


def register_generation_actions() -> None:
    register_action("listGenerationRequests", list_generation_requests)
    register_action("processQueue", process_queue)
    register_action("stopGeneration", stop_generation)
