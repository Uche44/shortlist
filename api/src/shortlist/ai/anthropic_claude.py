"""Claude adapter, using the official Anthropic SDK with structured outputs."""

from __future__ import annotations

import anthropic
from pydantic import BaseModel

from shortlist.ai import AIConfig, AIError
from shortlist.ai.schema import strict_schema


def _client(cfg: AIConfig) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=cfg.api_key)


async def complete_json(cfg: AIConfig, system: str, user: str, schema: type[BaseModel]) -> tuple[str, str]:
    client = _client(cfg)
    try:
        response = await client.beta.messages.create(
            model=cfg.model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={
                "effort": "high",
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
            },
            # If the model declines for policy reasons, the server retries on its
            # default fallback model. `model_served` records which model answered.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.APIConnectionError:
        raise AIError("Couldn't reach Anthropic") from None
    except anthropic.RateLimitError:
        raise AIError("Anthropic rate limit reached, try again shortly") from None
    except anthropic.AuthenticationError:
        raise AIError("Anthropic rejected the API key") from None
    except anthropic.APIStatusError as exc:
        raise AIError(f"Anthropic returned HTTP {exc.status_code}: {_api_message(exc)}") from None
    finally:
        await client.close()

    if response.stop_reason == "refusal":
        raise AIError("Claude declined this request")
    if response.stop_reason == "max_tokens":
        raise AIError("Claude stopped before finishing (output limit)")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise AIError("Claude returned no text")
    return text, response.model


def _api_message(exc: anthropic.APIStatusError) -> str:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return str(error.get("message", ""))[:300]
