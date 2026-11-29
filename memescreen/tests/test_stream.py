"""Offline tests for live trades, launch forensics, alerts and wallets (no network)."""

import base64
import json
import struct

from memescreen.pumpfun import PumpState, PumpToken, forensics_due, load_wallets
from memescreen.pumpview import live_stats, velocity
from memescreen.rpc import Rpc, launch_forensics
from memescreen.stream import (
    COMPLETE_EVENT, MIGRATION_EVENT, TRADE_EVENT, Complete, Migrated, Trade, b58encode, decode_event,
    events_from_logs, ws_url_for,
)

NOW = 1_800_000_000.0


def key(n: int) -> bytes:
    return bytes([n]) * 32


MINT, USER, CREATOR, POOL, OTHER = key(1), key(2), key(3), key(4), key(5)


def trade_bytes(mint=MINT, sol=1.5, tokens=20_000_000, buy=True, user=USER, creator=CREATOR,
                v_sol=60.0, v_tokens=536_500_000, real_tokens=256_600_000, ts=1_800_000_000):
    body = bytearray()
    body += mint + struct.pack("<QQ", int(sol * 1e9), int(tokens * 1e6)) + bytes([1 if buy else 0]) + user
    body += struct.pack("<qQQQQ", ts, int(v_sol * 1e9), int(v_tokens * 1e6), 0, int(real_tokens * 1e6))
    body += key(9) + struct.pack("<QQ", 95, 1000) + creator  # fee recipient, fee bps, fee, creator
    body += b"\x00" * 40  # later fields we don't read
    return TRADE_EVENT + bytes(body)


def log_line(raw: bytes) -> str:
    return "Program data: " + base64.b64encode(raw).decode()


def test_b58():
    assert b58encode(bytes(32)) == "1" * 32
    assert b58encode(b"\x00\x01") == "12"
    assert len(b58encode(key(7))) in (43, 44)


def test_decode_trade_complete_migration():
    t = decode_event(trade_bytes())
    assert isinstance(t, Trade) and t.mint == b58encode(MINT) and t.user == b58encode(USER)
    assert t.creator == b58encode(CREATOR) and t.is_buy and abs(t.sol - 1.5) < 1e-9
    assert t.tokens == 20_000_000 and t.real_tokens == 256_600_000 and t.v_sol == 60.0
    c = decode_event(COMPLETE_EVENT + key(2) + MINT + key(6) + struct.pack("<q", 0) + bytes(32))
    assert isinstance(c, Complete) and c.mint == b58encode(MINT)
    body = key(2) + MINT + struct.pack("<QQQ", 1, 2, 3) + key(6) + struct.pack("<q", 0) + POOL + bytes(32)
    m = decode_event(MIGRATION_EVENT + body)
    assert isinstance(m, Migrated) and m.pool == b58encode(POOL)
    assert decode_event(TRADE_EVENT + b"short") is None and decode_event(b"\x00" * 300) is None


def test_events_from_logs_skips_noise():
    logs = ["Program log: Instruction: Buy", log_line(trade_bytes()), "Program data: !!!notbase64",
            log_line(b"\x01" * 50), "Program 6EF8 success"]
    evs = events_from_logs(logs)
    assert len(evs) == 1 and isinstance(evs[0], Trade)


def test_ws_url():
    assert ws_url_for("https://mainnet.helius-rpc.com/?api-key=x") == "wss://mainnet.helius-rpc.com/?api-key=x"
    assert ws_url_for("http://localhost:8899") == "ws://localhost:8899"


def live_state():
    s = PumpState()
    s.stretch = 0.5
    s.on_message({"txType": "create", "mint": b58encode(MINT), "pool": "pump", "traderPublicKey": b58encode(CREATOR),
                  "initialBuy": 30_000_000, "vTokensInBondingCurve": 1.043e9, "symbol": "DOG"}, now=NOW)
    return s


