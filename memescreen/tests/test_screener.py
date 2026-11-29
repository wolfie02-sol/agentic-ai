"""Offline tests: parsing, safety flags, filters, scoring and rendering (no network)."""

from rich.console import Console

from memescreen.market import best_pairs, token_from_pair, token_key
from memescreen.pulse import Columns, render, split
from memescreen.report import html_page, table
from memescreen.safety import Safety, from_goplus, from_rugcheck
from memescreen.screen import Filters, momentum, screen

NOW = 1_800_000_000_000


def pair(addr="Abc123", chain="solana", liq=50_000, vol=200_000, age_h=2.0, buys=60, sells=40, ch1=10.0, sym="DOG"):
    return {
        "chainId": chain, "dexId": "raydium", "url": f"https://dexscreener.com/{chain}/{addr}",
        "baseToken": {"address": addr, "name": f"{sym} coin", "symbol": sym},
        "priceUsd": "0.0001", "liquidity": {"usd": liq}, "marketCap": 500_000, "fdv": 500_000,
        "volume": {"h1": vol / 10, "h24": vol},
        "txns": {"h1": {"buys": buys, "sells": sells}, "h24": {"buys": buys * 10, "sells": sells * 10}},
        "priceChange": {"m5": 1, "h1": ch1, "h6": 20, "h24": 50},
        "pairCreatedAt": NOW - age_h * 3_600_000,
        "info": {"socials": [{"type": "twitter"}], "websites": [{"url": "x"}]},
    }


def test_token_parsing():
    t = token_from_pair(pair(), NOW)
    assert t.symbol == "DOG" and t.liquidity_usd == 50_000 and t.buys_h1 == 60
    assert abs(t.age_hours - 2.0) < 1e-9 and t.socials == ["twitter"] and t.has_website


def test_missing_fields_dont_crash():
    t = token_from_pair({"chainId": "base", "baseToken": {"address": "0xAA"}}, NOW)
    assert t.liquidity_usd == 0 and t.age_hours is None


def test_keys_respect_address_case():
    assert token_key("solana", "AbC") == ("solana", "AbC")
    assert token_key("base", "0xAbC") == ("base", "0xabc")


def test_best_pair_is_most_liquid():
    low, high = pair(liq=1_000), pair(liq=90_000)
    assert best_pairs([low, high])[("solana", "Abc123")] is high


def test_goplus_flags():
    s = from_goplus({
        "is_honeypot": "1", "sell_tax": "0.25", "buy_tax": "0.02", "is_mintable": "1",
        "holders": [{"address": "0x1", "percent": "0.4"}, {"address": "0x2", "percent": "0.2"}],
        "lp_holders": [{"address": "0x000000000000000000000000000000000000dead", "percent": "0.3", "is_locked": 0}],
    })
    msgs = " | ".join(m for _, m in s.flags)
    assert s.grade == "danger"
    assert "Honeypot" in msgs and "Sell tax 25%" in msgs and "Buy tax 2.0%" in msgs
    assert "Top 10 wallets hold 60%" in msgs and s.lp_locked_pct == 30


def test_goplus_clean_and_rugcheck():
    assert from_goplus({"is_open_source": "1"}).grade == "ok"
    s = from_rugcheck({"risks": [{"name": "Mint authority", "level": "danger", "value": ""}], "lpLockedPct": 100})
    assert s.grade == "danger" and s.lp_locked_pct == 100
    assert from_rugcheck({"risks": [], "lpLockedPct": 10}).grade == "warn"
    assert Safety(checked=False).grade == "unknown"


def test_filters():
    f = Filters(chains=["solana"], min_liquidity=10_000, min_volume_h24=50_000, max_age_hours=24)
    ok = token_from_pair(pair(), NOW)
    assert f.reasons_to_drop(ok, None) == []
    assert "chain" in f.reasons_to_drop(token_from_pair(pair(chain="base"), NOW), None)
    assert "liquidity" in f.reasons_to_drop(token_from_pair(pair(liq=5), NOW), None)
    assert "too old" in f.reasons_to_drop(token_from_pair(pair(age_h=48), NOW), None)
    danger = Safety(checked=True, flags=[("danger", "x")])
    assert "danger flag" in f.reasons_to_drop(ok, danger)
    assert Filters(hide_danger=False).reasons_to_drop(ok, danger) == []


def test_momentum_bounded_and_ordered():
    hot = momentum(token_from_pair(pair(vol=2_000_000, buys=900, sells=100, ch1=300), NOW))
    cold = momentum(token_from_pair(pair(vol=1_000, buys=1, sells=9, ch1=-50), NOW))
    assert 0 <= cold["score"] < hot["score"] <= 100


def test_screen_sorts_and_renders():
    tokens = [token_from_pair(pair(addr=f"A{i}", sym=f"T{i}", vol=10_000 * (i + 3), age_h=age), NOW)
              for i, age in enumerate([0.2, 5, 100])]
    rows = screen(tokens, {}, Filters(min_volume_h24=0))
    scores = [r.momentum["score"] for r in rows]
    assert scores == sorted(scores, reverse=True)
    assert "T0" in table(rows)
    new, heating, est = split(rows, Columns())
    assert [len(new), len(heating), len(est)] == [1, 1, 1]
    console = Console(width=160, height=40, record=True)
    console.print(render(rows, "status", "filters", Columns(), 40), height=40)
    out = console.export_text()
    assert "New Pairs" in out and "T1" in out


def test_html_escapes_token_names():
    bad = pair(sym="<script>alert(1)</script>")
    rows = screen([token_from_pair(bad, NOW)], {}, Filters(min_volume_h24=0))
    page = html_page(rows, "<b>")
    assert "<script>alert(1)</script>" not in page and "&lt;b&gt;" in page
