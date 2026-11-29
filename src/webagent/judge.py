"""AI judge: scores how good a page looks and how well it fits the brief.

The automatic checks catch mechanical problems; this catches "it works but
it's ugly" or "it ignored half the brief". Scores are 1-5 per criterion.
"""

from __future__ import annotations

import base64
from pathlib import Path

import anthropic
from pydantic import BaseModel, Field

from .browser import DESKTOP_WIDTH, MOBILE_WIDTH, PageInspector
from .config import FALLBACK_BETA, AgentConfig

CRITERIA = {
    "brief_fit": "Does the page deliver everything the brief asks for?",
    "visual_design": "Hierarchy, spacing, alignment, color and typography. Would a client accept it?",
    "copy": "Is the text specific and believable (no lorem ipsum or filler)?",
    "mobile_layout": "Does the phone screenshot look deliberately designed, not just squeezed?",
}


class Score(BaseModel):
    criterion: str
    reasoning: str = Field(description="One or two sentences; cite what you see in the screenshots.")
    score: int = Field(description="1 = unacceptable, 3 = acceptable, 5 = excellent")


class Verdict(BaseModel):
    scores: list[Score]


JUDGE_PROMPT = """\
You are a strict design reviewer. Grade a web page built from this brief:

<brief>{brief}</brief>

You get two full-page screenshots: desktop (1280px) first, then phone (375px).
Score each criterion from 1 to 5. Be harsh: 5 is reserved for work you would
ship to a paying client unchanged, 3 is acceptable but generic.

Criteria:
{criteria}
"""


def _image(png: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(png).decode()}}


def judge_page(
    brief: str,
    html_path: Path,
    inspector: PageInspector,
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
) -> dict:
    client = client or anthropic.Anthropic()
    desktop = inspector.inspect(html_path, DESKTOP_WIDTH, full_page=True)
    mobile = inspector.inspect(html_path, MOBILE_WIDTH, full_page=True)
    criteria = "\n".join(f"- {k}: {v}" for k, v in CRITERIA.items())

    response = client.beta.messages.create(
        model=model or AgentConfig().model,
        max_tokens=4000,
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": _strict_schema(Verdict.model_json_schema())},
        },
        betas=[FALLBACK_BETA],
        fallbacks="default",
        messages=[{
            "role": "user",
            "content": [
                _image(desktop.screenshot_png),
                _image(mobile.screenshot_png),
                {"type": "text", "text": JUDGE_PROMPT.format(brief=brief, criteria=criteria)},
            ],
        }],
    )
    if response.stop_reason != "end_turn":
        return {"error": f"judge stopped with {response.stop_reason}", "mean": None, "scores": {}}

    text = next(b.text for b in response.content if b.type == "text")
    verdict = Verdict.model_validate_json(text)
    scores = {s.criterion: {"score": s.score, "reasoning": s.reasoning} for s in verdict.scores if s.criterion in CRITERIA}
    values = [v["score"] for v in scores.values()]
    return {"mean": sum(values) / len(values) if values else None, "scores": scores}


def _strict_schema(schema: dict) -> dict:
    """Pydantic schemas need additionalProperties: false everywhere for structured outputs."""
    def fix(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
            if isinstance(node.get("title"), str):  # a schema title, not a field named "title"
                node.pop("title")
            for v in node.values():
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)
        return node
    return fix(schema)
