"""Offline tests for the pump.fun live view (synthetic messages in the real feed's format)."""

from rich.console import Console

from memescreen.market import token_from_pair
from memescreen.pumpfun import (
    GRADUATION_MCAP_SOL, V_SOL_START, V_TOKENS_START, WSOL, PumpState, metadata_urls,
    progress_from_price, progress_from_vtokens, socials_from_metadata,
)
from memescreen.pumpview import PumpView, age_short, columns, render
from memescreen.safety import Safety

NOW = 1_800_000_000.0


def create_msg(mint="Mint1pump", initial_buy=35_000_000, v_tokens=1_038_000_000, symbol="DOG", mayhem=False):
    return {
        "signature": "sig", "mint": mint, "traderPublicKey": "DevWallet111", "txType": "create",
        "initialBuy": initial_buy, "solAmount": 1.0, "bondingCurveKey": "Curve111",
        "vTokensInBondingCurve": v_tokens, "vSolInBondingCurve": 31.0, "marketCapSol": 29.87,
        "name": f"{symbol} coin", "symbol": symbol, "uri": "https://ipfs.io/ipfs/bafkreiabc",
        "is_mayhem_mode": mayhem, "pool": "pump",
    }


def dex_pair(mint="Mint1pump", dex="pumpfun", price_native=1.5e-7, quote=WSOL, m5=(3, 1), h1=(40, 20),
             mcap=12_000.0, liq=None, created_ms=None):
    return {
        "chainId": "solana", "dexId": dex, "url": f"https://dexscreener.com/solana/{mint}",
        "baseToken": {"address": mint, "name": "DOG coin", "symbol": "DOG"},
        "quoteToken": {"address": quote, "symbol": "SOL"},
        "priceNative": str(price_native), "priceUsd": "0.00001", "marketCap": mcap, "fdv": mcap,
        "liquidity": {"usd": liq} if liq else None,
        "volume": {"m5": 100, "h1": 2_000, "h24": 5_000},
        "txns": {"m5": {"buys": m5[0], "sells": m5[1]}, "h1": {"buys": h1[0], "sells": h1[1]},
                 "h24": {"buys": h1[0], "sells": h1[1]}},
        "priceChange": {"m5": 1, "h1": 12, "h6": 30, "h24": 80},
        "pairCreatedAt": created_ms or (NOW - 120) * 1000,
    }


def test_curve_math():
    assert progress_from_price(V_SOL_START / V_TOKENS_START) == 0
    assert abs(progress_from_price(GRADUATION_MCAP_SOL / 1e9) - 1) < 1e-9
    assert 410 < GRADUATION_MCAP_SOL < 412
    # Price-based and reserve-based progress agree (real launch: 333M tokens bought by the dev).
    assert abs(progress_from_vtokens(739_544_738.07) - progress_from_price(58.85618036731636 / 1e9)) < 1e-9
    assert progress_from_vtokens(2e9) == 0 and progress_from_vtokens(0) == 1


def test_create_then_market_then_migrate():
    s = PumpState()
    s.on_message(create_msg(), now=NOW)
    t = s.tokens["Mint1pump"]
    assert t.seen_live and t.symbol == "DOG" and t.creator == "DevWallet111"
    assert abs(t.dev_buy_pct - 3.5) < 1e-9 and 0.04 < t.progress < 0.05
    assert t.grade() == "ok"

    s.apply_market("Mint1pump", token_from_pair(dex_pair(), NOW * 1000), NOW + 30)
    t = s.tokens["Mint1pump"]
    assert abs(t.progress - progress_from_price(1.5e-7)) < 1e-12 and t.progress > 0.5
    assert t.mcap_usd(80.0) == 12_000.0

    s.on_message({"signature": "x", "mint": "Mint1pump", "txType": "migrate", "pool": "pump-amm"}, now=NOW + 60)
    t = s.tokens["Mint1pump"]
    assert t.migrated and t.progress == 1.0 and s.migrations_seen == 1


def test_amm_pair_marks_migrated_even_without_event():
    s = PumpState()
    s.on_message(create_msg(), now=NOW)
    s.apply_market("Mint1pump", token_from_pair(dex_pair(dex="pumpswap", liq=9000), NOW * 1000), NOW + 30)
    assert s.tokens["Mint1pump"].migrated


def test_non_sol_quote_has_unknown_progress():
    s = PumpState()
    s.on_message(create_msg(), now=NOW)
    s.apply_market("Mint1pump", token_from_pair(dex_pair(quote="OtherToken111"), NOW * 1000), NOW + 30)
    assert s.tokens["Mint1pump"].progress is None


def test_server_notes_and_unknown_messages():
    s = PumpState()
    s.on_message({"message": "Successfully subscribed to token creation events."})
    s.on_message({"errors": "bad request"})
    s.on_message({"txType": "buy", "mint": "x"})  # not subscribed in the free tier; must not crash
    assert "bad request" in s.feed_note and not s.tokens


def test_dev_flags():
    s = PumpState()
    s.on_message(create_msg(initial_buy=333_000_000, v_tokens=740_000_000), now=NOW)
    t = s.tokens["Mint1pump"]
    assert t.grade() == "danger" and "33%" in t.flags()[0][1]
    t.dev_now_pct = 0.0
    assert any("sold" in m for _, m in t.flags())
    s.on_message(create_msg(mint="M2", initial_buy=0), now=NOW)
    t2 = s.tokens["M2"]
    t2.dev_now_pct = 40.0
    assert t2.grade() == "danger"


def test_migrated_safety_flags_count():
    s = PumpState()
    s.on_message({"mint": "M3", "txType": "migrate"}, now=NOW)
    t = s.tokens["M3"]
    assert t.grade() == "unknown"
    t.safety = Safety(checked=True, flags=[("warn", "Mutable metadata")])
    assert t.grade() == "warn"


