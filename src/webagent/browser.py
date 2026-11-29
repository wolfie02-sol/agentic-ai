"""Open a page in headless Chromium: take a screenshot and collect facts about it.

The agent uses this to *see* its work, and the eval uses the same facts to
score it, so "what the agent checks" and "what we grade" never drift apart.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from playwright.sync_api import Browser, sync_playwright

# Viewports the checks run at. 375 is a common phone width.
DESKTOP_WIDTH = 1280
MOBILE_WIDTH = 375
VIEWPORT_HEIGHT = 800
# Tall full-page screenshots get downscaled until unreadable, so cap them.
MAX_SCREENSHOT_HEIGHT = 4000

# JavaScript run inside the page to gather facts for the checks.
_FACTS_JS = """
() => {
  const doc = document.documentElement;
  const imgs = [...document.images];
  const inputs = [...document.querySelectorAll('input, select, textarea')]
    .filter(el => el.type !== 'hidden' && el.type !== 'submit' && el.type !== 'button');
  const labelled = el =>
    el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') ||
    (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) ||
    el.closest('label');
  return {
    title: document.title,
    lang: doc.getAttribute('lang') || '',
    has_viewport_meta: !!document.querySelector('meta[name="viewport"]'),
    scroll_width: doc.scrollWidth,
    client_width: doc.clientWidth,
    scroll_height: doc.scrollHeight,
    h1_count: document.querySelectorAll('h1').length,
    img_count: imgs.length,
    imgs_missing_alt: imgs.filter(i => !i.hasAttribute('alt')).length,
    inputs_count: inputs.length,
    inputs_unlabelled: inputs.filter(el => !labelled(el)).length,
    text_length: (document.body ? document.body.innerText : '').trim().length,
  };
}
"""


def _chromium_path() -> str | None:
    """Use CHROMIUM_PATH if set, else the pre-installed browser if present."""
    for candidate in (os.environ.get("CHROMIUM_PATH"), "/opt/pw-browsers/chromium"):
        if candidate and Path(candidate).exists():
            return candidate
    return None  # let Playwright find its own download


@dataclass
class PageReport:
    width: int
    screenshot_png: bytes
    facts: dict
    console_errors: list[str] = field(default_factory=list)
    blocked_requests: list[str] = field(default_factory=list)


class PageInspector:
    """Keeps one browser open across many inspections (launching is slow)."""

    def __init__(self) -> None:
        self._pw = sync_playwright().start()
        self._browser: Browser = self._pw.chromium.launch(executable_path=_chromium_path())

    def inspect(self, html_path: Path, width: int = DESKTOP_WIDTH, full_page: bool = False) -> PageReport:
        context = self._browser.new_context(viewport={"width": width, "height": VIEWPORT_HEIGHT})
        page = context.new_page()
        console_errors: list[str] = []
        blocked: list[str] = []
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(f"Uncaught: {e}"))

        # Pages must be self-contained: block anything not loaded from disk.
        def _route(route):
            if route.request.url.startswith(("file://", "data:")):
                route.continue_()
            else:
                blocked.append(route.request.url)
                route.abort()

        page.route("**/*", _route)
        try:
            page.goto(html_path.resolve().as_uri(), wait_until="load", timeout=15000)
            page.wait_for_timeout(300)  # let CSS transitions / small scripts settle
            facts = page.evaluate(_FACTS_JS)
            clip = None
            if full_page:
                height = min(facts["scroll_height"], MAX_SCREENSHOT_HEIGHT)
                clip = {"x": 0, "y": 0, "width": width, "height": height}
            png = page.screenshot(full_page=full_page, clip=clip)
        finally:
            context.close()
        return PageReport(width, png, facts, console_errors, blocked)

    def close(self) -> None:
        self._browser.close()
        self._pw.stop()

    def __enter__(self) -> "PageInspector":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
