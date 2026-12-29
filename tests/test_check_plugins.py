"""scripts/check-plugins.py: every plugin we write passes Hermes' own checker, and a bad one fails.

The real checks need the Agent revision this repository pins (release/agent-image-manifest.json or
image/ci-release.json), which CI names in HERMES_AGENT_SRC or HERMES_CORE_SOURCE.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check-plugins.py"
AGENT = os.environ.get("HERMES_AGENT_SRC") or os.environ.get("HERMES_CORE_SOURCE")
SPEC = importlib.util.spec_from_file_location("check_plugins", SCRIPT)
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

HOOKS = "provides_hooks: [on_session_start]\n"
TOOLS = "provides_tools: [made_up_echo]\n"
HOOK = "def register(ctx):\n    ctx.register_hook('on_session_start', lambda **_: None)\n"
SDK = ("from hermes_sdk import Plugin, ToolCall\n\nplugin = Plugin()\n\n\n"
       "@plugin.tool\ndef made_up_echo(ctx: ToolCall, text: str) -> str:\n"
       "    \"\"\"Return the text.\"\"\"\n    return text\n")


def lists(old=(), copied=(), **imports):
    return {"copied": dict.fromkeys(copied, "https://example.invalid/source"), "old_style": dict.fromkeys(old, "why"),
            "imports": {f"plugins/{name}": {"why": "why", "names": names} for name, names in imports.items()}}


class ListTests(unittest.TestCase):
    def test_lists_may_shrink_but_not_grow(self):
        base = lists(old=["plugins/a", "plugins/b"], a=["x.one", "x.two"])
        for head in (base, lists(), lists(old=["plugins/a"], a=["x.two"]), lists(old=["plugins/a"], a=["y.moved"])):
            self.assertEqual(check.growth(base, head), [])
        for head in (lists(old=["plugins/a", "plugins/new"]), lists(a=["x.one", "x.two", "x.three"]),
                     lists(new=["x.one"]), lists(copied=["plugins/a"])):
            self.assertEqual(len(check.growth(base, head)), 1, head)

    def test_sdk_gap_allows_only_the_named_hook(self):
        base = lists(old=["plugins/a"])
        self.assertEqual(len(check.growth(base, {**base, "sdk_gap": {"plugins/a": "why"}})), 1)
        with tempfile.TemporaryDirectory() as root:
            def problems(body):
                Path(root, "__init__.py").write_text("def register(ctx):\n" + body)
                return check.sdk_gap_problems(Path(root))
            self.assertEqual(problems("    ctx.register_platform_handler('slack', print)\n"), [])
            for body in ("    ctx.register_hook('on_session_start', print)\n", "    helper(ctx)\n",
                         "    ctx.register_platform_handler('slack', print)\n    other = ctx\n"):
                self.assertEqual(len(problems(body)), 1, body)

    def test_base_revision_is_compared(self):
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                               check=True, capture_output=True)
            def run(base):
                return subprocess.run([sys.executable, str(SCRIPT), "--root", root, "--base", base],
                                      capture_output=True, text=True)
            path = Path(root, check.LISTS)
            path.parent.mkdir()
            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "before the check")
            path.write_text(json.dumps(lists(old=["plugins/a"])))
            self.assertEqual(run("HEAD").returncode, 0)
            git("add", "-A")
            git("commit", "-q", "-m", "lists")
            path.write_text(json.dumps(lists(old=["plugins/a", "plugins/b"])))
            grown = run("HEAD")
            self.assertEqual((grown.returncode, "plugins/b" in grown.stdout), (1, True), grown)
            self.assertNotEqual(run("0" * 40).returncode, 0, "an unknown base must not pass")

    def test_every_listed_folder_has_a_reason(self):
        ours = json.loads((ROOT / check.LISTS).read_text())
        self.assertTrue(all(ours["sdk_gap"].values()))
        self.assertTrue(all(ours["old_style"].values()) and all(e["why"] for e in ours["imports"].values()))
        self.assertTrue(all(source.startswith("https://") for source in ours["copied"].values()))


@unittest.skipUnless(AGENT, "needs the pinned Agent source")
class AgentTests(unittest.TestCase):
    def run_check(self, root):
        done = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--agent-source", AGENT],
                              capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def made_up(self, plugins, allowed):
        """Check made-up plugins, {name: (code, manifest lines)}; return {name: its part of the output}."""
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "init", "-q", root], check=True)
            for name, (code, manifest) in plugins.items():
                plugin = Path(root, "plugins", name)
                plugin.mkdir(parents=True)
                (plugin / "plugin.yaml").write_text(
                    f"name: {name}\nversion: 1.0.0\ndescription: Made up for this test\nauthor: test\n{manifest}")
                (plugin / "__init__.py").write_text(code)
            path = Path(root, check.LISTS)
            path.parent.mkdir()
            path.write_text(json.dumps(allowed))
            code, output = self.run_check(root)
        parts = {part.split("plugins/", 1)[1].split(" ", 1)[0]: part
                 for part in re.split(r"^(?=ok    |FAIL  )", output, flags=re.M) if "plugins/" in part}
        self.assertEqual(set(parts), set(plugins), output)
        self.assertEqual(code, int(any(part.startswith("FAIL") for part in parts.values())), output)
        return parts

    def test_every_plugin_we_write_passes(self):
        code, output = self.run_check(ROOT)
        print(output)
        self.assertEqual(code, 0, output)

    def test_good_plugins_pass(self):
        # A converted plugin passes while the lists still name it, so a conversion need not edit them.
        parts = self.made_up({"listed": (HOOK, HOOKS), "sdk": (SDK, TOOLS), "converted": (SDK, TOOLS)},
                             lists(old=["plugins/listed", "plugins/converted"], converted=["tools.gone"]))
        for name, part in parts.items():
            self.assertTrue(part.startswith("ok"), part)
            self.assertIn("(old style)" if name == "listed" else "(hermes_sdk)", part)

    def test_bad_plugins_fail(self):
        cases = {
            "not-on-sdk": (HOOK, HOOKS, "must be built on hermes_sdk"),
            "undeclared-hook": (HOOK, "", "on_session_start"),
            "missing-import": ("import tools.not_there\n" + HOOK, HOOKS, "not_there"),
            "new-import": ("from hermes_cli.plugins import VALID_HOOKS\n" + HOOK, HOOKS,
                           "outside its public plugin API: hermes_cli.plugins.VALID_HOOKS"),
            "sdk-stale-manifest": (SDK, "", "Stale provides_tools"),
            "sdk-new-import": ("from hermes_cli.config import load_config_readonly\n" + SDK, TOOLS,
                               "outside hermes_sdk: hermes_cli.config.load_config_readonly"),
            "sdk-with-register": (SDK + HOOK, TOOLS, "legacy register(ctx)"),
        }
        parts = self.made_up({name: case[:2] for name, case in cases.items()},
                             lists(old=[f"plugins/{name}" for name in cases if name != "not-on-sdk"]))
        for name, part in parts.items():
            with self.subTest(name):
                self.assertTrue(part.startswith("FAIL"), part)
                self.assertIn(cases[name][2], part)


if __name__ == "__main__":
    unittest.main()
