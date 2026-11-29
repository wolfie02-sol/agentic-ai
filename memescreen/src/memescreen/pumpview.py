"""Live pump.fun dashboard: New Pairs | Final Stretch | Migrated."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .pulse import ACCENT, BG, CARD, DOWN, GOLD, LINE, MUTED, SAFETY_STYLE, TEXT, UP, _pct, _pressure_bar
from .keys import LABELS, KeyReader, copy_to_clipboard, open_chart
from .pumpfun import PumpState, PumpToken
from .report import money

CARD_LINES = 6  # 4 lines of content + top and bottom border
TRACK = "#343845"  # empty part of the progress bar


@dataclass
class PumpView:
    stretch: float = 0.5  # curve progress at which a token moves to Final Stretch
    max_dev: float | None = None  # hide tokens whose dev holds/bought more than this %
    min_mcap: float | None = None  # hide un-migrated tokens below this USD market cap
    hide_no_socials: bool = False


def age_short(seconds: float) -> str:
    seconds = max(0, seconds)
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds / 60:.0f}m"
    if seconds < 172800:
        return f"{seconds / 3600:.0f}h"
    return f"{seconds / 86400:.0f}d"


def visible(t: PumpToken, view: PumpView, sol_usd: float | None) -> bool:
    if view.max_dev is not None:
        if (t.dev_buy_pct or 0) > view.max_dev or (t.dev_now_pct or 0) > view.max_dev:
            return False
    if view.hide_no_socials and t.socials == {}:
        return False
    if view.min_mcap and not t.migrated:
        mc = t.mcap_usd(sol_usd)
        if mc is not None and mc < view.min_mcap:
            return False
    return True


def columns(tokens: list[PumpToken], view: PumpView, now: float, sol_usd: float | None):
    def in_stretch(t):
        return t.progress is not None and t.progress >= view.stretch

    def traded_recently(t):
        m = t.market
        return bool(m and m.buys_h1 + m.sells_h1 > 0) or (t.seen_live and now - t.created_at < 3600)

    shown = [t for t in tokens if visible(t, view, sol_usd)]
    new = sorted((t for t in shown if not t.migrated and t.seen_live and not in_stretch(t)),
                 key=lambda t: -t.created_at)
    stretch = sorted((t for t in shown if not t.migrated and in_stretch(t) and traded_recently(t)),
                     key=lambda t: -(t.progress or 0))
    migrated = sorted((t for t in shown if t.migrated), key=lambda t: -(t.migrated_at or 0))
    return new, stretch, migrated


def _socials(t: PumpToken) -> Text:
    out = Text()
    if t.socials is None:
        return out
    if not t.socials:
        out.append(" no socials", style=MUTED)
        return out
    for key, label in (("x", "X"), ("telegram", "TG"), ("website", "W")):
        if key in t.socials:
            out.append(f" {label}", style=f"bold {ACCENT}")
    return out


def _dev(t: PumpToken) -> Text:
    out = Text()
    if t.dev_buy_pct is None and t.dev_now_pct is None:
        return out
    sold = (t.dev_now_pct is not None and t.dev_buy_pct is not None and t.dev_buy_pct >= 1
            and t.dev_now_pct < t.dev_buy_pct * 0.5)
    if sold:
        out.append("dev sold", style=f"bold {GOLD}")
        return out
    pct = t.dev_now_pct if t.dev_now_pct is not None else t.dev_buy_pct
    color = DOWN if pct >= 25 else GOLD if pct >= 10 else MUTED
    out.append("dev ", style=MUTED)
    out.append(f"{pct:.1f}%" if pct < 10 else f"{pct:.0f}%", style=color)
    return out


def _top10(t: PumpToken) -> Text:
    out = Text()
    if t.top10_pct is None:
        return out
    color = DOWN if t.top10_pct >= 50 else GOLD if t.top10_pct >= 30 else MUTED
    out.append("top10 ", style=MUTED)
    out.append(f"{t.top10_pct:.0f}%", style=color)
    out.append("  ")
    return out


def _calls(n: int) -> str:
    return f"{n / 1000:.1f}K" if n >= 1000 else str(n)


def _progress_bar(p: float | None, width: int = 14) -> Text:
    out = Text()
    if p is None:
        out.append("curve ?", style=MUTED)
        return out
    filled = round(p * width)
    color = UP if p >= 0.999 else GOLD if p >= 0.8 else ACCENT
    out.append("█" * filled, style=color)
    out.append("░" * (width - filled), style=TRACK)
    out.append(f" {p * 100:.0f}%", style=f"bold {color}")
    return out


def _row(left: Text, right: Text) -> Table:
    g = Table.grid(expand=True)
    g.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    g.add_column(justify="right", no_wrap=True)
    g.add_row(left, right)
    return g


def live_stats(t: PumpToken, now: float, window: float = 300) -> tuple[int, int, float, int]:
    """Buys, sells, SOL volume and distinct traders in the last `window` seconds of live trades."""
    buys = sells = 0
    vol = 0.0
    traders = set()
    for ts, is_buy, sol, _tokens, user, _mc in reversed(t.trades or ()):
        if now - ts > window:
            break
        buys += is_buy
        sells += not is_buy
        vol += sol
        traders.add(user)
    return buys, sells, vol, len(traders)


def velocity(t: PumpToken, now: float, window: float = 300) -> float | None:
    """Market cap change over the last 5 minutes: from live trades when the stream follows
    the token, otherwise DexScreener's 5-minute price change."""
    if t.trades and now - t.last_trade_at < window:
        start = next((mc for ts, *_rest, mc in t.trades if now - ts <= window), None)
        end = t.trades[-1][5]
        if start and end:
            return (end / start - 1) * 100
    if t.market:
        return t.market.change_m5
    return None


