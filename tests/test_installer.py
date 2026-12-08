"""Install into a scratch HOME and check each agent's config, then uninstall.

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

CLI = Path(__file__).resolve().parent.parent / "scripts" / "surgical.py"
AGENTS = ["codex", "gemini", "cursor", "copilot", "devin"]


class InstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        # Existing user settings that must survive.
        (self.home / ".gemini").mkdir()
        (self.home / ".gemini" / "settings.json").write_text(json.dumps({"theme": "dark", "hooks": {
            "BeforeTool": [{"matcher": "x", "hooks": [{"type": "command", "command": "mine.sh"}]}]}}))
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "config.toml").write_text('model = "gpt"\n\n[mcp_servers.other]\ncommand = "x"\n')

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def cli(self, *args: str) -> str:
        env = {**os.environ, "HOME": str(self.home)}
        for key in ("CODEX_HOME", "COPILOT_HOME", "APPDATA"):
            env.pop(key, None)
        proc = subprocess.run([sys.executable, str(CLI), *args], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def read(self, rel: str):
        return json.loads((self.home / rel).read_text())

    def test_install_and_uninstall(self) -> None:
        self.cli("install", *AGENTS)

        codex = self.read(".codex/hooks.json")["hooks"]
        self.assertEqual(set(codex), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"})
        self.assertIn("--agent codex", codex["PreToolUse"][0]["hooks"][0]["command"])
        toml = (self.home / ".codex" / "config.toml").read_text()
        self.assertIn("[mcp_servers.surgical]", toml)
        self.assertIn("[mcp_servers.other]", toml)

        gemini = self.read(".gemini/settings.json")
        self.assertEqual(gemini["theme"], "dark")
        self.assertEqual(len(gemini["hooks"]["BeforeTool"]), 2)
        self.assertIn("surgical", gemini["mcpServers"])

        cursor = self.read(".cursor/hooks.json")
        self.assertEqual(cursor["version"], 1)
        self.assertIn("--agent cursor", cursor["hooks"]["beforeShellExecution"][0]["command"])
        self.assertIn("surgical", self.read(".cursor/mcp.json")["mcpServers"])

        copilot = self.read(".copilot/hooks/surgical.json")
        self.assertIn("--agent copilot", copilot["hooks"]["preToolUse"][0]["bash"])
        self.assertIn("--agent devin", json.dumps(self.read(".config/devin/config.json")))

        # Installing twice does not duplicate entries.
        self.cli("install", *AGENTS)
        self.assertEqual(len(self.read(".gemini/settings.json")["hooks"]["BeforeTool"]), 2)
        self.assertEqual(len(self.read(".codex/hooks.json")["hooks"]["Stop"]), 1)
        self.assertEqual((self.home / ".codex" / "config.toml").read_text().count("[mcp_servers.surgical]"), 1)

        status = self.cli("status")
        self.assertIn("gemini   found=yes  installed=yes", status)

        self.cli("uninstall", *AGENTS)
        gemini = self.read(".gemini/settings.json")
        self.assertEqual(gemini["hooks"]["BeforeTool"][0]["hooks"][0]["command"], "mine.sh")
        self.assertNotIn("surgical", gemini.get("mcpServers", {}))
        self.assertEqual(self.read(".codex/hooks.json")["hooks"], {})
        toml = (self.home / ".codex" / "config.toml").read_text()
        self.assertNotIn("surgical", toml)
        self.assertIn("[mcp_servers.other]", toml)
        self.assertFalse((self.home / ".copilot" / "hooks" / "surgical.json").exists())
        self.assertTrue((self.home / ".gemini" / "settings.json.surgical-bak").exists())

    def test_with_serena(self) -> None:
        bindir = self.home / "bin"
        bindir.mkdir()
        fake = bindir / "serena"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        (self.home / ".cursor").mkdir()
        (self.home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"serena": {"command": "mine"}}}))
        env_path = f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"
        old = os.environ.get("PATH")
        os.environ["PATH"] = env_path
        try:
            self.cli("install", "--with-serena", *AGENTS)
            toml = (self.home / ".codex" / "config.toml").read_text()
            self.assertIn("[mcp_servers.serena]", toml)
            self.assertIn("--context=codex", toml)
            gemini = self.read(".gemini/settings.json")["mcpServers"]["serena"]
            self.assertEqual(gemini["command"], str(fake))
            self.assertIn("--project-from-cwd", gemini["args"])
            self.assertIn("--context=copilot-cli", self.read(".copilot/mcp-config.json")["mcpServers"]["serena"]["args"])
            # An existing serena entry is left alone.
            self.assertEqual(self.read(".cursor/mcp.json")["mcpServers"]["serena"], {"command": "mine"})

            self.cli("install", "--with-serena", "codex")
            self.assertEqual((self.home / ".codex" / "config.toml").read_text().count("[mcp_servers.serena]"), 1)

            self.cli("uninstall", "--with-serena", *AGENTS)
            toml = (self.home / ".codex" / "config.toml").read_text()
            self.assertNotIn("serena", toml)
            self.assertIn("[mcp_servers.other]", toml)
            self.assertNotIn("serena", self.read(".gemini/settings.json").get("mcpServers", {}))
            # The user's own serena entry survives uninstall too.
            self.assertEqual(self.read(".cursor/mcp.json")["mcpServers"]["serena"], {"command": "mine"})
        finally:
            os.environ["PATH"] = old or ""

    def test_unknown_agent(self) -> None:
        env = {**os.environ, "HOME": str(self.home)}
        proc = subprocess.run([sys.executable, str(CLI), "install", "nope"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
