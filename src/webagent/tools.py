"""The agent's tools: their schemas (what the model sees) and how they run.

Every file operation is confined to one workspace directory.
"""

from __future__ import annotations

import base64
from pathlib import Path

from .browser import PageInspector
from .checks import format_for_agent, run_checks

MAX_READ_CHARS = 100_000


def _tool(name: str, description: str, properties: dict) -> dict:
    return {
        "name": name,
        "description": description,
        "strict": True,  # tool inputs are guaranteed to match the schema
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


_PATH = {"type": "string", "description": "Path relative to the workspace, e.g. 'index.html'."}

TOOL_DEFINITIONS = [
    _tool("list_files", "List every file in the workspace.", {}),
    _tool("read_file", "Read a text file from the workspace.", {"path": _PATH}),
    _tool(
        "write_file",
        "Create or overwrite a file in the workspace with the full new content.",
        {"path": _PATH, "content": {"type": "string", "description": "The complete file content."}},
    ),
    _tool(
        "screenshot",
        "Open an HTML file in a real browser and return a screenshot of it. "
        "Use this to see what you built, at desktop (1280), tablet (768) or phone (375) width.",
        {
            "path": _PATH,
            "width": {"type": "integer", "enum": [375, 768, 1280]},
            "full_page": {
                "type": "boolean",
                "description": "true captures the whole scrolling page; false only the first screen.",
            },
        },
    ),
    _tool(
        "run_checks",
        "Run the automatic quality checks (title, lang, one h1, alt text, form labels, "
        "console errors, external requests, horizontal scroll on phones) on an HTML file.",
        {"path": _PATH},
    ),
]


class ToolError(Exception):
    """A problem the model should see and can fix (bad path, missing file...)."""


class Toolbox:
    def __init__(self, workspace: Path, inspector: PageInspector) -> None:
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.inspector = inspector

    def _resolve(self, rel: str) -> Path:
        path = (self.workspace / rel).resolve()
        if not path.is_relative_to(self.workspace):
            raise ToolError(f"Path {rel!r} is outside the workspace.")
        return path

    def run(self, name: str, args: dict) -> str | list[dict]:
        """Run one tool. Returns tool_result content: a string or content blocks."""
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            raise ToolError(f"Unknown tool {name!r}.")
        return handler(**args)

    def _tool_list_files(self) -> str:
        files = sorted(str(p.relative_to(self.workspace)) for p in self.workspace.rglob("*") if p.is_file())
        return "\n".join(files) or "(workspace is empty)"

    def _tool_read_file(self, path: str) -> str:
        p = self._resolve(path)
        if not p.is_file():
            raise ToolError(f"{path} does not exist.")
        text = p.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_READ_CHARS:
            return text[:MAX_READ_CHARS] + f"\n... [truncated, file is {len(text)} characters]"
        return text

    def _tool_write_file(self, path: str, content: str) -> str:
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {path}."

    def _tool_screenshot(self, path: str, width: int, full_page: bool) -> list[dict]:
        p = self._resolve(path)
        if not p.is_file():
            raise ToolError(f"{path} does not exist.")
        report = self.inspector.inspect(p, width, full_page)
        notes = [f"Screenshot of {path} at {width}px wide."]
        if report.console_errors:
            notes.append("Console errors: " + "; ".join(report.console_errors[:5]))
        if report.blocked_requests:
            notes.append("Blocked external requests (pages must be self-contained): " + ", ".join(report.blocked_requests[:5]))
        return [
            {"type": "text", "text": "\n".join(notes)},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.standard_b64encode(report.screenshot_png).decode(),
                },
            },
        ]

    def _tool_run_checks(self, path: str) -> str:
        return format_for_agent(run_checks(self.inspector, self._resolve(path)))
