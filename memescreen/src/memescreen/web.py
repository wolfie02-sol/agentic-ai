"""Local web dashboard: `memescreen web` opens http://127.0.0.1:8787 in your browser.

The same live engine as `memescreen pulse`, shown as a web page: token logos,
small market cap charts, volume and holder indicators, and linked tweets.
The server only listens on your own computer (127.0.0.1).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from .pumpfun import PumpState, PumpToken
from .pumpview import PumpView, columns, live_stats, velocity
from .social import LogoCache, XCache, classify_x

STATIC = Path(__file__).parent / "static"
PER_COLUMN = 60  # tokens sent per column; the page filters further
TASKS = web.AppKey("tasks", list)
CSP = ("default-src 'self'; img-src 'self' data: https://pbs.twimg.com https://abs.twimg.com; "
       "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
       "connect-src 'self'; script-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _short(addr: str) -> str:
    return addr[:4] + "…" + addr[-4:] if len(addr) > 10 else addr


def _spark(t: PumpToken, points: int = 48) -> list[float]:
    """Market cap history thinned to at most `points` values for the card chart."""
    hist = list(t.hist or ())
    if len(hist) > points:
        step = len(hist) / points
        hist = [hist[int(i * step)] for i in range(points - 1)] + [hist[-1]]
    return [round(v, 2) for _, v in hist]


def token_json(t: PumpToken, now: float, sol_usd: float | None, followed: set, xcache: XCache) -> dict:
    m = t.market
    live = t.mint in followed and bool(t.trades)
    if live:
        buys5, sells5, vol5, traders5 = live_stats(t, now, 300)
        vol5_usd = vol5 * sol_usd if sol_usd else None
        buy_ratio = buys5 / (buys5 + sells5) if buys5 + sells5 else None
    else:
        traders5 = None
        vol5_usd = m.volume_m5 if m else None
        tx = (m.buys_h1 + m.sells_h1) if m else 0
        buy_ratio = (m.buys_h1 / tx) if m and tx else None
    if live and not m:
        b1, s1, v1, _ = live_stats(t, now, 3600)
        vol1h, tx1h = (v1 * sol_usd if sol_usd else None), b1 + s1
    else:
        vol1h = (m.volume_h1 if m else None)
        tx1h = (m.buys_h1 + m.sells_h1) if m else None

    x_url = (t.socials or {}).get("x", "")
    kind, handle, _ = classify_x(x_url) if x_url else ("", "", "")
    x = None
    if kind in ("tweet", "profile"):
        known, data = xcache.get(x_url)
        x = {"kind": kind, "handle": handle, "loaded": known}
        if data:
            a = data.get("author") or {}
            x.update({"name": a.get("name"), "avatar": a.get("avatar"), "followers": a.get("followers"),
                      "joined": a.get("joined"), "text": (data.get("text") or "")[:180] if kind == "tweet" else ""})

    dev = t.dev_now_pct if t.dev_now_pct is not None else t.dev_buy_pct
    dev_sold = (t.dev_now_pct is not None and t.dev_buy_pct is not None and t.dev_buy_pct >= 1
                and t.dev_now_pct < t.dev_buy_pct * 0.5)
    return {
        "mint": t.mint, "symbol": t.symbol, "name": t.name, "logo": bool(t.image),
        "created": t.created_at, "migrated": t.migrated_at, "live": live,
        "progress": t.progress, "complete": t.curve_complete, "mayhem": t.mayhem,
        "mcap": t.mcap_usd(sol_usd), "vel5m": velocity(t, now),
        "vol5m": vol5_usd, "vol1h": vol1h, "tx1h": tx1h, "buyRatio": buy_ratio, "traders5m": traders5,
        "liq": (m.liquidity_usd if m and t.migrated else None),
        "ch1h": m.change_h1 if m else None, "ch24h": m.change_h24 if m else None,
        "holders": t.holders, "holdersCapped": t.holders_capped,
        "top10": t.top10_pct, "dev": dev, "devSold": dev_sold,
        "bundle": t.bundle_pct, "bundleW": t.bundle_wallets, "snipers": t.sniper_pct, "snipersW": t.sniper_wallets,
        "devLaunches": t.dev_launches, "devMigrated": t.dev_migrated,
        "tracked": [[k, round(v, 2)] for k, v in t.tracked.items()],
        "grade": t.grade(), "flags": [[lvl, msg] for lvl, msg in t.flags()],
        "socials": {k: v for k, v in (t.socials or {}).items() if isinstance(v, str) and v.startswith(("https://", "http://"))},
        "socialsKnown": t.socials is not None,
        "x": x, "spark": _spark(t),
    }


def header_json(state: PumpState, now: float) -> dict:
    rpc = state.rpc
    return {
        "feed": state.feed_status, "launches": state.launches_per_minute(now), "migrations": state.migrations_seen,
        "sol": state.sol_usd, "seed": state.seed_status, "stretch": state.stretch,
        "stream": {"status": state.stream_status, "live": len(state.followed),
                   "creditsPerHour": state.stream_credits_per_hour(now)} if state.stream_status else None,
        "rpc": {"label": rpc.label, "calls": rpc.calls, "credits": rpc.credits, "holders": state.holders_enabled}
               if rpc else None,
        "wallets": len(state.wallet_names), "note": state.feed_note if "ubscribed" not in state.feed_note else "",
    }


class Dashboard:
    def __init__(self, state: PumpState) -> None:
        self.state = state
        self.xcache = XCache()
        self.logos = LogoCache()
        self.latest = "{}"
        self.visible_x: list[str] = []
        self._fetching: set[str] = set()
        self._lock = threading.Lock()

    def build(self) -> str:
        now = time.time()
        s = self.state
        tokens = s.snapshot()
        followed = set(s.followed)
        new, stretch, migrated = columns(tokens, PumpView(stretch=s.stretch), now, s.sol_usd)
        cols = {name: [token_json(t, now, s.sol_usd, followed, self.xcache) for t in lst[:PER_COLUMN]]
                for name, lst in (("new", new), ("stretch", stretch), ("migrated", migrated))}
        self.visible_x = [t["socials"]["x"] for lst in cols.values() for t in lst[:20] if t["socials"].get("x")]
        alerts = [{"at": a.at, "level": a.level, "mint": a.mint, "symbol": a.symbol, "text": a.text}
                  for a in s.recent_alerts(40)]
        return json.dumps({"t": now, "header": header_json(s, now), "columns": cols, "alerts": alerts},
                          separators=(",", ":"))

    # -- background tasks --
    async def snapshot_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            self.latest = await loop.run_in_executor(None, self.build)
            await asyncio.sleep(0.5)

    async def x_loop(self) -> None:
        """Fetch tweets and profiles for tokens on screen, two at a time."""
        loop = asyncio.get_running_loop()
        while True:
            todo = [u for u in dict.fromkeys(self.visible_x) if not self.xcache.get(u)[0] and u not in self._fetching]
            for url in todo[:2]:
                self._fetching.add(url)
                loop.run_in_executor(None, self._fetch_x, url)
            await asyncio.sleep(1.0)

    def _fetch_x(self, url: str) -> None:
        try:
            self.xcache.fetch(url)
        finally:
            self._fetching.discard(url)

    # -- routes --
    async def index(self, request: web.Request) -> web.StreamResponse:
        resp = web.FileResponse(STATIC / "index.html")
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def ws(self, request: web.Request) -> web.WebSocketResponse:
        sock = web.WebSocketResponse(heartbeat=30)
        await sock.prepare(request)
        sent = None

        async def pump() -> None:
            nonlocal sent
            while not sock.closed:
                if self.latest is not sent:
                    sent = self.latest
                    await sock.send_str(sent)
                await asyncio.sleep(0.25)

        task = asyncio.create_task(pump())
        try:
            async for msg in sock:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            task.cancel()
        return sock

    async def token(self, request: web.Request) -> web.Response:
        mint = request.match_info["mint"]
        s = self.state
        with s.lock:
            live = s.tokens.get(mint)
            if live:
                s.requested.add(mint)  # refresh its holder count soon
        if not live:
            raise web.HTTPNotFound(text="That token isn't on the dashboard anymore.")
        t = next((c for c in s.snapshot() if c.mint == mint), None)
        if t is None:
            raise web.HTTPNotFound(text="That token isn't on the dashboard anymore.")
        now = time.time()
        data = token_json(t, now, s.sol_usd, set(s.followed), self.xcache)
        x_url = (t.socials or {}).get("x", "")
        x_full = None
        if x_url and classify_x(x_url)[0] != "other":
            known, x_full = self.xcache.get(x_url)
            if not known:
                x_full = await asyncio.get_running_loop().run_in_executor(None, self.xcache.fetch, x_url)
        data.update({
            "creator": t.creator, "hist": [[round(ts), round(v, 2)] for ts, v in (t.hist or ())],
            "trades": [[round(now - ts), bool(b), round(sol, 4), round(tok), _short(u), u in s.wallet_names]
                       for ts, b, sol, tok, u, _mc in list(t.trades or ())[-80:]][::-1],
            "xFull": x_full,
            "links": {
                "pump": f"https://pump.fun/coin/{mint}",
                "dexscreener": f"https://dexscreener.com/solana/{mint}",
                "solscan": f"https://solscan.io/token/{mint}",
                "creator": f"https://solscan.io/account/{t.creator}" if t.creator else "",
            },
        })
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def logo(self, request: web.Request) -> web.Response:
        mint = request.match_info["mint"]
        with self.state.lock:
            t = self.state.tokens.get(mint)
            image = t.image if t else ""
        known, found = self.logos.get(mint)
        if not known:
            if not image:
                raise web.HTTPNotFound()
            found = await asyncio.get_running_loop().run_in_executor(None, self.logos.fetch, mint, image)
        if not found:
            raise web.HTTPNotFound()
        body, ctype = found
        return web.Response(body=body, content_type=ctype, headers={
            "Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'"})

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/api/token/{mint}", self.token)
        app.router.add_get("/logo/{mint}", self.logo)
        app.router.add_static("/static/", STATIC, show_index=False)

        async def start(app: web.Application) -> None:
            app[TASKS] = [asyncio.create_task(self.snapshot_loop()), asyncio.create_task(self.x_loop())]

        async def stop(app: web.Application) -> None:
            for task in app.get(TASKS, []):
                task.cancel()

        app.on_startup.append(start)
        app.on_cleanup.append(stop)
        return app


def serve(state: PumpState, port: int = 8787, open_browser: bool = True) -> int:
    url = f"http://127.0.0.1:{port}"
    print(f"memescreen is running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url, new=2)).start()
    web.run_app(Dashboard(state).app(), host="127.0.0.1", port=port, print=None, access_log=None)
    return 0
