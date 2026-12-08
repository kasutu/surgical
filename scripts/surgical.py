#!/usr/bin/env python3
"""Install Surgical's hooks and MCP server into coding agents.

  python3 scripts/surgical.py status
  python3 scripts/surgical.py install [AGENT ...]     default: every agent found on this machine
  python3 scripts/surgical.py uninstall [AGENT ...]

Agents: claude, codex, gemini, cursor, copilot, devin (Devin Desktop, formerly Windsurf).

Everything goes into user-level config, so it applies to every project. Each
file is backed up once to <file>.surgical-bak before its first change, and
only Surgical's own entries are added or removed. Other settings stay as
they are.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = HERE / "surgical-hook.py"
MCP = HERE / "surgical-mcp.py"
ROOT = HERE.parent
HOME = Path.home()
PY = "python3"
MARK = "surgical-hook.py"
AGENTS = ("claude", "codex", "gemini", "cursor", "copilot", "devin")


def cmd(agent: str) -> str:
    return f'{PY} "{HOOK}" --agent {agent}'


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or HOME / ".codex")


def copilot_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or HOME / ".copilot")


def devin_config() -> Path:
    base = Path(os.environ.get("APPDATA")) if os.name == "nt" and os.environ.get("APPDATA") else HOME / ".config"
    return base / "devin" / "config.json"


# ---------- files ----------

def backup(path: Path) -> None:
    bak = path.with_name(path.name + ".surgical-bak")
    if path.exists() and not bak.exists():
        shutil.copy2(path, bak)


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not plain JSON ({exc}); edit it by hand or remove comments first.")
    if not isinstance(data, dict):
        raise SystemExit(f"{path} does not hold a JSON object.")
    return data


def write_json(path: Path, data: dict) -> None:
    backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def ours(entry) -> bool:
    return MARK in json.dumps(entry)


def strip_hooks(hooks: dict) -> dict:
    """Drop Surgical's entries from an event -> [entries] map; keep everything else."""
    out = {}
    for event, entries in hooks.items():
        kept = [e for e in entries if not ours(e)] if isinstance(entries, list) else entries
        if kept:
            out[event] = kept
    return out


def merge_hooks(hooks: dict, add: dict) -> dict:
    hooks = strip_hooks(hooks)
    for event, entries in add.items():
        hooks.setdefault(event, []).extend(entries)
    return hooks


# ---------- per agent ----------

TOOL_MATCH = {
    "codex": "^(Bash|apply_patch|Edit|Write|.*replace_(range|lines))$",
    "gemini": "run_shell_command|write_file|replace|.*replace_(range|lines)",
    "copilot": "bash|powershell|edit|create|.*replace_(range|lines)",
    "devin": "exec|edit|write|create|apply_patch|.*replace_(range|lines)",
}


def claude_style(agent: str, events: dict[str, bool], timeout_key: str = "timeout", timeout: int = 30) -> dict:
    """Claude-shaped hook map: {event: [{matcher?, hooks: [command]}]}."""
    out = {}
    for event, tools in events.items():
        entry = {"hooks": [{"type": "command", "command": cmd(agent), timeout_key: timeout}]}
        if tools:
            entry = {"matcher": TOOL_MATCH[agent], **entry}
        out[event] = [entry]
    return out


def install_codex() -> list[str]:
    path = codex_home() / "hooks.json"
    data = read_json(path)
    data["hooks"] = merge_hooks(data.get("hooks", {}), claude_style("codex", {
        "SessionStart": False, "UserPromptSubmit": False, "PreToolUse": True, "PostToolUse": True, "Stop": False}))
    write_json(path, data)
    toml = codex_home() / "config.toml"
    text = toml.read_text(encoding="utf-8") if toml.exists() else ""
    notes = [f"hooks: {path}"]
    if "[mcp_servers.surgical]" not in text:
        backup(toml)
        toml.parent.mkdir(parents=True, exist_ok=True)
        block = f'\n[mcp_servers.surgical]\ncommand = "{PY}"\nargs = [{json.dumps(str(MCP))}]\n'
        toml.write_text(text.rstrip("\n") + ("\n" if text else "") + block, encoding="utf-8")
    notes.append(f"mcp: {toml}")
    notes.append("run /hooks in Codex once to review and trust the new hooks")
    return notes


