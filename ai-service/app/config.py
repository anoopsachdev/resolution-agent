"""Settings from environment variables. Defaults run fully offline, with no API key."""

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    model_backend: str = "policy"          # "policy" (offline, default) or "claude"
    claude_model: str = "claude-sonnet-5-5"
    optimised: bool = True                 # use the optimised agent path (identical decisions)
    cache_ttl_seconds: float = 300.0
    session_ttl_seconds: int = 1800        # 30 minutes
    turn_timeout_seconds: float = 30.0
    redis_url: str | None = None
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model_backend=os.environ.get("MODEL_BACKEND", "policy").strip().lower(),
            claude_model=os.environ.get("CLAUDE_MODEL", cls.claude_model),
            optimised=_bool("AGENT_OPTIMISED", True),
            cache_ttl_seconds=float(os.environ.get("CACHE_TTL_SECONDS", 300)),
            session_ttl_seconds=int(os.environ.get("SESSION_TTL_SECONDS", 1800)),
            turn_timeout_seconds=float(os.environ.get("TURN_TIMEOUT_SECONDS", 30)),
            redis_url=os.environ.get("REDIS_URL") or None,
            log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        )


def build_model(settings: Settings):
    from resolution_agent.models import ClaudeModel, PolicyModel

    if settings.model_backend == "claude":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("MODEL_BACKEND=claude needs ANTHROPIC_API_KEY")
        return ClaudeModel(model=settings.claude_model)
    if settings.model_backend != "policy":
        raise RuntimeError(f"Unknown MODEL_BACKEND '{settings.model_backend}' (use 'policy' or 'claude')")
    return PolicyModel()
