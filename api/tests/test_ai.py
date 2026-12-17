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