def uninstall_codex() -> list[str]:
    path = codex_home() / "hooks.json"
    if path.exists():
        data = read_json(path)
        data["hooks"] = strip_hooks(data.get("hooks", {}))
        write_json(path, data)
    toml = codex_home() / "config.toml"
    if toml.exists():
        lines, out, skip = toml.read_text(encoding="utf-8").splitlines(), [], False
        for line in lines:
            if line.strip().startswith("["):
                skip = line.strip() == "[mcp_servers.surgical]"
            if not skip:
                out.append(line)
        backup(toml)
        toml.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    return [str(path), str(toml)]


def install_gemini() -> list[str]:
    path = HOME / ".gemini" / "settings.json"
    data = read_json(path)
    hooks = claude_style("gemini", {"SessionStart": False, "BeforeAgent": False, "BeforeTool": True,
                                    "AfterTool": True, "AfterAgent": False}, timeout=30000)
    for entries in hooks.values():
        entries[0]["hooks"][0]["name"] = "surgical"
    data["hooks"] = merge_hooks(data.get("hooks", {}), hooks)
    data.setdefault("mcpServers", {})["surgical"] = {"command": PY, "args": [str(MCP)]}
    write_json(path, data)
    return [f"hooks and mcp: {path}", "run /hooks in Gemini CLI to confirm they are enabled"]


def uninstall_gemini() -> list[str]:
    path = HOME / ".gemini" / "settings.json"
    if path.exists():
        data = read_json(path)
        data["hooks"] = strip_hooks(data.get("hooks", {}))
        (data.get("mcpServers") or {}).pop("surgical", None)
        write_json(path, data)
    return [str(path)]


def install_cursor() -> list[str]:
    path = HOME / ".cursor" / "hooks.json"
    data = read_json(path)
    data.setdefault("version", 1)
    c = cmd("cursor")
    add = {
        "sessionStart": [{"command": c}],
        "beforeSubmitPrompt": [{"command": c}],
        "beforeShellExecution": [{"command": c}],
        "preToolUse": [{"command": c, "matcher": "Write|Delete|MCP:.*"}],
        "afterFileEdit": [{"command": c}],
        "postToolUse": [{"command": c, "matcher": "Shell|Write|Delete|MCP:.*"}],
        "stop": [{"command": c, "loop_limit": 1}],
    }
    data["hooks"] = merge_hooks(data.get("hooks", {}), add)
    write_json(path, data)
    mcp = HOME / ".cursor" / "mcp.json"
    m = read_json(mcp)
    m.setdefault("mcpServers", {})["surgical"] = {"command": PY, "args": [str(MCP)]}
    write_json(mcp, m)
    return [f"hooks: {path}", f"mcp: {mcp}"]


def uninstall_cursor() -> list[str]:
    path, mcp = HOME / ".cursor" / "hooks.json", HOME / ".cursor" / "mcp.json"
    if path.exists():
        data = read_json(path)
        data["hooks"] = strip_hooks(data.get("hooks", {}))
        write_json(path, data)
    if mcp.exists():
        m = read_json(mcp)
        (m.get("mcpServers") or {}).pop("surgical", None)
        write_json(mcp, m)
    return [str(path), str(mcp)]


def install_copilot() -> list[str]:
    path = copilot_home() / "hooks" / "surgical.json"
    c = cmd("copilot")
    entry = lambda matcher=None: ({"type": "command", "bash": c, "timeoutSec": 30}
                                  | ({"matcher": matcher} if matcher else {}))
    write_json(path, {"version": 1, "hooks": {
        "sessionStart": [entry()], "userPromptSubmitted": [entry()],
        "preToolUse": [entry(TOOL_MATCH["copilot"])], "postToolUse": [entry(TOOL_MATCH["copilot"])],
        "agentStop": [entry()]}})
    mcp = copilot_home() / "mcp-config.json"
    m = read_json(mcp)
    m.setdefault("mcpServers", {})["surgical"] = {"type": "local", "command": PY, "args": [str(MCP)], "tools": ["*"]}
    write_json(mcp, m)
    return [f"hooks: {path}", f"mcp: {mcp}"]


