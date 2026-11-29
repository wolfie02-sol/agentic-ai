"""Offline tests for Solana RPC lookups (fake transport shaped like real replies)."""

import urllib.error

import pytest

from memescreen.market import token_from_pair
from memescreen.pumpfun import PumpState, holders_due
from memescreen.rpc import HELIUS_RPC, PUBLIC_RPC, Rpc, RpcError, token_balance, top_holders

SECRET = "00000000-test-key-0000-000000000000"
OTHER = "9LPqP4ZxcvvBYNMkNTPMPKTcvWn7oM7maMYTant7DFLN"
MAYHEM_PDA = "89Fx1cA7VxFtBaDrRZar5tapKYzwruWgos1shRNDXaib"  # off-curve, even if system-owned
CURVE, DEV, POOL = "A4HBTCv9PDVm7LRaV2h2ZPNZnAiZtqRTYEbXBp3JQ6wL", "TWffuR5UvPoVBFypsWJAr4KybNRfutTVNfrB96r28bk", "SDbHMXc8RcTaECfLR6LVGd6cXC6UPL9feed2KkWDJKt"


def fake(replies):
    """Transport that answers each RPC method from a dict, recording calls."""
    calls = []

    def transport(url, body, timeout):
        import json
        method = json.loads(body)["method"]
        calls.append(method)
        reply = replies[method]
        if isinstance(reply, list):  # successive replies for repeated calls
            reply = reply[sum(1 for c in calls if c == method) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    transport.calls = calls
    return transport


def parsed_owner(owner):
    return {"data": {"parsed": {"info": {"owner": owner}}}}


MINT_INFO = {"data": {"parsed": {"info": {"supply": "1000000000000000", "decimals": 6}}}}


def test_top_holders_excludes_curve_and_merges_wallets():
    transport = fake({
        "getTokenLargestAccounts": {"result": {"value": [
            {"address": "acc1", "uiAmountString": "666500000"},  # the bonding curve's account
            {"address": "acc2", "uiAmountString": "300000000"},  # dev
            {"address": "acc3", "uiAmountString": "20000000"},   # dev's second account
            {"address": "acc4", "uiAmountString": "13500000"},
            {"address": "acc5", "uiAmountString": "500000000"},  # Mayhem vault: program-owned, not a person
        ]}},
        "getMultipleAccounts": [
            {"result": {"value": [MINT_INFO, parsed_owner(CURVE), parsed_owner(DEV), parsed_owner(DEV),
                                  parsed_owner(OTHER), parsed_owner(MAYHEM_PDA)]}},
            # owners left after the curve check, sorted: OTHER (unfunded wallet), DEV (system wallet)
            {"result": {"value": [None, {"owner": "11111111111111111111111111111111"}]}},
        ],
    })
    h = top_holders(Rpc("https://rpc.example", transport=transport, min_interval=0), "Mint", {CURVE, POOL})
    assert abs(h.top10_pct - 33.35) < 1e-9 and abs(h.top1_pct - 32.0) < 1e-9 and h.supply == 1e9
    assert transport.calls == ["getTokenLargestAccounts", "getMultipleAccounts", "getMultipleAccounts"]


def test_token_balance():
    transport = fake({"getTokenAccountsByOwner": {"result": {"value": [
        {"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmountString": "1500.5"}}}}}},
        {"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmountString": "0"}}}}}},
    ]}}})
    assert token_balance(Rpc("https://rpc.example", transport=transport, min_interval=0), DEV, "Mint") == 1500.5