def test_refresh_schedule():
    s = PumpState()
    s.on_message(create_msg(mint="fresh"), now=NOW)
    s.on_message(create_msg(mint="older"), now=NOW - 120)
    s.on_message({"mint": "mig", "txType": "migrate"}, now=NOW - 100)
    due = s.market_due(NOW, limit=10)
    assert "fresh" not in due  # too new for DexScreener
    assert due[0] == "mig" and "older" in due
    s.mark_checked(due, NOW)
    assert s.market_due(NOW + 5, limit=10) == []


def test_prune_forgets_quiet_launches_but_keeps_stretch():
    s = PumpState(keep_hours=3)
    s.on_message(create_msg(mint="dead"), now=NOW - 2000)
    s.on_message(create_msg(mint="hot", v_tokens=500_000_000), now=NOW - 2000)
    s.prune(NOW)
    assert "dead" not in s.tokens and "hot" in s.tokens


def test_columns_and_filters():
    s = PumpState()
    s.on_message(create_msg(mint="new1", symbol="NEW"), now=NOW - 10)
    s.on_message(create_msg(mint="big", symbol="BIG", v_tokens=400_000_000), now=NOW - 100)
    s.on_message({"mint": "gone", "txType": "migrate"}, now=NOW - 50)
    s.on_message(create_msg(mint="whale", symbol="WHL", initial_buy=300_000_000), now=NOW - 5)
    toks = s.snapshot()
    new, stretch, mig = columns(toks, PumpView(stretch=0.5), NOW, 80.0)
    assert [t.mint for t in stretch] == ["big"] and [t.mint for t in mig] == ["gone"]
    assert [t.mint for t in new] == ["whale", "new1"]  # newest first
    new, _, _ = columns(toks, PumpView(max_dev=20), NOW, 80.0)
    assert "whale" not in [t.mint for t in new]
    s.tokens["new1"].socials = {}
    new, _, _ = columns(s.snapshot(), PumpView(hide_no_socials=True), NOW, 80.0)
    assert "new1" not in [t.mint for t in new]


def test_metadata_helpers():
    assert metadata_urls("https://ipfs.io/ipfs/bafkabc")[0] == "https://4everland.io/ipfs/bafkabc"
    assert metadata_urls("https://meta.example/abc") == ["https://meta.example/abc"]
    assert metadata_urls("") == []
    assert socials_from_metadata({"twitter": "https://x.com/a", "telegram": " ", "website": "https://a.io"}) == {
        "x": "https://x.com/a", "website": "https://a.io"}
    assert socials_from_metadata({"extensions": {"telegram": "https://t.me/a"}}) == {"telegram": "https://t.me/a"}


def test_render_board():
    s = PumpState()
    s.sol_usd = 80.0
    s.feed_status = "live"
    s.on_message(create_msg(mint="a", symbol="ALPHA"), now=NOW - 20)
    s.on_message(create_msg(mint="b", symbol="BRAVO", v_tokens=420_000_000), now=NOW - 300)
    s.apply_market("b", token_from_pair(dex_pair(mint="b", price_native=2.5e-7), NOW * 1000), NOW)
    s.on_message({"mint": "c", "txType": "migrate"}, now=NOW - 30)
    s.tokens["a"].socials = {"x": "https://x.com/a"}
    console = Console(width=170, height=40, record=True)
    console.print(render(s, PumpView(), 40, now=NOW), height=40)
    out = console.export_text()
    for text in ("New Pairs", "Final Stretch", "Migrated", "ALPHA", "BRAVO", "SOL $80.00", "dev 3.5%", "X"):
        assert text in out, text
    assert age_short(5) == "5s" and age_short(90) == "2m" and age_short(7200) == "2h"


def test_other_launchpads_are_ignored():
    s = PumpState()
    s.on_message({"txType": "create", "mint": "BonkMint", "pool": "bonk", "initialBuy": 1e8,
                  "solInPool": 2.0, "tokensInPool": 8e8, "marketCapSol": 40.0}, now=NOW)
    s.on_message({"txType": "migrate", "mint": "OtherMint", "pool": "raydium"}, now=NOW)
    assert not s.tokens
    # A pump.fun launch without name/symbol still counts, and gets its name later from DexScreener.
    msg = create_msg(mint="Nameless")
    del msg["name"], msg["symbol"], msg["uri"]
    s.on_message(msg, now=NOW)
    assert s.tokens["Nameless"].symbol == "?"
    s.apply_market("Nameless", token_from_pair(dex_pair(mint="Nameless"), NOW * 1000), NOW + 30)
    assert s.tokens["Nameless"].symbol == "DOG"


def test_side_pools_dont_count_as_migration():
    from memescreen.pumpfun import pick_pairs

    curve = dex_pair(mint="M", dex="pumpfun")
    side = dex_pair(mint="M", dex="meteora", liq=50_000)
    assert pick_pairs([side, curve])["M"]["dexId"] == "pumpfun"
    amm = dex_pair(mint="M", dex="pumpswap", liq=9_000)
    assert pick_pairs([side, curve, amm])["M"]["dexId"] == "pumpswap"
    s = PumpState()
    s.on_message(create_msg(mint="M"), now=NOW)
    s.apply_market("M", token_from_pair(side, NOW * 1000), NOW + 30)
    assert not s.tokens["M"].migrated


def test_duplicate_migration_event_keeps_first_time():
    s = PumpState()
    s.on_message({"mint": "M", "txType": "migrate", "pool": "pump-amm"}, now=NOW)
    s.on_message({"mint": "M", "txType": "migrate", "pool": "pump-amm"}, now=NOW + 99)
    assert s.tokens["M"].migrated_at == NOW and s.migrations_seen == 1
