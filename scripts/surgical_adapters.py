"""Translate hook events between coding agents and Surgical's internal shape.

The engine in surgical-hook.py speaks Claude Code's hook format. Each adapter
turns an agent's stdin event into one or more Claude-shaped events, and turns
the engine's Claude-shaped answer back into what that agent expects.

Supported agents: claude, codex, gemini, cursor, copilot, devin (also used
for Windsurf, whose Cascade hooks now ship as Devin Desktop).
"""

from __future__ import annotations

import json
import os
import re

AGENTS = ("claude", "codex", "gemini", "cursor", "copilot", "devin")

EVENTS = {
    # agent event name -> internal (Claude) event name
    "SessionStart": "SessionStart", "sessionStart": "SessionStart",
    "UserPromptSubmit": "UserPromptSubmit", "userPromptSubmitted": "UserPromptSubmit",
    "BeforeAgent": "UserPromptSubmit", "beforeSubmitPrompt": "UserPromptSubmit",
    "PreToolUse": "PreToolUse", "preToolUse": "PreToolUse", "BeforeTool": "PreToolUse",
    "beforeShellExecution": "PreToolUse", "beforeMCPExecution": "PreToolUse",
    "PostToolUse": "PostToolUse", "postToolUse": "PostToolUse", "AfterTool": "PostToolUse",
    "afterFileEdit": "PostToolUse", "afterShellExecution": "PostToolUse", "afterMCPExecution": "PostToolUse",
    "Stop": "Stop", "stop": "Stop", "agentStop": "Stop", "AfterAgent": "Stop",
}

SHELL = {"bash", "powershell", "shell", "exec", "run_shell_command", "local_shell", "terminal",
         "run_terminal_cmd", "execute_command"}
EDIT = {"edit", "replace", "str_replace", "str_replace_editor", "edit_file", "search_replace", "multiedit",
        "multi_edit"}
WRITE = {"write", "create", "write_file", "create_file", "write_to_file"}
PATCH = {"apply_patch", "patch"}

PATH_KEYS = ("file_path", "path", "filePath", "notebook_path", "target_file", "filename", "file")
OLD_KEYS = ("old_string", "old_str", "oldString", "old_text", "search")
NEW_KEYS = ("new_string", "new_str", "newString", "new_text", "replace")
CONTENT_KEYS = ("content", "contents", "file_text", "text", "code")
COMMAND_KEYS = ("command", "cmd", "commandLine", "script")


def first(d: dict, keys: tuple[str, ...]):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {"command": value}
        except json.JSONDecodeError:
            return {"command": value}
    return {}


def project_root(raw: dict) -> str:
    roots = raw.get("workspace_roots") or []
    for value in (raw.get("cwd"), roots[0] if roots else None, os.environ.get("CLAUDE_PROJECT_DIR"),
                  os.environ.get("CURSOR_PROJECT_DIR"), os.environ.get("GEMINI_PROJECT_DIR"),
                  os.environ.get("DEVIN_PROJECT_DIR"), os.getcwd()):
        if value:
            return str(value)
    return os.getcwd()


# ---------- apply_patch ----------

def parse_patch(text: str) -> list[dict]:
    """Codex apply_patch format: one Edit-shaped change per file.

    old_string and new_string keep hunk order with context lines on both
    sides, so the engine's echo and oversize checks work on them."""
    files, cur = [], None
    for line in text.splitlines():
        m = re.match(r"\*\*\* (Update|Add|Delete) File: (.+)$", line)
        if m:
            cur = {"op": m.group(1), "path": m.group(2).strip(), "old": [], "new": []}
            files.append(cur)
            continue
        if cur is None or line.startswith(("*** ", "@@")):
            continue
        if line.startswith("+"):
            cur["new"].append(line[1:])
        elif line.startswith("-"):
            cur["old"].append(line[1:])
        elif line.startswith(" "):
            cur["old"].append(line[1:])
            cur["new"].append(line[1:])
    return files


def patch_text(tool_input: dict) -> str:
    value = first(tool_input, ("patch", "input", "command"))
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and "*** Begin Patch" in v), " ".join(map(str, value)))
    return str(value or "")


# ---------- normalize ----------

def canonical_tool(name: str, tool_input: dict, root: str) -> list[tuple[str, dict]]:
    low = name.lower().split(":")[-1]
    if re.search(r"(replace_range|replace_lines)$", name):
        return [(name, tool_input)]
    if low in SHELL:
        cmd = first(tool_input, COMMAND_KEYS)
        if isinstance(cmd, list):
            cmd = " ".join(map(str, cmd[2:] if cmd[:2] in (["bash", "-lc"], ["bash", "-c"]) else cmd))
        return [("Bash", {"command": str(cmd or "")})]
    if low in PATCH:
        out = []
        for f in parse_patch(patch_text(tool_input)):
            path = f["path"] if os.path.isabs(f["path"]) else os.path.join(root, f["path"])
            if f["op"] == "Add":
                out.append(("Write", {"file_path": path, "content": "\n".join(f["new"]) + "\n"}))
            elif f["op"] == "Delete":
                out.append(("Bash", {"command": f"rm {path}"}))
            else:
                out.append(("Edit", {"file_path": path, "old_string": "\n".join(f["old"]),
                                     "new_string": "\n".join(f["new"])}))
        return out
    path = first(tool_input, PATH_KEYS)
    if path and not os.path.isabs(str(path)):
        path = os.path.join(root, str(path))
    if low in EDIT:
        edits = tool_input.get("edits")
        if isinstance(edits, list):
            return [("MultiEdit", {"file_path": path, "edits": [
                {"old_string": str(first(e, OLD_KEYS) or ""), "new_string": str(first(e, NEW_KEYS) or "")}
                for e in edits if isinstance(e, dict)]})]
        return [("Edit", {"file_path": path, "old_string": str(first(tool_input, OLD_KEYS) or ""),
                          "new_string": str(first(tool_input, NEW_KEYS) or "")})]
    if low in WRITE:
        return [("Write", {"file_path": path, "content": str(first(tool_input, CONTENT_KEYS) or "")})]
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"):
        return [(name, tool_input)]
    return [(name, tool_input)]


