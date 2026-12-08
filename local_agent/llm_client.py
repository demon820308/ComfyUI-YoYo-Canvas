"""Unified streaming LLM client supporting OpenAI-compatible and Anthropic APIs.

Uses httpx directly (already installed in ComfyUI's python_embeded) so no extra
provider SDK is required. Emits normalized streaming events for text, thinking,
tool calls, and token usage.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx


@dataclass
class ToolCallChunk:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class StreamEvent:
    # kind: "thinking_delta" | "thinking_block" | "text_delta" | "tool_call" | "usage" | "done"
    kind: str
    text: str = ""
    tool_call: ToolCallChunk | None = None
    usage: dict[str, int] | None = None
    thinking_block: dict[str, Any] | None = None


def _openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in tools
    ]


def _anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["input_schema"],
        }
        for t in tools
    ]


def _to_openai_messages(system_prompt: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_prompt:
        out.append({"role": "system", "content": system_prompt})
    for m in messages:
        role = m["role"]
        if role == "user":
            images = m.get("images") or []
            if images:
                parts: list[dict[str, Any]] = []
                if m.get("text"):
                    parts.append({"type": "text", "text": m["text"]})
                for img in images:
                    parts.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{img['media_type']};base64,{img['data']}"},
                        }
                    )
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": m.get("text", "")})
        elif role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
            tcs = m.get("tool_calls") or []
            if tcs:
                msg["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                        },
                    }
                    for tc in tcs
                ]
            out.append(msg)
        elif role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m["tool_call_id"],
                    "content": m.get("text", ""),
                }
            )
    return out


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "user":
            blocks: list[dict[str, Any]] = []
            for img in m.get("images") or []:
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img["media_type"],
                            "data": img["data"],
                        },
                    }
                )
            if m.get("text"):
                blocks.append({"type": "text", "text": m["text"]})
            if not blocks:
                blocks.append({"type": "text", "text": " "})
            # Anthropic forbids two consecutive user messages; merge into the preceding user turn
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": "user", "content": blocks})
        elif role == "assistant":
            blocks = []
            for tb in m.get("thinking_blocks") or []:
                if isinstance(tb, dict) and tb.get("type") in ("thinking", "redacted_thinking"):
                    blocks.append(tb)
            if m.get("text"):
                blocks.append({"type": "text", "text": m["text"]})
            for tc in m.get("tool_calls") or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": tc["name"],
                        "input": tc.get("arguments", {}),
                    }
                )
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "tool":
            tool_block = {
                "type": "tool_result",
                "tool_use_id": m["tool_call_id"],
                "content": m.get("text", ""),
            }
            if m.get("is_error"):
                tool_block["is_error"] = True
            # Anthropic requires consecutive tool_result blocks merged into one user turn
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(tool_block)
            else:
                out.append({"role": "user", "content": [tool_block]})
    return out


async def stream_llm(
    profile: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    cancel_event: asyncio.Event | None = None,
) -> AsyncIterator[StreamEvent]:
    provider = (profile.get("provider") or "openai").lower()
    if provider == "anthropic":
        async for ev in _stream_anthropic(profile, system_prompt, messages, tools, cancel_event):
            yield ev
    else:
        async for ev in _stream_openai(profile, system_prompt, messages, tools, cancel_event):
            yield ev


_VERSION_SEG_RE = re.compile(r"/v\d+(?:alpha|beta)?(?:/|$)", re.IGNORECASE)


def _ensure_v1_if_needed(base: str) -> str:
    """Append /v1 unless the URL path already contains a version segment (e.g. /v1, /v3, /v4, /v1beta)."""
    path = urlparse(base).path.rstrip("/")
    if _VERSION_SEG_RE.search(path + "/"):
        return base
    return f"{base}/v1"


def _resolve_openai_url(base_url: str, endpoint: str) -> str:
    b = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if b.endswith(suffix):
            b = b[: -len(suffix)]
            break
    b = _ensure_v1_if_needed(b)
    return f"{b}/chat/completions" if endpoint == "chat" else f"{b}/models"


def _resolve_anthropic_url(base_url: str, endpoint: str) -> str:
    b = (base_url or "https://api.anthropic.com").strip().rstrip("/")
    for suffix in ("/messages", "/models"):
        if b.endswith(suffix):
            b = b[: -len(suffix)]
            break
    b = _ensure_v1_if_needed(b)
    return f"{b}/messages" if endpoint == "messages" else f"{b}/models"


async def _stream_openai(
    profile: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    cancel_event: asyncio.Event | None,
) -> AsyncIterator[StreamEvent]:
    url = _resolve_openai_url(profile.get("base_url") or "", "chat")
    api_key = profile.get("api_key") or ""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for k, v in (profile.get("extra_headers") or {}).items():
        headers[str(k)] = str(v)

    payload: dict[str, Any] = {
        "model": profile.get("model") or "gpt-4o",
        "messages": _to_openai_messages(system_prompt, messages),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if profile.get("max_tokens"):
        payload["max_tokens"] = int(profile["max_tokens"])
    if profile.get("temperature") is not None:
        payload["temperature"] = float(profile["temperature"])
    if tools:
        payload["tools"] = _openai_tools(tools)

    pending_calls: dict[int, dict[str, str]] = {}
    usage: dict[str, int] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30.0, read=180.0, write=30.0, pool=30.0)) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise RuntimeError(f"OpenAI API error {resp.status_code}: {body[:500]}")

            async for line in resp.aiter_lines():
                if cancel_event and cancel_event.is_set():
                    raise asyncio.CancelledError()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if isinstance(chunk.get("usage"), dict):
                    u = chunk["usage"]
                    usage["input_tokens"] = int(u.get("prompt_tokens") or 0)
                    usage["output_tokens"] = int(u.get("completion_tokens") or 0)
                    usage["total_tokens"] = int(u.get("total_tokens") or (usage["input_tokens"] + usage["output_tokens"]))
                    details = u.get("prompt_tokens_details") or {}
                    usage["cache_read_input_tokens"] = int(details.get("cached_tokens") or 0)

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                # DeepSeek-R1 / QwQ / OpenRouter reasoning_content support
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    yield StreamEvent(kind="thinking_delta", text=reasoning)

                content = delta.get("content")
                if isinstance(content, str) and content:
                    yield StreamEvent(kind="text_delta", text=content)

                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    slot = pending_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]

    for idx in sorted(pending_calls):
        slot = pending_calls[idx]
        raw_args = slot["arguments"].strip() or "{}"
        try:
            parsed = json.loads(raw_args)
            if not isinstance(parsed, dict):
                parsed = {"value": parsed}
        except json.JSONDecodeError:
            parsed = {"_raw": raw_args}
        yield StreamEvent(
            kind="tool_call",
            tool_call=ToolCallChunk(
                id=slot["id"] or f"call_{idx}",
                name=slot["name"],
                arguments=parsed,
            ),
        )

    yield StreamEvent(kind="usage", usage=usage)
    yield StreamEvent(kind="done")


async def _stream_anthropic(
    profile: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    cancel_event: asyncio.Event | None,
) -> AsyncIterator[StreamEvent]:
    url = _resolve_anthropic_url(profile.get("base_url") or "", "messages")
    api_key = profile.get("api_key") or ""
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": "2023-06-01",
    }
    if api_key:
        headers["x-api-key"] = api_key
        if "api.anthropic.com" not in url:
            headers["Authorization"] = f"Bearer {api_key}"
    for k, v in (profile.get("extra_headers") or {}).items():
        headers[str(k)] = str(v)

    max_tokens = int(profile.get("max_tokens") or 16384)
    payload: dict[str, Any] = {
        "model": profile.get("model") or "claude-sonnet-4-20250514",
        "max_tokens": max_tokens,
        "messages": _to_anthropic_messages(messages),
        "stream": True,
    }
    if system_prompt:
        payload["system"] = system_prompt
    if tools:
        payload["tools"] = _anthropic_tools(tools)

    thinking_enabled = bool(profile.get("thinking_enabled"))
    thinking_budget = int(profile.get("thinking_budget") or 0)
    if thinking_enabled and thinking_budget >= 1024 and max_tokens > thinking_budget:
        payload["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget}
        # Anthropic requires temperature=1 when extended thinking is enabled
        payload["temperature"] = 1.0
    else:
        if not thinking_enabled:
            payload["thinking"] = {"type": "disabled"}
        if profile.get("temperature") is not None:
            payload["temperature"] = float(profile["temperature"])

    active_blocks: dict[int, dict[str, Any]] = {}
    usage: dict[str, int] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30.0, read=180.0, write=30.0, pool=30.0)) as client:
        for attempt in range(2):
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    if (
                        attempt == 0
                        and resp.status_code == 400
                        and "thinking" in payload
                        and ("adaptive thinking" in body or "thinking.type" in body)
                    ):
                        payload = {k: v for k, v in payload.items() if k != "thinking"}
                        continue
                    raise RuntimeError(f"Anthropic API error {resp.status_code}: {body[:500]}")

                async for line in resp.aiter_lines():
                    if cancel_event and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        ev = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    ev_type = ev.get("type")
                    if ev_type == "message_start":
                        u = (ev.get("message") or {}).get("usage") or {}
                        usage["input_tokens"] = int(u.get("input_tokens") or 0)
                        usage["cache_read_input_tokens"] = int(u.get("cache_read_input_tokens") or 0)
                        usage["cache_creation_input_tokens"] = int(u.get("cache_creation_input_tokens") or 0)
                    elif ev_type == "message_delta":
                        u = ev.get("usage") or {}
                        if "output_tokens" in u:
                            usage["output_tokens"] = int(u["output_tokens"] or 0)
                    elif ev_type == "content_block_start":
                        idx = int(ev.get("index", 0))
                        blk = ev.get("content_block") or {}
                        active_blocks[idx] = {
                            "type": blk.get("type"),
                            "id": blk.get("id", ""),
                            "name": blk.get("name", ""),
                            "input_json": "",
                            "thinking": blk.get("thinking", ""),
                            "signature": blk.get("signature", ""),
                            "data": blk.get("data", ""),
                        }
                    elif ev_type == "content_block_delta":
                        idx = int(ev.get("index", 0))
                        delta = ev.get("delta") or {}
                        d_type = delta.get("type")
                        if d_type == "thinking_delta" and delta.get("thinking"):
                            if idx in active_blocks:
                                active_blocks[idx]["thinking"] += delta["thinking"]
                            yield StreamEvent(kind="thinking_delta", text=delta["thinking"])
                        elif d_type == "signature_delta" and delta.get("signature"):
                            if idx in active_blocks:
                                active_blocks[idx]["signature"] += delta["signature"]
                        elif d_type == "text_delta" and delta.get("text"):
                            yield StreamEvent(kind="text_delta", text=delta["text"])
                        elif d_type == "input_json_delta" and idx in active_blocks:
                            active_blocks[idx]["input_json"] += delta.get("partial_json", "")
                    elif ev_type == "content_block_stop":
                        idx = int(ev.get("index", 0))
                        blk = active_blocks.pop(idx, None)
                        if blk and blk["type"] == "thinking" and blk.get("signature"):
                            yield StreamEvent(
                                kind="thinking_block",
                                thinking_block={
                                    "type": "thinking",
                                    "thinking": blk["thinking"],
                                    "signature": blk["signature"],
                                },
                            )
                        elif blk and blk["type"] == "redacted_thinking" and blk.get("data"):
                            yield StreamEvent(
                                kind="thinking_block",
                                thinking_block={
                                    "type": "redacted_thinking",
                                    "data": blk["data"],
                                },
                            )
                        elif blk and blk["type"] == "tool_use":
                            raw = blk["input_json"].strip() or "{}"
                            try:
                                parsed = json.loads(raw)
                                if not isinstance(parsed, dict):
                                    parsed = {"value": parsed}
                            except json.JSONDecodeError:
                                parsed = {"_raw": raw}
                            yield StreamEvent(
                                kind="tool_call",
                                tool_call=ToolCallChunk(
                                    id=blk["id"] or f"toolu_{idx}",
                                    name=blk["name"],
                                    arguments=parsed,
                                ),
                            )
                    elif ev_type == "error":
                        err = ev.get("error") or {}
                        raise RuntimeError(f"Anthropic stream error: {err.get('message') or ev}")
                break

    usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    yield StreamEvent(kind="usage", usage=usage)
    yield StreamEvent(kind="done")


async def fetch_models(profile: dict[str, Any]) -> list[str]:
    """Fetch available model IDs from an OpenAI-compatible or Anthropic endpoint."""
    provider = (profile.get("provider") or "openai").lower()
    api_key = (profile.get("api_key") or "").strip()
    headers: dict[str, str] = {}
    if provider == "anthropic":
        url = _resolve_anthropic_url(profile.get("base_url") or "", "models")
        headers["anthropic-version"] = "2023-06-01"
        if api_key:
            headers["x-api-key"] = api_key
            headers["Authorization"] = f"Bearer {api_key}"
    else:
        url = _resolve_openai_url(profile.get("base_url") or "", "models")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    for k, v in (profile.get("extra_headers") or {}).items():
        headers[str(k)] = str(v)

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(url, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"GET {url} failed ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()

    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        items = data.get("models") if isinstance(data, dict) else []
    models: list[str] = []
    for item in items or []:
        if isinstance(item, dict) and item.get("id"):
            models.append(str(item["id"]))
        elif isinstance(item, dict) and item.get("name"):
            models.append(str(item["name"]))
        elif isinstance(item, str):
            models.append(item)
    return sorted(set(models))


async def test_profile_connection(profile: dict[str, Any]) -> dict[str, Any]:
    """Quick non-tool ping to verify API key, base URL, and model."""
    chunks: list[str] = []
    thinking_on = bool(profile.get("thinking_enabled"))
    budget = int(profile.get("thinking_budget") or 1024)
    ping_max_tokens = max(32, budget + 256) if thinking_on else 32
    async for ev in stream_llm(
        profile={**profile, "max_tokens": ping_max_tokens},
        system_prompt="Reply with OK.",
        messages=[{"role": "user", "text": "Say OK"}],
        tools=[],
    ):
        if ev.kind == "text_delta":
            chunks.append(ev.text)
    return {"ok": True, "reply": "".join(chunks).strip()[:100]}
