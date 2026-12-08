"""Feed each agent's own hook payloads through surgical-hook.py --agent and check its answers.

python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "surgical-hook.py"
APP = "def f(x):\n    return x + 1\n\n\ndef g(y):\n    return y * 2\n"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


class AdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo, self.data = base / "repo", base / "data"
        (self.repo / "src").mkdir(parents=True)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "src" / "app.py").write_text(APP)
        (self.repo / "package.json").write_text("{}\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.app = self.repo / "src" / "app.py"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def hook(self, agent: str, event: dict) -> tuple[dict, int]:
        env = {k: v for k, v in os.environ.items() if not k.endswith("_PROJECT_DIR")}
        env["CLAUDE_PLUGIN_DATA"] = str(self.data)
        proc = subprocess.run([sys.executable, str(HOOK), "--agent", agent], input=json.dumps(event),
                              capture_output=True, text=True, env=env, cwd=self.repo)
        self.assertNotIn("error", proc.stderr.lower(), proc.stderr)
        return (json.loads(proc.stdout) if proc.stdout.strip() else {}), proc.returncode

    # --- Codex: Claude-like names, apply_patch for edits ---

    def test_codex_session_start_context(self) -> None:
        out, _ = self.hook("codex", {"hook_event_name": "SessionStart", "session_id": "c", "cwd": str(self.repo),
                                     "source": "startup"})
        self.assertIn("Surgical mode is on", out["hookSpecificOutput"]["additionalContext"])

    def test_codex_bash_challenge(self) -> None:
        event = {"hook_event_name": "PreToolUse", "session_id": "c", "cwd": str(self.repo), "tool_name": "Bash",
                 "tool_input": {"command": "git reset --hard"}}
        out, _ = self.hook("codex", event)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(self.hook("codex", event)[0], {})

    def test_codex_apply_patch_echo(self) -> None:
        patch = ("*** Begin Patch\n*** Update File: src/app.py\n@@\n-def f(x):\n-    return x + 1\n-\n-\n"
                 " def g(y):\n     return y * 2\n+\n+\n+def f(x):\n+    return x + 1\n*** End Patch\n")
        out, _ = self.hook("codex", {"hook_event_name": "PreToolUse", "session_id": "c", "cwd": str(self.repo),
                                     "tool_name": "apply_patch", "tool_input": {"command": patch}})
        self.assertIn("adds the same text back", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_codex_apply_patch_protected(self) -> None:
        patch = "*** Begin Patch\n*** Update File: package.json\n@@\n-{}\n+{\"a\": 1}\n*** End Patch\n"
        out, _ = self.hook("codex", {"hook_event_name": "PreToolUse", "session_id": "c", "cwd": str(self.repo),
                                     "tool_name": "apply_patch", "tool_input": {"command": patch}})
        self.assertIn("package.json", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_codex_turn_review(self) -> None:
        base = {"session_id": "c", "cwd": str(self.repo)}
        self.hook("codex", {**base, "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        self.app.write_text(APP.replace("    return", "        return"))
        out, _ = self.hook("codex", {**base, "hook_event_name": "Stop", "stop_hook_active": False})
        self.assertEqual(out["decision"], "block")
        self.assertIn("only in whitespace", out["reason"])

    # --- Gemini CLI ---

    def test_gemini_shell_and_write(self) -> None:
        base = {"session_id": "g", "cwd": str(self.repo), "hook_event_name": "BeforeTool"}
        out, _ = self.hook("gemini", {**base, "tool_name": "run_shell_command",
                                      "tool_input": {"command": "npm install lodash"}})
        self.assertEqual(out["decision"], "deny")
        out, _ = self.hook("gemini", {**base, "tool_name": "write_file",
                                      "tool_input": {"file_path": "package.json", "content": "{}"}})
        self.assertEqual(out["decision"], "deny")

    def test_gemini_replace_echo(self) -> None:
        out, _ = self.hook("gemini", {"session_id": "g", "cwd": str(self.repo), "hook_event_name": "BeforeTool",
                                      "tool_name": "replace", "tool_input": {
                                          "file_path": str(self.app), "old_string": "def f(x):\n    return x + 1",
                                          "new_string": "    return x + 1\ndef f(x):"}})
        self.assertIn("adds the same text back", out["reason"])

    def test_gemini_after_agent_review(self) -> None:
        base = {"session_id": "g", "cwd": str(self.repo)}
        self.hook("gemini", {**base, "hook_event_name": "BeforeAgent", "prompt": "x"})
        self.app.unlink()
        out, _ = self.hook("gemini", {**base, "hook_event_name": "AfterAgent", "stop_hook_active": False})
        self.assertEqual(out["decision"], "deny")
        self.assertIn("deleted src/app.py", out["reason"])

    # --- Cursor ---

    def test_cursor_shell_deny_and_allow(self) -> None:
        base = {"conversation_id": "k", "workspace_roots": [str(self.repo)], "hook_event_name": "beforeShellExecution"}
        out, _ = self.hook("cursor", {**base, "command": "git clean -fd", "cwd": str(self.repo)})
        self.assertEqual(out["permission"], "deny")
        self.assertIn("git clean", out["agent_message"])
        out, _ = self.hook("cursor", {**base, "command": "ls", "cwd": str(self.repo)})
        self.assertEqual(out, {"permission": "allow"})

    def test_cursor_prompt_continues_and_stop_follows_up(self) -> None:
        base = {"conversation_id": "k", "workspace_roots": [str(self.repo)]}
        out, _ = self.hook("cursor", {**base, "hook_event_name": "beforeSubmitPrompt", "prompt": "x"})
        self.assertEqual(out, {"continue": True})
        self.app.write_text("def g(y):\n    return y * 2\n\n\ndef f(x):\n    return x + 1\n")
        self.hook("cursor", {**base, "hook_event_name": "afterFileEdit", "file_path": str(self.app), "edits": []})
        out, _ = self.hook("cursor", {**base, "hook_event_name": "stop", "status": "completed", "loop_count": 0})
        self.assertIn("added back unchanged", out["followup_message"])
        out, _ = self.hook("cursor", {**base, "hook_event_name": "stop", "status": "completed", "loop_count": 1})
        self.assertEqual(out, {})

    def test_cursor_session_start_context(self) -> None:
        out, _ = self.hook("cursor", {"session_id": "k", "hook_event_name": "sessionStart",
                                      "workspace_roots": [str(self.repo)]})
        self.assertIn("Surgical mode is on", out["additional_context"])

    # --- GitHub Copilot CLI (camelCase, toolArgs may be a JSON string) ---

    def test_copilot_pre_tool(self) -> None:
        base = {"sessionId": "p", "cwd": str(self.repo), "hook_event_name": "preToolUse"}
        out, _ = self.hook("copilot", {**base, "toolName": "bash",
                                       "toolArgs": json.dumps({"command": "rm -rf src"})})
        self.assertEqual(out["permissionDecision"], "deny")
        out, _ = self.hook("copilot", {**base, "toolName": "edit", "toolArgs": {
            "path": str(self.app), "old_str": "x + 1", "new_str": "x + 2"}})
        self.assertEqual(out, {})

    def test_copilot_session_start(self) -> None:
        out, _ = self.hook("copilot", {"sessionId": "p", "cwd": str(self.repo), "hook_event_name": "sessionStart"})
        self.assertIn("Surgical mode is on", out["additionalContext"])

    # --- Devin / Windsurf ---

    def test_devin_exec_block(self) -> None:
        out, _ = self.hook("devin", {"session_id": "d", "cwd": str(self.repo), "hook_event_name": "PreToolUse",
                                     "tool_name": "exec", "tool_input": {"command": "terraform apply"}})
        self.assertEqual(out["decision"], "block")

    def test_hard_refusal_is_rendered_for_every_agent(self) -> None:
        shapes = {"codex": lambda o: o["hookSpecificOutput"]["permissionDecision"],
                  "gemini": lambda o: o["decision"], "copilot": lambda o: o["permissionDecision"],
                  "devin": lambda o: o["decision"]}
        names = {"codex": "Bash", "gemini": "run_shell_command", "copilot": "bash", "devin": "exec"}
        for agent, get in shapes.items():
            with self.subTest(agent=agent):
                out, _ = self.hook(agent, {"session_id": agent, "sessionId": agent, "cwd": str(self.repo),
                                           "hook_event_name": "PreToolUse" if agent != "gemini" else "BeforeTool",
                                           "tool_name": names[agent], "toolName": names[agent],
                                           "tool_input": {"command": "rm -rf ~"}, "toolArgs": {"command": "rm -rf ~"}})
                self.assertIn(get(out), {"deny", "block"})


if __name__ == "__main__":
    unittest.main()
