"""Live terminal dashboard: a dark, three-column "pulse" view of tokens.

  New Pairs    | Heating Up    | Established
  (< 1h old)     (1h - 24h)      (> 24h)

Each token is a compact card. The screen refreshes on an interval; Ctrl+C quits.
"""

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

from .report import age, money
from .screen import Row

# Palette: near-black background, muted greys, bright green/red for moves.
BG = "#0b0c0f"
CARD = "#12141a"
LINE = "#23262f"
MUTED = "#6e7383"
TEXT = "#e6e8ee"
UP = "#2fe08b"
DOWN = "#ff4d63"
ACCENT = "#7b8cff"
GOLD = "#f5c451"
SAFETY_STYLE = {"ok": (UP, "●"), "warn": (GOLD, "▲"), "danger": (DOWN, "✖"), "unknown": (MUTED, "?")}


@dataclass
class Columns:
    new_max_hours: float = 1.0
    heating_max_hours: float = 24.0


def split(rows: list[Row], cols: Columns) -> tuple[list[Row], list[Row], list[Row]]:
    new, heating, est = [], [], []
    for r in rows:
        h = r.token.age_hours
        if h is not None and h < cols.new_max_hours:
            new.append(r)
        elif h is not None and h < cols.heating_max_hours:
            heating.append(r)
        else:
            est.append(r)
    new.sort(key=lambda r: r.token.age_hours or 0)  # newest first, like a live feed
    heating.sort(key=lambda r: r.momentum["score"], reverse=True)
    est.sort(key=lambda r: r.momentum["score"], reverse=True)
    return new, heating, est


def _pct(x: float) -> Text:
    color = UP if x >= 0 else DOWN
    sign = "+" if x >= 0 else ""
    if abs(x) >= 10_000:
        return Text(f"{sign}{x / 1000:.0f}K%", style=color)
    return Text(f"{sign}{x:.0f}%" if abs(x) >= 100 else f"{sign}{x:.1f}%", style=color)


def _pressure_bar(buy_share: float, width: int = 10) -> Text:
    buys = round(buy_share * width)
    t = Text()
    t.append("▮" * buys, style=UP)
    t.append("▮" * (width - buys), style=DOWN)
    return t


def card(r: Row) -> Panel:
    t, s = r.token, r.safety
    color, mark = SAFETY_STYLE[s.grade]

    top = Text()
    top.append(f"{mark} ", style=f"bold {color}")
    top.append(t.symbol[:12], style=f"bold {TEXT}")
    top.append(f"  {t.name[:18]}", style=MUTED)

    right = Text(justify="right")
    right.append(age(t.age_hours), style=ACCENT if (t.age_hours or 99) < 1 else MUTED)
    right.append(f"  {t.chain[:4].upper()}", style=MUTED)

    head = Table.grid(expand=True)
    head.add_column(ratio=1)
    head.add_column(justify="right")
    head.add_row(top, right)

    stats = Text()
    for label, val in (("MC", money(t.market_cap or t.fdv)), ("V", money(t.volume_h24)), ("L", money(t.liquidity_usd))):
        stats.append(f"{label} ", style=MUTED)
        stats.append(f"{val}  ", style=TEXT)

    tx = t.buys_h1 + t.sells_h1
    flow = Text()
    flow.append("1h ", style=MUTED)
    flow.append_text(_pct(t.change_h1))
    flow.append("  TX ", style=MUTED)
    flow.append(f"{tx}", style=TEXT)
    flow.append("  ", style=MUTED)
    flow.append_text(_pressure_bar(r.momentum["buy_share_h1"]))

    score = Text(justify="right")
    score.append(f"{r.momentum['score']:.0f}", style=f"bold {ACCENT}")

    bottom = Table.grid(expand=True)
    bottom.add_column(ratio=1)
    bottom.add_column(justify="right")
    bottom.add_row(stats, Text(""))
    bottom.add_row(flow, score)

    parts = [head, bottom]
    if s.flags:
        worst = next((m for lvl, m in s.flags if lvl == "danger"), s.flags[0][1])
        parts.append(Text(worst[:48], style=color))

    return Panel(Group(*parts), border_style=LINE, style=f"on {CARD}", padding=(0, 1))


