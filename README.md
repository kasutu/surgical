<p align="center">
  <a href="https://github.com/kasutu/surgical">
    <img src="./assets/logo.svg" width="100px" alt="Surgical logo" />
  </a>
</p>

<h2 align="center">The smallest change that does the job</h2>

<p align="center"><a href="#installation"><img src="./assets/readme/icon-install.svg" width="12" height="12"/> Install</a> · <a href="#how-it-works"><img src="./assets/readme/icon-book.svg" width="12" height="12"/> How it works</a> · <a href="#line-and-column-edits"><img src="./assets/readme/icon-cursor.svg" width="12" height="12"/> Line and column edits</a> · <a href="#settings"><img src="./assets/readme/icon-sliders.svg" width="12" height="12"/> Settings</a> · <a href="#tests"><img src="./assets/readme/icon-check.svg" width="12" height="12"/> Tests</a></p>

<p align="center">
  <a href="https://github.com/kasutu/surgical">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/cover-dark.svg" />
      <source media="(prefers-color-scheme: light)" srcset="./assets/readme/cover-light.svg" />
      <img src="./assets/readme/cover-light.svg" alt="Surgical banner: a one-character diff made with replace_range" />
    </picture>
  </a>
</p>

<br />

# Why Surgical

Coding agents change more than the task needs. Given bugs that were already fixed, agents still edited the code in up to 63% of runs ([ETH SRI](https://eth-sri.github.io/blog/fixedcode)). In 18 models, 11% of the code agents wrote was not needed for the fix ([arXiv 2611.34875](https://arxiv.org/abs/2611.34875)). Rules in a prompt help, and checks that run on every action help more.

Surgical is a Claude Code plugin that keeps the agent to the minimal change and makes it think through side effects. It never asks you anything. When the agent reaches for a risky or wasteful action, a hook sends the action back once with questions, and the agent argues the case with itself. If the action still holds up, the retry goes through. Every check is mechanical: pattern matching, line diffs, and git tree snapshots. No model judges the agent.

<a href="#how-it-works"><img src="./assets/readme/icon-star.svg" width="14" height="14"/> See what runs on each event</a>

<br />

# Installation

### <img src="./assets/readme/icon-install.svg" width="14" height="14"/> Claude Code plugin

Requires Python 3.10+ and git.

```bash
claude plugin marketplace add kasutu/surgical
claude plugin install surgical@surgical --scope user
```

Restart Claude Code. The plugin runs in every project, and the line and column tools appear as `mcp__plugin_surgical_surgical__*`.

### <img src="./assets/readme/icon-book.svg" width="14" height="14"/> Other agents

The same engine runs in Codex, Gemini CLI, Cursor, GitHub Copilot CLI, and Devin Desktop (formerly Windsurf). Clone the repo and run the installer. With no names it installs into every agent it finds.

```bash
git clone https://github.com/kasutu/surgical ~/.local/share/surgical
python3 ~/.local/share/surgical/scripts/surgical.py install          # or: install codex gemini cursor
python3 ~/.local/share/surgical/scripts/surgical.py status
```

The installer writes user-level config, backs up each file once to `<file>.surgical-bak`, and adds or removes only Surgical's own entries.

| Agent | Hooks | MCP server | Notes |
| ----- | ----- | ---------- | ----- |
| Claude Code | plugin | plugin | Also installable with `claude plugin install`. |
| Codex | `~/.codex/hooks.json` | `~/.codex/config.toml` | Run `/hooks` once to trust them. `apply_patch` edits get the same checks. |
| Gemini CLI | `~/.gemini/settings.json` | same file | Review with `/hooks`. |
| Cursor | `~/.cursor/hooks.json` | `~/.cursor/mcp.json` | The turn review arrives as a follow-up message. |
| GitHub Copilot CLI | `~/.copilot/hooks/surgical.json` | `~/.copilot/mcp-config.json` | |
| Devin Desktop / Windsurf | `~/.config/devin/config.json` | add by hand | |

Agents without hooks (Aider, Cline, Zed, Amp, and others) can still use Surgical. Register the MCP server, `python3 <clone>/scripts/surgical-mcp.py`, and copy [`templates/AGENTS.md`](./templates/AGENTS.md) into the project. The agent then runs the checks itself with `begin_task`, `check_command`, `check_edit`, and `review_changes`.

### <img src="./assets/readme/icon-sliders.svg" width="14" height="14"/> From a clone

Pass the clone's path to `claude plugin marketplace add`. After a change, bump `version` in `.claude-plugin/plugin.json`, then run:

```bash
claude plugin marketplace update surgical
claude plugin update surgical@surgical --scope user
```

<br />
<br />

# Everything you need

<table align="center">
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/feature-challenge-dark.svg" />
        <source media="(prefers-color-scheme: light)" srcset="./assets/readme/feature-challenge-light.svg" />
        <img src="./assets/readme/feature-challenge-light.svg" alt="Challenges, not prompts" />
      </picture>
      <p align="center"><a href="#how-it-works"><img src="./assets/readme/icon-book.svg" width="16" height="16"/> How challenges work</a></p>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/feature-review-dark.svg" />
        <source media="(prefers-color-scheme: light)" srcset="./assets/readme/feature-review-light.svg" />
        <img src="./assets/readme/feature-review-light.svg" alt="A review at the end of every turn" />
      </picture>
      <p align="center"><a href="#how-changes-are-measured"><img src="./assets/readme/icon-check.svg" width="16" height="16"/> How changes are measured</a></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/feature-range-dark.svg" />
        <source media="(prefers-color-scheme: light)" srcset="./assets/readme/feature-range-light.svg" />
        <img src="./assets/readme/feature-range-light.svg" alt="Edits by line and column" />
      </picture>
      <p align="center"><a href="#line-and-column-edits"><img src="./assets/readme/icon-cursor.svg" width="16" height="16"/> The MCP edit tools</a></p>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/feature-log-dark.svg" />
        <source media="(prefers-color-scheme: light)" srcset="./assets/readme/feature-log-light.svg" />
        <img src="./assets/readme/feature-log-light.svg" alt="A durable log in SQLite" />
      </picture>
      <p align="center"><a href="#state"><img src="./assets/readme/icon-sliders.svg" width="16" height="16"/> Where state lives</a></p>
    </td>
  </tr>
</table>

<br />

# How it works

| Event | What it does |
| ----- | ------------ |
| SessionStart | Adds the scope rules to the agent's context, also after `/clear` and compaction. |
| UserPromptSubmit | Snapshots the working tree as the turn's baseline. |
| PreToolUse on edits | Challenges the first write to a lockfile, manifest, `.env`, migration, CI or deploy config, existing test, or a file outside the project. Challenges an edit that removes lines and adds the same lines back, an Edit whose `old_string` is mostly unchanged context, and a `Write` that rewrites a file while keeping most of it. Covers the MCP edit tools too. |
| PreToolUse on Bash | Challenges destructive git, recursive deletes, destructive SQL, dependency changes, deploy or publish commands, and shell writes to protected files. `rm -r` on `/` or `~` is always refused. |
| PostToolUse | Snapshots the tree again and records lines removed and later put back, or added and later removed, across tool calls. |
| Stop | Diffs the turn. Over budget, whitespace-only line changes, moved or retyped lines, back-and-forth edits, deleted files, or protected files changed through Bash start one review in which the agent must defend or revert each item. Otherwise it prints `surgical: N files, +A -D`. |

Each action is challenged once per session. The challenge comes from a hook, says so, and tells the agent that nobody is waiting on an answer.

### How changes are measured

Changes are measured on the working tree, so edits made through Bash (`sed -i`, `printf >`, scripts) count the same as Edit and Write. Each snapshot is a git tree object built with a temporary index. Your real index and files are never touched, and your uncommitted work from before the turn is not counted. Projects outside git get the rules and the pre-action checks, but no turn measurement.

Snapshots write blob objects into `.git/objects`. Nothing references them, so `git gc` prunes them.

<br />

# Line and column edits

The plugin bundles a stdlib-only MCP server, [`scripts/surgical-mcp.py`](./scripts/surgical-mcp.py), declared in `plugin.json`.

| Tool | Does |
| ---- | ---- |
| `read_range` | Returns numbered lines, to get exact positions. |
| `replace_lines` | Replaces whole lines `start_line..end_line`. |
| `replace_range` | Replaces text from `start_line:start_col` up to, not including, `end_line:end_col`. |
| `begin_task` | Records the working tree as the task's baseline. |
| `check_command` | Reports what a shell command risks before it runs. |
| `check_edit` | Reports protected paths, put-back lines, and oversized old text before an edit. |
| `review_changes` | Reviews the diff since `begin_task`, the same way the Stop hook does. |

Positions are 1-based and columns count characters. Each edit takes `expected_text`, the text the range holds now. If the file has changed, nothing is written and the error shows the current lines, so a stale position cannot hit the wrong spot. Line endings and file mode are kept.

<br />

# State

State lives in SQLite at `~/.claude/plugins/data/surgical-surgical/surgical.db`, which survives plugin updates. Each hook run is one transaction, so parallel tool calls queue instead of overwriting each other.

| Table | Holds |
| ----- | ----- |
| `challenged` | Actions already challenged, per session. |
| `turns` | The current turn's baseline, last snapshot, and line history. |
| `events` | Every challenge, refusal, review, and turn summary, with time and project. |

```bash
sqlite3 ~/.claude/plugins/data/surgical-surgical/surgical.db \
  "select datetime(created_at,'unixepoch'), kind, detail from events order by id desc limit 20"
```

<br />

# Settings

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `SURGICAL_HOOK` | on | `off` turns every hook off. |
| `SURGICAL_MAX_FILES` | 8 | Files one turn may change before the review. |
| `SURGICAL_MAX_LINES` | 300 | Lines one turn may add or remove before the review. |

<br />

# Limits

- Bash checks match patterns. A command built to dodge them (for example `find -delete`) gets through the pre-check, though the Stop review still sees its effect on the tree. Text inside a heredoc can also trigger a challenge.
- Echo and move detection ignores lines shorter than four characters or without letters or digits, such as `}` or `);`.
- The agent is steered toward the MCP edit tools, not forced. Blocking Edit would mean gating.
- The Stop review runs once per turn.

<br />

# Tests

```bash
python3 -m unittest discover -s tests
```

<br />

# Stack

- Python 3 standard library for the hooks, the agent adapters, the installer, and the MCP server
- git tree objects for snapshots
- SQLite for state
- VectorCraft for the logo and README art; the `.vectorcraft` source and the SVG generator are in [`assets/source`](./assets/source)

<br />

# Thanks

- [ETH SRI](https://eth-sri.github.io/blog/fixedcode), for measuring agents that "fix" correct code and the reproduce-or-abstain prompt
- [Overeager Coding Agents](https://arxiv.org/abs/2605.18583) and [How Much Do Coding Agents Over-Edit](https://arxiv.org/abs/2611.34875), for the data behind the scope rules
- [forrestchang/andrej-karpathy-skills](https://github.com/forrestchang/andrej-karpathy-skills), for the "surgical changes" principle

MIT licensed.
