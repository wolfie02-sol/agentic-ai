"""memescreen: find active memecoins and flag the obvious scams.

  memescreen scan                    one scan, table in the terminal
  memescreen scan --html report.html also write a sortable web page
  memescreen pulse                   live three-column dashboard (New / Heating Up / Established)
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


def cmd_pulse(args) -> int:
    from .pulse import Columns, run

    http.QUIET = True
    return run(lambda publish: run_scan(args, publish), _describe(args), args.interval, Columns(args.new_hours, args.heating_hours))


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

    p = sub.add_parser("pulse", help="live three-column dashboard in the terminal")
    screen_opts(p)
    p.add_argument("--interval", type=int, default=60, help="seconds between refreshes (default 60, min 30)")
    p.add_argument("--new-hours", type=float, default=1.0, help="'New Pairs' column: younger than this (default 1)")
    p.add_argument("--heating-hours", type=float, default=24.0, help="'Heating Up' column: younger than this (default 24)")
    p.set_defaults(func=cmd_pulse, top=150)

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
