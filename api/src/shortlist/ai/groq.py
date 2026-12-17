"""Groq adapter, using its OpenAI-compatible chat completions endpoint over httpx."""

from __future__ import annotations

import httpx
from pydantic import BaseModel

from shortlist.ai import AIConfig, AIError
from shortlist.ai.schema import strict_schema

BASE_URL = "https://api.groq.com/openai/v1"
TIMEOUT = httpx.Timeout(120.0, connect=10.0)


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
            resp = await client.post("/chat/completions", json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise AIError(f"Couldn't reach Groq ({type(exc).__name__})") from None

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
        return str(resp.json().get("error", {}).get("message", ""))[:300]
    except ValueError:
        return ""