def uninstall_copilot() -> list[str]:
    path, mcp = copilot_home() / "hooks" / "surgical.json", copilot_home() / "mcp-config.json"
    if path.exists():
        backup(path)
        path.unlink()
    if mcp.exists():
        m = read_json(mcp)
        (m.get("mcpServers") or {}).pop("surgical", None)
        write_json(mcp, m)
    return [str(path), str(mcp)]


def install_devin() -> list[str]:
    path = devin_config()
    data = read_json(path)
    data["hooks"] = merge_hooks(data.get("hooks", {}), claude_style("devin", {
        "SessionStart": False, "UserPromptSubmit": False, "PreToolUse": True, "PostToolUse": True, "Stop": False}))
    write_json(path, data)
    return [f"hooks: {path}",
            f"mcp: add a server named surgical running `{PY} {MCP}` in Devin Desktop's MCP settings"]


def uninstall_devin() -> list[str]:
    path = devin_config()
    if path.exists():
        data = read_json(path)
        data["hooks"] = strip_hooks(data.get("hooks", {}))
        write_json(path, data)
    return [str(path)]


def install_claude() -> list[str]:
    if not shutil.which("claude"):
        return ["claude not on PATH; run: claude plugin marketplace add kasutu/surgical && "
                "claude plugin install surgical@surgical --scope user"]
    for args in (["plugin", "marketplace", "add", str(ROOT)], ["plugin", "install", "surgical@surgical", "--scope", "user"]):
        subprocess.run(["claude", *args], capture_output=True, text=True)
    return ["plugin surgical@surgical (user scope); restart Claude Code"]


def uninstall_claude() -> list[str]:
    if shutil.which("claude"):
        subprocess.run(["claude", "plugin", "uninstall", "surgical@surgical", "--scope", "user"],
                       capture_output=True, text=True)
    return ["plugin surgical@surgical removed"]


# ---------- detect and status ----------

def detected() -> dict[str, bool]:
    return {
        "claude": bool(shutil.which("claude")) or (HOME / ".claude").is_dir(),
        "codex": bool(shutil.which("codex")) or codex_home().is_dir(),
        "gemini": bool(shutil.which("gemini")) or (HOME / ".gemini").is_dir(),
        "cursor": bool(shutil.which("cursor")) or (HOME / ".cursor").is_dir(),
        "copilot": bool(shutil.which("copilot")) or copilot_home().is_dir(),
        "devin": devin_config().parent.is_dir(),
    }


def installed() -> dict[str, bool]:
    def has(path: Path) -> bool:
        return path.exists() and MARK in path.read_text(encoding="utf-8", errors="replace")
    claude = False
    plugins = HOME / ".claude" / "plugins" / "installed_plugins.json"
    if plugins.exists():
        claude = "surgical@surgical" in plugins.read_text(encoding="utf-8", errors="replace")
    return {
        "claude": claude,
        "codex": has(codex_home() / "hooks.json"),
        "gemini": has(HOME / ".gemini" / "settings.json"),
        "cursor": has(HOME / ".cursor" / "hooks.json"),
        "copilot": has(copilot_home() / "hooks" / "surgical.json"),
        "devin": has(devin_config()),
    }


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(__doc__.strip())
        return 0
    action, names = argv[0], argv[1:]
    unknown = [n for n in names if n not in AGENTS]
    if unknown:
        print(f"unknown agent(s): {', '.join(unknown)}; choose from {', '.join(AGENTS)}", file=sys.stderr)
        return 2
    if action == "status":
        found, done = detected(), installed()
        for agent in AGENTS:
            print(f"{agent:8} found={'yes' if found[agent] else 'no ':3}  installed={'yes' if done[agent] else 'no'}")
        return 0
    if action not in {"install", "uninstall"}:
        print(f"unknown command {action!r}; use status, install or uninstall", file=sys.stderr)
        return 2
    if not names:
        names = [a for a, ok in (detected() if action == "install" else installed()).items() if ok]
    funcs = globals()
    for agent in names:
        notes = funcs[f"{action}_{agent}"]()
        print(f"{action}ed {agent}:" if action == "install" else f"uninstalled {agent}:")
        for note in notes:
            print(f"  {note}")
    if action == "install":
        print("Agents without hooks (Aider, Cline, Zed, Amp, ...): register the MCP server "
              f"`{PY} {MCP}` and copy templates/AGENTS.md into the project.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
