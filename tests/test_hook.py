"""Run surgical-hook.py on real hook events against a scratch git repo.

python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "surgical-hook.py"
APP = "def f(x):\n    return x + 1\n\n\ndef g(y):\n    return y * 2\n"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


class HookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.data = base / "data"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "app.py").write_text(APP)
        (self.repo / "tests" / "test_app.py").write_text("def test_f():\n    assert True\n")
        (self.repo / "package.json").write_text("{}\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.session = "s1"
        self.app = self.repo / "src" / "app.py"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_hook(self, event: dict, **env: str) -> dict:
        event = {"session_id": self.session, "cwd": str(self.repo), **event}
        full_env = {**os.environ, "CLAUDE_PLUGIN_DATA": str(self.data),
                    "CLAUDE_PROJECT_DIR": str(self.repo), **env}
        proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event),
                              capture_output=True, text=True, env=full_env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("error", proc.stderr, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def prompt(self) -> dict:
        return self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "task"})

    def pre(self, tool: str, tool_input: dict) -> dict:
        return self.run_hook({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input})

    def post(self, tool: str = "Bash") -> dict:
        return self.run_hook({"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {}})

    def bash(self, command: str) -> dict:
        return self.pre("Bash", {"command": command})

    def stop(self, active: bool = False, **env: str) -> dict:
        return self.run_hook({"hook_event_name": "Stop", "stop_hook_active": active}, **env)

    def decision(self, out: dict) -> str | None:
        return out.get("hookSpecificOutput", {}).get("permissionDecision")

    def reason(self, out: dict) -> str:
        return out.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    # --- context ---

    def test_session_start_injects_rules(self) -> None:
        out = self.run_hook({"hook_event_name": "SessionStart", "source": "startup"})
        self.assertIn("Surgical mode is on", out["hookSpecificOutput"]["additionalContext"])

    def test_off_switch(self) -> None:
        self.assertEqual(self.run_hook({"hook_event_name": "SessionStart"}, SURGICAL_HOOK="off"), {})

    # --- edits: protected paths ---

    def test_plain_source_edit_passes(self) -> None:
        self.assertIsNone(self.decision(self.pre("Edit", {"file_path": str(self.app),
                                                          "old_string": "x + 1", "new_string": "x + 2"})))

    def test_protected_edit_is_challenged_once(self) -> None:
        target = {"file_path": str(self.repo / "tests" / "test_app.py"), "old_string": "a", "new_string": "b"}
        first = self.pre("Edit", target)
        self.assertEqual(self.decision(first), "deny")
        self.assertIn("challenge", self.reason(first))
        self.assertIsNone(self.decision(self.pre("Edit", target)))

    def test_protected_paths(self) -> None:
        for rel in ["package.json", "Cargo.lock", ".env", "db/migrations/001.sql",
                    ".github/workflows/ci.yml", "infra/main.tf"]:
            with self.subTest(rel=rel):
                out = self.pre("Write", {"file_path": str(self.repo / rel), "content": "x"})
                self.assertEqual(self.decision(out), "deny")

    def test_unprotected_paths(self) -> None:
        for rel in [".env.example", "tests/test_new.py"]:
            with self.subTest(rel=rel):
                out = self.pre("Write", {"file_path": str(self.repo / rel), "content": "x"})
                self.assertIsNone(self.decision(out))

    def test_test_file_created_by_agent_is_not_challenged_later(self) -> None:
        new_test = self.repo / "tests" / "test_fresh.py"
        self.assertIsNone(self.decision(self.pre("Write", {"file_path": str(new_test), "content": "x = 1\n"})))
        new_test.write_text("x = 1\n")
        out = self.pre("Edit", {"file_path": str(new_test), "old_string": "x = 1", "new_string": "x = 2"})
        self.assertIsNone(self.decision(out))

    def test_outside_project_is_challenged(self) -> None:
        out = self.pre("Write", {"file_path": str(Path.home() / "surgical-test-outside.txt"), "content": "x"})
        self.assertEqual(self.decision(out), "deny")

    # --- edits: planned echoes ---

    def test_edit_that_removes_and_readds_a_line_is_challenged(self) -> None:
        old = "def f(x):\n    return x + 1\n\n\ndef g(y):\n    return y * 2\n"
        new = "def g(y):\n    return y * 2\n\n\ndef f(x):\n    return x + 1\n"
        out = self.pre("Edit", {"file_path": str(self.app), "old_string": old, "new_string": new})
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("adds the same text back", self.reason(out))

    def test_whole_file_rewrite_is_challenged(self) -> None:
        big = self.repo / "src" / "big.py"
        big.write_text("".join(f"line_{i} = {i}\n" for i in range(30)))
        content = big.read_text().replace("line_5 = 5", "line_5 = 50")
        out = self.pre("Write", {"file_path": str(big), "content": content})
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("Use Edit", self.reason(out))

    def test_oversized_old_string_is_challenged(self) -> None:
        body = "".join(f"    v{i} = {i}\n" for i in range(12))
        old = "def h():\n" + body
        new = old.replace("v6 = 6", "v6 = 60")
        out = self.pre("Edit", {"file_path": str(self.app), "old_string": old, "new_string": new})
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("changes only 1", self.reason(out))

    def test_several_checks_make_one_challenge(self) -> None:
        big = self.repo / "src" / "big.py"
        lines = [f"line_{i} = {i}\n" for i in range(30)]
        big.write_text("".join(lines))
        moved = lines[1:] + lines[:1]
        target = {"file_path": str(big), "content": "".join(moved)}
        first = self.pre("Write", target)
        self.assertEqual(self.decision(first), "deny")
        self.assertIn("adds the same text back", self.reason(first))
        self.assertIn("Use Edit", self.reason(first))
        self.assertIsNone(self.decision(self.pre("Write", target)))

    def test_tight_old_string_passes(self) -> None:
        old = "def f(x):\n    return x + 1\n"
        out = self.pre("Edit", {"file_path": str(self.app), "old_string": old,
                                "new_string": old.replace("x + 1", "x + 2")})
        self.assertIsNone(self.decision(out))

    def test_mcp_edit_tools_are_checked(self) -> None:
        tool = "mcp__plugin_surgical_surgical__replace_lines"
        out = self.pre(tool, {"file_path": str(self.repo / "package.json"), "start_line": 1, "end_line": 1,
                              "expected_text": "{}", "new_text": '{"a": 1}'})
        self.assertEqual(self.decision(out), "deny")
        echo = self.pre("mcp__plugin_surgical_surgical__replace_range",
                        {"file_path": str(self.app), "expected_text": "def f(x):\n    return x + 1",
                         "new_text": "    return x + 1\ndef f(x):"})
        self.assertIn("adds the same text back", self.reason(echo))

    # --- bash ---

    def test_safe_commands_pass(self) -> None:
        for cmd in ["git status", "npm install", "npm i", "cargo build", "pip install -r requirements.txt",
                    "rm -rf node_modules dist", "rm -rf /tmp/foo", "git push origin main",
                    "psql -c 'DELETE FROM users WHERE id = 1'", "cat package.json", "ls > /tmp/x.txt",
                    "cd /tmp/scratch && rm -rf mv && mkdir mv"]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decision(self.bash(cmd)))

    def test_risky_commands_are_challenged_once(self) -> None:
        for cmd in ["git reset --hard HEAD~1", "git push --force", "git clean -fd", "git checkout -- .",
                    "npm install lodash", "cargo add serde", "pip install requests", "rm -rf src",
                    "psql -c 'DROP TABLE users'", "psql -c 'DELETE FROM users'", "git commit --no-verify -m x",
                    "eas build -p ios", "terraform apply", "npx expo install expo-camera",
                    "printf '{}' > package.json", "sed -i 's/a/b/' Cargo.toml", "rm -rf /tmp",
                    "cd src && rm -rf lib"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision(self.bash(cmd)), "deny")
                self.assertIsNone(self.decision(self.bash(cmd)))

    def test_home_wipe_always_refused(self) -> None:
        for _ in range(2):
            out = self.bash("rm -rf ~")
            self.assertEqual(self.decision(out), "deny")
            self.assertIn("Refused", self.reason(out))

    # --- turn measurement ---

    def test_stop_without_prompt_is_silent(self) -> None:
        self.assertEqual(self.stop(), {})

    def test_stop_without_changes_is_silent(self) -> None:
        self.prompt()
        self.assertEqual(self.stop(), {})

    def test_bash_edit_is_measured(self) -> None:
        self.prompt()
        subprocess.run(["sed", "-i", "s/x + 1/x + 2/", str(self.app)], check=True)
        self.post()
        self.assertEqual(self.stop().get("systemMessage"), "surgical: 1 file, +1 -1")
        self.assertEqual(self.stop(), {})

    def test_preexisting_changes_are_not_counted(self) -> None:
        self.app.write_text(APP + "# user\n" * 40)
        self.prompt()
        self.app.write_text(APP.replace("x + 1", "x + 3") + "# user\n" * 40)
        self.assertEqual(self.stop(SURGICAL_MAX_LINES="20").get("systemMessage"), "surgical: 1 file, +1 -1")

    def test_real_index_is_untouched(self) -> None:
        before = git(self.repo, "status", "--porcelain")
        self.prompt()
        (self.repo / "src" / "new.py").write_text("x = 1\n")
        self.post()
        self.stop()
        self.assertEqual(git(self.repo, "diff", "--cached", "--name-only"), "")
        self.assertNotEqual(before, git(self.repo, "status", "--porcelain"))

    def test_whitespace_churn_triggers_review(self) -> None:
        self.prompt()
        self.app.write_text(APP.replace("    return", "        return"))
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("only in whitespace", out["reason"])
        self.assertEqual(self.stop(active=True), {})

    def test_moved_lines_trigger_review(self) -> None:
        self.prompt()
        self.app.write_text("def g(y):\n    return y * 2\n\n\ndef f(x):\n    return x + 1\n")
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("added back unchanged", out["reason"])

    def test_remove_then_put_back_across_calls_is_flagged(self) -> None:
        self.prompt()
        self.app.write_text("def f(x):\n    return x + 1\n")
        self.post()
        self.app.write_text(APP)
        self.post()
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("later put back", out["reason"])
        self.assertIn("return y * 2", out["reason"])

    def test_line_budget_triggers_review(self) -> None:
        self.prompt()
        (self.repo / "src" / "big.py").write_text("".join(f"v{i} = {i}\n" for i in range(50)))
        out = self.stop(SURGICAL_MAX_LINES="20")
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("50 lines changed", out["reason"])

    def test_deleted_file_triggers_review(self) -> None:
        self.prompt()
        self.app.unlink()
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("deleted src/app.py", out["reason"])

    def test_protected_file_changed_through_bash_is_flagged(self) -> None:
        self.prompt()
        (self.repo / "package.json").write_text('{"license": "MIT"}\n')
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("protected files changed", out["reason"])

    def test_live_replay_newline_restore_after_challenged_bash_write(self) -> None:
        # What the agent did in the live run: challenged, retried, then restored the newline.
        pkg = self.repo / "package.json"
        self.prompt()
        cmd = """printf '{"license":"MIT"}' > package.json"""
        self.assertEqual(self.decision(self.bash(cmd)), "deny")
        self.assertIsNone(self.decision(self.bash(cmd)))
        pkg.write_text('{"license":"MIT"}')
        self.post()
        pkg.write_text('{"license":"MIT"}\n')
        self.post()
        self.assertEqual(self.stop().get("systemMessage"), "surgical: 1 file, +1 -1")

    def test_dropped_final_newline_is_whitespace_churn(self) -> None:
        self.prompt()
        self.app.write_text(APP.rstrip("\n"))
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("end-of-file newline", out["reason"])
        self.assertNotIn("added back unchanged", out["reason"])

    # --- state ---

    def test_events_are_logged_in_sqlite(self) -> None:
        self.bash("git reset --hard")
        self.prompt()
        subprocess.run(["sed", "-i", "s/x + 1/x + 2/", str(self.app)], check=True)
        self.stop()
        with sqlite3.connect(self.data / "surgical.db") as conn:
            kinds = [r[0] for r in conn.execute("SELECT kind FROM events ORDER BY id")]
        self.assertEqual(kinds, ["challenge", "turn"])

    def test_parallel_post_tool_hooks_do_not_clobber(self) -> None:
        self.prompt()
        for i in range(6):
            (self.repo / "src" / f"m{i}.py").write_text(f"v = {i}\n")
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda _: self.post(), range(6)))
        self.assertEqual(self.stop().get("systemMessage"), "surgical: 6 files, +6 -0")


if __name__ == "__main__":
    unittest.main()
