"""Tweets, X profiles and token logos for the web dashboard.

Tweets and profiles come from the free FxTwitter API (api.fxtwitter.com), which
needs no key. Everything is cached, and fetched only for tokens on screen.
"""

from __future__ import annotations

import re
import threading
import time
import urllib.error
import urllib.request

from .http import USER_AGENT, FetchError, get_json
from .pumpfun import metadata_urls

FX_API = "https://api.fxtwitter.com"
TWEET_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d+)")
PROFILE_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/?(?:[?#].*)?$")
NOT_HANDLES = {"i", "home", "search", "explore", "intent", "share", "hashtag", "messages", "settings"}
TWIMG_HOSTS = ("https://pbs.twimg.com/", "https://abs.twimg.com/", "https://video.twimg.com/")


def classify_x(url: str) -> tuple[str, str, str]:
    """('tweet', handle, id), ('profile', handle, ''), or ('other', '', '') for X links."""
    url = (url or "").strip()
    m = TWEET_RE.match(url)
    if m and m.group(1).lower() not in NOT_HANDLES:
        return "tweet", m.group(1), m.group(2)
    m = PROFILE_RE.match(url)
    if m and m.group(1).lower() not in NOT_HANDLES:
        return "profile", m.group(1), ""
    return "other", "", ""


def _twimg(url) -> str:
    """Only keep image URLs on X's own image hosts (the page shows them directly)."""
    return url if isinstance(url, str) and url.startswith(TWIMG_HOSTS) else ""


def _author(a: dict) -> dict:
    return {
        "name": str(a.get("name") or "")[:80],
        "handle": str(a.get("screen_name") or "")[:20],
        "avatar": _twimg(a.get("avatar_url")),
        "followers": a.get("followers") if isinstance(a.get("followers"), int) else None,
        "joined": str(a.get("joined") or ""),
        "verified": bool((a.get("verification") or {}).get("verified")) if isinstance(a.get("verification"), dict) else False,
    }


def fetch_tweet(handle: str, tweet_id: str) -> dict | None:
    data = get_json(f"{FX_API}/{handle}/status/{tweet_id}", timeout=10, retries=1)
    t = (data or {}).get("tweet") if isinstance(data, dict) else None
    if not isinstance(t, dict):
        return None
    media = []
    for item in ((t.get("media") or {}).get("all") or [])[:4]:
        thumb = _twimg(item.get("thumbnail_url") or item.get("url"))
        if thumb:
            media.append({"type": str(item.get("type") or "photo"), "thumb": thumb})
    quote = t.get("quote") if isinstance(t.get("quote"), dict) else None
    return {
        "kind": "tweet",
        "url": f"https://x.com/{handle}/status/{tweet_id}",
        "author": _author(t.get("author") or {}),
        "text": str(t.get("text") or "")[:1200],
        "created_at": str(t.get("created_at") or ""),
        "likes": t.get("likes"), "retweets": t.get("retweets"), "replies": t.get("replies"), "views": t.get("views"),
        "media": media,
        "quote": {"author": _author(quote.get("author") or {}), "text": str(quote.get("text") or "")[:400]} if quote else None,
    }


def fetch_profile(handle: str) -> dict | None:
    data = get_json(f"{FX_API}/{handle}", timeout=10, retries=1)
    u = (data or {}).get("user") if isinstance(data, dict) else None
    if not isinstance(u, dict):
        return None
    return {
        "kind": "profile",
        "url": f"https://x.com/{handle}",
        "author": _author(u),
        "bio": str(u.get("description") or "")[:300],
        "tweets": u.get("tweets") if isinstance(u.get("tweets"), int) else None,
    }


class XCache:
    """Remembers tweets and profiles (good ones for 15 minutes, failures for 5)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, dict | None]] = {}

    def get(self, url: str) -> tuple[bool, dict | None]:
        """(known, data): known is False if we haven't fetched it (recently)."""
        with self._lock:
            hit = self._items.get(url)
        if not hit:
            return False, None
        at, data = hit
        return time.time() - at < (900 if data else 300), data

    def fetch(self, url: str) -> dict | None:
        kind, handle, tid = classify_x(url)
        data = None
        try:
            if kind == "tweet":
                data = fetch_tweet(handle, tid)
            elif kind == "profile":
                data = fetch_profile(handle)
        except FetchError:
            data = None
        with self._lock:
            self._items[url] = (time.time(), data)
            if len(self._items) > 2000:
                for k in sorted(self._items, key=lambda k: self._items[k][0])[:500]:
                    del self._items[k]
        return data


# --- logos ----------------------------------------------------------------------

IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp", "image/avif"}
MAX_LOGO_BYTES = 3_000_000


def logo_urls(image: str) -> list[str]:
    """The image itself, with other IPFS gateways to fall back on (some rate-limit)."""
    if image.startswith("ipfs://"):
        image = "https://ipfs.io/ipfs/" + image[len("ipfs://"):]
    return metadata_urls(image)


def fetch_image(url: str) -> tuple[bytes, str] | None:
    """Download one image. SVGs are refused: they can carry scripts."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            ctype = (resp.headers.get_content_type() or "").lower()
            if ctype not in IMAGE_TYPES:
                return None
            data = resp.read(MAX_LOGO_BYTES + 1)
            if len(data) > MAX_LOGO_BYTES:
                return None
            return data, ctype
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


class LogoCache:
    """Logos by mint, kept in memory (about the last 400)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, tuple[bytes, str] | None]] = {}

    def get(self, mint: str) -> tuple[bool, tuple[bytes, str] | None]:
        with self._lock:
            hit = self._items.get(mint)
        if not hit:
            return False, None
        at, data = hit
        return (data is not None or time.time() - at < 120), data

    def fetch(self, mint: str, image: str) -> tuple[bytes, str] | None:
        found = None
        for url in logo_urls(image):
            found = fetch_image(url)
            if found:
                break
        with self._lock:
            self._items[mint] = (time.time(), found)
            if len(self._items) > 400:
                for k in sorted(self._items, key=lambda k: self._items[k][0])[:100]:
                    del self._items[k]
        return found
