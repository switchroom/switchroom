"""The baked Honcho plugin must fail the bake, loudly, when Agent core lacks an import it needs at load time."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "verify_honcho_plugin_core_seams", ROOT / "scripts" / "verify-honcho-plugin-core-seams.py")
seams = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(seams)

PLUGIN = (
    "from agent.skill_commands import extract_user_instruction_from_skill_message\n"
    "from agent.memory_provider import MemoryProvider\n"
    "from . import sibling\n"
    "def lazy():\n"
    "    from hermes_cli.plugin_compat import warn_once  # lazy, not a load-time requirement\n"
    "class Provider:\n"
    "    def get_tool_schemas(self):\n"
    "        if self._cron_skipped:\n"
    "            return []\n"
    "        return list(ALL_TOOL_SCHEMAS)\n"
)

CORE = {
    "agent/skill_commands.py": "def extract_user_instruction_from_skill_message(c):\n    return c\n",
    "agent/memory_provider.py": "class MemoryProvider:\n    pass\n",
}


def _tool_schemas(**changes: set[str] | None) -> str:
    """The plugin's tool list, cut down to names and arguments; a tool changed to None is left out."""
    tools = [{"name": name, "parameters": {"properties": dict.fromkeys(sorted(arguments), {})}}
             for name, arguments in (seams.TOOLS | changes).items() if arguments is not None]
    return f"ALL_TOOL_SCHEMAS = {tools!r}\n"


def _tree(root: Path, core_files: dict[str, str]) -> tuple[Path, Path]:
    plugin, core = root / "plugin", root / "core"
    plugin.mkdir()
    (plugin / "__init__.py").write_text(PLUGIN, encoding="utf-8")
    (plugin / "tool_schemas.py").write_text(_tool_schemas(), encoding="utf-8")
    for rel, text in core_files.items():
        target = core / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return plugin, core


class CoreSeamTests(unittest.TestCase):
    def test_complete_core_passes_and_lazy_imports_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin, core = _tree(Path(tmp), CORE)
            self.assertEqual(seams.find_missing(plugin, core), [])
            self.assertEqual(seams.main(["x", str(plugin), str(core)]), 0)

    def test_missing_name_is_reported_and_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin, core = _tree(Path(tmp), {
                "agent/skill_commands.py": "def other():\n    pass\n",
                "agent/memory_provider.py": "class MemoryProvider:\n    pass\n",
            })
            missing = seams.find_missing(plugin, core)
            self.assertEqual(len(missing), 1)
            self.assertIn("extract_user_instruction_from_skill_message", missing[0])
            self.assertEqual(seams.main(["x", str(plugin), str(core)]), 1)

    def test_missing_module_is_reported_and_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin, core = _tree(Path(tmp), {"agent/memory_provider.py": "class MemoryProvider:\n    pass\n"})
            missing = seams.find_missing(plugin, core)
            self.assertEqual(len(missing), 1)
            self.assertIn("module agent.skill_commands not found", missing[0])

    def test_missing_directories_fail(self):
        self.assertEqual(seams.main(["x", "/nonexistent-plugin", "/nonexistent-core"]), 2)

    def _check(self, schemas: str, provider: str = PLUGIN) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            plugin, core = _tree(Path(tmp), CORE)
            (plugin / "tool_schemas.py").write_text(schemas, encoding="utf-8")
            (plugin / "__init__.py").write_text(provider, encoding="utf-8")
            problems = seams.tool_problems(plugin)
            self.assertEqual(seams.main(["x", str(plugin), str(core)]), 1 if problems else 0)
            return problems

    def test_reviewed_plugin_versions_pass(self):
        conclude = seams.TOOLS["honcho_conclude"]
        self.assertEqual(self._check(_tool_schemas()), [])  # 1.3.3
        self.assertEqual(self._check(_tool_schemas(honcho_conclude=conclude - {"delete_ids"} | {"delete_id"})), [])  # 1.3.2

    def test_any_other_way_to_delete_fails(self):
        conclude, profile = seams.TOOLS["honcho_conclude"], seams.TOOLS["honcho_profile"]
        cases = {
            "argument renamed": (dict(honcho_conclude=conclude - {"delete_ids"} | {"remove_ids"}), ["honcho_conclude"]),
            "argument added": (dict(honcho_conclude=conclude | {"delete_all"}), ["honcho_conclude"]),
            "both delete arguments": (dict(honcho_conclude=conclude | {"delete_id"}), ["honcho_conclude"]),
            "tool renamed": (dict(honcho_conclude=None, honcho_forget=conclude), ["honcho_conclude", "honcho_forget"]),
            "new tool that deletes": (dict(honcho_forget={"delete_ids"}), ["honcho_forget"]),
            "another tool learns to delete": (dict(honcho_profile=profile | {"delete_ids"}), ["honcho_profile"]),
            "tool gone": (dict(honcho_search=None), ["honcho_search"]),
        }
        for name, (changes, tools) in cases.items():
            with self.subTest(name):
                self.assertEqual([line.split(":")[0] for line in self._check(_tool_schemas(**changes))], tools)

    def test_tools_added_outside_the_list_fail(self):
        for provider in (PLUGIN.replace("list(ALL_TOOL_SCHEMAS)", "[*ALL_TOOL_SCHEMAS, FORGET]"),
                         PLUGIN.replace("get_tool_schemas", "tool_schemas")):
            with self.subTest(provider=provider):
                self.assertIn("get_tool_schemas()", self._check(_tool_schemas(), provider)[0])

    def test_dockerfile_runs_check_after_plugin_install(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertLess(text.index('hermes-plugin-honcho/." /opt/hermes/plugins/memory/honcho/'),
                        text.index("verify-honcho-plugin-core-seams.py /opt/hermes/plugins/memory/honcho /opt/hermes"))


if __name__ == "__main__":
    unittest.main()
