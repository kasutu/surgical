---
name: surgical
description: Per-task loop for small, scoped code changes with side effects checked. Use when writing, fixing, or refactoring code in any project, when a change touches shared interfaces (functions, types, schemas, config, public APIs), or when the user asks for a minimal, careful, or surgical edit.
---

# Surgical edits

Run this loop for every coding task. The plugin's hooks check parts of it; the rest is on you.

1. **Restate** the task and your assumptions in one or two lines. If the request has two readings, pick the one the context supports and say which.
2. **Reproduce** the problem (test, command, or reading the code path). If it is not present, say so and change nothing.
3. **Map impact.** For each symbol you plan to change, find its references (Serena's `find_referencing_symbols` if it is available, else LSP find-references, or grep for Rust and TypeScript). Name the callers, routes, schemas, or apps that will behave differently.
4. **Plan** the smallest change that does the job. Name the files.
5. **Edit** only those files and only the lines that change. Never remove a line only to add it back, and never rewrite a whole file to change part of it. When you know the position, use the surgical MCP tools (`read_range`, then `replace_lines` or `replace_range`) instead of Edit. Match the existing style. No renames, reformatting, or comment rewrites the task did not ask for.
6. **Verify** with tests, the type checker, and the linter. Keep the output.
7. **Prune.** Read your diff. Revert every hunk you cannot tie to the task. Remove only what your own change made unused.
8. **Report** the files changed, what you verified (with output), what you did not verify, and side effects for other code or people.

## When a hook challenges you

A "Surgical challenge" comes from a hook, not from the user. Nobody is waiting on an answer. Answer the questions to yourself:

- Does the task require this action?
- What depends on the file or resource, and what changes for it?
- How would it be undone?
- Is there a smaller action that does the job?

If it holds up, give your reason in one line and retry the same action. If it does not, drop it and list it in the report.

## When the review fires at the end of a turn

Argue against your own diff. For each changed file, name the part of the task it serves. Revert what you cannot defend, then finish.