def test_trades_update_progress_mcap_and_alerts():
    s = live_state()
    t = s.tokens[b58encode(MINT)]
    s.on_trade(decode_event(trade_bytes(real_tokens=500_000_000)), NOW + 1)
    assert 0.36 < t.progress < 0.37 and t.trades and abs(t.mcap_sol - 60 / 536.5e6 * 1e9) < 1e-6
    s.on_trade(decode_event(trade_bytes(real_tokens=300_000_000, sol=6)), NOW + 2)  # whale, enters stretch
    texts = [a.text for a in s.alerts]
    assert any("whale buy 6.0 SOL" in x for x in texts) and any("entered Final Stretch" in x for x in texts)
    s.on_trade(decode_event(trade_bytes(buy=False, user=CREATOR, tokens=30_000_000)), NOW + 3)
    assert s.alerts[0].text.startswith("dev sold 3.0%") and s.bells == 1 and t.dev_at == 0
    buys, sells, vol, traders = live_stats(t, NOW + 4)
    assert (buys, sells, traders) == (2, 1, 2) and abs(vol - 9.0) < 1e-9
    assert velocity(t, NOW + 4) is not None


def test_tracked_wallet_on_unknown_token_creates_it():
    s = live_state()
    s.wallet_names = {b58encode(OTHER): "Ansem"}
    s.on_trade(decode_event(trade_bytes(mint=key(8), user=OTHER, sol=2.5)), NOW + 5)
    t = s.tokens[b58encode(key(8))]
    assert t.tracked == {"Ansem": 2.5} and "Ansem bought 2.50 SOL" in s.alerts[0].text and s.bells == 1
    s.on_trade(decode_event(trade_bytes(mint=key(10), user=USER)), NOW + 6)  # untracked, unknown: ignored
    assert b58encode(key(10)) not in s.tokens


def test_complete_and_migration_dedupe():
    s = live_state()
    mint = b58encode(MINT)
    s.on_complete(mint, NOW + 10)
    s.on_migrated(mint, b58encode(POOL), NOW + 12)
    s.on_message({"txType": "migrate", "mint": mint, "pool": "pump-amm"}, now=NOW + 13)  # PumpPortal, later
    t = s.tokens[mint]
    assert t.curve_complete and t.migrated and b58encode(POOL) in t.pair_addresses
    assert s.migrations_seen == 1 and [a.text for a in s.alerts][:2] == ["migrated", "curve complete: migrating now"]
    assert s.creator_migrated[b58encode(CREATOR)] == 1
    # The same dev launching again is worth a beep.
    s.on_message({"txType": "create", "mint": "Next", "pool": "pump", "traderPublicKey": b58encode(CREATOR)}, now=NOW + 20)
    assert s.tokens["Next"].dev_launches == 2 and s.tokens["Next"].dev_migrated == 1 and s.bells == 2


def test_live_targets_pick_closest_to_migration():
    s = PumpState()
    s.stretch = 0.5
    for i, prog in enumerate([0.9, 0.6, 0.3, 0.95]):
        s.tokens[f"m{i}"] = PumpToken(mint=f"m{i}", created_at=NOW, progress=prog, last_trade_at=0)
    s.tokens["m3"].migrated_at = NOW  # migrated: not followed
    import time as _t
    for t in s.tokens.values():
        t.created_at = _t.time()  # brand new counts as active
    assert s.live_targets(2) == ["m0", "m1"] and s.live_targets(0) == []


def test_forensics_schedule():
    t = PumpToken(mint="m", created_at=NOW, progress=0.2)
    assert not forensics_due(t, NOW + 10)  # launch not settled yet
    assert forensics_due(t, NOW + 60)
    t.forensics_at, t.forensics_tries = NOW + 60, 1
    assert not forensics_due(t, NOW + 90) and forensics_due(t, NOW + 130)
    t.bundle_pct = 5.0
    assert not forensics_due(t, NOW + 500)


