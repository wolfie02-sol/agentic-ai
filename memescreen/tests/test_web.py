"""Offline tests for the web dashboard: serialization, X links and the local server."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from memescreen.pumpfun import PumpState, PumpToken
from memescreen.social import XCache, _twimg, classify_x
from memescreen.web import CSP, Dashboard, token_json

NOW = 1_800_000_000.0


def test_classify_x_links():
    assert classify_x("https://x.com/Polymarket/status/2127150356685586850") == ("tweet", "Polymarket", "2127150356685586850")
    assert classify_x("https://twitter.com/elonmusk/status/1?s=20") == ("tweet", "elonmusk", "1")
    assert classify_x("https://x.com/pumpdotfun") == ("profile", "pumpdotfun", "")
    assert classify_x("https://x.com/pumpdotfun/") == ("profile", "pumpdotfun", "")
    assert classify_x("https://x.com/i/communities/12345")[0] == "other"
    assert classify_x("https://evil.example/x.com/a/status/1")[0] == "other"
    assert classify_x("javascript:alert(1)")[0] == "other"


def test_only_x_image_hosts_are_kept():
    assert _twimg("https://pbs.twimg.com/profile_images/1/a.jpg")
    assert not _twimg("https://evil.example/a.jpg") and not _twimg("javascript:alert(1)") and not _twimg(None)


def test_token_json_with_tweet_preview():
    t = PumpToken(mint="M", symbol="DOG", name="Dog", created_at=NOW - 30, progress=0.4, dev_buy_pct=3.0,
                  socials={"x": "https://x.com/someone/status/42", "website": "javascript:alert(1)"})
    t.add_point(NOW - 10, 5000)
    t.add_point(NOW, 6000)
    cache = XCache()
    cache._items["https://x.com/someone/status/42"] = (1e18, {"author": {"handle": "someone", "followers": 10},
                                                           "text": "gm " * 100})
    d = token_json(t, NOW, 80.0, set(), cache)
    assert d["symbol"] == "DOG" and d["spark"] == [5000, 6000] and d["dev"] == 3.0
    assert d["x"]["kind"] == "tweet" and d["x"]["loaded"] and len(d["x"]["text"]) == 180
    assert "website" not in d["socials"]  # only http(s) links reach the page


def test_server_routes():
    async def go():
        state = PumpState()
        state.tokens["M"] = PumpToken(mint="M", symbol="DOG", created_at=NOW)
        dash = Dashboard(state)
        async with TestClient(TestServer(dash.app())) as client:
            r = await client.get("/")
            assert r.status == 200 and r.headers["Content-Security-Policy"] == CSP
            assert "memescreen" in await r.text()
            assert (await client.get("/static/app.js")).status == 200
            assert (await client.get("/api/token/unknown")).status == 404
            assert (await client.get("/logo/M")).status == 404  # no image known
            r = await client.get("/api/token/M")
            assert r.status == 200 and (await r.json())["symbol"] == "DOG"
            assert "M" in state.requested  # opening a token asks for a fresh holder count
            ws = await client.ws_connect("/ws")
            msg = await ws.receive_json(timeout=5)
            assert set(msg) == {"t", "header", "columns", "alerts"}
            await ws.close()

    asyncio.run(go())
