"""The agent loop: ask the model, run the tools it calls, repeat until it's done.

This is written out by hand rather than using the SDK's tool runner, so every
step of the loop is visible and easy to change while experimenting.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import anthropic

from .browser import PageInspector
from .config import FALLBACK_BETA, AgentConfig
from .tools import TOOL_DEFINITIONS, Toolbox, ToolError

SYSTEM_PROMPT = """\
You are a front-end developer who builds web pages from a short brief.

Your workspace starts empty. Build the page as index.html. Keep it to a single
self-contained file: inline CSS and JavaScript, no external fonts, scripts,
stylesheets or images (pages are opened offline). Use inline SVG or CSS for
visuals.

Work in a loop, like a careful developer:
1. Write a first version of index.html.
2. Look at it with the screenshot tool, at 1280px and at 375px wide.
3. Run run_checks and fix every failing check.
4. Fix anything that looks wrong or unpolished in the screenshots, then look again.

Aim for a page a real client would accept: a clear visual hierarchy, consistent
spacing, readable contrast, real-sounding copy (no lorem ipsum), and a layout
that works on phones. When the page is done and all checks pass, reply with a
two- or three-sentence summary of what you built. Don't call more tools after that.
"""


@dataclass
class RunResult:
    status: str  # "done" | "max_turns" | "refusal" | "max_tokens" | "error"
    turns: int
    summary: str
    seconds: float
    usage: dict = field(default_factory=dict)
    tool_calls: list[dict] = field(default_factory=list)


def _text_of(content) -> str:
    return "\n".join(b.text for b in content if b.type == "text").strip()


def run_agent(
    brief: str,
    workspace: Path,
    inspector: PageInspector,
    config: AgentConfig | None = None,
    client: anthropic.Anthropic | None = None,
    on_event: Callable[[str], None] = lambda _msg: None,
) -> RunResult:
    config = config or AgentConfig()
    client = client or anthropic.Anthropic()
    toolbox = Toolbox(workspace, inspector)

    # The conversation is append-only: we never edit earlier turns, which keeps
    # prompt caching effective and thinking blocks valid.
    messages: list[dict] = [{"role": "user", "content": f"Brief: {brief}"}]
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    tool_log: list[dict] = []
    start = time.monotonic()

    def finish(status: str, turns: int, summary: str) -> RunResult:
        return RunResult(status, turns, summary, round(time.monotonic() - start, 1), usage, tool_log)

    for turn in range(1, config.max_turns + 1):
        try:
            response = client.beta.messages.create(
                model=config.model,
                max_tokens=config.max_tokens,
                system=SYSTEM_PROMPT,
                tools=TOOL_DEFINITIONS,
                messages=messages,
                output_config={"effort": config.effort},
                cache_control={"type": "ephemeral"},  # cache the growing conversation
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.APIError as e:
            return finish("error", turn, f"API error: {e}")

        for key in usage:
            usage[key] += getattr(response.usage, key, 0) or 0

        # Append the whole response (thinking blocks included), not just the text.
        messages.append({"role": "assistant", "content": response.content})
        text = _text_of(response.content)
        if text:
            on_event(f"[turn {turn}] {text[:300]}")

        if response.stop_reason == "end_turn":
            return finish("done", turn, text)
        if response.stop_reason == "pause_turn":
            continue
        if response.stop_reason == "refusal":
            return finish("refusal", turn, str(response.stop_details))
        if response.stop_reason == "max_tokens":
            return finish("max_tokens", turn, "Response hit max_tokens before finishing.")

        # stop_reason == "tool_use": run every tool call, return all results in one message.
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            on_event(f"[turn {turn}] tool {block.name} {json.dumps(block.input)[:120]}")
            entry = {"turn": turn, "tool": block.name, "input": {k: v for k, v in block.input.items() if k != "content"}}
            try:
                content = toolbox.run(block.name, block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": content})
                entry["ok"] = True
            except ToolError as e:
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": str(e), "is_error": True})
                entry["ok"] = False
                entry["error"] = str(e)
            tool_log.append(entry)
        messages.append({"role": "user", "content": results})

    return finish("max_turns", config.max_turns, "Stopped: reached the turn limit.")


def save_result(result: RunResult, path: Path) -> None:
    path.write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
