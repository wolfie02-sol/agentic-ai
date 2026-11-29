"""memescreen: find active memecoins and flag the obvious scams.

  memescreen web                     live pump.fun dashboard in your browser (logos, charts, tweets)
  memescreen pulse                   the same dashboard in the terminal
  memescreen feed                    pump.fun launches and migrations as plain text lines
  memescreen trending                live dashboard of promoted tokens on all chains (DexScreener)
  memescreen scan                    one scan, table in the terminal
  memescreen scan --html report.html also write a sortable web page
  memescreen watch --interval 120    rescan forever, print tokens that newly pass
  memescreen check solana <address>  full details and safety flags for one token
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import http, market, report, safety
from .screen import Filters, Row, momentum, screen


def run_scan(args, publish=None) -> list[Row]:
    """publish(rows), if given, gets a first result before the slow safety checks finish."""
    filters = _filters(args)
    candidates = market.discover(args.sources, args.search)
    tokens = market.fetch_tokens(candidates)
    # Market filters first: safety lookups are the slow part, so only check survivors.
    survivors = [t for t in tokens if not filters.reasons_to_drop(t, None)]
    if publish and not args.no_safety:
        publish(screen(survivors, safety.cached([t.key for t in survivors]), filters)[: args.top])
    checks = safety.check_tokens([t.key for t in survivors]) if not args.no_safety else {}
    rows = screen(survivors, checks, filters)[: args.top]
    if not http.QUIET:
        print(f"{len(candidates)} candidates -> {len(tokens)} with market data -> {len(rows)} pass filters",
              file=sys.stderr)
    return rows


def _write_outputs(rows: list[Row], args) -> None:
    if args.html:
        Path(args.html).write_text(report.html_page(rows, _describe(args)), encoding="utf-8")
        print(f"wrote {args.html}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(report.to_records(rows), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)


def cmd_scan(args) -> int:
    rows = run_scan(args)
    print(report.table(rows))
    _write_outputs(rows, args)
    return 0


def cmd_watch(args) -> int:
    seen: set[tuple[str, str]] = set()
    first = True
    while True:
        try:
            rows = run_scan(args)
        except KeyboardInterrupt:
            return 0
        new = [r for r in rows if r.token.key not in seen]
        seen.update(r.token.key for r in rows)
        stamp = time.strftime("%H:%M:%S")
        if first:
            print(f"[{stamp}] watching; {len(rows)} tokens currently pass. New ones will be listed below.")
            print(report.table(rows))
            first = False
        elif new:
            print(f"\n[{stamp}] {len(new)} new token(s) passed the filters:")
            print(report.table(new))
        else:
            print(f"[{stamp}] nothing new", file=sys.stderr)
        _write_outputs(rows, args)
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


def cmd_trending(args) -> int:
    from .pulse import Columns, run

    http.QUIET = True
    return run(lambda publish: run_scan(args, publish), _describe(args), args.interval,
               Columns(args.new_hours, args.heating_hours))


def _start_engine(args):
    """Start the live pump.fun engine (feeds, enrichment, stream). Returns the shared state, or None."""
    import os

    from .pumpfun import Enricher, PumpFeed, PumpState, load_wallets
    from .rpc import Rpc
    from .stream import HeliusStream

    http.QUIET = True
    state = PumpState(keep_hours=args.keep_hours)
    state.stretch = args.stretch / 100
    state.whale_sol = args.whale
    wallets_file = args.wallets or ("wallets.txt" if os.path.exists("wallets.txt") else None)
    if wallets_file:
        try:
            state.wallet_names = load_wallets(wallets_file)
        except OSError as e:
            print(f"Can't read {wallets_file}: {e.strerror}", file=sys.stderr)
            return None
    rpc = Rpc.from_env(args.rpc_url)
    PumpFeed(state).start()
    Enricher(state, seed=not args.no_seed, dev_check=not args.no_dev_check, holders=not args.no_holders,
             socials=not args.no_socials, forensics=not args.no_forensics, rpc=rpc).start()
    if not rpc.is_public and (args.live > 0 or state.wallet_names):
        state.stream_started = time.time()
        state.stream_status = "connecting"
        HeliusStream(state, rpc.ws_url(), max_live=args.live).start()
    return state


def cmd_pulse(args) -> int:
    from .pumpview import PumpView, run

    state = _start_engine(args)
    if state is None:
        return 1
    view = PumpView(stretch=args.stretch / 100, max_dev=args.max_dev, min_mcap=args.min_mcap,
                    hide_no_socials=args.hide_no_socials)
    return run(state, view, bell=args.bell)


def cmd_web(args) -> int:
    from .web import serve

    state = _start_engine(args)
    if state is None:
        return 1
    return serve(state, port=args.port, open_browser=not args.no_open)


def cmd_feed(args) -> int:
    from .pumpfun import TOTAL_SUPPLY, PumpFeed, PumpState

    state = PumpState()
    print("Listening for pump.fun launches and migrations (Ctrl+C to stop)…", file=sys.stderr)

    def show(msg: dict) -> None:
        stamp = time.strftime("%H:%M:%S")
        kind = msg.get("txType")
        if kind == "create" and msg.get("pool", "pump") == "pump":
            dev = float(msg.get("initialBuy") or 0) / TOTAL_SUPPLY * 100
            if args.max_dev is not None and dev > args.max_dev:
                return
            print(f"{stamp}  NEW       {str(msg.get('symbol') or '?')[:12]:<13}{str(msg.get('name') or '')[:28]:<29}"
                  f"dev {dev:5.1f}%   https://pump.fun/coin/{msg.get('mint')}", flush=True)
        elif kind == "migrate" and msg.get("pool", "pump-amm") == "pump-amm":
            print(f"{stamp}  MIGRATED  {msg.get('mint')}   https://dexscreener.com/solana/{msg.get('mint')}",
                  flush=True)

    feed = PumpFeed(state, on_event=show)
    feed.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def cmd_check(args) -> int:
    tokens = market.fetch_tokens([(args.chain, args.address)])
    if not tokens:
        print("No trading pair found for that token on DexScreener.")
        return 1
    t = tokens[0]
    s = safety.check_tokens([t.key]).get(t.key) or safety.Safety(checked=False, source="not checked")
    print(report.details(Row(t, s, momentum(t))))
    return 0


def _filters(args) -> Filters:
    return Filters(
        chains=args.chains or [],
        min_liquidity=args.min_liq,
        min_volume_h24=args.min_vol,
        max_market_cap=args.max_mcap,
        min_age_hours=args.min_age,
        max_age_hours=args.max_age,
        hide_danger=not args.show_danger,
    )


def _describe(args) -> str:
    parts = [f"chains={','.join(args.chains) if args.chains else 'all'}",
             f"liq≥{report.money(args.min_liq)}", f"vol24≥{report.money(args.min_vol)}"]
    if args.max_mcap:
        parts.append(f"mcap≤{report.money(args.max_mcap)}")
    if args.min_age is not None:
        parts.append(f"age≥{args.min_age}h")
    if args.max_age is not None:
        parts.append(f"age≤{args.max_age}h")
    parts.append("danger shown" if args.show_danger else "danger hidden")
    return ", ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memescreen", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def screen_opts(p):
        p.add_argument("--chains", nargs="+", help="e.g. solana base bsc ethereum (default: all)")
        p.add_argument("--sources", nargs="+", default=list(market.SOURCES), choices=list(market.SOURCES),
                       help="where to find candidates (default: all)")
        p.add_argument("--search", nargs="+", help="also include DexScreener search results, e.g. --search pepe dog")
        p.add_argument("--min-liq", type=float, default=10_000, help="minimum liquidity in USD (default 10000)")
        p.add_argument("--min-vol", type=float, default=25_000, help="minimum 24h volume in USD (default 25000)")
        p.add_argument("--max-mcap", type=float, help="maximum market cap in USD")
        p.add_argument("--min-age", type=float, help="minimum pair age in hours")
        p.add_argument("--max-age", type=float, help="maximum pair age in hours")
        p.add_argument("--show-danger", action="store_true", help="keep tokens with danger flags")
        p.add_argument("--no-safety", action="store_true", help="skip safety scanners (faster)")
        p.add_argument("--top", type=int, default=50, help="show at most N tokens (default 50)")
        p.add_argument("--html", help="write a sortable HTML report to this file")
        p.add_argument("--json", help="write results as JSON to this file")

    p = sub.add_parser("scan", help="scan once")
    screen_opts(p)
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("watch", help="rescan on an interval and report new tokens")
    screen_opts(p)
    p.add_argument("--interval", type=int, default=120, help="seconds between scans (default 120, min 30)")
    p.set_defaults(func=cmd_watch)

    def engine_opts(p):
        p.add_argument("--stretch", type=float, default=50,
                       help="bonding-curve %% at which a token moves to Final Stretch (default 50)")
        p.add_argument("--keep-hours", type=float, default=3, help="forget tokens quiet for this long (default 3)")
        p.add_argument("--no-seed", action="store_true", help="don't load recent tokens from GeckoTerminal at startup")
        p.add_argument("--no-dev-check", action="store_true", help="don't look up creator wallets on Solana")
        p.add_argument("--no-holders", action="store_true", help="don't look up holders")
        p.add_argument("--no-forensics", action="store_true", help="don't reconstruct launches (bundles, snipers)")
        p.add_argument("--live", type=int, default=3,
                       help="follow this many Final Stretch tokens trade by trade (needs Helius; 0 = off; default 3)")
        p.add_argument("--wallets", help="file of wallets to track, one `address name` per line (default: wallets.txt)")
        p.add_argument("--whale", type=float, default=5.0, help="alert on single buys of at least this many SOL (default 5)")
        p.add_argument("--rpc-url", help="Solana RPC URL (default: Helius if HELIUS_API_KEY is set, else public)")
        p.add_argument("--no-socials", action="store_true", help="don't load token metadata for socials and logos")

    p = sub.add_parser("web", help="live pump.fun dashboard in your browser, with logos, charts and tweets")
    engine_opts(p)
    p.add_argument("--port", type=int, default=8787, help="local port (default 8787)")
    p.add_argument("--no-open", action="store_true", help="don't open the browser automatically")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("pulse", help="live pump.fun dashboard in the terminal: New Pairs / Final Stretch / Migrated")
    engine_opts(p)
    p.add_argument("--max-dev", type=float, help="hide tokens whose creator bought or holds more than this %% of supply")
    p.add_argument("--min-mcap", type=float, help="hide un-migrated tokens below this market cap in USD")
    p.add_argument("--hide-no-socials", action="store_true", help="hide tokens with no X/Telegram/website")
    p.add_argument("--bell", action="store_true", help="beep on important alerts (tracked wallets, dev sells)")
    p.set_defaults(func=cmd_pulse)

    p = sub.add_parser("feed", help="print pump.fun launches and migrations as they happen")
    p.add_argument("--max-dev", type=float, help="skip launches where the creator bought more than this %%")
    p.set_defaults(func=cmd_feed)

    p = sub.add_parser("trending", help="live dashboard of promoted tokens on all chains (DexScreener)")
    screen_opts(p)
    p.add_argument("--interval", type=int, default=60, help="seconds between refreshes (default 60, min 30)")
    p.add_argument("--new-hours", type=float, default=1.0, help="'New Pairs' column: younger than this (default 1)")
    p.add_argument("--heating-hours", type=float, default=24.0, help="'Heating Up' column: younger than this (default 24)")
    p.set_defaults(func=cmd_trending, top=150)

    p = sub.add_parser("check", help="details and safety flags for one token")
    p.add_argument("chain", help="e.g. solana, base, bsc, ethereum")
    p.add_argument("address")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    if getattr(args, "interval", 120) < 30:
        parser.error("--interval must be at least 30 seconds (free APIs have rate limits)")
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
