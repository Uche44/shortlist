"""Groq adapter, using its OpenAI-compatible chat completions endpoint over httpx."""

from __future__ import annotations

import asyncio
import re

import httpx
from pydantic import BaseModel

from shortlist.ai import AIConfig, AIError
from shortlist.ai.schema import strict_schema

BASE_URL = "https://api.groq.com/openai/v1"
TIMEOUT = httpx.Timeout(120.0, connect=10.0)
# The free tier allows 8,000 tokens a minute, so short waits are normal.
MAX_WAIT_SECONDS = 65.0
MAX_TRIES = 5


async def complete_json(
    cfg: AIConfig,
    system: str,
    user: str,
    schema: type[BaseModel],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str]:
    body = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": True, "schema": strict_schema(schema)},
        },
        "max_completion_tokens": 8000,
    }
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=TIMEOUT, transport=transport) as client:
            for attempt in range(1, MAX_TRIES + 1):
                resp = await client.post("/chat/completions", json=body, headers=headers)
                if resp.status_code != 429 or attempt == MAX_TRIES:
                    break
                wait = _retry_after(resp)
                if wait is None or wait > MAX_WAIT_SECONDS:
                    break  # a daily limit, not a per-minute one: don't wait for it
                await asyncio.sleep(wait + 0.5)
    except httpx.HTTPError as exc:
        raise AIError(f"Couldn't reach Groq ({type(exc).__name__})") from None

    if resp.status_code == 429:
        raise AIError(f"Groq rate limit reached: {_error_message(resp)}")
    if resp.status_code != 200:
        raise AIError(f"Groq returned HTTP {resp.status_code}: {_error_message(resp)}")
    data = resp.json()
    try:
        choice = data["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIError("Groq returned an unexpected response shape") from None
    if choice.get("finish_reason") == "length":
        raise AIError("Groq stopped before finishing (output limit)")
    if not content:
        raise AIError("Groq returned an empty answer")
    return content, data.get("model", cfg.model)


def _error_message(resp: httpx.Response) -> str:
    try:
        message = str(resp.json().get("error", {}).get("message", ""))
    except ValueError:
        return ""
    # drop the organization id and upsell link Groq includes
    message = re.sub(r"\s*in organization `[^`]*`", "", message)
    return message.split(" Need more tokens?")[0][:300]


def _retry_after(resp: httpx.Response) -> float | None:
    header = resp.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    match = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", _error_message(resp))
    if match:
        return int(match.group(1) or 0) * 60 + float(match.group(2))
    return None
