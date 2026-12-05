"""HF-757: the baked Honcho plugin moves profiles onto the shipped SDK."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SDK_LOCK = ROOT / "release" / "honcho-sdk-requirements.txt"
# Dependency block of hermes-plugin-honcho/pyproject.toml shaped like the pinned plugin's.
PINNED_PYPROJECT = '''[project]
name = "hermes-plugin-honcho"
version = "1.3.0"
dependencies = [
    "honcho-ai>=2.2.0,<3",
    "httpx>=0.27,<1",
]
'''


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


floor = _load("patch_honcho_sdk_floor", "patch-honcho-sdk-floor.py")


class SdkFloor(unittest.TestCase):
    def test_floor_matches_the_reviewed_sdk_lock(self):
        version = floor.reviewed_version(SDK_LOCK.read_text(encoding="utf-8"))
        patched = floor.patch_pyproject(PINNED_PYPROJECT, version)
        self.assertIn(f'"honcho-ai>={version},<3"', patched)
        self.assertNotIn('"honcho-ai>=2.2.0,<3"', patched)
        self.assertIn('"httpx>=0.27,<1"', patched)

    def test_main_rewrites_the_plugin_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            (plugin / "pyproject.toml").write_text(PINNED_PYPROJECT, encoding="utf-8")
            lock = plugin / "lock.txt"
            lock.write_text("honcho-ai==2.9.0 \\\n    --hash=sha256:00\n", encoding="utf-8")
            self.assertEqual(floor.main(["x", str(plugin), str(lock)]), 0)
            self.assertIn('"honcho-ai>=2.9.0,<3"', (plugin / "pyproject.toml").read_text(encoding="utf-8"))

    def test_fails_closed_on_unexpected_shapes(self):
        with self.assertRaises(SystemExit):
            floor.reviewed_version("honcho-ai>=2.9.0\n")
        with self.assertRaises(SystemExit):
            floor.patch_pyproject(PINNED_PYPROJECT.replace("honcho-ai>=2.2.0,<3", "honcho-ai"), "2.9.0")
        with self.assertRaises(SystemExit):  # never lower a floor the plugin raised itself
            floor.patch_pyproject(PINNED_PYPROJECT.replace("2.2.0", "3.1.0"), "2.9.0")


if __name__ == "__main__":
    unittest.main()