def test_errors_never_show_the_key_and_rate_limits_pause(monkeypatch):
    monkeypatch.setenv("HELIUS_API_KEY", SECRET)
    rpc = Rpc.from_env()
    assert rpc.label == "Helius" and not rpc.is_public and SECRET not in repr(rpc)
    rpc._transport = fake({"getSlot": {"error": {"code": 429, "message": "Too many requests"}}})
    rpc.min_interval = 0
    with pytest.raises(RpcError) as e:
        rpc.call("getSlot", [])
    assert SECRET not in str(e.value) and rpc.paused_until > 0
    with pytest.raises(RpcError):
        rpc.call("getSlot", [])  # paused: refused without calling out
    url = HELIUS_RPC.format(key=SECRET)
    http_err = urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
    rpc2 = Rpc(url, label="Helius", min_interval=0, transport=fake({"getSlot": http_err}))
    with pytest.raises(RpcError) as e:
        rpc2.call("getSlot", [])
    assert SECRET not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__


def test_from_env_defaults(monkeypatch):
    monkeypatch.delenv("HELIUS_API_KEY", raising=False)
    monkeypatch.delenv("SOLANA_RPC_URL", raising=False)
    assert Rpc.from_env().is_public and Rpc.from_env()._url == PUBLIC_RPC
    monkeypatch.setenv("SOLANA_RPC_URL", "https://my.rpc")
    assert Rpc.from_env().label == "custom"
    assert Rpc.from_env("https://other.rpc").label == "custom"


def test_holder_lookup_schedule():
    now = 1_800_000_000.0
    s = PumpState()
    s.on_message({"txType": "create", "mint": "M", "pool": "pump", "bondingCurveKey": CURVE,
                  "traderPublicKey": DEV, "initialBuy": 0, "vTokensInBondingCurve": 1.073e9}, now=now)
    t = s.tokens["M"]
    assert t.bonding_curve == CURVE
    assert not holders_due(t, now + 10)  # too new
    assert not holders_due(t, now + 60)  # no traction yet
    pair = {"chainId": "solana", "dexId": "pumpfun", "pairAddress": CURVE,
            "baseToken": {"address": "M", "symbol": "M"}, "quoteToken": {"address": "x"},
            "txns": {"h1": {"buys": 4, "sells": 2}}, "priceNative": "0"}
    s.apply_market("M", token_from_pair(pair, now * 1000), now + 60)
    assert holders_due(t, now + 60)
    t.holders_at = now + 60
    assert not holders_due(t, now + 100) and holders_due(t, now + 200)
    # After migration it's always worth a look; pool addresses are remembered for exclusion.
    s.on_message({"txType": "migrate", "mint": "M", "pool": "pump-amm"}, now=now + 300)
    t.holders_at = 0
    assert holders_due(t, now + 301)
    amm = dict(pair, dexId="pumpswap", pairAddress=POOL, liquidity={"usd": 9000})
    s.apply_market("M", token_from_pair(amm, now * 1000), now + 320)
    assert {CURVE, POOL} <= t.pair_addresses


def test_top10_flags():
    s = PumpState()
    s.on_message({"txType": "migrate", "mint": "M", "pool": "pump-amm"}, now=1.0)
    t = s.tokens["M"]
    t.top10_pct = 35
    assert t.grade() == "warn"
    t.top10_pct = 99.6
    assert t.grade() == "danger" and "Top 10 wallets hold 100%" in t.flags()[0][1]


def test_on_curve_tells_wallets_from_pdas():
    from memescreen.rpc import is_on_curve

    assert is_on_curve("TWffuR5UvPoVBFypsWJAr4KybNRfutTVNfrB96r28bk")  # a creator's wallet
    assert is_on_curve("9LPqP4ZxcvvBYNMkNTPMPKTcvWn7oM7maMYTant7DFLN")  # a holder's wallet
    assert not is_on_curve("A4HBTCv9PDVm7LRaV2h2ZPNZnAiZtqRTYEbXBp3JQ6wL")  # bonding curve PDA
    assert not is_on_curve("SDbHMXc8RcTaECfLR6LVGd6cXC6UPL9feed2KkWDJKt")  # PumpSwap pool PDA
    assert not is_on_curve("short") and not is_on_curve("0OIl")  # wrong length / not base58
