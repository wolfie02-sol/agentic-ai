"""Drive the agent loop with a scripted fake model (no API key needed)."""

from types import SimpleNamespace as NS

import pytest

from webagent.agent import run_agent
from webagent.browser import PageInspector
from webagent.config import AgentConfig

from .test_offline import GOOD


def _usage():
    return NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def _tool(id_, name, input_):
    return NS(type="tool_use", id=id_, name=name, input=input_)


class FakeClient:
    """Plays back a fixed list of responses and records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kwargs):
        # Snapshot: the agent keeps appending to the same messages list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


@pytest.fixture(scope="module")
def inspector():
    with PageInspector() as i:
        yield i


def test_loop_runs_tools_and_finishes(inspector, tmp_path):
    client = FakeClient([
        NS(stop_reason="tool_use", usage=_usage(), stop_details=None, content=[
            NS(type="text", text="Writing the page."),
            _tool("t1", "write_file", {"path": "index.html", "content": GOOD}),
            _tool("t2", "run_checks", {"path": "index.html"}),
        ]),
        NS(stop_reason="tool_use", usage=_usage(), stop_details=None, content=[
            _tool("t3", "read_file", {"path": "missing.html"}),
        ]),
        NS(stop_reason="end_turn", usage=_usage(), stop_details=None, content=[NS(type="text", text="Done.")]),
    ])
    result = run_agent("a page", tmp_path / "site", inspector, AgentConfig(), client)

    assert result.status == "done" and result.turns == 3 and result.summary == "Done."
    assert (tmp_path / "site" / "index.html").read_text() == GOOD
    assert result.usage["output_tokens"] == 15
    assert [c["tool"] for c in result.tool_calls] == ["write_file", "run_checks", "read_file"]
    assert result.tool_calls[2]["ok"] is False

    # Both tool results go back in ONE user message, matched by id.
    second = client.requests[1]["messages"]
    results = second[-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert results[1]["content"].startswith("10/10")
    # The error from the missing file is reported to the model, not raised.
    third = client.requests[2]["messages"][-1]["content"][0]
    assert third["is_error"] is True
    # Request settings
    assert client.requests[0]["fallbacks"] == "default"
    assert client.requests[0]["output_config"] == {"effort": AgentConfig().effort}


def test_loop_stops_at_max_turns(inspector, tmp_path):
    looping = NS(stop_reason="tool_use", usage=_usage(), stop_details=None,
                 content=[_tool("t", "list_files", {})])
    client = FakeClient([looping] * 3)
    result = run_agent("a page", tmp_path / "site", inspector, AgentConfig(max_turns=3), client)
    assert result.status == "max_turns" and len(client.requests) == 3


def test_refusal_is_reported(inspector, tmp_path):
    client = FakeClient([NS(stop_reason="refusal", usage=_usage(), stop_details="declined", content=[])])
    result = run_agent("a page", tmp_path / "site", inspector, AgentConfig(), client)
    assert result.status == "refusal"
