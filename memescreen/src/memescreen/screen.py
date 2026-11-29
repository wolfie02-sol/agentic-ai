"""Filters and a momentum score.

The momentum score ranks how *active* a token is right now. It does not
predict where the price goes: high momentum is also what a pump-and-dump
looks like right before the dump. Always read the safety flags next to it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .market import Token
from .safety import Safety


@dataclass
class Filters:
    chains: list[str] = field(default_factory=list)  # empty = all chains
    min_liquidity: float = 10_000
    min_volume_h24: float = 25_000
    max_market_cap: float | None = None
    min_age_hours: float | None = None
    max_age_hours: float | None = None
    hide_danger: bool = True  # drop tokens with any "danger" safety flag

    def reasons_to_drop(self, t: Token, s: Safety | None) -> list[str]:
        why = []
        if self.chains and t.chain not in self.chains:
            why.append("chain")
        if t.liquidity_usd < self.min_liquidity:
            why.append("liquidity")
        if t.volume_h24 < self.min_volume_h24:
            why.append("volume")
        if self.max_market_cap and (t.market_cap or t.fdv) > self.max_market_cap:
            why.append("market cap")
        if self.min_age_hours is not None and (t.age_hours is None or t.age_hours < self.min_age_hours):
            why.append("too new")
        if self.max_age_hours is not None and (t.age_hours is None or t.age_hours > self.max_age_hours):
            why.append("too old")
        if self.hide_danger and s is not None and s.grade == "danger":
            why.append("danger flag")
        return why


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def momentum(t: Token) -> dict:
    """0-100 activity score, with its parts so you can see why."""
    # Turnover: 24h volume relative to liquidity. 5x+ is very active.
    turnover = _clamp(t.volume_h24 / t.liquidity_usd / 5) if t.liquidity_usd else 0.0
    # Buy pressure in the last hour: share of transactions that are buys.
    tx_h1 = t.buys_h1 + t.sells_h1
    buy_share = t.buys_h1 / tx_h1 if tx_h1 else 0.5
    pressure = _clamp((buy_share - 0.4) / 0.3)  # 40% buys -> 0, 70% -> 1
    # Activity: transactions in the last hour, log scale (1000+ -> 1).
    activity = _clamp(math.log10(tx_h1 + 1) / 3)
    # Trend: recent price change, rewarding up-moves but capped so a single
    # +900% candle doesn't dominate.
    trend = _clamp((0.6 * t.change_h1 + 0.4 * t.change_h6) / 50 * 0.5 + 0.5)
    parts = {"turnover": turnover, "buy_pressure": pressure, "activity": activity, "trend": trend}
    weights = {"turnover": 0.3, "buy_pressure": 0.25, "activity": 0.25, "trend": 0.2}
    score = 100 * sum(parts[k] * w for k, w in weights.items())
    return {"score": round(score, 1), "parts": {k: round(v, 2) for k, v in parts.items()}, "buy_share_h1": buy_share}


@dataclass
class Row:
    token: Token
    safety: Safety
    momentum: dict


def screen(tokens: list[Token], safety: dict, filters: Filters) -> list[Row]:
    rows = []
    for t in tokens:
        s = safety.get(t.key) or Safety(checked=False, source="not checked")
        if filters.reasons_to_drop(t, s):
            continue
        rows.append(Row(t, s, momentum(t)))
    rows.sort(key=lambda r: r.momentum["score"], reverse=True)
    return rows
