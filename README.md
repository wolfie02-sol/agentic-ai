# webagent

An agent that builds web pages from a short brief, opens them in a real
browser, looks at the screenshots, and keeps fixing them until they're good.
It comes with an **eval suite** that scores the agent, so every change to the
prompt, tools or settings can be measured instead of guessed.

```
brief ──▶ ┌────────────── agent loop (Claude) ──────────────┐
          │ write_file ─▶ screenshot ─▶ run_checks ─▶ fix … │ ──▶ index.html
          └─────────────────────────────────────────────────┘
                                                        │
evals/tasks.jsonl ─▶ run agent on each task ─▶ automatic checks + AI judge ─▶ score
```

## How it works

| Part | File | What it does |
| --- | --- | --- |
| Agent loop | `src/webagent/agent.py` | Sends the conversation to Claude, runs the tools it asks for, sends the results back, repeats until it's done or hits the turn limit. |
| Tools | `src/webagent/tools.py` | `list_files`, `read_file`, `write_file`, `screenshot` (returns an image the model can see), `run_checks`. All file access is locked inside the run's workspace. |
| Browser | `src/webagent/browser.py` | Headless Chromium through Playwright: screenshots at desktop or phone width, console errors, blocked external requests, page facts. |
| Automatic checks | `src/webagent/checks.py` | 10 pass/fail checks: title, `lang`, viewport meta, one `h1`, real content, image alt text, form labels, no console errors, self-contained, no sideways scrolling on phones. |
| AI judge | `src/webagent/judge.py` | Claude looks at desktop and phone screenshots and scores 1–5 for fit to the brief, visual design, copy and mobile layout. |
| Eval runner | `src/webagent/evals.py` | Runs every task, scores it (half checks, half judge), saves pages, transcripts and a summary. |

## Setup

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium   # skip if Chromium is already installed; or set CHROMIUM_PATH
export ANTHROPIC_API_KEY=...  # needed for build and eval; tests don't need it
```

## Usage

```bash
# Build one page and watch the agent work
webagent build "A landing page for a bike repair shop with prices and opening hours"

# Run the eval suite (10 tasks), or a cheap subset without the AI judge
webagent eval
webagent eval --limit 3 --no-judge -v

# Try a different setting and compare runs
webagent eval --effort medium
webagent compare runs/eval-20261129-100000 runs/eval-20261129-113000

# Run the automatic checks on any HTML file
webagent check path/to/page.html

# Offline tests (browser, tools, and the agent loop with a fake model)
pytest
```

Settings can also come from the environment: `WEBAGENT_MODEL`
(default `claude-opus-5-5`), `WEBAGENT_EFFORT` (default `high`) and
`WEBAGENT_MAX_TURNS` (default `25`).

**Cost:** every `build` and `eval` call uses the Claude API. Start with
`--limit` and `--no-judge` while you're iterating, and check the token counts
in the eval table.

## Plan

**Day 1: the agent**
- [x] Agent loop, tools, browser, automatic checks, CLI
- [x] Offline tests, including the loop driven by a fake model
- [ ] First real runs: read the transcripts and see where the agent struggles
- [ ] Improve the system prompt and tool descriptions based on what you see

**Day 2: the evals**
- [x] Eval runner, AI judge, 10 starter tasks
- [ ] Grow to ~20 tasks, including hard ones (interactive widgets, dense data, odd layouts)
- [ ] Check the judge against your own opinion on a few pages, and tune it if it disagrees
- [ ] Hill-climb: change one thing at a time (prompt, effort, tools), rerun, keep what helps

**Stretch ideas**
- Run eval tasks in parallel
- An HTML report with the screenshots side by side for each run
- More tools: a contrast checker, Lighthouse scores, a "click this and screenshot" tool for interactive pages
- Multi-page sites
