"""Settings in one place, so evals can compare configurations."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AgentConfig:
    model: str = os.environ.get("WEBAGENT_MODEL", "claude-opus-5-5")
    # Opus 5.5 defaults to "medium"; set it explicitly so runs are comparable.
    effort: str = os.environ.get("WEBAGENT_EFFORT", "high")
    max_tokens: int = 16000
    # Hard stop on model round-trips, so a confused agent can't loop forever.
    max_turns: int = int(os.environ.get("WEBAGENT_MAX_TURNS", "25"))


# Server-side refusal fallback: if the model declines, the API retries on a
# fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
