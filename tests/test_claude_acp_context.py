"""Provider discovery and context resolution against real Agent source.

The required CI lane supplies HERMES_AGENT_SRC and runs this file separately
from unit tests that install module stubs. Import failures fail that lane.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SOURCE = os.environ.get("HERMES_AGENT_SRC", "")


@unittest.skipUnless(SOURCE, "real Agent source is supplied by the integration lane")
class ClaudeACPContextTests(unittest.TestCase):
    def probe(self, assertions: str) -> None:
        with tempfile.TemporaryDirectory(prefix="claude-acp-context-") as directory:
            home = Path(directory)
            shutil.copytree(
                ROOT / "plugins/model-providers/claude-acp",
                home / "plugins/model-providers/claude-acp",
            )
            (home / "config.yaml").write_text("{}\n")
            code = "\n".join((
                "import sys",
                "sys.path.insert(0, sys.argv[1])",
                "from providers import get_provider_profile",
                "from agent.model_metadata import get_model_context_length",
                "profile = get_provider_profile('claude-acp')",
                "assert profile is not None, 'Claude ACP plugin was not discovered'",
                assertions,
            ))
            result = subprocess.run(
                [sys.executable, "-c", code, str(Path(SOURCE).resolve())],
                cwd=home,
                env={"PATH": os.defpath, "HOME": str(home), "HERMES_HOME": str(home),
                     "HERMES_RUNTIME_DIR": str(home / "runtime"), "TZ": "UTC"},
                text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plugin_declares_only_its_annotated_model_and_alias_resolves(self) -> None:
        self.probe("\n".join((
            "assert profile.get_model_context_length(' OPUS[1M] ') == 1_000_000",
            "assert profile.get_model_context_length('opus') is None",
            "assert profile.get_model_context_length('sonnet') is None",
            "assert get_provider_profile('anthropic').get_model_context_length('opus[1m]') is None",
            "assert get_model_context_length('opus[1m]', provider='claude-acp', base_url='acp://claude') == 1_000_000",
            "assert get_model_context_length('opus[1m]', provider='claude-code-acp', base_url='acp://claude') == 1_000_000",
        )))

    def test_explicit_user_overrides_win_over_plugin_metadata(self) -> None:
        self.probe("\n".join((
            "assert get_model_context_length('opus[1m]', provider='claude-acp', base_url='acp://claude', config_context_length=65536) == 65536",
            "assert get_model_context_length('opus[1m]', provider='claude-code-acp', base_url='acp://claude', config_context_length=32768) == 32768",
        )))



@unittest.skipUnless(SOURCE, "real Agent source is supplied by the integration lane")
class ClaudeAccountConnectorsTests(unittest.TestCase):
    """The sibling connectors plugin, on the pinned Agent's SDK."""

    TOOLS = ("claude_connector_call", "claude_connector_search")

    @classmethod
    def setUpClass(cls) -> None:
        paths = mock.patch.object(sys, "path", [str(Path(SOURCE).resolve()), *sys.path])
        paths.start()
        cls.addClassCleanup(paths.stop)
        folder = ROOT / "plugins/claude-account-connectors"
        spec = importlib.util.spec_from_file_location(
            "connectors_sdk_test", folder / "__init__.py", submodule_search_locations=[str(folder)])
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        cls.addClassCleanup(sys.modules.pop, spec.name)
        cls.addClassCleanup(sys.modules.pop, spec.name + ".plugin", None)
        spec.loader.exec_module(cls.module)

    @contextlib.contextmanager
    def host(self, **settings):
        from hermes_sdk.testing import FakeServices, TestHost
        with mock.patch.object(self.module, "NativeBackend") as backend:
            backend.return_value.run.return_value = {"status": "completed", "retry": False}
            with TestHost(self.module.plugin, services=FakeServices(settings=settings)) as host:
                yield host, backend

    def test_declares_both_tools_in_the_existing_toolset(self) -> None:
        tools = {tool.name: tool for tool in self.module.plugin.tools}
        self.assertEqual(tuple(sorted(tools)), self.TOOLS)
        self.assertEqual({tool.toolset for tool in tools.values()}, {"claude_account_connectors"})
        schemas = {name: tool.schema["parameters"] for name, tool in tools.items()}
        self.assertEqual(schemas["claude_connector_search"]["properties"], {"query": {"type": "string", "maxLength": 2000}})
        self.assertEqual(schemas["claude_connector_call"]["properties"],
                         {"tool": {"type": "string"}, "arguments": {"type": "object"}})
        for schema in schemas.values():
            self.assertEqual(schema["required"], list(schema["properties"]))

    def test_only_enabled_true_turns_the_tools_on(self) -> None:
        from hermes_sdk import ToolError
        for settings in ({}, {"enabled": False}, {"enabled": None}, {"enabled": "true"}, {"enabled": 1}):
            with self.subTest(settings=settings), self.host(**settings) as (host, backend):
                for name in self.TOOLS:
                    self.assertFalse(host.is_tool_available(name))
                    self.assertIsInstance(host.call_tool(name, {"query": "x"}), ToolError)
                backend.assert_not_called()
        with self.host(enabled=True) as (host, _):
            self.assertTrue(all(host.is_tool_available(name) for name in self.TOOLS))

    def test_settings_reach_the_worker(self) -> None:
        with self.host(enabled=True) as (_, backend):
            backend.assert_called_once_with("sonnet", 90)
        with self.host(enabled=True, worker_model="haiku", timeout=30) as (_, backend):
            backend.assert_called_once_with("haiku", 30)

    def test_a_bad_worker_model_refuses_at_load(self) -> None:
        from hermes_sdk.testing import FakeServices, TestHost
        with self.assertRaisesRegex(ValueError, "unsupported worker model"):
            with TestHost(self.module.plugin, services=FakeServices(settings={"enabled": True, "worker_model": "gpt-9"})):
                self.fail("loaded")

    def test_bad_input_keeps_the_plugins_own_answer(self) -> None:
        invalid = {"status": "invalid_input", "retry": False}
        name = "mcp__claude_ai_Example__read"
        with self.host(enabled=True) as (host, backend):
            for args in ({}, {"query": ""}, {"query": " "}, {"query": 5}, {"query": None}, {"query": "x" * 2001}):
                with self.subTest(args=args):
                    self.assertEqual(host.call_tool("claude_connector_search", args), invalid)
            for args in ({}, {"tool": "Bash", "arguments": {}}, {"tool": name}, {"tool": name, "arguments": "text"},
                         {"tool": name, "arguments": '{"count": 1}'}):
                with self.subTest(args=args):
                    self.assertEqual(host.call_tool("claude_connector_call", args), invalid)
            backend.return_value.run.assert_not_called()
            extra = {"tool": name, "arguments": {"count": 1}, "why": "models add these"}
            self.assertEqual(host.call_tool("claude_connector_call", extra)["status"], "completed")
            self.assertEqual(backend.return_value.run.call_args.kwargs["arguments"], {"count": 1})

    def press_stop(self, isolation: str, mode: str, route: str = "direct") -> dict:
        with tempfile.TemporaryDirectory(prefix="claude-connectors-") as home:
            result = subprocess.run(
                [sys.executable, str(ROOT / "tests/fixtures/claude_connector_stop.py"),
                 str(Path(SOURCE).resolve()), home, isolation, mode, route],
                cwd=home, env={"PATH": os.defpath, "HOME": home, "HERMES_HOME": home, "TMPDIR": home,
                               "HERMES_RUNTIME_DIR": str(Path(home) / "runtime"), "TZ": "UTC"},
                text=True, capture_output=True, timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_a_real_call_completes_in_both_isolation_modes(self) -> None:
        for isolation in ("in_process", "host"):
            with self.subTest(isolation=isolation):
                result = self.press_stop(isolation, "normal")["result"]
                self.assertEqual((result["status"], result["rawOutput"]), ("completed", {"value": 42}), result)

    def test_stop_ends_the_call_it_was_aimed_at(self) -> None:
        """Before approval nothing ran; after approval the outcome is unknown. Never a retry."""
        for isolation in ("in_process", "host"):
            for mode, route, status in (("stall_before", "direct", "no_execution"),
                                        ("stall_after", "direct", "unknown_outcome"),
                                        ("stall_after", "worker", "unknown_outcome")):
                with self.subTest(isolation=isolation, mode=mode, route=route):
                    report = self.press_stop(isolation, mode, route)
                    self.assertTrue(report["stalled"], report)
                    self.assertTrue(report["survived_another_stop"], report)
                    self.assertLess(report["seconds_to_stop"], 5, report)  # the call's own limit is 60
                    self.assertEqual((report["result"]["status"], report["result"]["retry"]), (status, False), report)


if __name__ == "__main__":
    unittest.main()
