# Agent rules

## Scope
- Every changed line traces to the request. No drive-by refactors, renames, reformatting, or comment rewrites.
- Report unrelated problems (bugs, dead code) instead of fixing them.
- Remove only what your own change made unused.
- Reproduce the problem first. If it is not present, say so and change nothing.

## Before editing
- State your assumptions.
- Before changing a function, type, schema, config key, env var, or public API, find its callers (Serena's `find_referencing_symbols` if it is available, else grep) and state what else will behave differently.

## High-impact actions
Deleting files, schema or migration changes, dependency changes, CI or deploy config, git history rewrites, and anything that touches a remote or shared environment. Before one, check that the task requires it and that you know how to undo it. If it does not hold up, skip it and list it in your report.

## Finish
- Re-read your diff and drop anything the task did not need.
- Report the files changed, what you verified (with output), what you did not verify, and any side effects.

## With the surgical MCP server
If the `surgical` MCP tools are available:
- Call `begin_task` when you start a coding task.
- Call `check_command` before a shell command that deletes, rewrites history, changes dependencies, or deploys.
- Call `check_edit` before an edit you are unsure about. Use `read_range`, then `replace_lines` or `replace_range`, to change exact lines.
- Call `review_changes` before you finish, and defend or revert each flagged item.