def column(title: str, rows: list[Row], height: int) -> Panel:
    per_card = 5  # approximate lines per card incl. border
    shown = rows[: max(1, (height - 2) // per_card)]
    body = Group(*[card(r) for r in shown]) if shown else Text("no tokens right now", style=MUTED)
    head = Text()
    head.append(title, style=f"bold {TEXT}")
    head.append(f"  {len(rows)}", style=MUTED)
    return Panel(body, title=head, title_align="left", border_style=LINE, style=f"on {BG}", padding=(0, 0))


def header(status: str, filters_desc: str, counts: dict) -> Panel:
    t = Table.grid(expand=True)
    t.add_column(ratio=1)
    t.add_column(justify="right")
    left = Text()
    left.append("◆ PULSE", style=f"bold {ACCENT}")
    left.append("  memescreen", style=MUTED)
    left.append(f"   {filters_desc}", style=MUTED)
    right = Text()
    for grade in ("ok", "warn", "unknown"):
        color, mark = SAFETY_STYLE[grade]
        right.append(f"{mark} {counts.get(grade, 0)}  ", style=color)
    right.append(status, style=MUTED)
    t.add_row(left, right)
    return Panel(t, border_style=LINE, style=f"on {BG}", padding=(0, 1))


def footer() -> Padding:
    return Padding(Text(" ● ok  ▲ warning  ? not checked  ·  bar = buys vs sells (1h)  ·  number = momentum  ·  "
                "not financial advice  ·  Ctrl+C to quit", style=MUTED), style=f"on {BG}", expand=True)


def render(rows: list[Row], status: str, filters_desc: str, cols: Columns, height: int) -> Layout:
    new, heating, est = split(rows, cols)
    counts: dict = {}
    for r in rows:
        counts[r.safety.grade] = counts.get(r.safety.grade, 0) + 1
    layout = Layout()
    layout.split_column(Layout(name="head", size=3), Layout(name="body"), Layout(name="foot", size=1))
    layout["head"].update(header(status, filters_desc, counts))
    body_h = max(8, height - 4)
    layout["body"].split_row(
        Layout(column(f"New Pairs  <{cols.new_max_hours:g}h", new, body_h)),
        Layout(column(f"Heating Up  <{cols.heating_max_hours:g}h", heating, body_h)),
        Layout(column("Established", est, body_h)),
    )
    layout["foot"].update(footer())
    return layout


def run(scan, filters_desc: str, interval: int, cols: Columns) -> int:
    """scan(publish) -> list[Row]; publish(rows) shows early results.

    Fetches in a background thread so the clock keeps ticking."""
    console = Console()
    state = {"rows": [], "updated": None, "error": None, "busy": False, "attempt": 0.0, "partial": False}

    def publish(rows):
        state["rows"] = rows
        state["partial"] = True

    def refresh():
        state["busy"] = True
        state["attempt"] = time.time()
        try:
            state["rows"] = scan(publish)
            state["partial"] = False
            state["updated"] = time.time()
            state["error"] = None
        except Exception as e:  # keep the dashboard alive on network errors
            state["error"] = str(e)[:60]
        finally:
            state["busy"] = False

    def status() -> str:
        if state["busy"]:
            return "checking safety…" if state["partial"] else "refreshing…"
        if state["error"]:
            return f"error: {state['error']}"
        if state["updated"]:
            left = max(0, int(interval - (time.time() - state["attempt"])))
            return f"updated {time.strftime('%H:%M:%S', time.localtime(state['updated']))} · next in {left}s"
        return "loading…"

    worker = threading.Thread(target=refresh, daemon=True)
    worker.start()
    try:
        with Live(console=console, screen=True, auto_refresh=False) as live:
            while True:
                if not state["busy"] and time.time() - state["attempt"] >= interval:
                    worker = threading.Thread(target=refresh, daemon=True)
                    worker.start()
                live.update(render(state["rows"], status(), filters_desc, cols, console.size.height), refresh=True)
                time.sleep(1)
    except KeyboardInterrupt:
        return 0
