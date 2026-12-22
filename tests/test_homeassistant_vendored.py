"""The Home Assistant platform plugin is the official catalog copy, vendored unmodified and mounted, never baked."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "homeassistant"


class VendoredHomeAssistantTests(unittest.TestCase):
    def test_plugin_is_vendored_unmodified(self) -> None:
        upstream = json.loads((PLUGIN / "UPSTREAM.json").read_text(encoding="utf-8"))
        self.assertEqual(upstream["repository"], "https://github.com/NousResearch/hermes-official-plugins.git")
        self.assertEqual(upstream["path"], "homeassistant")
        self.assertRegex(upstream["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(upstream["version"], "2.0.6")
        self.assertEqual(upstream["patches"], [])
        self.assertEqual(upstream["license"], "MIT")
        on_disk = sorted(p.name for p in PLUGIN.iterdir() if p.is_file())
        self.assertEqual(on_disk, sorted([*upstream["files_sha256"], "UPSTREAM.json"]))
        self.assertFalse(any(p.is_dir() for p in PLUGIN.iterdir()))
        for name, digest in upstream["files_sha256"].items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((PLUGIN / name).read_bytes()).hexdigest(), digest)
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("version: 2.0.6", manifest)
        # A platform adapter: deployment mounts it under plugins/platforms/ so it loads as built-in
        # code (in-process under plugins.isolation: host) and core scrubs its declared secrets.
        self.assertIn("kind: platform", manifest)

    def test_not_baked_into_the_image(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("plugins/homeassistant", dockerfile)


if __name__ == "__main__":
    unittest.main()
