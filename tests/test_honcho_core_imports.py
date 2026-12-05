"""The Honcho plugin import repoint is exact, fails closed, and runs before the core-seam check."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("patch_honcho_core_imports", ROOT / "scripts" / "patch-honcho-core-imports.py")
patcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(patcher)

INIT = "import re\nfrom agent.skill_commands import extract_user_instruction_from_skill_message\nX = 1\n"
# Plugin 1.3.0's client.py imports nothing from hermes_state_common; the patch must leave it alone.
CLIENT = "import json\nfrom agent.secret_scope import get_secret\n"


def _plugin(tmp: Path, init: str = INIT, client: str = CLIENT) -> Path:
    plugin = tmp / "honcho"
    plugin.mkdir()
    (plugin / "__init__.py").write_text(init, encoding="utf-8")
    (plugin / "client.py").write_text(client, encoding="utf-8")
    return plugin


class HonchoCoreImportPatch(unittest.TestCase):
    def test_the_skill_import_moves_to_its_current_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = _plugin(Path(tmp))
            patcher.patch(plugin)
            init = (plugin / "__init__.py").read_text(encoding="utf-8")
            client = (plugin / "client.py").read_text(encoding="utf-8")
        self.assertIn("from session_rules.turns import extract_user_instruction_from_skill_message\n", init)
        self.assertNotIn("agent.skill_commands", init)
        self.assertTrue(init.endswith("X = 1\n"))
        self.assertEqual(client, CLIENT)

    def test_only_init_is_patched(self):
        self.assertEqual(set(patcher.REPLACEMENTS), {"__init__.py"})

    def test_a_pin_that_already_changed_the_import_stops_the_bake(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = _plugin(Path(tmp), INIT.replace("agent.skill_commands", "session_rules.turns"))
            with self.assertRaises(SystemExit):
                patcher.patch(plugin)

    def test_dockerfile_repoints_before_the_seam_check(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertLess(text.index("patch-honcho-core-imports.py /opt/hermes/plugins/memory/honcho"),
                        text.index("verify-honcho-plugin-core-seams.py /opt/hermes/plugins/memory/honcho /opt/hermes"))


if __name__ == "__main__":
    unittest.main()
