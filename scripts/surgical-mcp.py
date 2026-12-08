#!/usr/bin/env python3
"""Surgical MCP server: read and edit files by line and column.

Stdlib only. Speaks MCP (JSON-RPC 2.0, one message per line) on stdio.

Tools:
  read_range      numbered lines from a file
  replace_lines   replace whole lines, guarded by their current text
  replace_range   replace text between two line:column positions, guarded by
                  the current text in that range
  begin_task      record the working tree as the task's baseline
  check_command   say what a shell command risks, before running it
  check_edit      say what a planned edit risks, before making it
  review_changes  review the diff since begin_task, as the Stop hook does

The last four run the same engine as the hooks. They let agents without
hook support (or any agent, on request) run Surgical's checks themselves.

Positions are 1-based. Columns count characters, so a tab is one column.
A range runs from (start_line, start_col) up to but not including
(end_line, end_col). Every edit takes expected_text: the text the range
holds now. If the file no longer matches, nothing is written and the
error shows what is there, so a stale position cannot hit the wrong spot.

Relative paths resolve against CLAUDE_PROJECT_DIR, or the working directory.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

SERVER = {"name": "surgical", "version": "0.4.0"}
DEFAULT_PROTOCOL = "2025-06-18"
CONTEXT = 2

TOOLS = [
    {
        "name": "read_range",
        "description": "Read numbered lines from a text file, to get exact line and column positions before "
                       "an edit. Returns 'LINE<TAB>text' rows.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path, or relative to the project."},
                "start_line": {"type": "integer", "minimum": 1, "default": 1},
                "end_line": {"type": "integer", "minimum": 1,
                             "description": "Last line to return, inclusive. Default: start_line + 99."},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "replace_lines",
        "description": "Replace whole lines start_line..end_line (inclusive) with new_text. expected_text must "
                       "equal those lines now, joined with newlines, without the final newline. Use an empty "
                       "new_text to delete the lines. To insert before line N without replacing anything, use "
                       "replace_range with start and end both at N:1 and expected_text ''. Prefer this over "
                       "Edit when you know the line numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "expected_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            "required": ["file_path", "start_line", "end_line", "expected_text", "new_text"],
        },
    },
    {
        "name": "replace_range",
        "description": "Replace the text from start_line:start_col up to (not including) end_line:end_col. "
                       "Positions are 1-based and count characters. expected_text must equal the text in that "
                       "range now; use '' with start == end to insert. Use this to change part of a line "
                       "without touching the rest of it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "start_line": {"type": "integer", "minimum": 1},
                "start_col": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "end_col": {"type": "integer", "minimum": 1},
                "expected_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            "required": ["file_path", "start_line", "start_col", "end_line", "end_col",
                         "expected_text", "new_text"],
        },
    },
]


PROJECT_PROP = {"type": "string", "description": "Project root. Default: CLAUDE_PROJECT_DIR or the working directory."}

TOOLS += [
    {
        "name": "begin_task",
        "description": "Call at the start of a coding task. Records the working tree (git) as the baseline that "
                       "review_changes compares against. Your uncommitted work from before is not counted.",
        "inputSchema": {"type": "object", "properties": {"project_dir": PROJECT_PROP}},
    },
    {
        "name": "check_command",
        "description": "Call before running a shell command you are unsure about. Reports destructive git, "
                       "recursive deletes, destructive SQL, dependency changes, deploys, and writes to protected "
                       "files. Argue any risk out with yourself before running the command.",
        "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}, "project_dir": PROJECT_PROP},
                        "required": ["command"]},
    },
    {
        "name": "check_edit",
        "description": "Call before an edit. Reports protected paths, lines removed only to be added back, and "
                       "old text that is mostly unchanged context.",
        "inputSchema": {"type": "object", "properties": {
            "file_path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"},
            "project_dir": PROJECT_PROP}, "required": ["file_path", "old_text", "new_text"]},
    },
    {
        "name": "review_changes",
        "description": "Call before you finish. Reviews the diff since begin_task: size budget, whitespace-only "
                       "changes, moved or put-back lines, deleted and protected files. Defend or revert each "
                       "flagged item. finish=true closes the task.",
        "inputSchema": {"type": "object", "properties": {"project_dir": PROJECT_PROP,
                                                         "finish": {"type": "boolean", "default": False}}},
    },
]

_ENGINE = None


def engine():
    """The hook engine (surgical-hook.py), loaded once."""
    global _ENGINE
    if _ENGINE is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("surgical_engine", Path(__file__).resolve().parent / "surgical-hook.py")
        _ENGINE = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_ENGINE)
    return _ENGINE


def project_of(args: dict) -> Path:
    return resolve(args.get("project_dir") or ".")


class Session:
    """Open the engine's state database for one tool call."""

    def __init__(self, project: Path):
        self.eng = engine()
        self.project = project
        self.id = "mcp:" + str(project.resolve())

    def __enter__(self):
        self.eng.DB = self.eng.open_db()
        self.eng.DB.execute("BEGIN IMMEDIATE")
        self.eng.OUT.clear()
        return self

    def __exit__(self, *exc):
        try:
            self.eng.DB.execute("COMMIT")
        finally:
            self.eng.DB.close()
        return False

    def event(self) -> dict:
        return {"session_id": self.id, "cwd": str(self.project)}


