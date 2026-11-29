"""Automatic checks: pass/fail facts about a page, no model involved.

These are cheap, deterministic and shared by the agent (as a tool) and the
eval (as part of the score).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from .browser import DESKTOP_WIDTH, MOBILE_WIDTH, PageInspector


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


def run_checks(inspector: PageInspector, html_path: Path) -> list[Check]:
    if not html_path.exists():
        return [Check("file_exists", False, f"{html_path.name} does not exist")]

    desktop = inspector.inspect(html_path, DESKTOP_WIDTH)
    mobile = inspector.inspect(html_path, MOBILE_WIDTH)
    f = desktop.facts
    m = mobile.facts

    return [
        Check("has_title", bool(f["title"].strip()), f"title={f['title']!r}"),
        Check("has_lang", bool(f["lang"]), f"lang={f['lang']!r}"),
        Check("has_viewport_meta", f["has_viewport_meta"]),
        Check("one_h1", f["h1_count"] == 1, f"h1 count={f['h1_count']}"),
        Check("has_content", f["text_length"] >= 200, f"{f['text_length']} characters of text"),
        Check(
            "images_have_alt",
            f["imgs_missing_alt"] == 0,
            f"{f['imgs_missing_alt']} of {f['img_count']} images missing alt",
        ),
        Check(
            "inputs_labelled",
            f["inputs_unlabelled"] == 0,
            f"{f['inputs_unlabelled']} of {f['inputs_count']} form fields unlabelled",
        ),
        Check(
            "no_console_errors",
            not (desktop.console_errors or mobile.console_errors),
            "; ".join(desktop.console_errors + mobile.console_errors)[:500],
        ),
        Check(
            "self_contained",
            not desktop.blocked_requests,
            "blocked: " + ", ".join(desktop.blocked_requests[:5]) if desktop.blocked_requests else "",
        ),
        Check(
            "no_horizontal_scroll_mobile",
            m["scroll_width"] <= m["client_width"],
            f"content {m['scroll_width']}px wide in a {m['client_width']}px viewport",
        ),
    ]


def summarize(checks: list[Check]) -> dict:
    passed = sum(c.passed for c in checks)
    return {
        "passed": passed,
        "total": len(checks),
        "score": passed / len(checks) if checks else 0.0,
        "checks": [asdict(c) for c in checks],
    }


def format_for_agent(checks: list[Check]) -> str:
    lines = [f"{'PASS' if c.passed else 'FAIL'}  {c.name}" + (f"  ({c.detail})" if c.detail else "") for c in checks]
    passed = sum(c.passed for c in checks)
    return f"{passed}/{len(checks)} checks passed\n" + "\n".join(lines)
