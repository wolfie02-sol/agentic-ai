"""Eval runner: run the agent on every task, score the results, save a report.

Each run writes to runs/<run-id>/:
  <task-id>/site/index.html   what the agent built
  <task-id>/result.json       agent status, tokens, tool calls, scores
  summary.json                everything, for comparing runs
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

import anthropic

from .agent import run_agent
from .browser import PageInspector
from .checks import run_checks, summarize
from .config import AgentConfig
from .judge import judge_page


def load_tasks(path: Path, only: list[str] | None = None) -> list[dict]:
    tasks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if only:
        tasks = [t for t in tasks if t["id"] in only]
    return tasks


def combined_score(check_score: float, judge_mean: float | None) -> float:
    """0-1. Half automatic checks, half the judge (rescaled from 1-5)."""
    if judge_mean is None:
        return check_score
    return 0.5 * check_score + 0.5 * (judge_mean - 1) / 4


def run_eval(
    tasks: list[dict],
    out_dir: Path,
    config: AgentConfig,
    use_judge: bool = True,
    verbose: bool = False,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    client = anthropic.Anthropic()
    rows = []
    with PageInspector() as inspector:
        for i, task in enumerate(tasks, 1):
            print(f"\n=== [{i}/{len(tasks)}] {task['id']} ===")
            task_dir = out_dir / task["id"]
            site = task_dir / "site"
            result = run_agent(
                task["brief"], site, inspector, config, client,
                on_event=print if verbose else (lambda _m: None),
            )
            page = site / "index.html"
            checks = summarize(run_checks(inspector, page))
            judged = None
            if use_judge and page.exists():
                try:
                    judged = judge_page(task["brief"], page, inspector, client, config.model)
                except anthropic.APIError as e:
                    judged = {"error": str(e), "mean": None, "scores": {}}
            judge_mean = judged["mean"] if judged else None
            row = {
                "task": task["id"],
                "status": result.status,
                "turns": result.turns,
                "seconds": result.seconds,
                "output_tokens": result.usage.get("output_tokens", 0),
                "input_tokens": result.usage.get("input_tokens", 0),
                "cache_read_tokens": result.usage.get("cache_read_input_tokens", 0),
                "check_score": checks["score"],
                "judge_mean": judge_mean,
                "score": combined_score(checks["score"], judge_mean),
            }
            (task_dir / "result.json").write_text(
                json.dumps({"row": row, "agent": asdict(result), "checks": checks, "judge": judged}, indent=2),
                encoding="utf-8",
            )
            print(f"status={row['status']} turns={row['turns']} checks={checks['passed']}/{checks['total']} "
                  f"judge={judge_mean if judge_mean is None else round(judge_mean, 2)} score={row['score']:.2f}")
            rows.append(row)

    summary = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": asdict(config),
        "judge": use_judge,
        "mean_score": sum(r["score"] for r in rows) / len(rows) if rows else 0.0,
        "rows": rows,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def format_table(summary: dict) -> str:
    header = f"{'task':<22}{'status':<11}{'turns':>6}{'checks':>8}{'judge':>7}{'score':>7}{'out tok':>9}{'secs':>7}"
    lines = [header, "-" * len(header)]
    for r in summary["rows"]:
        judge = "-" if r["judge_mean"] is None else f"{r['judge_mean']:.2f}"
        lines.append(
            f"{r['task']:<22}{r['status']:<11}{r['turns']:>6}{r['check_score']:>8.2f}{judge:>7}"
            f"{r['score']:>7.2f}{r['output_tokens']:>9}{r['seconds']:>7.0f}"
        )
    lines.append("-" * len(header))
    lines.append(f"mean score: {summary['mean_score']:.3f}")
    return "\n".join(lines)
