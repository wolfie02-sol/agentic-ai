"""Command line:  webagent build "<brief>"   |   webagent eval   |   webagent check <file>"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

from .config import AgentConfig

ROOT = Path.cwd()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "run"


def cmd_build(args) -> int:
    from .agent import run_agent, save_result
    from .browser import PageInspector

    config = _config(args)
    out = Path(args.out or ROOT / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(args.brief)}")
    with PageInspector() as inspector:
        result = run_agent(args.brief, out / "site", inspector, config, on_event=print)
    save_result(result, out / "result.json")
    print(f"\n{result.status} after {result.turns} turns, {result.seconds}s, "
          f"{result.usage['output_tokens']} output tokens")
    print(result.summary)
    print(f"\nPage: {out / 'site' / 'index.html'}")
    return 0 if result.status == "done" else 1


def cmd_eval(args) -> int:
    from .evals import format_table, load_tasks, run_eval

    tasks = load_tasks(Path(args.tasks), args.only)
    if args.limit:
        tasks = tasks[: args.limit]
    if not tasks:
        print("No tasks matched.", file=sys.stderr)
        return 1
    out = Path(args.out or ROOT / "runs" / f"eval-{time.strftime('%Y%m%d-%H%M%S')}")
    summary = run_eval(tasks, out, _config(args), use_judge=not args.no_judge, verbose=args.verbose)
    print("\n" + format_table(summary))
    print(f"\nSaved to {out}")
    return 0


def cmd_check(args) -> int:
    from .browser import PageInspector
    from .checks import format_for_agent, run_checks

    with PageInspector() as inspector:
        checks = run_checks(inspector, Path(args.file))
    print(format_for_agent(checks))
    return 0 if all(c.passed for c in checks) else 1


def cmd_compare(args) -> int:
    """Side-by-side mean scores of several eval runs."""
    for path in args.runs:
        s = json.loads((Path(path) / "summary.json").read_text())
        c = s["config"]
        print(f"{s['mean_score']:.3f}  {path}  (model={c['model']} effort={c['effort']}, {len(s['rows'])} tasks)")
    return 0


def _config(args) -> AgentConfig:
    config = AgentConfig()
    if getattr(args, "model", None):
        config = replace(config, model=args.model)
    if getattr(args, "effort", None):
        config = replace(config, effort=args.effort)
    if getattr(args, "max_turns", None):
        config = replace(config, max_turns=args.max_turns)
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="webagent", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def agent_opts(p):
        p.add_argument("--model")
        p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
        p.add_argument("--max-turns", type=int)
        p.add_argument("--out", help="output directory (default: runs/...)")

    p = sub.add_parser("build", help="build one page from a brief")
    p.add_argument("brief")
    agent_opts(p)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("eval", help="run the agent on the eval tasks and score it")
    p.add_argument("--tasks", default="evals/tasks.jsonl")
    p.add_argument("--only", nargs="+", help="task ids to run")
    p.add_argument("--limit", type=int, help="run only the first N tasks")
    p.add_argument("--no-judge", action="store_true", help="skip the AI judge (cheaper)")
    p.add_argument("-v", "--verbose", action="store_true")
    agent_opts(p)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("check", help="run the automatic checks on an HTML file")
    p.add_argument("file")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("compare", help="compare mean scores of eval runs")
    p.add_argument("runs", nargs="+")
    p.set_defaults(func=cmd_compare)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
