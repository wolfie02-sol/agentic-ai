"""Tests that need a browser but no API key."""

from pathlib import Path

import pytest

from webagent.browser import PageInspector
from webagent.checks import run_checks
from webagent.evals import combined_score, load_tasks
from webagent.judge import Verdict, _strict_schema
from webagent.tools import TOOL_DEFINITIONS, Toolbox, ToolError

GOOD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Good page</title>
<style>body{font-family:sans-serif;max-width:40rem;margin:auto;padding:1rem}</style></head>
<body><h1>Hello</h1><p>""" + "Real words about a real product. " * 10 + """</p>
<label for="e">Email</label><input id="e" type="email"><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="dot">
</body></html>"""

BAD = """<html><head></head><body><h1>A</h1><h1>B</h1>
<div style="width:900px">wide</div><img src="https://example.com/x.png"><input type="text">
<script>undefinedFunction()</script></body></html>"""


@pytest.fixture(scope="module")
def inspector():
    with PageInspector() as i:
        yield i


def _write(tmp_path: Path, html: str) -> Path:
    p = tmp_path / "index.html"
    p.write_text(html)
    return p


def test_good_page_passes_all_checks(inspector, tmp_path):
    checks = run_checks(inspector, _write(tmp_path, GOOD))
    assert [c.name for c in checks if not c.passed] == []


def test_bad_page_fails_expected_checks(inspector, tmp_path):
    failed = {c.name for c in run_checks(inspector, _write(tmp_path, BAD)) if not c.passed}
    assert failed >= {
        "has_title", "has_lang", "has_viewport_meta", "one_h1", "images_have_alt",
        "inputs_labelled", "no_console_errors", "self_contained", "no_horizontal_scroll_mobile",
    }


def test_missing_file(inspector, tmp_path):
    checks = run_checks(inspector, tmp_path / "nope.html")
    assert len(checks) == 1 and not checks[0].passed


def test_toolbox_round_trip_and_sandbox(inspector, tmp_path):
    tb = Toolbox(tmp_path / "ws", inspector)
    tb.run("write_file", {"path": "index.html", "content": GOOD})
    assert "index.html" in tb.run("list_files", {})
    assert tb.run("read_file", {"path": "index.html"}) == GOOD
    shot = tb.run("screenshot", {"path": "index.html", "width": 375, "full_page": True})
    assert shot[1]["type"] == "image" and len(shot[1]["source"]["data"]) > 100
    assert tb.run("run_checks", {"path": "index.html"}).startswith("10/10")
    with pytest.raises(ToolError):
        tb.run("read_file", {"path": "../../etc/passwd"})
    with pytest.raises(ToolError):
        tb.run("no_such_tool", {})


def test_tool_schemas_are_strict():
    for t in TOOL_DEFINITIONS:
        s = t["input_schema"]
        assert t["strict"] and s["additionalProperties"] is False
        assert set(s["required"]) == set(s["properties"])


def test_judge_schema_is_strict():
    schema = _strict_schema(Verdict.model_json_schema())
    assert schema["additionalProperties"] is False
    assert all(d["additionalProperties"] is False for d in schema["$defs"].values())


def test_tasks_file_and_scoring():
    tasks = load_tasks(Path(__file__).parent.parent / "evals" / "tasks.jsonl")
    assert len(tasks) >= 10 and len({t["id"] for t in tasks}) == len(tasks)
    assert combined_score(1.0, 5) == 1.0
    assert combined_score(0.0, 1) == 0.0
    assert combined_score(0.8, None) == 0.8
