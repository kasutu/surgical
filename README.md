# Surgical

A Claude Code plugin that keeps coding agents to the minimal change that achieves the goal, and makes them think through side effects. It never asks you anything. When the agent reaches for a risky or wasteful action, a hook sends the action back once with questions, and the agent argues the case with itself. If the action still holds up, the retry goes through.

All checks are mechanical: pattern matching, line diffs, and git tree snapshots. No model judges the agent.

## What runs

| Event | What it does |
| ----- | ------------ |
| SessionStart | Adds the scope rules to the agent's context (also after `/clear` and compaction). |
| UserPromptSubmit | Snapshots the working tree as the turn's baseline. |
| PreToolUse on edits | Challenges the first write to a lockfile, manifest, `.env`, migration, CI or deploy config, existing test, or a file outside the project. Challenges an edit that removes lines and adds the same lines back, an Edit whose `old_string` is mostly unchanged context, and a `Write` that rewrites a file while keeping most of it. Covers the MCP edit tools too. |
| PreToolUse on Bash | Challenges destructive git, recursive deletes, destructive SQL, dependency changes, deploy or publish commands, and shell writes to protected files. `rm -r` on `/` or `~` is always refused. |
| PostToolUse | Snapshots the tree again and records lines removed and later put back (or added and later removed) across tool calls. |
| Stop | Diffs the turn. Over budget, whitespace-only line changes, moved or retyped lines, back-and-forth edits, deleted files, or protected files changed through Bash start one review in which the agent must defend or revert each item. Otherwise it prints `surgical: N files, +A -D`. |

Each action is challenged once per session.

## Line and column edits (MCP)

The plugin bundles a stdlib-only MCP server, `scripts/surgical-mcp.py`, with three tools:

| Tool | Does |
| ---- | ---- |
| `read_range` | Returns numbered lines, to get exact positions. |
| `replace_lines` | Replaces whole lines `start_line..end_line`. |
| `replace_range` | Replaces text from `start_line:start_col` up to, not including, `end_line:end_col`. |

Positions are 1-based and columns count characters. Each edit takes `expected_text`, the text the range holds now. If the file has changed, nothing is written and the error shows the current lines, so a stale position cannot hit the wrong spot. Line endings and file mode are kept.

Other MCP clients (Codex, Cursor) can run the same server: `python3 <clone>/scripts/surgical-mcp.py`.

## How changes are measured

Changes are measured on the working tree, so edits made through Bash (`sed -i`, `printf >`, scripts) count the same as Edit and Write. Each snapshot is a git tree object built with a temporary index; your real index and files are never touched. Your uncommitted work from before the turn is not counted. Projects outside git get the rules and the pre-action checks, but no turn measurement.

Snapshots write blob objects into `.git/objects`. Nothing references them, so `git gc` prunes them.

## State

State lives in SQLite at `~/.claude/plugins/data/surgical-surgical/surgical.db`, which survives plugin updates. Each hook run is one transaction, so parallel tool calls queue instead of overwriting each other.

| Table | Holds |
| ----- | ----- |
| `challenged` | Actions already challenged, per session. |
| `turns` | The current turn's baseline, last snapshot, and line history. |
| `events` | Every challenge, refusal, review, and turn summary, with time and project. |

```console
sqlite3 ~/.claude/plugins/data/surgical-surgical/surgical.db \
  "select datetime(created_at,'unixepoch'), kind, detail from events order by id desc limit 20"
```

## Install

Requires Python 3.10+ and git.

```console
claude plugin marketplace add kasutu/surgical
claude plugin install surgical@surgical --scope user
```

From a local clone, pass the clone's path to `marketplace add` instead. After changing the plugin, bump `version` in `.claude-plugin/plugin.json`, then run `claude plugin marketplace update surgical` and `claude plugin update surgical@surgical --scope user`.

## Settings

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `SURGICAL_HOOK` | on | `off` turns every hook off. |
| `SURGICAL_MAX_FILES` | 8 | Files one turn may change before the review. |
| `SURGICAL_MAX_LINES` | 300 | Lines one turn may add or remove before the review. |

## Other agents

Hooks only run in Claude Code. For Codex, Cursor, Copilot, and others, copy `templates/AGENTS.md` into the repo root.

## Limits

- Bash checks match patterns. A command built to dodge them (for example `find -delete`) gets through the pre-check, though the Stop review still sees its effect on the tree.
- Echo and move detection ignores lines shorter than four characters or without letters or digits, such as `}` or `);`.
- The Stop review runs once per turn.

## Tests

```console
python3 -m unittest discover -s tests
```
