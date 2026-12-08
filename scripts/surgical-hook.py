#!/usr/bin/env python3
"""Surgical: keep coding agents to minimal, scoped edits in Claude Code.

hooks/hooks.json runs this script on five events. It reads the event as JSON
on stdin, always exits 0, and writes decisions as JSON on stdout.

No hook asks the user anything. A risky or wasteful action is sent back to
the agent once with a challenge. The agent argues the case with itself and
retries if the action still holds up; the retry goes through.

Changes are measured on the working tree, not per tool, so edits made
through Bash (sed -i, printf >, scripts) count the same as Edit and Write.
Snapshots are git tree objects built with a temporary index; the real index
and the files are never touched. Projects outside git get the rules and the
pre-action checks but no turn measurement.

- SessionStart: add the scope rules to the agent's context.
- UserPromptSubmit: snapshot the working tree as the turn's baseline.
- PreToolUse, edits: challenge the first write to a protected path, and any
  edit that removes lines only to add the same lines back.
- PreToolUse, Bash: challenge destructive git, recursive deletes,
  destructive SQL, dependency changes, deploy or publish commands, and
  writes to protected files. A recursive delete of / or ~ is always refused.
- PostToolUse: snapshot again and record lines that were removed and put
  back (or added and removed again) across tool calls.
- Stop: diff the turn. Over budget, whitespace-only line changes, moved or
  echoed lines, thrash, deleted files, or protected files changed through
  Bash start one adversarial review of the agent's own diff. Otherwise
  print a one-line summary.

State lives in SQLite at $CLAUDE_PLUGIN_DATA/surgical.db (WAL mode). Each
hook run is one IMMEDIATE transaction, so parallel tool calls queue instead
of overwriting each other. The events table keeps every challenge, review,
and turn summary.

Environment:
  SURGICAL_HOOK=off         turn every hook off
  SURGICAL_MAX_FILES=8      files one turn may change before review
  SURGICAL_MAX_LINES=300    lines one turn may add or remove before review
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import time
import sys
import tempfile
from collections import Counter
from pathlib import Path

RULES = """Surgical mode is on. When you change code:
- Make the smallest change that achieves the goal. Every changed line traces to the request. No drive-by refactors, renames, reformatting, or comment rewrites. Report unrelated problems instead of fixing them.
- Never remove a line only to add it back. Edit the lines that change and leave the rest in place.
- Target the exact lines. Keep Edit's old_string to the changed lines plus only enough context to be unique. When you know the position, use the surgical MCP tools (load them with ToolSearch "select:mcp__plugin_surgical_surgical__read_range,mcp__plugin_surgical_surgical__replace_lines,mcp__plugin_surgical_surgical__replace_range"): read_range for line numbers, then replace_lines for whole lines or replace_range for part of a line (line:column).
- Reproduce the problem first. If it is not present, say so and change nothing.
- Before changing a function, type, schema, config key, env var, or public API, find its callers (Serena's find_referencing_symbols if it is available, else LSP find-references or grep) and state what else will behave differently.
- High-impact actions: deleting files, changing schemas or migrations, changing dependencies, editing CI or deploy config, rewriting git history, touching a remote or shared environment. Before one, argue it out with yourself: is it required, what depends on it, how is it undone? Do it if it holds up; otherwise skip it and list it in your report.
- Before you finish, re-read your diff and drop anything the task did not need. Report the files changed, what you verified (with output), what you did not verify, and any side effects."""

CHALLENGE = (
    "Surgical challenge (from a hook, not the user; nobody is waiting on an answer). {why} "
    "Argue it out with yourself before going on: Does the task require this? What else depends "
    "on it or changes because of it? Can it be undone, and how? Is there a smaller action that "
    "does the job? If it is still needed, state your reason in one line and retry the exact same "
    "action; the retry will go through. If not, drop it or narrow it, and list it in your final report."
)

EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
MCP_EDIT = re.compile(r"(replace_range|replace_lines)$")
OVERSIZE_MIN_LINES = 8   # old_string shorter than this is never called oversized


def is_edit_tool(tool: str) -> bool:
    return tool in EDIT_TOOLS or bool(MCP_EDIT.search(tool))

LOCKFILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "Cargo.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock",
    "go.sum", "composer.lock", "Podfile.lock", "pubspec.lock", "flake.lock",
}
MANIFESTS = {
    "package.json", "Cargo.toml", "pyproject.toml", "go.mod", "Gemfile",
    "Pipfile", "pubspec.yaml", "composer.json", "build.gradle", "build.gradle.kts",
}
DEPLOY_FILES = {
    "Dockerfile", "fly.toml", "vercel.json", "netlify.toml", "wrangler.toml",
    "railway.json", "railway.toml", "eas.json", "Procfile", ".gitlab-ci.yml",
    "azure-pipelines.yml", "Jenkinsfile", "bitbucket-pipelines.yml",
}
CI_DIRS = (".github/workflows/", ".circleci/", ".buildkite/")
MIGRATION_DIRS = {"migrations", "migration", "migrate"}
TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs", "e2e"}
TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.\w+$|\.(test|spec)\.\w+$|Tests?\.\w+$)")
ENV_NAME = re.compile(r"^\.env(\..+)?$")
ENV_SAFE = (".example", ".sample", ".template", ".dist")

REGENERABLE = {
    "node_modules", "dist", "build", "target", ".next", ".expo", ".turbo",
    "coverage", "__pycache__", ".pytest_cache", ".cache", "out", ".parcel-cache",
    ".svelte-kit", ".nuxt", ".dart_tool",
}

SEG = r"[^\n;&|]*"
BASH_RISKS = [
    (rf"\bgit\s+push\b{SEG}(\s--force\b|\s--force-with-lease\b|\s-f\b|\s\+\S)", "force-pushes, which rewrites remote history"),
    (rf"\bgit\s+reset\b{SEG}\s--hard\b", "runs git reset --hard, which discards uncommitted work"),
    (rf"\bgit\s+clean\b{SEG}\s-[a-zA-Z]*f", "runs git clean, which deletes untracked files"),
    (rf"\bgit\s+(checkout|restore)\b{SEG}\s(--\s+)?\.(?=\s|$)", "discards working-tree changes"),
    (rf"\bgit\s+branch\b{SEG}\s-D\b", "deletes a branch"),
    (r"\bgit\s+stash\s+(drop|clear)\b", "deletes stashed work"),
    (r"\bgit\s+(rebase|filter-branch|filter-repo)\b", "rewrites git history"),
    (r"--no-verify\b", "skips the repo's git hooks"),
    (r"(?i)\b(drop\s+(table|database|schema|view|index|column)|truncate\s+(table\s+)?\w)", "runs destructive SQL"),
    (r"(?i)\bdelete\s+from\s+\w+(?![^;\n]*\bwhere\b)", "runs DELETE without WHERE"),
    (r"\bkubectl\s+(apply|delete|replace|patch|scale|rollout|edit)\b", "changes a cluster"),
    (r"\bterraform\s+(apply|destroy|import|state\s+rm)\b", "changes infrastructure"),
    (r"\bpulumi\s+(up|destroy)\b", "changes infrastructure"),
    (r"\bhelm\s+(install|upgrade|uninstall|rollback)\b", "changes a cluster"),
    (rf"\bvercel\b{SEG}(\s--prod\b|\sdeploy\b|\srm\b)", "deploys or removes a deployment"),
    (r"\bnetlify\s+deploy\b", "deploys"),
    (r"\bfly(ctl)?\s+(deploy|destroy|apps\s+destroy)\b", "deploys or destroys an app"),
    (r"\brailway\s+(up|down|delete)\b", "deploys or deletes"),
    (r"\bwrangler\s+(deploy|publish|delete)\b", "deploys or deletes a worker"),
    (r"\bfirebase\s+deploy\b", "deploys"),
    (r"\beas\s+(build|submit|update)\b", "starts a remote build or release"),
    (r"\bgh\s+(pr\s+merge|release\s+create|repo\s+delete)\b", "changes the GitHub repo"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\bcargo\s+publish\b|\btwine\s+upload\b", "publishes a package"),
    (r"\bdocker\s+push\b", "pushes an image"),
    (r"\baws\s+\S+\s+(delete|rm|terminate|remove)\S*", "deletes cloud resources"),
    (rf"\bgcloud\b{SEG}\s(delete|deploy)\b", "changes cloud resources"),
    (r"\bcargo\s+(add|remove|rm|update)\b", "changes Rust dependencies"),
    (r"\b(uv|poetry|pdm|rye)\s+(add|remove|update)\b", "changes Python dependencies"),
    (r"\bgo\s+get\b", "changes Go dependencies"),
    (r"\bnpx\s+expo\s+install\s+\S", "adds an Expo package"),
    (r"\b(flutter|dart)\s+pub\s+(add|remove|upgrade)\b", "changes Dart dependencies"),
    (r"\bbundle\s+(add|update|remove)\b|\bgem\s+install\b", "changes Ruby dependencies"),
    (r"\bcomposer\s+(require|remove|update)\b", "changes PHP dependencies"),
]
BASH_WRITE = re.compile(r">|\bsed\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*i|\btee\b|\bmv\b|\bcp\b|\bperl\s+-[a-zA-Z]*i|\btruncate\b|\brm\b|\bpython3?\b|\bnode\b")

JS_PM = {"npm", "pnpm", "yarn", "bun"}
JS_ADD = {"i", "install", "add"}
JS_CHANGE = {"remove", "rm", "uninstall", "un", "update", "up", "upgrade"}


# ---------- io and state ----------

OUT: list[dict] = []


def emit(payload: dict) -> int:
    """Collect the engine's answer; main() renders it for the calling agent."""
    OUT.append(payload)
    return 0


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def data_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PLUGIN_DATA") or tempfile.gettempdir())


def safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", text or "default")


SCHEMA = """
CREATE TABLE IF NOT EXISTS challenged (
    session_id TEXT NOT NULL,
    key        TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (session_id, key)
);
CREATE TABLE IF NOT EXISTS turns (
    session_id TEXT PRIMARY KEY,
    data       TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    kind       TEXT NOT NULL,
    project    TEXT,
    detail     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_session ON events (session_id, created_at);
"""

DB: sqlite3.Connection | None = None


def open_db() -> sqlite3.Connection:
    data_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir() / "surgical.db", timeout=30, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    return conn


def load_state(session_id: str) -> dict:
    keys = [r[0] for r in DB.execute("SELECT key FROM challenged WHERE session_id = ?", (session_id,))]
    row = DB.execute("SELECT data FROM turns WHERE session_id = ?", (session_id,)).fetchone()
    turn = json.loads(row[0]) if row else None
    return {"challenged": keys, "turn": turn}


def save_state(session_id: str, state: dict) -> None:
    now = time.time()
    for key in state["challenged"]:
        DB.execute("INSERT OR IGNORE INTO challenged VALUES (?, ?, ?)", (session_id, key, now))
    if state.get("turn"):
        DB.execute("INSERT OR REPLACE INTO turns VALUES (?, ?, ?)",
                   (session_id, json.dumps(state["turn"]), now))
    else:
        DB.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))


