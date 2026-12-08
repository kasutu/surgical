"""Talk to surgical-mcp.py over stdio the way an MCP client does.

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

SERVER = Path(__file__).resolve().parent.parent / "scripts" / "surgical-mcp.py"
TEXT = "def f(x):\n    return x + 1\n\n\ndef g(y):\n    return y * 2\n"


class McpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "app.py"
        self.file.write_text(TEXT)
        self.proc = subprocess.Popen([sys.executable, str(SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.dir)})
        self.next_id = 0
        init = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "0"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")

    def tearDown(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()
        self.tmp.cleanup()

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        self.assertEqual(reply["id"], self.next_id)
        return reply

    def call(self, name: str, **arguments) -> tuple[str, bool]:
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})["result"]
        return result["content"][0]["text"], result["isError"]

    def test_lists_tools(self) -> None:
        names = [t["name"] for t in self.rpc("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["read_range", "replace_lines", "replace_range", "begin_task", "check_command",
                                 "check_edit", "review_changes"])

    def test_check_command(self) -> None:
        text, err = self.call("check_command", command="git push --force")
        self.assertFalse(err)
        self.assertIn("force-pushes", text)
        self.assertEqual(self.call("check_command", command="ls")[0], "No risks found.")
        self.assertIn("Do not run it", self.call("check_command", command="rm -rf ~")[0])

    def test_check_edit(self) -> None:
        text, _ = self.call("check_edit", file_path="app.py", old_text="def f(x):\n    return x + 1",
                            new_text="    return x + 1\ndef f(x):")
        self.assertIn("adds the same text back", text)

    def test_begin_and_review_changes(self) -> None:
        subprocess.run(["git", "-C", str(self.dir), "init", "-q"], check=True)
        text, err = self.call("review_changes")
        self.assertTrue(err)
        self.assertIn("begin_task", text)
        text, err = self.call("begin_task")
        self.assertFalse(err, text)
        self.file.write_text(TEXT.replace("    return", "        return"))
        text, _ = self.call("review_changes", finish=True)
        self.assertIn("only in whitespace", text)
        self.assertTrue(self.call("review_changes")[1])  # finished: no baseline left

    def test_read_range_numbers_lines(self) -> None:
        text, err = self.call("read_range", file_path="app.py", start_line=5, end_line=6)
        self.assertFalse(err)
        self.assertIn("5\tdef g(y):\n6\t    return y * 2", text)

    def test_replace_range_changes_only_the_span(self) -> None:
        text, err = self.call("replace_range", file_path=str(self.file), start_line=2, start_col=16,
                              end_line=2, end_col=17, expected_text="1", new_text="2")
        self.assertFalse(err, text)
        self.assertEqual(self.file.read_text(), TEXT.replace("x + 1", "x + 2"))

    def test_replace_range_insert(self) -> None:
        _, err = self.call("replace_range", file_path=str(self.file), start_line=1, start_col=1,
                           end_line=1, end_col=1, expected_text="", new_text="import os\n\n\n")
        self.assertFalse(err)
        self.assertEqual(self.file.read_text(), "import os\n\n\n" + TEXT)

    def test_replace_range_append_at_end(self) -> None:
        _, err = self.call("replace_range", file_path=str(self.file), start_line=7, start_col=1,
                           end_line=7, end_col=1, expected_text="", new_text="\n\nh = 1\n")
        self.assertFalse(err)
        self.assertTrue(self.file.read_text().endswith("y * 2\n\n\nh = 1\n"))

    def test_stale_expected_text_writes_nothing(self) -> None:
        text, err = self.call("replace_range", file_path=str(self.file), start_line=2, start_col=16,
                              end_line=2, end_col=17, expected_text="9", new_text="2")
        self.assertTrue(err)
        self.assertIn('found "1"', text)
        self.assertEqual(self.file.read_text(), TEXT)

    def test_out_of_range_column(self) -> None:
        text, err = self.call("replace_range", file_path=str(self.file), start_line=1, start_col=40,
                              end_line=1, end_col=41, expected_text="", new_text="x")
        self.assertTrue(err)
        self.assertIn("valid columns 1..10", text)

    def test_replace_lines(self) -> None:
        _, err = self.call("replace_lines", file_path=str(self.file), start_line=5, end_line=6,
                           expected_text="def g(y):\n    return y * 2", new_text="def g(y):\n    return y * 3")
        self.assertFalse(err)
        self.assertEqual(self.file.read_text(), TEXT.replace("y * 2", "y * 3"))

    def test_replace_lines_delete(self) -> None:
        _, err = self.call("replace_lines", file_path=str(self.file), start_line=3, end_line=6,
                           expected_text="\n\ndef g(y):\n    return y * 2", new_text="")
        self.assertFalse(err)
        self.assertEqual(self.file.read_text(), "def f(x):\n    return x + 1\n")

    def test_replace_lines_mismatch_shows_current_lines(self) -> None:
        text, err = self.call("replace_lines", file_path=str(self.file), start_line=1, end_line=1,
                              expected_text="def h(x):", new_text="def k(x):")
        self.assertTrue(err)
        self.assertIn("1\tdef f(x):", text)
        self.assertEqual(self.file.read_text(), TEXT)

    def test_crlf_is_preserved(self) -> None:
        self.file.write_bytes(TEXT.replace("\n", "\r\n").encode())
        _, err = self.call("replace_lines", file_path=str(self.file), start_line=2, end_line=2,
                           expected_text="    return x + 1", new_text="    return x + 2\n    # done")
        self.assertFalse(err)
        data = self.file.read_bytes()
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertIn(b"x + 2\r\n    # done\r\n", data)

    def test_mode_is_preserved(self) -> None:
        self.file.chmod(0o755)
        self.call("replace_range", file_path=str(self.file), start_line=1, start_col=5,
                  end_line=1, end_col=6, expected_text="f", new_text="h")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o755)

    def test_unknown_method(self) -> None:
        self.assertEqual(self.rpc("nope")["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
