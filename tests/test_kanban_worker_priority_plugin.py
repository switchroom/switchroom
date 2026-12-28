"""kanban-worker-priority: the package's public contract. Behaviour runs on the SDK test kit in
test_plugin_sdk_kanban_worker_priority.py, which needs Hermes."""
from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kanban-worker-priority"
CONTRACT = ROOT / "contracts" / "plugins.json"
HERMES = {"agent", "gateway", "hermes_cli", "hermes_constants", "hermes_sdk", "hermes_yaml", "tools"}


class WorkerPriorityContractTests(unittest.TestCase):
    def test_manifest_and_contract(self):
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: kanban-worker-priority", manifest)
        self.assertIn("- on_kanban_worker_spawned", manifest)
        self.assertIn('requires_hermes: ">=1.1.0"', manifest)  # first release with hermes_sdk
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        self.assertEqual(len([c for c in contract["components"] if c["id"] == "kanban-worker-priority"]), 1)

    def test_hermes_is_reached_through_the_sdk_plus_one_named_import(self):
        """The SDK has no route to ``plugins.config.<id>``, so exactly one config reader stays."""
        tree = ast.parse((PLUGIN / "__init__.py").read_text(encoding="utf-8"))
        names = {f"{node.module}.{a.name}" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                 for a in node.names}
        names |= {a.name for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
        hermes = {name for name in names if name.split(".")[0] in HERMES}
        self.assertIn("hermes_sdk.Plugin", hermes)
        self.assertEqual({name for name in hermes if name.split(".")[0] != "hermes_sdk"},
                         {"hermes_cli.config.load_config_readonly"})


if __name__ == "__main__":
    unittest.main()