def log_event(session_id: str, kind: str, detail: str, project: str | None = None) -> None:
    DB.execute("INSERT INTO events (session_id, created_at, kind, project, detail) VALUES (?, ?, ?, ?, ?)",
               (session_id, time.time(), kind, project, detail))


def project_dir(event: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def pre_decision(decision: str, reason: str) -> int:
    return emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }})


def challenge_many(state: dict, session: str, items: list[tuple[str, str]]) -> int:
    """One challenge for every check an action trips that has not been argued yet."""
    fresh = [(k, w) for k, w in items if k not in state["challenged"]]
    if not fresh:
        return 0
    first, *rest = fresh
    why = " ".join(w for _, w in fresh)
    result = challenge(state, session, first[0], why, [k for k, _ in rest])
    return result if result is not None else 0


def challenge(state: dict, session: str, key: str, why: str, also: list[str] | None = None) -> int | None:
    """Send the action back once. Return None when it was already challenged.

    `also` holds extra keys to mark, such as the files a Bash command writes,
    so the Stop review knows those files were already argued for."""
    if key in state["challenged"]:
        return None
    state["challenged"].append(key)
    state["challenged"].extend(k for k in (also or []) if k not in state["challenged"])
    save_state(session, state)
    log_event(session, "challenge", why)
    return pre_decision("deny", CHALLENGE.format(why=why))


