"""Token safety checks from free public scanners.

- Solana: RugCheck  (https://api.rugcheck.xyz)
- EVM chains: GoPlus Security  (https://api.gopluslabs.io)

These catch common scams (honeypots, mint authority, huge taxes, unlocked
liquidity, one wallet holding most of the supply). A clean result does NOT
mean a token is safe: new scam tricks appear all the time.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .http import FetchError, get_json
from .market import token_key

GOPLUS = "https://api.gopluslabs.io/api/v1/token_security/{chain_id}?contract_addresses={addresses}"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary"

EVM_CHAIN_IDS = {
    "ethereum": 1, "bsc": 56, "base": 8453, "arbitrum": 42161, "polygon": 137,
    "avalanche": 43114, "optimism": 10,
}
DEAD = {"0x000000000000000000000000000000000000dead", "0x0000000000000000000000000000000000000000"}

DANGER, WARN = "danger", "warn"

# Contract facts rarely change, so reuse results for a while. Unchecked results
# (scanner errors) are cached only briefly so they get retried soon.
CACHE_TTL = 600
UNCHECKED_TTL = 120
_cache: dict[tuple[str, str], tuple[float, "Safety"]] = {}
_lock = threading.Lock()


@dataclass
class Safety:
    checked: bool
    flags: list[tuple[str, str]] = field(default_factory=list)  # (level, message)
    lp_locked_pct: float | None = None
    source: str = ""

    @property
    def grade(self) -> str:
        if not self.checked:
            return "unknown"
        levels = {lvl for lvl, _ in self.flags}
        return DANGER if DANGER in levels else WARN if WARN in levels else "ok"


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def from_goplus(r: dict) -> Safety:
    s = Safety(checked=True, source="GoPlus")
    add = s.flags.append
    if r.get("is_honeypot") == "1":
        add((DANGER, "Honeypot: buyers can't sell"))
    if r.get("cannot_sell_all") == "1":
        add((DANGER, "Holders can't sell their whole balance"))
    if r.get("is_open_source") == "0":
        add((DANGER, "Contract source code not verified"))
    if r.get("owner_change_balance") == "1":
        add((DANGER, "Owner can change wallet balances"))
    if r.get("hidden_owner") == "1":
        add((DANGER, "Hidden owner"))
    for side in ("buy", "sell"):
        tax = _f(r.get(f"{side}_tax")) * 100
        if tax > 10:
            add((DANGER, f"{side.title()} tax {tax:.0f}%"))
        elif tax > 0:
            add((WARN, f"{side.title()} tax {tax:.1f}%"))
    for key, msg in [
        ("can_take_back_ownership", "Owner can reclaim ownership"),
        ("is_mintable", "Supply can be increased (mintable)"),
        ("transfer_pausable", "Transfers can be paused"),
        ("is_blacklisted", "Contract has a blacklist"),
        ("slippage_modifiable", "Tax can be changed by the owner"),
        ("is_proxy", "Upgradeable proxy contract"),
    ]:
        if r.get(key) == "1":
            add((WARN, msg))

    top10 = sum(_f(h.get("percent")) for h in (r.get("holders") or [])[:10]
                if not h.get("is_locked") and h.get("address", "").lower() not in DEAD) * 100
    if top10 > 50:
        add((DANGER, f"Top 10 wallets hold {top10:.0f}% of supply"))
    elif top10 > 30:
        add((WARN, f"Top 10 wallets hold {top10:.0f}% of supply"))

    lp = r.get("lp_holders") or []
    if lp:
        locked = sum(_f(h.get("percent")) for h in lp
                     if h.get("is_locked") == 1 or h.get("address", "").lower() in DEAD) * 100
        s.lp_locked_pct = min(locked, 100.0)
        if locked < 50:
            add((WARN, f"Only {locked:.0f}% of liquidity locked or burned"))
    return s


def from_rugcheck(r: dict) -> Safety:
    s = Safety(checked=True, source="RugCheck")
    for risk in r.get("risks") or []:
        level = DANGER if risk.get("level") == "danger" else WARN
        msg = risk.get("name", "risk")
        if risk.get("value"):
            msg += f" ({risk['value']})"
        s.flags.append((level, msg))
    if r.get("lpLockedPct") is not None:
        s.lp_locked_pct = _f(r["lpLockedPct"])
        if s.lp_locked_pct < 50:
            s.flags.append((WARN, f"Only {s.lp_locked_pct:.0f}% of liquidity locked"))
    return s


def check_tokens(tokens: list[tuple[str, str]], workers: int = 6) -> dict[tuple[str, str], Safety]:
    """Safety for each (chain, address), using the cache where fresh."""
    now = time.time()
    out: dict[tuple[str, str], Safety] = {}
    todo = []
    with _lock:
        for chain, addr in tokens:
            hit = _cache.get(token_key(chain, addr))
            if hit and now - hit[0] < (CACHE_TTL if hit[1].checked else UNCHECKED_TTL):
                out[token_key(chain, addr)] = hit[1]
            else:
                todo.append((chain, addr))
    fresh = _check_uncached(todo, workers)
    with _lock:
        for k, v in fresh.items():
            _cache[k] = (now, v)
    out.update(fresh)
    return out


def cached(tokens: list[tuple[str, str]]) -> dict[tuple[str, str], Safety]:
    """Only what's already in the cache (no network), for showing results instantly."""
    with _lock:
        return {token_key(c, a): _cache[token_key(c, a)][1] for c, a in tokens if token_key(c, a) in _cache}


def _check_uncached(tokens: list[tuple[str, str]], workers: int) -> dict[tuple[str, str], Safety]:
    out: dict[tuple[str, str], Safety] = {}

    evm: dict[str, list[str]] = {}
    solana: list[str] = []
    for chain, addr in tokens:
        if chain == "solana":
            solana.append(addr)
        elif chain in EVM_CHAIN_IDS:
            evm.setdefault(chain, []).append(addr)
        else:
            out[token_key(chain, addr)] = Safety(checked=False, source="no scanner for this chain")

    for chain, addrs in evm.items():
        for i in range(0, len(addrs), 20):
            chunk = addrs[i : i + 20]
            try:
                data = get_json(GOPLUS.format(chain_id=EVM_CHAIN_IDS[chain], addresses=",".join(chunk)),
                                timeout=10, retries=1)
                result = data.get("result") or {}
            except FetchError:
                result = {}
            for a in chunk:
                r = result.get(a.lower())
                out[token_key(chain, a)] = from_goplus(r) if r else Safety(checked=False, source="GoPlus: no data")

    def rug(mint: str) -> tuple[str, Safety]:
        try:
            r = get_json(RUGCHECK.format(mint=mint), timeout=10, retries=1)
            if "error" in r:
                return mint, Safety(checked=False, source=f"RugCheck: {r['error']}")
            return mint, from_rugcheck(r)
        except FetchError as e:
            return mint, Safety(checked=False, source=f"RugCheck: {e}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for mint, s in pool.map(rug, solana):
            out[token_key("solana", mint)] = s
    return out
