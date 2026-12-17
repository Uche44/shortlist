"""The one interface every AI call goes through.

Callers build an `AIConfig` (provider, model, key) and call `generate`. Nothing
else in the codebase talks to a provider directly, so a user's own key can be
supported later by building a different `AIConfig`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from shortlist import config

T = TypeVar("T", bound=BaseModel)

PROVIDERS = ("groq", "anthropic")
KEY_ENV = {"groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


class AIError(Exception):
    """An AI call failed. The message never contains the API key."""


@dataclass(frozen=True)
class AIConfig:
    provider: str
    model: str
    api_key: str = field(repr=False)

    def __post_init__(self) -> None:
        if self.provider not in PROVIDERS:
            raise AIError(f"Unknown AI provider: {self.provider!r}")
        if not self.api_key:
            raise AIError(f"No API key for provider {self.provider!r}")


@dataclass(frozen=True)
class AIResult[T]:
    value: T
    provider: str
    model_requested: str
    model_served: str


def config_from_env(role: str = "writer") -> AIConfig:
    """The app's default config. `role` is 'fast' (facts, scores) or 'writer' (emails)."""
    provider = config.env("AI_PROVIDER", config.DEFAULT_AI_PROVIDER)
    model_var = "AI_MODEL_FAST" if role == "fast" else "AI_MODEL_WRITER"
    model = config.env(model_var, config.DEFAULT_AI_MODEL)
    if provider not in KEY_ENV:
        raise AIError(f"Unknown AI provider: {provider!r}")
    return AIConfig(provider, model, config.require_env(KEY_ENV[provider]))


def compare_claude_config() -> AIConfig:
    """Only for the milestone 1 comparison."""
    model = config.env("COMPARE_CLAUDE_MODEL", config.DEFAULT_COMPARE_CLAUDE_MODEL)
    return AIConfig("anthropic", model, config.require_env("ANTHROPIC_API_KEY"))


async def generate(cfg: AIConfig, system: str, user: str, schema: type[T]) -> AIResult[T]:
    """Ask the model for JSON matching `schema` and validate it with Pydantic."""
    if cfg.provider == "groq":
        from shortlist.ai import groq as adapter
    elif cfg.provider == "anthropic":
        from shortlist.ai import anthropic_claude as adapter
    else:  # guarded by AIConfig, kept for clarity
        raise AIError(f"Unknown AI provider: {cfg.provider!r}")

    raw_json, served = await adapter.complete_json(cfg, system, user, schema)
    try:
        value = schema.model_validate_json(raw_json)
    except ValidationError as exc:
        raise AIError(f"{cfg.provider} returned JSON that doesn't match the schema: {exc.error_count()} errors") from None
    return AIResult(value, cfg.provider, cfg.model, served)