def _velocity(v: float | None) -> Text:
    out = Text()
    if v is None or abs(v) < 0.5:
        return out
    out.append(f"  {'▲' if v > 0 else '▼'}", style=UP if v > 0 else DOWN)
    out.append_text(_pct(abs(v)) if v > 0 else _pct(v))
    return out


def _launch(t: PumpToken) -> Text:
    out = Text()
    if t.bundle_pct is None:
        out.append("launch: —", style=MUTED)
        return out
    color = DOWN if t.bundle_pct >= 20 else GOLD if t.bundle_pct >= 10 else MUTED
    out.append("bundle ", style=MUTED)
    out.append(f"{t.bundle_pct:.0f}%", style=color)
    if t.bundle_wallets:
        out.append(f"/{t.bundle_wallets}w", style=MUTED)
    color = DOWN if (t.sniper_pct or 0) >= 35 else GOLD if (t.sniper_pct or 0) >= 20 else MUTED
    out.append("  snipers ", style=MUTED)
    out.append(f"{t.sniper_pct or 0:.0f}%", style=color)
    if t.sniper_wallets:
        out.append(f"/{t.sniper_wallets}w", style=MUTED)
    return out


def _tags(t: PumpToken) -> Text:
    out = Text()
    for name, net in list(t.tracked.items())[:2]:
        out.append(f"★ {name} ", style=f"bold {UP if net >= 0 else GOLD}")
        out.append(f"{net:+.1f}  ", style=UP if net >= 0 else GOLD)
    if t.curve_complete and not t.migrated:
        out.append("COMPLETE  ", style=f"bold {UP}")
    if t.dev_migrated:
        out.append(f"dev mig {t.dev_migrated}  ", style=UP)
    if t.dev_launches >= 2:
        out.append(f"dev#{t.dev_launches}", style=GOLD if t.dev_launches >= 3 else MUTED)
    return out


