import json

import httpx
import pytest
from pydantic import BaseModel

from shortlist import ai
from shortlist.ai import groq
from shortlist.ai.schema import strict_schema


class Inner(BaseModel):
    title: str
    n: int


class Outer(BaseModel):
    items: list[Inner]
    note: str


def test_strict_schema_keeps_a_field_named_title():
    schema = strict_schema(Outer)
    inner = schema["$defs"]["Inner"]
    assert inner["required"] == ["title", "n"]
    assert "title" in inner["properties"]
    assert inner["additionalProperties"] is False
    assert schema["additionalProperties"] is False
    assert "title" not in schema  # the keyword is dropped


def test_config_hides_key_in_repr():
    cfg = ai.AIConfig("groq", "openai/gpt-oss-120b", "gsk_secret")
    assert "gsk_secret" not in repr(cfg)


def test_unknown_provider_rejected():
    with pytest.raises(ai.AIError):
        ai.AIConfig("nope", "m", "k")


def test_config_from_env_defaults(monkeypatch):
    for var in ("AI_PROVIDER", "AI_MODEL_FAST", "AI_MODEL_WRITER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_x")
    cfg = ai.config_from_env("fast")
    assert (cfg.provider, cfg.model) == ("groq", "openai/gpt-oss-120b")


@pytest.mark.anyio
async def test_groq_request_and_validation(monkeypatch):
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers["authorization"]
        content = json.dumps({"items": [{"title": "a", "n": 1}], "note": "ok"})
        return httpx.Response(200, json={"model": "openai/gpt-oss-120b", "choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

    original = groq.complete_json

    async def patched(cfg, system, user, schema):
        return await original(cfg, system, user, schema, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(groq, "complete_json", patched)
    cfg = ai.AIConfig("groq", "openai/gpt-oss-120b", "gsk_secret")
    result = await ai.generate(cfg, "sys", "user", Outer)
    assert result.value.items[0].n == 1
    assert captured["auth"] == "Bearer gsk_secret"
    assert captured["body"]["response_format"]["json_schema"]["strict"] is True


@pytest.mark.anyio
async def test_groq_error_has_no_key(monkeypatch):
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    cfg = ai.AIConfig("groq", "openai/gpt-oss-120b", "gsk_secret")
    with pytest.raises(ai.AIError) as exc:
        await groq.complete_json(cfg, "s", "u", Outer, transport=httpx.MockTransport(handler))
    assert "gsk_secret" not in str(exc.value)


GROQ_429 = {"error": {"message": "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_secret123` "
                      "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 6877, Requested 2565. "
                      "Please try again in 0.01s. Need more tokens? Upgrade to Dev Tier today at https://x"}}


def _ok_response():
    content = json.dumps({"items": [], "note": "ok"})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


@pytest.mark.anyio
async def test_groq_waits_and_retries_per_minute_limit():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, json=GROQ_429) if len(calls) < 3 else _ok_response()

    cfg = ai.AIConfig("groq", "openai/gpt-oss-120b", "gsk_secret")
    raw, _ = await groq.complete_json(cfg, "s", "u", Outer, transport=httpx.MockTransport(handler))
    assert len(calls) == 3 and json.loads(raw)["note"] == "ok"


@pytest.mark.anyio
async def test_groq_does_not_wait_for_a_daily_limit():
    calls = []
    daily = {"error": {"message": "Rate limit reached on tokens per day (TPD). Please try again in 12m30s."}}

    def handler(request):
        calls.append(1)
        return httpx.Response(429, json=daily)

    cfg = ai.AIConfig("groq", "openai/gpt-oss-120b", "gsk_secret")
    with pytest.raises(ai.AIError, match="rate limit"):
        await groq.complete_json(cfg, "s", "u", Outer, transport=httpx.MockTransport(handler))
    assert len(calls) == 1


def test_groq_error_drops_org_id_and_upsell():
    message = groq._error_message(httpx.Response(429, json=GROQ_429))
    assert "org_secret123" not in message and "Need more tokens" not in message
    assert groq._retry_after(httpx.Response(429, json=GROQ_429)) == pytest.approx(0.01)
