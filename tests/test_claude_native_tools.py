"""scripts/verify-claude-native-tools.py: the image checks fail when Claude Code has a tool the deny list lacks."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts/verify-claude-native-tools.py"
CLIENT = ROOT / "plugins/model-providers/claude-acp/client.py"
FAKE = """#!{python}
import json, sys
sys.stdin.readline()
tools = {tools!r}
if "--disallowedTools" in sys.argv:
    denied = sys.argv[sys.argv.index("--disallowedTools") + 1].split(",")
    tools = [tool for tool in tools if tool not in denied] + {always!r}
print("not json")
print(json.dumps({{"type": "system", "subtype": "init", "tools": tools}}), flush=True)
"""


def run(tools: list[str], always: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp, "claude")
        fake.write_text(FAKE.format(python=sys.executable, tools=tools, always=always or []), encoding="utf-8")
        os.chmod(fake, 0o755)
        return subprocess.run([sys.executable, str(VERIFIER), str(CLIENT), str(fake)], text=True, capture_output=True, timeout=60)


class ClaudeNativeToolsTests(unittest.TestCase):
    def test_a_release_with_only_known_tools_passes(self) -> None:
        result = run(["Bash", "CronCreate", "Workflow", "ToolSearch"])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_tool_that_is_not_on_the_list_fails_by_name(self) -> None:
        result = run(["Bash", "BrandNewTool", "ToolSearch"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("BrandNewTool", result.stderr)

    def test_a_listed_tool_that_survives_the_deny_list_fails(self) -> None:
        self.assertEqual(run(["Bash", "ToolSearch"], always=["Bash"]).returncode, 1)

    def test_a_list_that_proves_nothing_fails(self) -> None:
        for tools in ([], ["ToolSearch"]):
            with self.subTest(tools):
                self.assertEqual(run(tools).returncode, 1)

    def test_a_missing_claude_fails(self) -> None:
        result = subprocess.run([sys.executable, str(VERIFIER), str(CLIENT), "/nonexistent/claude"], capture_output=True)
        self.assertEqual(result.returncode, 1)

    def test_both_image_gates_ask_the_bundled_binary(self) -> None:
        workflow = (ROOT / ".github/workflows/fleet-image.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count("/verify-claude-native-tools.py /opt/hermes/plugins/model-providers/claude-acp/client.py\n"), 2)


if __name__ == "__main__":
    unittest.main()