class ToolError(Exception):
    pass


# ---------- files ----------

def resolve(raw: str) -> Path:
    path = Path(os.path.expanduser(str(raw)))
    if not path.is_absolute():
        path = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()) / path
    return path


def read_text(path: Path) -> str:
    if not path.is_file():
        raise ToolError(f"{path} is not a file.")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ToolError(f"{path} looks binary.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{path} is not UTF-8: {exc}") from None


def write_text(path: Path, text: str) -> None:
    mode = path.stat().st_mode
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def split(text: str) -> list[str]:
    """Lines without their endings. A final newline does not start an extra line."""
    lines = text.splitlines()
    return lines if lines else [""]


def line_starts(text: str) -> list[int]:
    starts, pos = [0], 0
    for line in text.splitlines(keepends=True):
        pos += len(line)
        starts.append(pos)
    return starts


def numbered(lines: list[str], first: int, last: int) -> str:
    first = max(first, 1)
    last = min(last, len(lines))
    return "\n".join(f"{n}\t{lines[n - 1]}" for n in range(first, last + 1))


def offset(text: str, line: int, col: int) -> int:
    lines = split(text)
    starts = line_starts(text)
    if line == len(lines) + 1 and col == 1 and text.endswith(("\n", "\r")):
        return len(text)
    if not 1 <= line <= len(lines):
        raise ToolError(f"Line {line} is out of range; the file has {len(lines)} lines.")
    width = len(lines[line - 1])
    if not 1 <= col <= width + 1:
        raise ToolError(f"Column {col} is out of range for line {line}, which has {width} characters "
                        f"(valid columns 1..{width + 1}).")
    return starts[line - 1] + col - 1


def show(expected: str, actual: str) -> str:
    return f"expected {json.dumps(expected)}, found {json.dumps(actual)}"


# ---------- tools ----------

def read_range(args: dict) -> str:
    path = resolve(args["file_path"])
    lines = split(read_text(path))
    start = int(args.get("start_line", 1))
    end = int(args.get("end_line", start + 99))
    if start > len(lines):
        raise ToolError(f"Line {start} is past the end; the file has {len(lines)} lines.")
    return f"{path} ({len(lines)} lines)\n" + numbered(lines, start, end)


def replace_lines(args: dict) -> str:
    path = resolve(args["file_path"])
    text = read_text(path)
    lines = split(text)
    start, end = int(args["start_line"]), int(args["end_line"])
    if not 1 <= start <= end <= len(lines):
        raise ToolError(f"Lines {start}..{end} are out of range; the file has {len(lines)} lines.")
    actual = "\n".join(lines[start - 1:end])
    expected = str(args["expected_text"]).replace("\r\n", "\n")
    if actual != expected:
        raise ToolError(f"Lines {start}..{end} do not match; nothing was written. " + show(expected, actual)
                        + "\nCurrent lines:\n" + numbered(lines, start - CONTEXT, end + CONTEXT))
    new = str(args["new_text"]).replace("\r\n", "\n")
    new_lines = new.split("\n") if new != "" else []
    if new.endswith("\n"):
        new_lines = new_lines[:-1]
    result = lines[:start - 1] + new_lines + lines[end:]
    nl = newline_of(text)
    out = nl.join(result)
    if text.endswith(("\n", "\r")) and result:
        out += nl
    write_text(path, out)
    last = start + len(new_lines) - 1
    return (f"Replaced lines {start}..{end} of {path} with {len(new_lines)} line(s).\n"
            + numbered(split(out), start - CONTEXT, max(last, start) + CONTEXT))


def replace_range(args: dict) -> str:
    path = resolve(args["file_path"])
    text = read_text(path)
    sl, sc = int(args["start_line"]), int(args["start_col"])
    el, ec = int(args["end_line"]), int(args["end_col"])
    a, b = offset(text, sl, sc), offset(text, el, ec)
    if b < a:
        raise ToolError(f"The end {el}:{ec} comes before the start {sl}:{sc}.")
    actual = text[a:b]
    expected = str(args["expected_text"])
    if actual.replace("\r\n", "\n") != expected.replace("\r\n", "\n"):
        raise ToolError(f"Range {sl}:{sc}..{el}:{ec} does not match; nothing was written. "
                        + show(expected, actual) + "\nCurrent lines:\n"
                        + numbered(split(text), sl - CONTEXT, el + CONTEXT))
    new = str(args["new_text"]).replace("\r\n", "\n")
    if newline_of(text) == "\r\n":
        new = new.replace("\n", "\r\n")
    out = text[:a] + new + text[b:]
    write_text(path, out)
    last = sl + new.count("\n")
    return (f"Replaced {sl}:{sc}..{el}:{ec} in {path}.\n"
            + numbered(split(out), sl - CONTEXT, last + CONTEXT))


