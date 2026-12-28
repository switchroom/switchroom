"""The read-only source tools, called through Hermes' own plugin test kit. Needs an Agent that has hermes_sdk."""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # the Agent has a `tests` package too
if os.environ.get("HERMES_AGENT_SRC"):
    sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])

from readonly_source_cases import ROOT, BoundaryCases, SnapshotCase, refusal

PLUGIN = ROOT / "plugins" / "readonly-source"
SCHEMAS = {
    "source_list": {
        "type": "object", "additionalProperties": False,
        "properties": {"repository": {"type": "string"}},
        "required": ["repository"],
    },
    "source_read": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "repository": {"type": "string"}, "path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        "required": ["repository", "path"],
    },
    "source_search": {
        "type": "object", "additionalProperties": False,
        "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 256}, "repository": {"type": "string"}},
        "required": ["query"],
    },
}


def load_plugin():
    spec = importlib.util.spec_from_file_location(
        "readonly_source_sdk_plugin", PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.plugin


@unittest.skipUnless(importlib.util.find_spec("hermes_sdk"), "needs an Agent with hermes_sdk")
class SdkToolTests(BoundaryCases, SnapshotCase):
    """Every refusal must reach the model as the plugin wrote it, never as a generic argument error."""

    settings: dict[str, object] | None = None

    def call(self, tool: str, arguments: dict[str, object]) -> object:
        from hermes_sdk.testing import FakeServices, TestHost

        settings = {"roots": self.roots} if self.settings is None else self.settings
        with TestHost(load_plugin(), services=FakeServices(settings=settings)) as host:
            return host.call_tool(tool, arguments)

    def test_tools_keep_their_names_toolset_and_inputs(self) -> None:
        tools = load_plugin().tools
        self.assertEqual({tool.name: tool.schema["parameters"] for tool in tools}, SCHEMAS)
        self.assertEqual({tool.toolset for tool in tools}, {"source_snapshot"})

    def test_an_extra_argument_cannot_widen_access(self) -> None:
        self.assertEqual(
            self.call("source_read", {"repository": "demo", "path": "../outside/secret.txt", "roots": {"demo": "/"}}),
            refusal("path_not_allowed"))

    def test_without_usable_roots_there_is_nothing_to_read(self) -> None:
        for settings in ({}, {"roots": None}, {"roots": {}}, {"roots": ["/etc"]}, {"roots": "/etc"}):
            with self.subTest(settings=settings):
                self.settings = settings
                self.assertEqual(self.call("source_list", {"repository": "demo"}), refusal("unknown_repository"))


if __name__ == "__main__":
    unittest.main()
