"""Tools the agents can call, their JSON schemas, and their implementations.

Workspace tools act on the shared project directory. Every agent also gets one
*terminal* tool that ends its turn and carries its structured hand-off:

- producers call ``complete_task`` (summary, files, notes for the next agent)
- reviewers call ``submit_review`` (verdict, issues)
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .workspace import Workspace, WorkspaceError

MAX_READ_BYTES = 200_000
IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # API limit for a base64 image

COMPLETE_TASK = "complete_task"
SUBMIT_REVIEW = "submit_review"


def _schema(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


WORKSPACE_TOOLS: dict[str, dict] = {
    "list_files": {
        "description": "List files in the shared workspace (recursively). Use it to see what earlier agents produced.",
        "input_schema": _schema(
            {"path": {"type": "string", "description": "Directory to list, relative to the workspace root. Defaults to '.'."}},
            [],
        ),
    },
    "read_file": {
        "description": "Read a file from the workspace. Text files are returned as text; PNG/JPEG/GIF/WebP images are returned as images you can see.",
        "input_schema": _schema(
            {
                "path": {"type": "string", "description": "File path relative to the workspace root."},
                "offset": {"type": "integer", "description": "First line to read, counting from 1 (text files only)."},
                "limit": {"type": "integer", "description": "How many lines to read from offset (text files only)."},
            },
            ["path"],
        ),
    },
    "write_file": {
        "description": "Create or overwrite a text file in the workspace with the full contents given. Parent directories are created automatically.",
        "input_schema": _schema(
            {
                "path": {"type": "string", "description": "File path relative to the workspace root."},
                "content": {"type": "string", "description": "The complete file contents."},
            },
            ["path", "content"],
        ),
    },
    "edit_file": {
        "description": "Replace one exact, unique occurrence of old_str with new_str in a workspace file. Prefer this over rewriting a whole file for small changes.",
        "input_schema": _schema(
            {
                "path": {"type": "string"},
                "old_str": {"type": "string", "description": "Exact text to replace; must occur exactly once."},
                "new_str": {"type": "string", "description": "Replacement text."},
            },
            ["path", "old_str", "new_str"],
        ),
    },
    "delete_file": {
        "description": "Delete a file from the workspace.",
        "input_schema": _schema({"path": {"type": "string"}}, ["path"]),
    },
    "render_page": {
        "description": (
            "Render an HTML file from the workspace in a headless browser and return a screenshot, "
            "so you can see the page as a user would. A plain call captures one 1280x800 viewport at the top; "
            "use scroll_y to look further down. Use different widths to check responsive layouts "
            "(e.g. 375 for mobile, 1280 for desktop)."
        ),
        "input_schema": _schema(
            {
                "path": {"type": "string", "description": "HTML file relative to the workspace root."},
                "width": {"type": "integer", "description": "Viewport width in CSS pixels (default 1280)."},
                "full_page": {
                    "type": "boolean",
                    "description": (
                        "Capture the whole scrollable page (default false, capped at 5000px tall). For a layout "
                        "overview only: the image is scaled down, so small text won't be readable. Use scroll_y "
                        "frames to inspect detail. Ignored when scroll_y is set."
                    ),
                },
                "scroll_y": {
                    "type": "integer",
                    "description": "Scroll to this many pixels from the top and capture one 800px-tall viewport. Use several values to check scroll-driven animations frame by frame.",
                },
            },
            ["path"],
        ),
    },
}

WORKSPACE_TOOLS["check_contrast"] = {
    "description": (
        "Compute WCAG 2.x contrast ratios for foreground/background colour pairs (hex, e.g. #1a2b3c or #fff). "
        "Use it instead of estimating contrast by eye."
    ),
    "input_schema": _schema(
        {
            "pairs": {
                "type": "array",
                "items": _schema(
                    {
                        "foreground": {"type": "string"},
                        "background": {"type": "string"},
                        "label": {"type": "string", "description": "Optional name, e.g. 'body text on surface'."},
                    },
                    ["foreground", "background"],
                ),
            }
        },
        ["pairs"],
    ),
}

WORKSPACE_TOOLS["prepare_image"] = {
    "description": (
        "Prepare images in the workspace. operation: 'info' (size, transparency, metadata), 'crop' (box), "
        "'resize' (width; never enlarges), 'cutout' (make a plain background transparent), 'export' "
        "(web sizes at the given widths, metadata stripped, returns a srcset), 'strip' (remove metadata)."
    ),
    "input_schema": _schema(
        {
            "operation": {"type": "string", "enum": ["info", "crop", "resize", "cutout", "export", "strip"]},
            "path": {"type": "string", "description": "Source image, relative to the workspace root."},
            "out": {"type": "string", "description": "Output file (crop, resize, cutout, strip)."},
            "box": {"type": "array", "items": {"type": "integer"}, "description": "crop: [x, y, width, height]."},
            "width": {"type": "integer", "description": "resize: target width."},
            "widths": {"type": "array", "items": {"type": "integer"}, "description": "export: widths, e.g. [560, 1120]."},
            "out_dir": {"type": "string", "description": "export: output folder."},
            "name": {"type": "string", "description": "export: base file name."},
            "format": {"type": "string", "enum": ["webp", "png", "jpeg"]},
            "tolerance": {"type": "integer", "description": "cutout: 0-100, default 12."},
        },
        ["operation", "path"],
    ),
}

# Tools an agent definition may list.
AGENT_TOOLS = WORKSPACE_TOOLS

# Added automatically to agents that have skills attached.
SKILL_TOOL = "read_skill_file"
SKILL_TOOLS: dict[str, dict] = {
    SKILL_TOOL: {
        "description": "Read a supporting file that belongs to one of your skills (the skill's instructions say which).",
        "input_schema": _schema(
            {
                "skill": {"type": "string", "description": "Skill name."},
                "path": {"type": "string", "description": "File path inside the skill, e.g. 'themes/ocean-depths.md'."},
            },
            ["skill", "path"],
        ),
    }
}

TERMINAL_TOOLS: dict[str, dict] = {
    COMPLETE_TASK: {
        "description": (
            "Finish your task and hand off to the next agent. Call this exactly once, after all your files are written. "
            "Your turn ends when you call it."
        ),
        "input_schema": _schema(
            {
                "summary": {"type": "string", "description": "What you produced and the key decisions you made (a few sentences to a short list)."},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Workspace paths of the files you created or changed.",
                },
                "notes_for_next_agent": {
                    "type": "string",
                    "description": "Anything the next agent must know: open questions, assumptions, known gaps, where to start.",
                },
            },
            ["summary", "files", "notes_for_next_agent"],
        ),
    },
    SUBMIT_REVIEW: {
        "description": (
            "Submit your review verdict. Call this exactly once when your review is complete. "
            "Use 'approve' when the work meets the bar (minor nits alone are not a reason to block), "
            "'revise' when there are issues that must be fixed."
        ),
        "input_schema": _schema(
            {
                "verdict": {"type": "string", "enum": ["approve", "revise"]},
                "summary": {"type": "string", "description": "Overall assessment in a few sentences."},
                "issues": {
                    "type": "array",
                    "description": "Concrete problems, most important first. Empty when approving with nothing to fix.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "severity": {"type": "string", "enum": ["blocker", "major", "minor"]},
                            "location": {"type": "string", "description": "File and element/section the issue is in."},
                            "problem": {"type": "string"},
                            "fix": {"type": "string", "description": "What to change, specifically."},
                        },
                        "required": ["severity", "location", "problem", "fix"],
                        "additionalProperties": False,
                    },
                },
            },
            ["verdict", "summary", "issues"],
        ),
    },
}


def terminal_tool_for(role: str) -> str:
    return SUBMIT_REVIEW if role == "reviewer" else COMPLETE_TASK


def tool_params(names: list[str], terminal: str, eager: bool = True) -> list[dict]:
    """Build the `tools` request parameter for an agent.

    Requests are streamed, so each tool sets ``eager_input_streaming``: large file
    contents stream as they are generated instead of arriving in one burst. The
    server then no longer validates inputs, which is why every input is checked
    with :func:`validate_input` before a tool runs.
    """
    params = []
    for name in [*names, terminal]:
        spec = _ALL_TOOLS[name]
        param = {"name": name, "description": spec["description"], "input_schema": spec["input_schema"]}
        if eager:
            param["eager_input_streaming"] = True
        params.append(param)
    return params


_ALL_TOOLS = {**WORKSPACE_TOOLS, **SKILL_TOOLS, **TERMINAL_TOOLS}


def schema_for(name: str) -> dict:
    return _ALL_TOOLS[name]["input_schema"]


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def validate_input(schema: dict, value: Any, path: str = "input") -> str | None:
    """Check a value against the subset of JSON Schema used by our tools.

    Returns an error message, or None when the value is valid.
    """
    expected = schema.get("type")
    if expected:
        types = _JSON_TYPES[expected]
        is_bool = isinstance(value, bool)
        if not isinstance(value, types) or (is_bool and expected in ("integer", "number")):
            return f"{path} must be of type {expected}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path} must be one of {schema['enum']}"
    if expected == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                return f"{path} is missing required field '{key}'"
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                return f"{path} has unexpected fields {extra}"
        for key, sub in props.items():
            if key in value:
                err = validate_input(sub, value[key], f"{path}.{key}")
                if err:
                    return err
    if expected == "array" and "items" in schema:
        for i, item in enumerate(value):
            err = validate_input(schema["items"], item, f"{path}[{i}]")
            if err:
                return err
    return None


def image_block_from_bytes(data: bytes, media_type: str) -> dict:
    if len(data) > MAX_IMAGE_BYTES:
        raise WorkspaceError(
            f"image is {len(data) / 1e6:.1f} MB; the limit is {MAX_IMAGE_BYTES / 1e6:.0f} MB"
        )
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": base64.standard_b64encode(data).decode("ascii"),
        },
    }


class ToolError(Exception):
    """An error returned to the model as an `is_error` tool result."""


@dataclass
class ToolOutcome:
    content: str | list[dict]
    is_error: bool = False


class ScreenshotBudget:
    """Caps screenshots per agent turn: a warning once the budget is used, a refusal at twice the budget.

    `budget` None means unlimited. `used` counts screenshots taken in the current turn.
    """

    def __init__(self, budget: int | None, used: int = 0):
        self.budget = budget
        self.used = used

    def take(self) -> str:
        """Record one screenshot. Returns a note to append (may be empty); raises ToolError when over the hard cap."""
        if self.budget is None:
            return ""
        if self.used >= 2 * self.budget:
            raise ToolError(
                f"screenshot budget used up ({self.used} taken; budget {self.budget}). Don't take more: finish "
                "with what you have and list anything you would still check in your notes for the next agent."
            )
        self.used += 1
        if self.used >= self.budget:
            return (f" Screenshot budget reached ({self.used} of {self.budget}): take more only for a final check; "
                    f"they stop working after {2 * self.budget}.")
        return f" ({self.used} of {self.budget} screenshots used.)"


SCREENSHOT_BUDGET_ENV = "AGENTFLOW_SCREENSHOT_BUDGET"
SCREENSHOT_COUNTER_ENV = "AGENTFLOW_SCREENSHOT_COUNTER"


def cli_screenshot_budget() -> tuple[ScreenshotBudget, Path | None]:
    """The budget for `agentflow screenshot` run inside a Claude Code agent session (from its environment)."""
    raw = os.environ.get(SCREENSHOT_BUDGET_ENV, "").strip()
    counter = os.environ.get(SCREENSHOT_COUNTER_ENV, "").strip()
    if not raw.isdigit() or not counter:
        return ScreenshotBudget(None), None
    path = Path(counter)
    try:
        used = int(path.read_text().strip() or 0)
    except (OSError, ValueError):
        used = 0
    return ScreenshotBudget(int(raw), used), path


class ToolExecutor:
    """Runs workspace tools for one agent."""

    def __init__(self, workspace: Workspace, renderer: Callable[..., bytes] | None = None, skills: dict | None = None,
                 screenshot_budget: int | None = None):
        self.workspace = workspace
        self._renderer = renderer
        self.skills = skills or {}
        self.files_written: set[str] = set()
        self.screenshots = ScreenshotBudget(screenshot_budget)

    def run(self, name: str, args: dict) -> ToolOutcome:
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return ToolOutcome(f"Unknown tool '{name}'", is_error=True)
        try:
            return ToolOutcome(handler(**args))
        except (WorkspaceError, ToolError) as exc:
            return ToolOutcome(f"Error: {exc}", is_error=True)

    # --- workspace tools -------------------------------------------------

    def _tool_list_files(self, path: str = ".") -> str:
        files = self.workspace.list_files(path)
        if not files:
            return "(no files)"
        return "\n".join(files)

    def _tool_read_file(self, path: str, offset: int | None = None, limit: int | None = None) -> str | list[dict]:
        resolved = self.workspace.resolve(path)
        media_type = IMAGE_MEDIA_TYPES.get(resolved.suffix.lower())
        data = self.workspace.read_bytes(path)
        if media_type:
            return [image_block_from_bytes(data, media_type), {"type": "text", "text": f"Image: {path}"}]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError(f"{path} is a binary file and cannot be read as text")
        if (offset is not None and offset < 1) or (limit is not None and limit < 1):
            raise ToolError("offset and limit must be 1 or more")
        lines = text.splitlines(keepends=True)
        first = offset or 1
        if first > len(lines) and lines:
            raise ToolError(f"{path} has only {len(lines)} lines")
        chosen = lines[first - 1 : first - 1 + limit if limit else None]
        out, size = [], 0
        for line in chosen:  # stop at a line boundary once the size cap is reached
            size += len(line.encode("utf-8"))
            if size > MAX_READ_BYTES and out:
                break
            out.append(line)
        result = "".join(out)
        if len(out) < len(chosen):
            last = first + len(out) - 1
            result += (
                f"\n\n[truncated: file is {len(data)} bytes and {len(lines)} lines; showing lines {first} to {last}. "
                f"Read more with offset={last + 1} (and limit for fewer lines).]"
            )
        return result

    def _tool_write_file(self, path: str, content: str) -> str:
        size = self.workspace.write_text(path, content)
        self.files_written.add(self.workspace.relative(self.workspace.resolve(path)))
        return f"Wrote {path} ({size} bytes)"

    def _tool_edit_file(self, path: str, old_str: str, new_str: str) -> str:
        self.workspace.edit(path, old_str, new_str)
        self.files_written.add(self.workspace.relative(self.workspace.resolve(path)))
        return f"Edited {path}"

    def _tool_delete_file(self, path: str) -> str:
        self.workspace.delete(path)
        self.files_written.discard(self.workspace.relative(self.workspace.resolve(path)))
        return f"Deleted {path}"

    def _tool_render_page(self, path: str, width: int = 1280, full_page: bool = False, scroll_y: int | None = None) -> list[dict]:
        target = self.workspace.resolve(path)
        if not target.is_file():
            raise ToolError(f"file not found: {path}")
        if not 200 <= width <= 3000:
            raise ToolError("width must be between 200 and 3000")
        if scroll_y is not None and scroll_y < 0:
            raise ToolError("scroll_y must be 0 or more")
        note = self.screenshots.take()
        renderer = self._renderer or render_html_screenshot
        png = renderer(target, width=width, full_page=full_page, scroll_y=scroll_y)
        where = f", scrolled to y={scroll_y}px" if scroll_y is not None else ""
        return [
            image_block_from_bytes(png, "image/png"),
            {"type": "text", "text": f"Screenshot of {path} at {width}px wide{where}.{note}"},
        ]

    def _tool_check_contrast(self, pairs: list[dict]) -> str:
        if not pairs:
            raise ToolError("give at least one pair")
        lines = []
        for pair in pairs[:100]:
            ratio = contrast_ratio(pair["foreground"], pair["background"])
            label = pair.get("label") or f"{pair['foreground']} on {pair['background']}"
            verdict = (
                "AAA" if ratio >= 7 else "AA" if ratio >= 4.5 else "AA large text only" if ratio >= 3 else "FAIL"
            )
            lines.append(f"{label}: {ratio:.2f}:1 — {verdict}")
        return "\n".join(lines)

    def _tool_prepare_image(self, operation: str, path: str, out: str | None = None, box: list | None = None,
                            width: int | None = None, widths: list | None = None, out_dir: str | None = None,
                            name: str | None = None, format: str = "webp", tolerance: int = 12) -> str:
        from . import images

        root = self.workspace.root

        def need(value, label):
            if value in (None, "", []):
                raise ToolError(f"'{operation}' needs '{label}'")
            return value

        try:
            if operation == "info":
                return images.info(path, root).describe()
            if operation == "crop":
                b = need(box, "box")
                if len(b) != 4:
                    raise ToolError("box must be [x, y, width, height]")
                result = images.crop(path, need(out, "out"), tuple(b), root)
            elif operation == "resize":
                result = images.resize(path, need(out, "out"), need(width, "width"), root)
            elif operation == "cutout":
                result = images.cutout(path, need(out, "out"), root, tolerance=tolerance)
            elif operation == "export":
                result = images.export(path, need(out_dir, "out_dir"), need(name, "name"), need(widths, "widths"),
                                       root, fmt=format)
            elif operation == "strip":
                result = images.strip(path, need(out, "out"), root)
            else:
                raise ToolError(f"unknown operation '{operation}'")
        except images.ImageError as exc:
            raise ToolError(str(exc)) from exc
        for written in re.findall(r"(\S+\.(?:webp|png|jpe?g))", result):
            if self.workspace.exists(written):
                self.files_written.add(written)
        return result

    def _tool_read_skill_file(self, skill: str, path: str) -> str:
        if skill not in self.skills:
            raise ToolError(f"you have no skill named '{skill}' (yours: {sorted(self.skills)})")
        try:
            return self.skills[skill].read(path)
        except Exception as exc:  # SkillError, OSError
            raise ToolError(str(exc)) from exc


def render_html_screenshot(
    path, width: int = 1280, full_page: bool = False, scroll_y: int | None = None, max_height: int = 5000
) -> bytes:
    """Screenshot a local HTML file with Playwright (optional dependency)."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ToolError(
            "render_page is unavailable: install the optional dependency with "
            "`pip install 'agentflow[render]' && playwright install chromium`"
        ) from exc
    # Point AGENTFLOW_CHROMIUM at an existing Chrome/Chromium binary to skip `playwright install`.
    executable = os.environ.get("AGENTFLOW_CHROMIUM") or None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=executable)
            try:
                page = browser.new_page(viewport={"width": width, "height": 800})
                page.goto(path.as_uri(), wait_until="networkidle", timeout=20_000)
                if scroll_y is not None:
                    page.evaluate("y => window.scrollTo(0, y)", scroll_y)
                    page.wait_for_timeout(400)  # let scroll-linked animations and observers settle
                elif full_page:
                    height = min(int(page.evaluate("document.documentElement.scrollHeight")), max_height)
                    page.set_viewport_size({"width": width, "height": max(height, 1)})
                return page.screenshot(full_page=False)
            finally:
                browser.close()
    except PlaywrightError as exc:
        raise ToolError(f"could not render {path.name}: {exc}") from exc


def invalid_json_result(tool_use_id: str, raw_input: Any, reason: str) -> dict:
    """Error result for a tool call whose input failed validation (see eager input streaming)."""
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "is_error": True,
        "content": json.dumps({"INVALID_INPUT": reason, "received": raw_input}, default=str),
    }


def _parse_hex(colour: str) -> tuple[float, float, float]:
    c = colour.strip().lstrip("#")
    if len(c) in (3, 4):
        c = "".join(ch * 2 for ch in c[:3])
    elif len(c) == 8:
        c = c[:6]
    if len(c) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in c):
        raise ToolError(f"'{colour}' is not a hex colour like #1a2b3c")
    return tuple(int(c[i : i + 2], 16) / 255 for i in (0, 2, 4))


def _luminance(colour: str) -> float:
    def channel(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in _parse_hex(colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground: str, background: str) -> float:
    a, b = _luminance(foreground), _luminance(background)
    light, dark = max(a, b), min(a, b)
    return (light + 0.05) / (dark + 0.05)