def begin_task(args: dict) -> str:
    project = project_of(args)
    with Session(project) as s:
        if not s.eng.repo_root(project):
            raise ToolError(f"{project} is not in a git repository; begin_task needs git to measure changes.")
        s.eng.on_prompt(s.event())
        turn = s.eng.load_state(s.id)["turn"]
    if not turn:
        raise ToolError("Could not snapshot the working tree.")
    return (f"Baseline recorded for {turn['root']} (tree {turn['base'][:12]}). "
            "Call review_changes before you finish.")


def check_command(args: dict) -> str:
    project = project_of(args)
    refusal, why, _ = engine().bash_risks(str(args["command"]), project)
    if refusal:
        return refusal + " Do not run it."
    if why:
        return (why + " Before running it, argue it out: does the task require it, what depends on it, "
                "how would it be undone, and is there a smaller command?")
    return "No risks found."


def check_edit(args: dict) -> str:
    eng = engine()
    project = project_of(args)
    path = resolve(args["file_path"])
    old, new = str(args["old_text"]), str(args["new_text"])
    notes = []
    reason = eng.protected_reason(path, project)
    if reason:
        notes.append(reason)
    removed, added = eng.line_changes(old, new)
    echo = eng.echoes(removed, added)
    if echo:
        notes.append(f"The edit removes {len(echo)} line(s) and adds the same text back: {eng.preview(echo)}. "
                     "Narrow it to the lines that change.")
    total = len(old.splitlines())
    same, changed = eng.unchanged_context(old, new)
    if total >= eng.OVERSIZE_MIN_LINES and same > max(4, 3 * max(changed, 1)):
        notes.append(f"The old text has {total} lines but only {changed} change. Use replace_lines or "
                     "replace_range on the exact lines.")
    return " ".join(notes) if notes else "No risks found."


def review_changes(args: dict) -> str:
    project = project_of(args)
    with Session(project) as s:
        state = s.eng.load_state(s.id)
        if not state.get("turn"):
            raise ToolError("No baseline. Call begin_task at the start of the task.")
        s.eng.on_post_tool(s.event())
        state = s.eng.load_state(s.id)
        root = state["turn"]["root"]
        tree = s.eng.tree_snapshot(root)
        if not tree:
            raise ToolError("Could not snapshot the working tree.")
        signals, files, added, removed = s.eng.turn_signals(state, root, tree)
        summary = f"{len(files)} file{'s' if len(files) != 1 else ''}, +{added} -{removed}"
        s.eng.log_event(s.id, "review" if signals else "turn", "; ".join(signals) or summary, root)
        if args.get("finish"):
            state["turn"] = None
            s.eng.save_state(s.id, state)
    if signals:
        return ("Review: " + summary + ". Flagged: " + "; ".join(signals) + ". For each item, name the part of "
                "the task that needs it or revert it.")
    return "Review: " + summary + ". Nothing flagged."


HANDLERS = {"read_range": read_range, "replace_lines": replace_lines, "replace_range": replace_range,
            "begin_task": begin_task, "check_command": check_command, "check_edit": check_edit,
            "review_changes": review_changes}


# ---------- protocol ----------

def respond(msg_id, result=None, error=None) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def handle(msg: dict) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if msg_id is None:
        return  # notification
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or DEFAULT_PROTOCOL
        respond(msg_id, {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": SERVER,
                         "instructions": "Line and column edits guarded by the current text. Call read_range "
                                         "for positions, then replace_lines or replace_range."})
    elif method == "ping":
        respond(msg_id, {})
    elif method == "tools/list":
        respond(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        handler = HANDLERS.get(name)
        if not handler:
            respond(msg_id, error={"code": -32602, "message": f"Unknown tool: {name}"})
            return
        try:
            text, is_error = handler(params.get("arguments") or {}), False
        except ToolError as exc:
            text, is_error = str(exc), True
        except (KeyError, ValueError, TypeError) as exc:
            text, is_error = f"Bad arguments: {exc}", True
        except OSError as exc:
            text, is_error = f"File error: {exc}", True
        respond(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    else:
        respond(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            respond(None, error={"code": -32700, "message": "Parse error"})
            continue
        for item in msg if isinstance(msg, list) else [msg]:
            handle(item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