# ---------- line analysis ----------

def significant(line: str) -> bool:
    text = line.strip()
    return len(text) >= 4 and any(ch.isalnum() for ch in text)


def squash(line: str) -> str:
    return re.sub(r"\s+", "", line)


def line_changes(old: str, new: str) -> tuple[list[str], list[str]]:
    a, b = old.splitlines(), new.splitlines()
    removed, added = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += a[i1:i2]
        if tag in ("replace", "insert"):
            added += b[j1:j2]
    return removed, added


def echoes(removed: list[str], added: list[str]) -> list[str]:
    """Lines removed and added back with the same text (moved or retyped)."""
    rem = Counter(l.rstrip("\r") for l in removed if significant(l))
    add = Counter(l.rstrip("\r") for l in added if significant(l))
    return [l.strip() for l in (rem & add).elements()]


def whitespace_only(removed: list[str], added: list[str]) -> int:
    """Lines whose only change is whitespace."""
    exact = Counter(removed) & Counter(added)
    rem = Counter(squash(l) for l in (Counter(removed) - exact).elements() if squash(l))
    add = Counter(squash(l) for l in (Counter(added) - exact).elements() if squash(l))
    return sum((rem & add).values())


def preview(lines: list[str], limit: int = 3) -> str:
    shown = [f"`{l[:60]}`" for l in lines[:limit]]
    more = f" and {len(lines) - limit} more" if len(lines) > limit else ""
    return ", ".join(shown) + more


