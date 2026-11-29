"""Tiny JSON-over-HTTP helper with retries (standard library only)."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "memescreen/0.1"


QUIET = False  # set by the live dashboard so log lines don't break the screen


def warn(msg: str) -> None:
    if not QUIET:
        print(f"warning: {msg}", file=sys.stderr)


class FetchError(Exception):
    pass


def get_json(url: str, timeout: float = 20, retries: int = 3):
    delay = 2.0
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # Rate limited or server hiccup: back off and retry.
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise FetchError(f"HTTP {e.code} for {url}") from e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise FetchError(f"{type(e).__name__} for {url}: {e}") from e
    raise FetchError(f"gave up on {url}")
