"""Market data from DexScreener's free public API (no key needed).

Docs: https://docs.dexscreener.com/api/reference
Rate limits: ~60 requests/min for profile/boost lists, ~300/min for pair data.
"""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field

from .http import FetchError, get_json, warn

API = "https://api.dexscreener.com"
BATCH = 30  # max token addresses per /tokens/v1 request

# Where to look for candidate tokens.
SOURCES = {
    "profiles": "/token-profiles/latest/v1",  # tokens that just paid for a DexScreener profile
    "boosts": "/token-boosts/latest/v1",  # tokens that just bought promotion ("boosts")
    "top-boosts": "/token-boosts/top/v1",  # tokens with the most active boosts
}


@dataclass
class Token:
    chain: str
    address: str
    symbol: str
    name: str
    url: str
    dex: str
    price_usd: float
    liquidity_usd: float
    market_cap: float
    fdv: float
    volume_h1: float
    volume_h24: float
    buys_h1: int
    sells_h1: int
    buys_h24: int
    sells_h24: int
    change_m5: float
    change_h1: float
    change_h6: float
    change_h24: float
    age_hours: float | None
    socials: list[str] = field(default_factory=list)
    has_website: bool = False
    boosted: bool = False
    buys_m5: int = 0
    sells_m5: int = 0
    volume_m5: float = 0.0
    price_native: float = 0.0  # price in the quote token (SOL for most pump.fun pairs)
    pair_created_ms: float | None = None
    quote_address: str = ""
    pair_address: str = ""
    image_url: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return token_key(self.chain, self.address)


def token_key(chain: str, address: str) -> tuple[str, str]:
    """EVM addresses are case-insensitive; Solana addresses are not."""
    return (chain, address if chain == "solana" else address.lower())


def _num(d: dict | None, *path, default=0.0) -> float:
    for p in path:
        if not isinstance(d, dict):
            return default
        d = d.get(p)
    try:
        return float(d) if d is not None else default
    except (TypeError, ValueError):
        return default


def token_from_pair(pair: dict, now_ms: float | None = None) -> Token:
    now_ms = now_ms if now_ms is not None else time.time() * 1000
    created = pair.get("pairCreatedAt")
    info = pair.get("info") or {}
    base = pair.get("baseToken") or {}
    return Token(
        chain=pair.get("chainId", ""),
        address=base.get("address", ""),
        symbol=base.get("symbol", "?"),
        name=base.get("name", ""),
        url=pair.get("url", ""),
        dex=pair.get("dexId", ""),
        price_usd=_num(pair, "priceUsd"),
        liquidity_usd=_num(pair, "liquidity", "usd"),
        market_cap=_num(pair, "marketCap"),
        fdv=_num(pair, "fdv"),
        volume_h1=_num(pair, "volume", "h1"),
        volume_h24=_num(pair, "volume", "h24"),
        buys_h1=int(_num(pair, "txns", "h1", "buys")),
        sells_h1=int(_num(pair, "txns", "h1", "sells")),
        buys_h24=int(_num(pair, "txns", "h24", "buys")),
        sells_h24=int(_num(pair, "txns", "h24", "sells")),
        change_m5=_num(pair, "priceChange", "m5"),
        change_h1=_num(pair, "priceChange", "h1"),
        change_h6=_num(pair, "priceChange", "h6"),
        change_h24=_num(pair, "priceChange", "h24"),
        age_hours=(now_ms - created) / 3_600_000 if created else None,
        socials=sorted({s.get("type", "") for s in info.get("socials") or [] if s.get("type")}),
        has_website=bool(info.get("websites")),
        boosted=bool((pair.get("boosts") or {}).get("active")),
        buys_m5=int(_num(pair, "txns", "m5", "buys")),
        sells_m5=int(_num(pair, "txns", "m5", "sells")),
        volume_m5=_num(pair, "volume", "m5"),
        price_native=_num(pair, "priceNative"),
        pair_created_ms=float(created) if created else None,
        quote_address=(pair.get("quoteToken") or {}).get("address", ""),
        pair_address=pair.get("pairAddress", ""),
        image_url=info.get("imageUrl", "") or "",
    )


def best_pairs(pairs: list[dict]) -> dict[tuple[str, str], dict]:
    """A token trades in several pools; keep the one with the most liquidity."""
    best: dict[tuple[str, str], dict] = {}
    for p in pairs:
        base = (p.get("baseToken") or {}).get("address")
        if not base:
            continue
        k = token_key(p.get("chainId", ""), base)
        if k not in best or _num(p, "liquidity", "usd") > _num(best[k], "liquidity", "usd"):
            best[k] = p
    return best


def discover(sources: list[str], searches: list[str] | None = None) -> list[tuple[str, str]]:
    """Candidate (chain, address) pairs from the chosen sources, de-duplicated, in order."""
    seen: dict[tuple[str, str], None] = {}
    for name in sources:
        try:
            for item in get_json(API + SOURCES[name]):
                if item.get("chainId") and item.get("tokenAddress"):
                    seen.setdefault((item["chainId"], item["tokenAddress"]), None)
        except FetchError as e:
            warn(f"{name}: {e}")
    for q in searches or []:
        try:
            data = get_json(f"{API}/latest/dex/search?q={urllib.parse.quote(q)}")
            for p in data.get("pairs") or []:
                base = (p.get("baseToken") or {}).get("address")
                if base:
                    seen.setdefault((p["chainId"], base), None)
        except FetchError as e:
            warn(f"search {q!r}: {e}")
    return list(seen)


def fetch_tokens(candidates: list[tuple[str, str]]) -> list[Token]:
    by_chain: dict[str, list[str]] = {}
    for chain, addr in candidates:
        by_chain.setdefault(chain, []).append(addr)
    pairs: list[dict] = []
    for chain, addrs in by_chain.items():
        for i in range(0, len(addrs), BATCH):
            chunk = ",".join(addrs[i : i + BATCH])
            try:
                pairs.extend(get_json(f"{API}/tokens/v1/{chain}/{chunk}") or [])
            except FetchError as e:
                warn(f"pairs for {chain}: {e}")
    now = time.time() * 1000
    return [token_from_pair(p, now) for p in best_pairs(pairs).values()]
