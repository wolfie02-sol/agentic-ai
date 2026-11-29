"""Live pump.fun data, from free sources only.

- PumpPortal websocket: new launches and migrations, the moment they happen.
  (Following each token's individual trades needs a paid PumpPortal key, so
  we don't; market numbers come from DexScreener instead.)
- DexScreener: market cap, trades, volume and price, refreshed on a schedule.
- Solana public RPC: how many tokens the creator ("dev") still holds.
- Token metadata (usually on IPFS): X / Telegram / website links.
- GeckoTerminal: seeds the Final Stretch and Migrated lists at startup.
- RugCheck: safety flags once a token has migrated.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from . import market, safety
from .http import FetchError, get_json
from .market import Token
from .rpc import Rpc, RpcError, holder_count, launch_forensics, token_balance, top_holders
from .safety import DANGER, WARN, Safety

# --- pump.fun bonding curve -------------------------------------------------
# Every SOL-paired pump.fun token starts with the same virtual reserves and
# follows x * y = k until 793.1M tokens are sold, then migrates to an AMM.
TOTAL_SUPPLY = 1_000_000_000
V_TOKENS_START = 1_073_000_000
V_SOL_START = 30.0
K = V_TOKENS_START * V_SOL_START
TOKENS_FOR_SALE = 793_100_000
WSOL = "So11111111111111111111111111111111111111112"
# Where pump.fun tokens trade after finishing the curve (PumpSwap since 2025, Raydium before).
MIGRATION_DEXES = {"pumpswap", "raydium"}


def progress_from_vtokens(v_tokens: float) -> float:
    """Share of the curve sold, 0..1, from the virtual token reserve."""
    return max(0.0, min(1.0, (V_TOKENS_START - v_tokens) / TOKENS_FOR_SALE))


def progress_from_price(price_sol: float) -> float:
    """Curve progress from the token's price in SOL (price = vSol / vTokens, vSol * vTokens = K)."""
    if price_sol <= 0:
        return 0.0
    return progress_from_vtokens(math.sqrt(K / price_sol))


GRADUATION_MCAP_SOL = K / (V_TOKENS_START - TOKENS_FOR_SALE) ** 2 * TOTAL_SUPPLY  # ≈ 411 SOL


# --- token state ------------------------------------------------------------

@dataclass
class Alert:
    at: float
    level: str  # "ok", "warn", "danger" or "info"
    mint: str
    symbol: str
    text: str