def test_launch_forensics_counts_bundles_and_snipers():
    mint = b58encode(MINT)
    sigs = [  # newest first, like the RPC returns them
        {"signature": "late", "slot": 120, "err": None},
        {"signature": "failed", "slot": 101, "err": {"InstructionError": [0, "x"]}},
        {"signature": "snipe", "slot": 102, "err": None},
        {"signature": "bundle", "slot": 100, "err": None},
        {"signature": "create", "slot": 100, "err": None},
    ]
    txs = {
        "create": [trade_bytes(user=CREATOR, tokens=30_000_000)],  # the dev's own launch buy: not a bundle
        "bundle": [trade_bytes(user=USER, tokens=150_000_000)],
        "snipe": [trade_bytes(user=OTHER, tokens=60_000_000)],
    }
    calls = []

    def transport(url, body, timeout):
        req = json.loads(body)
        calls.append(req["method"])
        if req["method"] == "getSignaturesForAddress":
            return {"result": sigs}
        logs = [log_line(b) for b in txs[req["params"][0]]]
        return {"result": {"meta": {"logMessages": logs}}}

    f = launch_forensics(Rpc("https://rpc.example", transport=transport, min_interval=0), mint)
    assert f.launch_slot == 100 and f.creator == b58encode(CREATOR)
    assert (round(f.bundle_pct, 6), f.bundle_wallets) == (15.0, 1)
    assert (round(f.sniper_pct, 6), f.sniper_wallets) == (6.0, 1)
    assert calls.count("getTransaction") == 3  # create, bundle, snipe: not the failed or late ones


def test_load_wallets(tmp_path):
    p = tmp_path / "wallets.txt"
    p.write_text("# my list\nAnsem, 3pWgzh5o9GsUVqkBpUvBzSMHvYmsxzWqmshGtmgvdJ2c\n"
                 "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM  smart one\nnot a wallet line\n")
    w = load_wallets(str(p))
    assert w == {"3pWgzh5o9GsUVqkBpUvBzSMHvYmsxzWqmshGtmgvdJ2c": "Ansem",
                 "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM": "smart one"}


def test_stream_cost_estimate():
    s = PumpState()
    assert s.stream_credits_per_hour(NOW) is None
    s.stream_started = NOW - 3600
    s.stream_bytes = 100_000_000  # 100 MB in an hour
    assert abs(s.stream_credits_per_hour(NOW) - 2000) < 1e-6


def test_old_migrations_are_not_news():
    from memescreen.market import token_from_pair

    s = PumpState()
    s.tokens["old"] = PumpToken(mint="old", symbol="OLD", created_at=NOW - 90_000)
    pair = {"chainId": "solana", "dexId": "pumpswap", "pairAddress": "Pool", "liquidity": {"usd": 5000},
            "baseToken": {"address": "old", "symbol": "OLD"}, "quoteToken": {"address": "x"},
            "pairCreatedAt": (NOW - 7200) * 1000}
    s.apply_market("old", token_from_pair(pair, NOW * 1000), NOW)
    t = s.tokens["old"]
    assert t.migrated and t.migrated_at == NOW - 7200 and not s.alerts and s.migrations_seen == 0
    # A nameless token's alert picks up its name once DexScreener supplies it.
    s.on_message({"txType": "migrate", "mint": "anon", "pool": "pump-amm"}, now=NOW)
    s.tokens["anon"].symbol = "ANON"
    assert s.recent_alerts(1)[0].symbol == "ANON"


def test_mayhem_tokens_have_unknown_progress():
    from memescreen.market import token_from_pair

    s = PumpState()
    s.on_message({"txType": "create", "mint": b58encode(MINT), "pool": "pump", "is_mayhem_mode": True,
                  "vTokensInBondingCurve": 1.0e9, "traderPublicKey": b58encode(CREATOR)}, now=NOW)
    t = s.tokens[b58encode(MINT)]
    assert t.mayhem and t.progress is None
    pair = {"chainId": "solana", "dexId": "pumpfun", "priceNative": "1e-7", "baseToken": {"address": b58encode(MINT)},
            "quoteToken": {"address": "So11111111111111111111111111111111111111112"}}
    s.apply_market(b58encode(MINT), token_from_pair(pair, NOW * 1000), NOW + 30)
    s.on_trade(decode_event(trade_bytes(real_tokens=100_000_000)), NOW + 31)
    assert t.progress is None and s.live_targets(3) == []