def card(t: PumpToken, now: float, sol_usd: float | None, followed: set | None = None,
         label: str | None = None) -> Panel:
    grade = t.grade()
    color, mark = SAFETY_STYLE[grade]
    m = t.market
    is_live = bool(followed and t.mint in followed)

    head = Text()
    if label:
        head.append(f"{label} ", style=f"bold {ACCENT}")
    head.append(f"{mark} ", style=f"bold {color}")
    head.append(t.symbol[:12], style=f"bold {TEXT}")
    if t.name and t.name != t.symbol:
        head.append(f"  {t.name[:22]}", style=MUTED)
    if t.mayhem:
        head.append("  MAYHEM", style=f"bold {GOLD}")
    when = Text()
    if is_live:
        when.append("◉ ", style=f"bold {ACCENT}")
    if t.migrated:
        when.append(f"mig {age_short(now - (t.migrated_at or now))}", style=UP)
    else:
        fresh = now - t.created_at < 60
        when.append(age_short(now - t.created_at), style=f"bold {ACCENT}" if fresh else MUTED)
    when.append_text(_socials(t))

    stats = Text()
    mc = t.mcap_usd(sol_usd)
    stats.append("MC ", style=MUTED)
    stats.append(money(mc) if mc is not None else "—", style=TEXT)
    flow = Text()
    if is_live and t.trades:
        buys, sells, vol, traders = live_stats(t, now)
        stats.append("  5m V ", style=MUTED)
        stats.append(money(vol * sol_usd) if sol_usd else f"{vol:.1f} SOL", style=TEXT)
        stats.append("  TX ", style=MUTED)
        stats.append(str(buys + sells), style=TEXT)
        stats.append("  W ", style=MUTED)
        stats.append(str(traders), style=TEXT)
        if buys + sells:
            flow.append_text(_pressure_bar(buys / (buys + sells), width=8))
    elif m:
        stats.append("  V ", style=MUTED)
        stats.append(money(m.volume_h1 if not t.migrated else m.volume_h24), style=TEXT)
        if t.migrated and m.liquidity_usd:
            stats.append("  L ", style=MUTED)
            stats.append(money(m.liquidity_usd), style=TEXT)
        stats.append("  TX ", style=MUTED)
        stats.append(str(m.buys_h1 + m.sells_h1), style=TEXT)
        if m.buys_h1 + m.sells_h1:
            flow.append_text(_pressure_bar(m.buys_h1 / (m.buys_h1 + m.sells_h1), width=8))
    else:
        stats.append("  no market data yet", style=MUTED)

    worst = next((msg for lvl, msg in t.flags() if lvl == "danger"), None) if t.migrated else None
    bottom_left = Text()
    if t.migrated:
        if m:
            bottom_left.append("1h ", style=MUTED)
            bottom_left.append_text(_pct(m.change_h1))
            if not worst:  # leave room for the warning
                bottom_left.append("  24h ", style=MUTED)
                bottom_left.append_text(_pct(m.change_h24))
        else:
            bottom_left.append("loading market data…", style=MUTED)
    else:
        bottom_left.append_text(_progress_bar(t.progress))
        bottom_left.append_text(_velocity(velocity(t, now)))
    if worst:
        bottom_right = Text(worst[:34], style=DOWN)
    else:
        bottom_right = _top10(t)
        bottom_right.append_text(_dev(t))

    rows = [_row(head, when), _row(stats, flow), _row(bottom_left, bottom_right), _row(_launch(t), _tags(t))]
    return Panel(Group(*rows), border_style=ACCENT if is_live else LINE, style=f"on {CARD}", padding=(0, 1))


