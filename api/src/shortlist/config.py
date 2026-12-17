"""Settings read from the environment. Nothing here is ever logged."""

import os

DEFAULT_AI_PROVIDER = "groq"
DEFAULT_AI_MODEL = "openai/gpt-oss-120b"
DEFAULT_COMPARE_CLAUDE_MODEL = "claude-opus-5-5"


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or default


def require_env(name: str) -> str:
    value = env(name)
    if not value:
        raise RuntimeError(f"{name} is not set. Add it to .env (see .env.example).")
    return value