@dataclass
class PumpToken:
    mint: str
    name: str = ""
    symbol: str = "?"
    uri: str = ""
    creator: str = ""
    created_at: float = 0.0  # unix seconds
    seen_live: bool = False  # True if we saw the launch ourselves (not seeded)
    last_active_at: float = 0.0  # best estimate of the last trade, for cleanup
    dev_buy_pct: float | None = None  # % of supply the creator bought at launch
    mcap_sol: float = 0.0
    progress: float | None = None  # bonding curve 0..1; None if unknown (e.g. not SOL-paired)
    mayhem: bool = False
    migrated_at: float | None = None
    market: Token | None = None  # latest DexScreener data
    market_at: float = 0.0
    dev_now_pct: float | None = None  # % of supply the creator holds now
    dev_at: float = 0.0
    socials: dict | None = None  # {"x": url, "telegram": url, "website": url}; None = not loaded
    meta_tries: int = 0
    meta_at: float = 0.0
    safety: Safety | None = None  # RugCheck, after migration
    bonding_curve: str = ""  # curve account: from the launch message, or DexScreener's pump.fun pair
    pair_addresses: set[str] = field(default_factory=set)  # every pool seen; not counted as holders
    top10_pct: float | None = None  # % of supply in the 10 biggest wallets (curve and pools excluded)
    top1_pct: float | None = None
    holders_at: float = 0.0
    # live trades (only while the stream follows this token)
    trades: deque | None = None  # (time, is_buy, sol, tokens, user, mcap_sol) per trade
    last_trade_at: float = 0.0
    curve_complete: bool = False
    stretch_alerted: bool = False
    # launch forensics: who bought in the first blocks
    bundle_pct: float | None = None  # % of supply bought in the launch block by wallets other than the dev
    bundle_wallets: int = 0
    sniper_pct: float | None = None  # % bought in the next few blocks by other wallets
    sniper_wallets: int = 0
    forensics_at: float = 0.0
    forensics_tries: int = 0
    # the creator's record while we've been watching
    dev_launches: int = 0  # tokens this creator launched (this one included)
    dev_migrated: int = 0  # how many of their earlier tokens migrated
    tracked: dict = field(default_factory=dict)  # tracked wallet name -> net SOL in (+) / out (-)
    # for the web dashboard
    image: str = ""  # logo URL from the token's metadata (or DexScreener)
    hist: deque | None = None  # (time, market cap USD) points for the small chart
    holders: int | None = None  # wallets holding the token (program accounts excluded)
    holders_capped: bool = False  # more holders than we paged through
    holders_count_at: float = 0.0

    def add_point(self, now: float, mcap_usd: float | None) -> None:
        """Record a market cap point for the chart (at most one every 2 seconds)."""
        if not mcap_usd:
            return
        if self.hist is None:
            self.hist = deque(maxlen=240)
        if self.hist and now - self.hist[-1][0] < 2:
            self.hist[-1] = (self.hist[-1][0], mcap_usd)
        else:
            self.hist.append((now, mcap_usd))

    @property
    def migrated(self) -> bool:
        return self.migrated_at is not None

    def mcap_usd(self, sol_usd: float | None) -> float | None:
        if self.trades and self.last_trade_at >= self.market_at and sol_usd and self.mcap_sol:
            return self.mcap_sol * sol_usd  # live trade is newer than DexScreener's number
        if self.market and (self.market.market_cap or self.market.fdv):
            return self.market.market_cap or self.market.fdv
        if sol_usd and self.mcap_sol:
            return self.mcap_sol * sol_usd
        return None

    def flags(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.dev_buy_pct is not None:
            if self.dev_buy_pct >= 25:
                out.append((DANGER, f"Dev bought {self.dev_buy_pct:.0f}% of supply at launch"))
            elif self.dev_buy_pct >= 10:
                out.append((WARN, f"Dev bought {self.dev_buy_pct:.0f}% of supply at launch"))
        if self.dev_now_pct is not None:
            if self.dev_buy_pct and self.dev_buy_pct >= 1 and self.dev_now_pct < self.dev_buy_pct * 0.5:
                out.append((WARN, "Dev sold or moved most of their tokens"))
            if self.dev_now_pct >= 25 and not (self.dev_buy_pct and self.dev_buy_pct >= 25):
                out.append((DANGER, f"Dev holds {self.dev_now_pct:.0f}% of supply"))
        if self.top10_pct is not None:
            if self.top10_pct >= 50:
                out.append((DANGER, f"Top 10 wallets hold {self.top10_pct:.0f}%"))
            elif self.top10_pct >= 30:
                out.append((WARN, f"Top 10 wallets hold {self.top10_pct:.0f}%"))
        if self.bundle_pct is not None:
            msg = f"Bundled: {self.bundle_pct:.0f}% bought in the launch block by {self.bundle_wallets} wallets"
            if self.bundle_pct >= 20:
                out.append((DANGER, msg))
            elif self.bundle_pct >= 10:
                out.append((WARN, msg))
        if self.sniper_pct is not None:
            msg = f"Snipers: {self.sniper_pct:.0f}% bought in the first seconds by {self.sniper_wallets} wallets"
            if self.sniper_pct >= 35:
                out.append((DANGER, msg))
            elif self.sniper_pct >= 20:
                out.append((WARN, msg))
        if self.dev_launches >= 3:
            out.append((WARN, f"Dev launched {self.dev_launches} tokens while we watched"))
        if self.safety and self.safety.checked:
            out.extend(self.safety.flags)
        return out

    def grade(self) -> str:
        if (self.dev_buy_pct is None and self.dev_now_pct is None and self.top10_pct is None
                and self.bundle_pct is None and not (self.safety and self.safety.checked)):
            return "unknown"
        levels = {lvl for lvl, _ in self.flags()}
        return DANGER if DANGER in levels else WARN if WARN in levels else "ok"

    def active(self, now: float) -> bool:
        """Traded in the last 5 minutes (live, or per DexScreener), or brand new."""
        if now - (self.migrated_at or self.created_at) < 300 or now - self.last_trade_at < 300:
            return True
        m = self.market
        return bool(m and (m.buys_m5 + m.sells_m5 > 0))


class PumpState:
    """All tokens we're tracking. Shared between threads; every access holds the lock."""

    def __init__(self, keep_hours: float = 3.0, max_tokens: int = 4000) -> None:
        self.lock = threading.Lock()
        self.tokens: dict[str, PumpToken] = {}
        self.keep_seconds = keep_hours * 3600
        self.max_tokens = max_tokens
        self.sol_usd: float | None = None
        self.feed_status = "connecting"
        self.feed_note = ""  # last notice from the feed server
        self.seed_status = ""
        self.launch_times: deque[float] = deque(maxlen=2000)
        self.migrations_seen = 0
        self.rpc: Rpc | None = None  # set by the Enricher, shown in the header
        self.holders_enabled = False
        self.stretch = 0.5  # curve progress where Final Stretch starts
        self.whale_sol = 5.0  # alert on single buys at least this big (followed tokens)
        self.wallet_names: dict[str, str] = {}  # tracked wallets: address -> name
        self.followed: set[str] = set()  # mints the live stream is following right now
        self.stream_status = ""  # "" = no live stream
        self.stream_bytes = 0
        self.stream_started = 0.0
        self.stream_connections = 0
        self.alerts: deque[Alert] = deque(maxlen=200)
        self.bells = 0  # count of alerts that asked for a sound
        self.creator_launches: dict[str, list[str]] = {}
        self.creator_migrated: dict[str, int] = {}
        self.requested: set[str] = set()  # tokens someone opened: refresh their holder count first

    def _alert(self, t: "PumpToken", text: str, level: str = "info", bell: bool = False) -> None:
        """Record an alert. Call with the lock held."""
        self.alerts.appendleft(Alert(time.time(), level, t.mint, t.symbol, text))
        if bell:
            self.bells += 1

    def stream_credits_per_hour(self, now: float) -> float | None:
        """Helius bills streamed data at about 20 credits per MB."""
        if not self.stream_started or now - self.stream_started < 30:
            return None
        return self.stream_bytes / (now - self.stream_started) * 3600 / 1e6 * 20

    # -- feed messages --
    def on_message(self, msg: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        kind = msg.get("txType")
        with self.lock:
            if kind == "create":
                self._on_create(msg, now)
            elif kind == "migrate":
                self._on_migrate(msg, now)
            elif "message" in msg:
                self.feed_note = str(msg["message"])[:120]
            elif "errors" in msg:
                self.feed_note = str(msg["errors"])[:120]

    def _on_create(self, msg: dict, now: float) -> None:
        mint = msg.get("mint")
        # The feed also carries other launchpads (e.g. "bonk" = LetsBonk.fun) with
        # different curves; this view is pump.fun only.
        if not mint or msg.get("pool", "pump") != "pump":
            return
        t = self.tokens.get(mint) or PumpToken(mint=mint)
        t.name = msg.get("name") or t.name
        t.symbol = msg.get("symbol") or t.symbol
        t.uri = msg.get("uri") or t.uri
        t.creator = msg.get("traderPublicKey") or t.creator
        t.bonding_curve = msg.get("bondingCurveKey") or t.bonding_curve
        t.created_at = now
        t.seen_live = True
        t.last_active_at = now
        t.mayhem = bool(msg.get("is_mayhem_mode"))
        try:
            t.dev_buy_pct = float(msg.get("initialBuy") or 0) / TOTAL_SUPPLY * 100
            t.mcap_sol = float(msg.get("marketCapSol") or 0)
            # Mayhem-mode tokens (pump.fun's AI-agent mode, 2B supply) use different curve
            # settings, so the standard progress formula would be wrong for them.
            if msg.get("vTokensInBondingCurve") is not None and not t.mayhem:
                t.progress = progress_from_vtokens(float(msg["vTokensInBondingCurve"]))
        except (TypeError, ValueError):
            pass
        self.tokens[mint] = t
        self.launch_times.append(now)
        if t.creator:
            launches = self.creator_launches.setdefault(t.creator, [])
            if mint not in launches:
                launches.append(mint)
            t.dev_launches = len(launches)
            t.dev_migrated = self.creator_migrated.get(t.creator, 0)
            if t.dev_migrated:
                self._alert(t, f"new launch by a dev with {t.dev_migrated} migrated token(s)", "ok", bell=True)

    def _on_migrate(self, msg: dict, now: float) -> None:
        mint = msg.get("mint")
        if not mint:
            return
        t = self.tokens.get(mint)
        if t is None:
            if msg.get("pool", "pump-amm") != "pump-amm":
                return  # another launchpad's migration
            t = self.tokens[mint] = PumpToken(mint=mint, created_at=now, last_active_at=now)
        self._mark_migrated(t, now)

    def _mark_migrated(self, t: PumpToken, now: float, pool: str = "", when: float | None = None) -> None:
        """`when`: the migration time if it's known to be earlier than now (an old pool)."""
        if pool:
            t.pair_addresses.add(pool)
        if t.migrated:
            return  # duplicate event (PumpPortal and the live stream both report it)
        t.migrated_at = when or now
        t.progress = 1.0
        t.market_at = 0.0  # refresh soon: it now trades on an AMM
        if now - t.migrated_at > 600:
            return  # an old migration we only just noticed: not news
        self.migrations_seen += 1
        if t.creator:
            self.creator_migrated[t.creator] = self.creator_migrated.get(t.creator, 0) + 1
        self._alert(t, "migrated", "ok")

    # -- live stream events --
    def on_trade(self, ev, now: float) -> None:
        with self.lock:
            t = self.tokens.get(ev.mint)
            wallet = self.wallet_names.get(ev.user)
            if t is None:
                if not wallet:
                    return  # a token we aren't showing, traded by someone we don't track
                t = self.tokens[ev.mint] = PumpToken(mint=ev.mint, created_at=now, last_active_at=now)
            t.creator = t.creator or ev.creator
            t.last_trade_at = t.last_active_at = now
            if ev.v_sol > 0 and ev.v_tokens > 0:
                t.mcap_sol = ev.v_sol / ev.v_tokens * TOTAL_SUPPLY
                if self.sol_usd:
                    t.add_point(now, t.mcap_sol * self.sol_usd)
            before = t.progress
            if not t.mayhem:
                t.progress = max(0.0, min(1.0, 1 - ev.real_tokens / TOKENS_FOR_SALE))
            if t.trades is None:
                t.trades = deque(maxlen=3000)
            t.trades.append((now, ev.is_buy, ev.sol, ev.tokens, ev.user, t.mcap_sol))
            if ev.user == t.creator and not ev.is_buy:
                self._alert(t, f"dev sold {ev.tokens / TOTAL_SUPPLY * 100:.1f}% of supply", "warn", bell=True)
                t.dev_at = 0.0  # re-check their balance now
            if wallet:
                t.tracked[wallet] = t.tracked.get(wallet, 0.0) + (ev.sol if ev.is_buy else -ev.sol)
                verb = "bought" if ev.is_buy else "sold"
                self._alert(t, f"{wallet} {verb} {ev.sol:.2f} SOL", "ok" if ev.is_buy else "warn", bell=True)
            elif ev.is_buy and ev.sol >= self.whale_sol:
                self._alert(t, f"whale buy {ev.sol:.1f} SOL", "info")
            self._check_stretch(t, before)

    def on_complete(self, mint: str, now: float) -> None:
        with self.lock:
            t = self.tokens.get(mint)
            if t and not t.curve_complete:
                t.curve_complete = True
                t.progress = 1.0
                self._alert(t, "curve complete: migrating now", "ok", bell=True)

    def on_migrated(self, mint: str, pool: str, now: float) -> None:
        with self.lock:
            t = self.tokens.get(mint)
            if t:
                self._mark_migrated(t, now, pool)

    def _check_stretch(self, t: PumpToken, before: float | None) -> None:
        # Only a crossing we actually saw: tokens first seen half-way up the curve don't count.
        if (not t.stretch_alerted and not t.migrated and t.progress is not None and before is not None
                and before < self.stretch <= t.progress):
            t.stretch_alerted = True
            self._alert(t, f"entered Final Stretch ({t.progress * 100:.0f}%)", "info")

    def live_targets(self, n: int) -> list[str]:
        """The tokens worth following trade by trade: active, on the curve, closest to migrating."""
        if n <= 0:
            return []
        now = time.time()
        with self.lock:
            cands = [t for t in self.tokens.values()
                     if not t.migrated and t.progress is not None and t.progress >= self.stretch and t.active(now)]
            cands.sort(key=lambda t: -(t.progress or 0))
            return [t.mint for t in cands[:n]]

    # -- enrichment --
    def apply_market(self, mint: str, tok: Token, now: float) -> None:
        with self.lock:
            t = self.tokens.get(mint)
            if t is None:
                return
            t.market = tok
            t.market_at = now
            if tok.image_url and not t.image:
                t.image = tok.image_url
            t.add_point(now, tok.market_cap or tok.fdv)
            if tok.pair_address:
                t.pair_addresses.add(tok.pair_address)
                if tok.dex == "pumpfun" and not t.bonding_curve:
                    t.bonding_curve = tok.pair_address  # DexScreener's pump.fun pair is the curve account
            if tok.buys_m5 + tok.sells_m5 > 0:
                t.last_active_at = now
            elif tok.buys_h1 + tok.sells_h1 > 0:
                t.last_active_at = max(t.last_active_at, now - 1800)
            before = t.progress
            if tok.symbol and tok.symbol != "?":
                t.symbol = t.symbol if t.symbol not in ("", "?") else tok.symbol
                t.name = t.name or tok.name
            if tok.dex == "pumpfun":
                if t.mayhem:
                    t.progress = None  # different curve settings: our formula doesn't apply
                elif tok.quote_address == WSOL and tok.price_native > 0:
                    t.progress = progress_from_price(tok.price_native)
                    t.mcap_sol = tok.price_native * TOTAL_SUPPLY
                elif tok.quote_address and tok.quote_address != WSOL:
                    t.progress = None  # curve priced in another token: our math doesn't apply
            elif tok.dex in MIGRATION_DEXES and not t.migrated:
                # Trading on pump.fun's AMM means it graduated, even if we missed the event.
                self._mark_migrated(t, now, when=(tok.pair_created_ms / 1000) if tok.pair_created_ms else None)
            if not t.created_at:
                t.created_at = (tok.pair_created_ms / 1000) if tok.pair_created_ms else now
            self._check_stretch(t, before)

    def mark_checked(self, mints: list[str], now: float) -> None:
        with self.lock:
            for m in mints:
                if m in self.tokens:
                    self.tokens[m].market_at = now

    def market_due(self, now: float, limit: int) -> list[str]:
        """Which tokens to refresh from DexScreener now, most important first."""
        due: list[tuple[int, float, str]] = []
        with self.lock:
            for t in self.tokens.values():
                since = now - t.market_at
                age = now - t.created_at
                if t.migrated:
                    ok, prio = since >= 20, 0
                elif t.progress is not None and t.progress >= 0.25:
                    ok, prio = since >= 10, 1
                elif age < 15:
                    ok, prio = False, 9  # DexScreener needs a moment to index brand-new tokens
                elif age < 600:
                    ok, prio = since >= 20, 2
                elif age < 3600 and t.active(now):
                    ok, prio = since >= 60, 3
                else:
                    ok, prio = t.market_at == 0, 4  # at least one look
                if ok:
                    due.append((prio, -t.created_at, t.mint))
        due.sort()
        return [m for _, _, m in due[:limit]]

    def watch_list(self, now: float, n_new: int = 40) -> list[PumpToken]:
        """Tokens worth extra lookups (dev wallet, socials): what's likely on screen."""
        with self.lock:
            live = sorted((t for t in self.tokens.values() if not t.migrated and t.seen_live),
                          key=lambda t: -t.created_at)[:n_new]
            stretch = [t for t in self.tokens.values()
                       if not t.migrated and t.progress is not None and t.progress >= 0.3]
            migrated = [t for t in self.tokens.values() if t.migrated and now - t.migrated_at < 3600]
            seen, out = set(), []
            for t in stretch + live + migrated:
                if t.mint not in seen:
                    seen.add(t.mint)
                    out.append(t)
            return out

    def prune(self, now: float) -> None:
        with self.lock:
            drop = []
            for m, t in self.tokens.items():
                if t.migrated:
                    stale = now - t.migrated_at > self.keep_seconds
                else:
                    stale = now - t.last_active_at > self.keep_seconds
                    # Most launches never take off: forget them after 30 quiet minutes.
                    stale = stale or (t.seen_live and now - t.created_at > 1800
                                      and (t.progress or 0) < 0.05 and not t.active(now))
                if stale:
                    drop.append(m)
            for m in drop:
                del self.tokens[m]
            if len(self.tokens) > self.max_tokens:
                oldest = sorted(self.tokens.values(), key=lambda t: (t.migrated, (t.progress or 0), t.created_at))
                for t in oldest[: len(self.tokens) - self.max_tokens]:
                    del self.tokens[t.mint]

    def launches_per_minute(self, now: float) -> int:
        with self.lock:
            return sum(1 for ts in self.launch_times if now - ts <= 60)

    def snapshot(self) -> list[PumpToken]:
        """Copies safe to read while the background threads keep updating."""
        with self.lock:
            out = []
            for t in self.tokens.values():
                c = copy.copy(t)
                if t.trades is not None:
                    c.trades = deque(t.trades)
                if t.hist is not None:
                    c.hist = deque(t.hist)
                c.tracked = dict(t.tracked)
                c.pair_addresses = set(t.pair_addresses)
                out.append(c)
            return out

    def recent_alerts(self, n: int) -> list[Alert]:
        """Newest first, with symbols filled in for tokens that got their name after the alert."""
        with self.lock:
            out = []
            for a in list(self.alerts)[:n]:
                t = self.tokens.get(a.mint)
                if a.symbol in ("", "?") and t and t.symbol not in ("", "?"):
                    a = Alert(a.at, a.level, a.mint, t.symbol, a.text)
                out.append(a)
            return out


# --- live feed ----------------------------------------------------------------

FEED_URL = "wss://pumpportal.fun/api/data"


class PumpFeed(threading.Thread):
    """One websocket connection to PumpPortal (their rules: one connection per client)."""

    def __init__(self, state: PumpState, on_event=None) -> None:
        super().__init__(daemon=True, name="pump-feed")
        self.state = state
        self.on_event = on_event  # optional callback(msg) for the plain-text feed command

    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        from websockets.asyncio.client import connect

        backoff = 2.0
        while True:
            try:
                async with connect(FEED_URL, open_timeout=20, ping_interval=20, ping_timeout=30,
                                   max_size=2**22) as ws:
                    await ws.send(json.dumps({"method": "subscribeNewToken"}))
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    self.state.feed_status = "live"
                    backoff = 2.0
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        self.state.on_message(msg)
                        if self.on_event:
                            self.on_event(msg)
            except Exception as e:  # network drop, server restart...: reconnect
                self.state.feed_status = f"reconnecting ({type(e).__name__})"
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


# --- enrichment workers -------------------------------------------------------

GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/dexes/{dex}/pools?page=1&sort={sort}"
GATEWAYS = ("https://4everland.io/ipfs/", "https://gateway.pinata.cloud/ipfs/", "https://ipfs.io/ipfs/")


def metadata_urls(uri: str) -> list[str]:
    """The metadata URL itself, plus other IPFS gateways if it's an IPFS link."""
    urls = [uri] if uri else []
    m = re.search(r"/ipfs/([A-Za-z0-9]+)", uri or "") or re.match(r"ipfs://([A-Za-z0-9]+)", uri or "")
    if m:
        urls = [gw + m.group(1) for gw in GATEWAYS] + [u for u in urls if u.startswith("http")]
    seen: list[str] = []
    for u in urls:
        if u.startswith("http") and u not in seen:
            seen.append(u)
    return seen


def socials_from_metadata(meta: dict) -> dict:
    merged = {**(meta.get("extensions") or {}), **meta} if isinstance(meta.get("extensions"), dict) else meta
    out = {}
    for key, name in (("twitter", "x"), ("x", "x"), ("telegram", "telegram"), ("website", "website")):
        v = merged.get(key)
        if isinstance(v, str) and v.strip() and name not in out:
            out[name] = v.strip()
    return out


def pick_pairs(pairs: list[dict]) -> dict[str, dict]:
    """One pair per token: its migration pool if it has one, else its pump.fun curve, else the most liquid."""
    def rank(p):
        dex = p.get("dexId")
        tier = 0 if dex in MIGRATION_DEXES else 1 if dex == "pumpfun" else 2
        return (tier, -float((p.get("liquidity") or {}).get("usd") or 0))

    out: dict[str, dict] = {}
    for p in sorted(pairs, key=rank):
        base = (p.get("baseToken") or {}).get("address")
        if base and p.get("chainId") == "solana" and base not in out:
            out[base] = p
    return out


def holder_count_due(t: PumpToken, now: float, requested: bool = False) -> bool:
    """Holder counts cost 10 Helius credits per lookup, so only for tokens with traction,
    every 5 minutes near or after migration and every 10 otherwise (sooner if opened)."""
    if requested:
        return now - t.holders_count_at > 60
    if now - t.created_at < 30:
        return False
    hot = t.migrated or (t.progress or 0) >= 0.3
    if now - t.holders_count_at < (300 if hot else 600):
        return False
    return t.migrated or has_traction(t)


def holders_due(t: PumpToken, now: float) -> bool:
    """Whether to look up this token's biggest holders now. Only tokens with some
    traction: most launches never trade, and each lookup costs three RPC calls."""
    if now - t.created_at < 20:
        return False
    hot = t.migrated or (t.progress or 0) >= 0.3
    if now - t.holders_at < (60 if hot else 120):
        return False
    if t.migrated:
        return True
    return has_traction(t)


def has_traction(t: PumpToken) -> bool:
    m = t.market
    return ((t.progress or 0) >= 0.1 or bool(m and m.buys_h1 + m.sells_h1 >= 5)
            or bool(t.trades and len(t.trades) >= 5) or bool(t.tracked))


def forensics_due(t: PumpToken, now: float) -> bool:
    """Whether to reconstruct this token's launch (bundles, snipers) now: once per token
    with some traction, after the launch blocks have settled. Costs about 5-25 RPC calls."""
    if t.bundle_pct is not None or t.forensics_tries >= 2 or now - t.forensics_at < 60:
        return False
    age = now - t.created_at
    if age < 30 or age > 6 * 3600:  # too fresh to be final, or too much history to page through
        return False
    return t.migrated or has_traction(t)


def _seed_time(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class Enricher:
    """Background threads that fill in market data, dev holdings, socials and safety."""

    def __init__(self, state: PumpState, seed: bool = True, dev_check: bool = True, holders: bool = True,
                 socials: bool = True, forensics: bool = True, rpc: Rpc | None = None) -> None:
        self.state = state
        self.seed = seed
        self.rpc = rpc or Rpc.from_env()
        state.rpc = self.rpc
        # The public RPC refuses holder lists, so only look them up with Helius or another provider.
        state.holders_enabled = holders and not self.rpc.is_public
        self.threads = [threading.Thread(target=self._market_loop, daemon=True, name="pump-market")]
        if dev_check:
            self.threads.append(threading.Thread(target=self._dev_loop, daemon=True, name="pump-dev"))
        if state.holders_enabled:
            self.threads.append(threading.Thread(target=self._holders_loop, daemon=True, name="pump-holders"))
            self.threads.append(threading.Thread(target=self._holder_count_loop, daemon=True, name="pump-count"))
        # Reading old transactions also needs more than the public RPC allows.
        if forensics and not self.rpc.is_public:
            self.threads.append(threading.Thread(target=self._forensics_loop, daemon=True, name="pump-forensics"))
        if socials:
            self.threads.append(threading.Thread(target=self._meta_loop, daemon=True, name="pump-meta"))
        if seed:
            self.threads.append(threading.Thread(target=self._seed, daemon=True, name="pump-seed"))

    def start(self) -> None:
        for t in self.threads:
            t.start()

    # -- DexScreener market data, SOL price, pruning, RugCheck after migration --
    def _market_loop(self) -> None:
        last_sol = 0.0
        while True:
            now = time.time()
            if now - last_sol > 60:
                self._refresh_sol_price()
                last_sol = now
            mints = self.state.market_due(now, limit=90)  # ≤ 3 requests of 30
            for i in range(0, len(mints), market.BATCH):
                chunk = mints[i : i + market.BATCH]
                try:
                    pairs = get_json(f"{market.API}/tokens/v1/solana/{','.join(chunk)}", timeout=15, retries=1) or []
                except FetchError:
                    pairs = []
                fetched = time.time()
                self.state.mark_checked(chunk, fetched)
                for addr, pair in pick_pairs(pairs).items():
                    self.state.apply_market(addr, market.token_from_pair(pair, fetched * 1000), fetched)
            self._check_migrated_safety()
            self.state.prune(time.time())
            time.sleep(4)

    def _refresh_sol_price(self) -> None:
        try:
            pairs = get_json(f"{market.API}/tokens/v1/solana/{WSOL}", timeout=15, retries=1) or []
            best = market.best_pairs(pairs).get(("solana", WSOL))
            if best and float(best.get("priceUsd") or 0) > 0:
                self.state.sol_usd = float(best["priceUsd"])
        except (FetchError, ValueError, TypeError):
            pass

    def _check_migrated_safety(self) -> None:
        with self.state.lock:
            todo = [t.mint for t in self.state.tokens.values()
                    if t.migrated and (t.safety is None or not t.safety.checked)
                    and time.time() - (t.migrated_at or 0) > 60]  # give scanners a minute after migration
        if not todo:
            return
        results = safety.check_tokens([("solana", m) for m in todo[:10]])
        with self.state.lock:
            for m in todo[:10]:
                if m in self.state.tokens:
                    self.state.tokens[m].safety = results.get(("solana", m))

    # -- dev wallet holdings via Solana RPC --
    def _dev_loop(self) -> None:
        backoff = 1.0
        while True:
            now = time.time()
            if now < self.rpc.paused_until:
                time.sleep(min(5.0, self.rpc.paused_until - now))
                continue
            target = None
            for t in self.state.watch_list(now):
                if t.creator and now - t.dev_at > (30 if (t.progress or 0) >= 0.3 else 60) and now - t.created_at > 10:
                    target = t
                    break
            if target is None:
                time.sleep(2)
                continue
            try:
                pct = token_balance(self.rpc, target.creator, target.mint) / TOTAL_SUPPLY * 100
            except RpcError:
                pct = None
            with self.state.lock:
                live = self.state.tokens.get(target.mint)
                if live:
                    live.dev_at = time.time()
                    if pct is not None:
                        live.dev_now_pct = pct
            if pct is None:
                backoff = min(backoff * 2, 30)
            else:
                backoff = 1.0
            time.sleep(max(0.7, backoff))

    # -- top-10 holder concentration (needs Helius or another full RPC provider) --
    def _holders_loop(self) -> None:
        while True:
            now = time.time()
            if now < self.rpc.paused_until:
                time.sleep(min(5.0, self.rpc.paused_until - now))
                continue
            target = next((t for t in self.state.watch_list(now) if holders_due(t, now)), None)
            if target is None:
                time.sleep(2)
                continue
            exclude = set(target.pair_addresses) | ({target.bonding_curve} if target.bonding_curve else set())
            try:
                found = top_holders(self.rpc, target.mint, exclude)
            except RpcError:
                found = None
            with self.state.lock:
                live = self.state.tokens.get(target.mint)
                if live:
                    live.holders_at = time.time()
                    if found:
                        live.top10_pct, live.top1_pct = found.top10_pct, found.top1_pct

    # -- holder counts (Helius DAS; needs Helius) --
    def _holder_count_loop(self) -> None:
        while True:
            now = time.time()
            if now < self.rpc.paused_until:
                time.sleep(min(5.0, self.rpc.paused_until - now))
                continue
            with self.state.lock:
                asked = [self.state.tokens[m] for m in list(self.state.requested) if m in self.state.tokens]
                self.state.requested.clear()
            target = next((t for t in asked if holder_count_due(t, now, requested=True)), None)
            if target is None:
                target = next((t for t in self.state.watch_list(now) if holder_count_due(t, now)), None)
            if target is None:
                time.sleep(2)
                continue
            try:
                found = holder_count(self.rpc, target.mint)
            except RpcError:
                found = None
            with self.state.lock:
                live = self.state.tokens.get(target.mint)
                if live:
                    live.holders_count_at = time.time()
                    if found:
                        live.holders, live.holders_capped = found

    # -- launch forensics: bundles and snipers (needs Helius or another full RPC provider) --
    def _forensics_loop(self) -> None:
        while True:
            now = time.time()
            if now < self.rpc.paused_until:
                time.sleep(min(5.0, self.rpc.paused_until - now))
                continue
            target = next((t for t in self.state.watch_list(now) if forensics_due(t, now)), None)
            if target is None:
                time.sleep(3)
                continue
            try:
                found = launch_forensics(self.rpc, target.mint)
            except RpcError:
                found = None
            with self.state.lock:
                live = self.state.tokens.get(target.mint)
                if live:
                    live.forensics_at = time.time()
                    if found:
                        live.bundle_pct, live.bundle_wallets = found.bundle_pct, found.bundle_wallets
                        live.sniper_pct, live.sniper_wallets = found.sniper_pct, found.sniper_wallets
                        live.creator = live.creator or found.creator
                    else:
                        live.forensics_tries += 1

    # -- socials from token metadata --
    def _meta_loop(self) -> None:
        while True:
            now = time.time()
            target = None
            for t in self.state.watch_list(now):
                if t.uri and t.socials is None and t.meta_tries < 3 and now - t.meta_at > 20:
                    target = t
                    break
            if target is None:
                time.sleep(2)
                continue
            found = None
            image = ""
            for url in metadata_urls(target.uri):
                try:
                    meta = get_json(url, timeout=5, retries=0)
                    if isinstance(meta, dict):
                        found = socials_from_metadata(meta)
                        image = meta.get("image") if isinstance(meta.get("image"), str) else ""
                        break
                except FetchError:
                    continue
            with self.state.lock:
                live = self.state.tokens.get(target.mint)
                if live:
                    live.meta_tries += 1
                    live.meta_at = time.time()
                    if found is not None:
                        live.socials = found
                    if image.startswith(("https://", "http://", "ipfs://")):
                        live.image = image
            time.sleep(0.5)

    # -- startup seed from GeckoTerminal (best effort; rate-limited) --
    def _seed(self) -> None:
        self.state.seed_status = "loading recent tokens…"
        added = 0
        for dex, sort in (("pump-fun", "h24_volume_usd_desc"), ("pumpswap", "h24_tx_count_desc")):
            data = None
            for attempt in range(2):
                try:
                    data = get_json(GECKO.format(dex=dex, sort=sort), timeout=20, retries=0)
                    break
                except FetchError:
                    time.sleep(15)
            if not data:
                continue
            now = time.time()
            with self.state.lock:
                for pool in data.get("data") or []:
                    try:
                        mint = pool["relationships"]["base_token"]["data"]["id"].split("_", 1)[1]
                    except (KeyError, IndexError, AttributeError):
                        continue
                    created = _seed_time((pool.get("attributes") or {}).get("pool_created_at"))
                    if dex == "pumpswap":
                        # PumpSwap also hosts pools for tokens that never were on pump.fun.
                        # Tokens launched on pump.fun's site have addresses ending in "pump".
                        if not mint.endswith("pump") or created is None or now - created > self.state.keep_seconds:
                            continue
                    created = created or now
                    if mint in self.state.tokens:
                        continue
                    name = ((pool.get("attributes") or {}).get("name") or "").split(" / ")[0]
                    t = PumpToken(mint=mint, symbol=name or "?", created_at=created, last_active_at=now)
                    if dex == "pumpswap":
                        t.migrated_at = created
                        t.progress = 1.0
                    self.state.tokens[mint] = t
                    added += 1
            time.sleep(3)
        self.state.seed_status = f"loaded {added} recent tokens" if added else "startup list unavailable"


def load_wallets(path: str) -> dict[str, str]:
    """Tracked wallets file: one wallet per line as `address name` (or `name address`,
    comma or space separated). Lines starting with # are ignored."""
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].replace(",", " ").strip()
            if not line:
                continue
            parts = line.split()
            addr = next((p for p in parts if 32 <= len(p) <= 44 and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]+", p)), None)
            if addr:
                name = " ".join(p for p in parts if p != addr) or addr[:4] + "…" + addr[-4:]
                out[addr] = name[:16]
    return out