# ---------- git snapshots ----------

def git(root: str, *args: str, env: dict | None = None, timeout: int = 15) -> tuple[int, str]:
    try:
        proc = subprocess.run(["git", "-C", root, "--no-optional-locks", *args], capture_output=True,
                              text=True, timeout=timeout, env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return proc.returncode, proc.stdout


def repo_root(path: Path) -> str | None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if probe.is_file():
        probe = probe.parent
    code, out = git(str(probe), "rev-parse", "--show-toplevel")
    return out.strip() if code == 0 and out.strip() else None


def tree_snapshot(root: str) -> str | None:
    """Hash the whole working tree (tracked and untracked, minus ignored) into a tree object."""
    code, gitdir = git(root, "rev-parse", "--absolute-git-dir")
    if code != 0:
        return None
    index = data_dir() / f"index-{hashlib.sha1(root.encode()).hexdigest()[:12]}"
    try:
        data_dir().mkdir(parents=True, exist_ok=True)
        real = Path(gitdir.strip()) / "index"
        if real.exists():
            shutil.copy2(real, index)  # keep mtime so git still rechecks racily clean entries
        elif index.exists():
            index.unlink()
    except OSError:
        return None
    env = {"GIT_INDEX_FILE": str(index)}
    if git(root, "add", "-A", "--", ".", env=env)[0] != 0:
        return None
    code, tree = git(root, "write-tree", env=env)
    return tree.strip() if code == 0 and tree.strip() else None


def tree_diff(root: str, a: str, b: str) -> dict:
    """Per-file removed and added lines, plus deleted and added files, between two trees."""
    files: dict[str, dict] = {}
    code, status = git(root, "diff", "--no-renames", "--name-status", a, b)
    for line in status.splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            files[parts[1]] = {"status": parts[0], "removed": [], "added": [], "eof": False}
    code, out = git(root, "diff", "--no-renames", "--no-color", "--no-ext-diff", "-U0", a, b)
    current = None
    for line in out.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            if line.startswith("+++ "):
                name = line[4:]
                current = name[2:] if name.startswith("b/") else None
            elif line.startswith("--- ") and line[4:] != "/dev/null":
                current = line[6:]
            continue
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.*) b/(.*)$", line)
            current = match.group(2) if match else None
            continue
        if current is None or current not in files:
            continue
        if line.startswith("-"):
            files[current]["removed"].append(line[1:])
        elif line.startswith("+"):
            files[current]["added"].append(line[1:])
        elif line.startswith("\\"):
            files[current]["eof_marker"] = True
    for change in files.values():
        # A newline added or dropped at end of file shows as -line/+line with the same text.
        if change.pop("eof_marker", False):
            for text in (change["removed"][-1:] + change["added"][-1:]):
                if text in change["removed"] and text in change["added"]:
                    change["removed"].remove(text)
                    change["added"].remove(text)
                    change["eof"] = True
                    break
    return files


# ---------- protected paths ----------