def column(title: str, hint: str, tokens: list[PumpToken], height: int, now: float, sol_usd,
           followed: set | None = None, labels: dict | None = None, pool: list | None = None) -> Panel:
    n = max(1, (height - 2) // CARD_LINES)
    shown = tokens[:n]
    cards = []
    for t in shown:
        label = pool.pop(0) if pool else None
        if label and labels is not None:
            labels[label] = t
        cards.append(card(t, now, sol_usd, followed, label))
    body = Group(*cards) if cards else Text(f"\n  {hint}", style=MUTED)
    head = Text()
    head.append(title, style=f"bold {TEXT}")
    head.append(f"  {len(tokens)}", style=MUTED)
    return Panel(body, title=head, title_align="left", border_style=LINE, style=f"on {BG}", padding=(0, 0))


def header(state: PumpState, now: float, ui: dict | None = None) -> Panel:
    left = Text()
    left.append("◆ PULSE", style=f"bold {ACCENT}")
    left.append("  pump.fun live", style=TEXT)
    if state.sol_usd:
        left.append(f"   SOL ${state.sol_usd:,.2f}", style=MUTED)
    if ui and ui.get("paused"):
        left.append("   PAUSED (space resumes)", style=f"bold {GOLD}")
    if ui and ui.get("toast") and now < ui.get("toast_until", 0):
        left.append(f"   {ui['toast']}", style=f"bold {UP}")
    right = Text()
    live = state.feed_status == "live"
    right.append("● " if live else "○ ", style=UP if live else GOLD)
    right.append(f"feed {state.feed_status}", style=MUTED)
    right.append(f"   {state.launches_per_minute(now)} launches/min", style=MUTED)
    right.append(f"   {state.migrations_seen} migrated", style=MUTED)
    if state.seed_status and not state.seed_status.startswith("loaded"):
        right.append(f"   {state.seed_status}", style=MUTED)
    if state.stream_status:
        on = state.stream_status == "live"
        right.append("   ◉ " if on else "   ○ ", style=ACCENT if on else GOLD)
        right.append(f"live {len(state.followed)}" if on else f"stream {state.stream_status}", style=MUTED)
        cr = state.stream_credits_per_hour(now)
        if cr is not None:
            right.append(f" ≈{_calls(int(cr))} cr/h", style=MUTED)
    if state.wallet_names:
        right.append(f"   ★ {len(state.wallet_names)} wallets", style=MUTED)
    if state.rpc is not None:
        if state.holders_enabled:
            right.append(f"   {state.rpc.label} {_calls(state.rpc.calls)} calls", style=MUTED)
        else:
            right.append("   holders off: set HELIUS_API_KEY", style=GOLD)
    if state.feed_note and "ubscribed" not in state.feed_note:
        right.append(f"   {state.feed_note[:40]}", style=GOLD)
    return Panel(_row(left, right), border_style=LINE, style=f"on {BG}", padding=(0, 1))


ALERT_COLORS = {"ok": UP, "warn": GOLD, "danger": DOWN, "info": ACCENT}


def alerts_panel(state: PumpState, lines: int) -> Panel:
    body = Text()
    alerts = state.recent_alerts(lines)
    if not alerts:
        body.append("alerts appear here: tracked wallets, dev sells, Final Stretch entries, curve completes, migrations",
                    style=MUTED)
    for i, a in enumerate(alerts):
        if i:
            body.append("\n")
        body.append(time.strftime("%H:%M:%S  ", time.localtime(a.at)), style=MUTED)
        body.append(f"{a.symbol[:12]:<13}", style=f"bold {TEXT}")
        body.append(a.text, style=ALERT_COLORS.get(a.level, MUTED))
        body.append(f"   {a.mint}", style=LINE)
    return Panel(body, title=Text("Alerts", style=f"bold {TEXT}"), title_align="left", border_style=LINE,
                 style=f"on {BG}", padding=(0, 1))


def footer() -> Padding:
    return Padding(Text(" a-z copy address · A-Z open chart · space pause · q quit  │  bar = curve · ▲▼ = 5m change · "
                        "top10 = 10 biggest wallets · dev = creator · bundle/snipers = bought at launch by others · "
                        "◉ live · ★ tracked · not financial advice", style=MUTED), style=f"on {BG}", expand=True)


ALERT_LINES = 5


def render(state: PumpState, view: PumpView, height: int, now: float | None = None,
           labels: dict | None = None, ui: dict | None = None, tokens: list | None = None) -> Layout:
    """labels, if given, is filled with {letter: token} for the cards on screen."""
    now = time.time() if now is None else now
    tokens = state.snapshot() if tokens is None else tokens
    followed = set(state.followed)
    new, stretch, migrated = columns(tokens, view, now, state.sol_usd)
    pool = list(LABELS) if labels is not None else None
    layout = Layout()
    layout.split_column(Layout(name="head", size=3), Layout(name="body"),
                        Layout(name="alerts", size=ALERT_LINES + 2), Layout(name="foot", size=1))
    layout["head"].update(header(state, now, ui))
    body_h = max(8, height - 6 - ALERT_LINES)
    layout["body"].split_row(
        Layout(column("New Pairs", "waiting for launches…", new, body_h, now, state.sol_usd, followed, labels, pool)),
        Layout(column(f"Final Stretch  ≥{view.stretch * 100:.0f}%", "no tokens near migration yet",
                      stretch, body_h, now, state.sol_usd, followed, labels, pool)),
        Layout(column("Migrated", "no migrations yet", migrated, body_h, now, state.sol_usd, followed, labels, pool)),
    )
    layout["alerts"].update(alerts_panel(state, ALERT_LINES))
    layout["foot"].update(footer())
    return layout


def run(state: PumpState, view: PumpView, bell: bool = False) -> int:
    console = Console()
    rang = state.bells
    lock = threading.Lock()
    ui: dict = {"paused": False, "quit": False, "toast": "", "toast_until": 0.0, "labels": {}}

    def on_key(ch: str) -> None:
        with lock:
            if ch == "q":
                ui["quit"] = True
            elif ch == " ":
                ui["paused"] = not ui["paused"]
            elif ch.lower() in ui["labels"]:
                t = ui["labels"][ch.lower()]
                if ch.isupper():
                    open_chart(t.mint, t.migrated)
                    ui["toast"] = f"opened {t.symbol}"
                else:
                    copied = copy_to_clipboard(t.mint)
                    ui["toast"] = f"{'copied ' if copied else ''}{t.symbol}: {t.mint}"
                ui["toast_until"] = time.time() + 5

    keys = KeyReader(on_key)
    keys.start()
    frozen = None
    try:
        with Live(console=console, screen=True, auto_refresh=False) as live:
            while not ui["quit"]:
                with lock:
                    paused = ui["paused"]
                frozen = (frozen or state.snapshot()) if paused else None
                labels: dict = {}
                layout = render(state, view, console.size.height, labels=labels, ui=ui, tokens=frozen)
                with lock:
                    ui["labels"] = labels
                live.update(layout, refresh=True)
                if bell and state.bells > rang:
                    console.bell()
                rang = state.bells
                time.sleep(0.25 if paused else 0.5)
    except KeyboardInterrupt:
        pass
    finally:
        keys.stop()
    return 0