def normalize(raw: dict, agent: str) -> list[dict]:
    """Return Claude-shaped events. Usually one; an apply_patch over several files gives several."""
    if agent == "claude":
        return [raw]
    agent_event = raw.get("hook_event_name") or raw.get("hookEventName") or raw.get("event") or ""
    name = EVENTS.get(agent_event, agent_event)
    root = project_root(raw)
    base = {
        "hook_event_name": name,
        "session_id": str(raw.get("session_id") or raw.get("sessionId") or raw.get("conversation_id")
                          or raw.get("conversationId") or "default"),
        "cwd": root,
        "stop_hook_active": bool(raw.get("stop_hook_active") or raw.get("stopHookActive")
                                 or (raw.get("loop_count") or 0) > 0),
        "_agent_event": agent_event,
    }
    if name not in ("PreToolUse", "PostToolUse"):
        return [base]

    if agent_event in ("beforeShellExecution", "afterShellExecution"):
        tool, tool_input = "Bash", {"command": str(raw.get("command") or "")}
        return [{**base, "tool_name": tool, "tool_input": tool_input}]
    if agent_event == "afterFileEdit":
        return [{**base, "tool_name": "Edit", "tool_input": {"file_path": raw.get("file_path")}}]
    tool = str(raw.get("tool_name") or raw.get("toolName") or "")
    tool_input = as_dict(raw.get("tool_input") if "tool_input" in raw else raw.get("toolArgs"))
    if agent_event in ("beforeMCPExecution", "afterMCPExecution"):
        tool = str(raw.get("tool_name") or tool)
        tool_input = as_dict(raw.get("tool_input") or tool_input)
    return [{**base, "tool_name": t, "tool_input": i} for t, i in canonical_tool(tool, tool_input, root)] or [base]


# ---------- render ----------

def classify(out: dict | None) -> tuple[str, str]:
    """Reduce the engine's Claude-shaped output to (kind, text)."""
    if not out:
        return "none", ""
    hso = out.get("hookSpecificOutput") or {}
    if hso.get("permissionDecision") == "deny":
        return "deny", hso.get("permissionDecisionReason", "")
    if "additionalContext" in hso:
        return "context", hso["additionalContext"]
    if out.get("decision") == "block":
        return "continue", out.get("reason", "")
    if "systemMessage" in out:
        return "info", out["systemMessage"]
    return "none", ""


def render(out: dict | None, agent: str, event: dict) -> tuple[str, int]:
    """Return (stdout, exit code) for the agent."""
    if agent == "claude":
        return (json.dumps(out) if out else ""), 0
    kind, text = classify(out)
    name = event.get("hook_event_name", "")
    agent_event = event.get("_agent_event", name)

    if agent == "cursor":
        if agent_event == "beforeSubmitPrompt":
            return json.dumps({"continue": True}), 0
        if kind == "context":
            return json.dumps({"additional_context": text}), 0
        if kind == "deny":
            return json.dumps({"permission": "deny", "agent_message": text,
                               "user_message": "Surgical sent this action back to the agent to reconsider."}), 0
        if kind == "continue":
            return json.dumps({"followup_message": text}), 0
        if agent_event in ("beforeShellExecution", "preToolUse", "beforeMCPExecution"):
            return json.dumps({"permission": "allow"}), 0
        return "", 0

    if agent == "gemini":
        if kind == "context":
            return json.dumps({"hookSpecificOutput": {"hookEventName": agent_event, "additionalContext": text}}), 0
        if kind in ("deny", "continue"):
            return json.dumps({"decision": "deny", "reason": text}), 0
        if kind == "info":
            return json.dumps({"systemMessage": text}), 0
        return "", 0

    if agent == "copilot":
        if kind == "context":
            return json.dumps({"additionalContext": text}), 0
        if kind == "deny":
            return json.dumps({"permissionDecision": "deny", "permissionDecisionReason": text}), 0
        if kind == "continue":
            return json.dumps({"decision": "block", "reason": text}), 0
        return "", 0

    if agent == "codex":
        if kind == "context":
            return json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}), 0
        if kind == "deny":
            return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                      "permissionDecisionReason": text}}), 0
        if kind == "continue":
            return json.dumps({"decision": "block", "reason": text}), 0
        return "", 0

    if agent == "devin":
        if kind == "context":
            return json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}), 0
        if kind in ("deny", "continue"):
            return json.dumps({"decision": "block", "reason": text}), 0
        return "", 0

    return "", 0