def under(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def protected_reason(path: Path, project: Path, check_outside: bool = True) -> str | None:
    name = path.name
    parts = set(path.parts)
    posix = path.as_posix()
    if name in LOCKFILES:
        return f"{name} is a lockfile; change dependencies through the package manager."
    if name in MANIFESTS:
        return f"{name} declares dependencies or build settings."
    if ENV_NAME.match(name) and not name.endswith(ENV_SAFE):
        return f"{name} holds environment config and may hold secrets."
    if parts & MIGRATION_DIRS or "/prisma/migrations/" in posix:
        return f"{name} is a schema migration."
    if name in DEPLOY_FILES or name.startswith("docker-compose") or name.endswith(".tf") \
            or any(d in posix for d in CI_DIRS):
        return f"{name} is CI or deploy config."
    if path.exists() and (TEST_NAME.search(name) or parts & TEST_DIRS):
        return f"{name} is an existing test; do not weaken a test to make it pass."
    if check_outside:
        allowed = [project, Path.home() / ".claude", Path(tempfile.gettempdir()), Path("/tmp")]
        if not any(under(path, base) for base in allowed):
            return f"{path} is outside the project ({project})."
    return None


# ---------- edits ----------

def planned_change(tool: str, tool_input: dict, path: Path) -> tuple[str, str] | None:
    if MCP_EDIT.search(tool):
        return str(tool_input.get("expected_text", "")), str(tool_input.get("new_text", ""))
    if tool == "Edit":
        return str(tool_input.get("old_string", "")), str(tool_input.get("new_string", ""))
    if tool == "MultiEdit":
        edits = tool_input.get("edits") or []
        return ("\n".join(str(e.get("old_string", "")) for e in edits),
                "\n".join(str(e.get("new_string", "")) for e in edits))
    if tool == "Write" and path.is_file():
        try:
            return path.read_text(encoding="utf-8", errors="replace"), str(tool_input.get("content", ""))
        except OSError:
            return None
    return None


def edit_pairs(tool: str, tool_input: dict) -> list[tuple[str, str]]:
    if tool == "Edit":
        return [(str(tool_input.get("old_string", "")), str(tool_input.get("new_string", "")))]
    if tool == "MultiEdit":
        return [(str(e.get("old_string", "")), str(e.get("new_string", ""))) for e in tool_input.get("edits") or []]
    return []


def unchanged_context(old: str, new: str) -> tuple[int, int]:
    """(unchanged lines, changed lines) of old_string: the shared head and tail versus the rest."""
    a, b = old.splitlines(), new.splitlines()
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    return head + tail, len(a) - head - tail


def on_pre_edit(event: dict, tool: str) -> int:
    session = event.get("session_id", "")
    state = load_state(session)
    tool_input = event.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not raw:
        return 0
    path = Path(raw)
    pending: list[tuple[str, str]] = []

    reason = protected_reason(path, project_dir(event))
    if not path.exists() and not reason and f"edit:{path}" not in state["challenged"]:
        # A plain file the agent creates is its own work, so a later edit to it (say, a new
        # test) is not an edit to an existing test.
        state["challenged"].append(f"edit:{path}")
        save_state(session, state)
    if reason:
        pending.append((f"edit:{path}", reason))

    change = planned_change(tool, tool_input, path)
    if change:
        old, new = change
        removed, added = line_changes(old, new)
        echo = echoes(removed, added)
        digest = hashlib.sha1(f"{path}\0{old}\0{new}".encode()).hexdigest()[:16]
        if echo:
            why = (f"This edit to {path.name} removes {len(echo)} line(s) and adds the same text back: "
                   f"{preview(echo)}. Narrow the edit to the lines that actually change.")
            pending.append((f"echo:{digest}", why))
        for old_s, new_s in edit_pairs(tool, tool_input):
            total = len(old_s.splitlines())
            same, changed = unchanged_context(old_s, new_s)
            if total >= OVERSIZE_MIN_LINES and same > max(4, 3 * max(changed, 1)):
                pair = hashlib.sha1(f"{path}\0{old_s}\0{new_s}".encode()).hexdigest()[:16]
                why = (f"This edit to {path.name} sends {total} lines of old_string but changes only "
                       f"{changed}; {same} lines are unchanged context. Trim old_string to the changed lines "
                       "plus just enough context to be unique, or use mcp__plugin_surgical_surgical__replace_lines / "
                       "replace_range with the exact line and column.")
                pending.append((f"oversize:{pair}", why))
        if tool == "Write":
            old_lines = old.splitlines()
            kept = len(old_lines) - len(removed)
            if len(old_lines) >= 20 and kept / len(old_lines) >= 0.5:
                why = (f"This Write rewrites all of {path.name} but keeps {kept} of its "
                       f"{len(old_lines)} lines unchanged. Use Edit for the lines that change.")
                pending.append((f"rewrite:{digest}", why))
    return challenge_many(state, session, pending)


# ---------- bash ----------

def segments(command: str) -> list[str]:
    return [s.strip() for s in re.split(r"&&|\|\||;|\||\n", command) if s.strip()]


def tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def follow_cd(toks: list[str], base: Path) -> Path:
    """Track `cd DIR` through a chained command so relative paths resolve."""
    if len(toks) >= 2 and toks[0] in {"cd", "pushd"}:
        target = Path(os.path.expanduser(toks[1]))
        return target if target.is_absolute() else base / target
    return base


def rm_check(toks: list[str], base: Path, project: Path) -> tuple[str, str] | None:
    while toks and (toks[0] in {"sudo", "command", "env"} or "=" in toks[0]):
        toks = toks[1:]
    if not toks or toks[0] != "rm":
        return None
    args = [t for t in toks[1:] if not re.match(r"^\d*[<>]", t)]  # drop redirections such as 2>/dev/null
    flags = [t for t in args if t.startswith("-")]
    targets = [t for t in args if not t.startswith("-")]
    recursive = any(t == "--recursive" or (not t.startswith("--") and "r" in t.lower()) for t in flags)
    if not recursive:
        return None
    home = str(Path.home())
    for target in targets:
        clean = target.rstrip("/") or "/"
        if clean in {"/", "~", "$HOME", "${HOME}", home, "/*", "~/*", "*", ".", ".."}:
            return "deny", f"Surgical: rm -r on {target} would delete far more than any task needs. Refused."
    scratch = [Path("/tmp"), Path(tempfile.gettempdir())]

    def disposable(t: str) -> bool:
        path = Path(os.path.expanduser(t))
        path = path if path.is_absolute() else base / path
        if path.name in REGENERABLE:
            return True
        return not under(path, project) and any(under(path, d) and path != d for d in scratch)

    if targets and all(disposable(t) for t in targets):
        return None
    return "challenge", f"deletes {' '.join(targets) or 'files'} recursively"


def dep_check(toks: list[str]) -> str | None:
    if not toks:
        return None
    if toks[0] in JS_PM and len(toks) > 1:
        sub = toks[1]
        args = [t for t in toks[2:] if not t.startswith("-")]
        if sub in JS_ADD and args:
            return f"adds packages ({' '.join(args)})"
        if sub in JS_CHANGE:
            return f"runs {toks[0]} {sub}, which changes dependencies"
    if toks[0] in {"pip", "pip3"} or toks[:3] in (["python", "-m", "pip"], ["python3", "-m", "pip"]):
        if "uninstall" in toks:
            return "uninstalls Python packages"
        rest = toks[toks.index("install") + 1:] if "install" in toks else []
        pkgs, skip = [], False
        for t in rest:
            if skip:
                skip = False
            elif t in {"-r", "--requirement", "-e", "--editable", "-c", "--constraint"}:
                skip = True
            elif not t.startswith("-"):
                pkgs.append(t)
        if pkgs:
            return f"installs Python packages ({' '.join(pkgs)})"
    return None


def protected_writes(command: str, project: Path) -> list[tuple[Path, str]]:
    if not BASH_WRITE.search(command):
        return []
    hits = []
    base = project
    for seg in segments(command):
        base = follow_cd(tokens(seg), base)
        if not BASH_WRITE.search(seg):
            continue
        for tok in tokens(seg):
            tok = tok.lstrip(">").strip("'\"")
            if not tok or tok.startswith("-") or "/" not in tok and "." not in tok:
                continue
            path = Path(tok) if tok.startswith("/") else base / tok
            reason = protected_reason(path, project, check_outside=False)
            if reason and all(p != path for p, _ in hits):
                hits.append((path, reason))
    return hits


def bash_risks(command: str, project: Path) -> tuple[str | None, str, list[tuple[Path, str]]]:
    """(refusal, risk summary, protected writes) for a shell command. No state."""
    risks: list[str] = []
    base = project
    for seg in segments(command):
        toks = tokens(seg)
        base = follow_cd(toks, base)
        rm = rm_check(toks, base, project)
        if rm and rm[0] == "deny":
            return rm[1], "", []
        if rm:
            risks.append(rm[1])
        dep = dep_check(toks)
        if dep:
            risks.append(dep)
    for pattern, reason in BASH_RISKS:
        if re.search(pattern, command):
            risks.append(reason)
    why = ""
    if risks:
        why = "This command " + "; ".join(dict.fromkeys(risks)) + "."
    writes = protected_writes(command, project)
    if writes:
        why += (" " if why else "") + "It writes to a protected file: " + " ".join(r for _, r in writes)
    return None, why, writes


def on_pre_bash(event: dict) -> int:
    session = event.get("session_id", "")
    command = str((event.get("tool_input") or {}).get("command", ""))
    refusal, why, writes = bash_risks(command, project_dir(event))
    if refusal:
        log_event(session, "refused", command)
        return pre_decision("deny", refusal)
    if why:
        key = "bash:" + " ".join(command.split())
        also = [f"edit:{p}" for p, _ in writes]
        result = challenge(load_state(session), session, key, why, also)
        if result is not None:
            return result
    return 0


# ---------- turn tracking ----------

def on_prompt(event: dict) -> int:
    session = event.get("session_id", "")
    state = load_state(session)
    root = repo_root(project_dir(event))
    tree = tree_snapshot(root) if root else None
    state["turn"] = {"root": root, "base": tree, "prev": tree, "hist": {}, "thrash": {}} if tree else None
    save_state(session, state)
    return 0


def on_post_tool(event: dict) -> int:
    session = event.get("session_id", "")
    state = load_state(session)
    turn = state.get("turn")
    if not turn:
        return 0
    tree = tree_snapshot(turn["root"])
    if not tree or tree == turn["prev"]:
        return 0
    for name, change in tree_diff(turn["root"], turn["prev"], tree).items():
        hist = turn["hist"].setdefault(name, {"removed": {}, "added": {}})
        earlier_removed = Counter(hist["removed"])
        earlier_added = Counter(hist["added"])
        now_removed = Counter(l.strip() for l in change["removed"] if significant(l))
        now_added = Counter(l.strip() for l in change["added"] if significant(l))
        back = (now_added & earlier_removed) + (now_removed & earlier_added)
        if back:
            turn["thrash"].setdefault(name, [])
            turn["thrash"][name] = (turn["thrash"][name] + list(back.elements()))[:20]
        hist["removed"] = dict(earlier_removed + now_removed)
        hist["added"] = dict(earlier_added + now_added)
    turn["prev"] = tree
    save_state(session, state)
    return 0


def on_stop(event: dict) -> int:
    session = event.get("session_id", "")
    state = load_state(session)
    turn = state.get("turn")
    if not turn:
        return 0
    if event.get("stop_hook_active"):
        state["turn"] = None
        save_state(session, state)
        return 0
    root = turn["root"]
    tree = tree_snapshot(root)
    if not tree:
        return 0
    if tree != turn["prev"]:
        on_post_tool(event)
        state = load_state(session)
        turn = state["turn"]
    if tree == turn["base"] and not turn["thrash"]:
        state["turn"] = None
        save_state(session, state)
        return 0

    signals, files, added, removed = turn_signals(state, root, tree)
    if signals:
        save_state(session, state)
        log_event(session, "review", "; ".join(signals), root)
        return emit({
            "decision": "block",
            "reason": "Surgical review (from a hook, not the user): " + "; ".join(signals) + ". "
                      "Argue against your own diff. For each flagged item, either name the part of the task "
                      "that needs it or revert it, so the diff holds only the minimal change. Then finish with "
                      "the files changed, what you verified, and any side effects. If everything holds up, "
                      "say so in one line per item and finish.",
        })
    state["turn"] = None
    save_state(session, state)
    count = len(files)
    summary = f"surgical: {count} file{'s' if count != 1 else ''}, +{added} -{removed}"
    log_event(session, "turn", summary, root)
    return emit({"systemMessage": summary})


def turn_signals(state: dict, root: str, tree: str) -> tuple[list[str], dict, int, int]:
    """Everything the turn review flags, measured from the turn's baseline to `tree`."""
    turn = state["turn"]
    files = tree_diff(root, turn["base"], tree)
    added = sum(len(c["added"]) for c in files.values())
    removed = sum(len(c["removed"]) for c in files.values())
    project = Path(root)
    signals = []
    max_files = env_int("SURGICAL_MAX_FILES", 8)
    max_lines = env_int("SURGICAL_MAX_LINES", 300)
    if len(files) > max_files:
        signals.append(f"{len(files)} files changed (budget {max_files})")
    if added + removed > max_lines:
        signals.append(f"{added + removed} lines changed (budget {max_lines})")
    ws, moved, deleted, protected = [], [], [], []
    for name, change in files.items():
        count = whitespace_only(change["removed"], change["added"])
        if count:
            ws.append(f"{name} ({count})")
        if change["eof"]:
            ws.append(f"{name} (end-of-file newline)")
        echo = echoes(change["removed"], change["added"])
        if echo:
            moved.append(f"{name}: {preview(echo, 2)}")
        if change["status"] == "D":
            deleted.append(name)
        path = project / name
        if f"edit:{path}" not in state["challenged"] and protected_reason(path, project, check_outside=False):
            protected.append(name)
    if ws:
        signals.append("lines changed only in whitespace in " + ", ".join(ws))
    if moved:
        signals.append("lines removed and added back unchanged (moved or retyped) in " + "; ".join(moved))
    if turn["thrash"]:
        signals.append("lines removed and later put back (or added and later removed) during the turn in "
                       + "; ".join(f"{n}: {preview(v, 2)}" for n, v in turn["thrash"].items()))
    if deleted:
        signals.append("deleted " + ", ".join(deleted))
    if protected:
        signals.append("protected files changed without a challenge (probably through Bash): " + ", ".join(protected))
    return signals, files, added, removed


def load_adapters():
    import importlib.util
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("surgical_adapters", here / "surgical_adapters.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def agent_arg(argv: list[str]) -> str:
    for i, arg in enumerate(argv):
        if arg == "--agent" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--agent="):
            return arg.split("=", 1)[1]
    return os.environ.get("SURGICAL_AGENT", "claude")


def run_events(events: list[dict]) -> None:
    """Run each internal event until one produces an answer."""
    global DB
    needs_db = any(e.get("hook_event_name") != "SessionStart" for e in events)
    if needs_db:
        try:
            DB = open_db()
            DB.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            print(f"surgical hook: state database unavailable: {exc}", file=sys.stderr)
            return
    try:
        for event in events:
            dispatch(event, event.get("hook_event_name", ""), event.get("tool_name", ""))
            if OUT:
                break
    finally:
        if needs_db:
            try:
                DB.execute("COMMIT")
            except sqlite3.Error:
                pass
            DB.close()


def main() -> int:
    if os.environ.get("SURGICAL_HOOK", "").lower() in {"off", "0", "false"}:
        return 0
    try:
        raw = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    agent = agent_arg(sys.argv[1:])
    adapters = load_adapters()
    if agent not in adapters.AGENTS:
        print(f"surgical hook: unknown agent {agent!r}", file=sys.stderr)
        return 0
    try:
        events = adapters.normalize(raw, agent)
    except Exception as exc:
        print(f"surgical hook: cannot read {agent} event: {exc}", file=sys.stderr)
        return 0
    run_events(events)
    text, code = adapters.render(OUT[0] if OUT else None, agent, events[0] if events else {})
    if text:
        print(text)
    return code


def dispatch(event: dict, name: str, tool: str) -> int:
    try:
        if name == "SessionStart":
            return emit({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": RULES}})
        if name == "UserPromptSubmit":
            return on_prompt(event)
        if name == "PreToolUse" and is_edit_tool(tool):
            return on_pre_edit(event, tool)
        if name == "PreToolUse" and tool == "Bash":
            return on_pre_bash(event)
        if name == "PostToolUse":
            return on_post_tool(event)
        if name == "Stop":
            return on_stop(event)
    except Exception as exc:  # a broken hook must never block work
        print(f"surgical hook error: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
