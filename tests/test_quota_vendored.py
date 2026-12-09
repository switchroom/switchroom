"""The quota plugin is vendored with one recorded patch and mounted, never baked.

Under ``plugins.isolation: host`` only bundled code keeps ``register_cli_command``, so ``hermes quota`` (which the
Desktop widget polls through ``cli.exec``) exists only when the plugin arrives as a mounted bundle plugin.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "quota"
OMITTED = (".github/", ".gitignore", "CHANGELOG.md", "README.md", "biome.json", "docs/", "install.sh", "scripts/", "tests/", "uninstall.sh")


class VendoredQuotaTests(unittest.TestCase):
    def test_plugin_is_vendored_unmodified(self) -> None:
        upstream = json.loads((PLUGIN / "UPSTREAM.json").read_text(encoding="utf-8"))
        self.assertEqual(upstream["repository"], "https://github.com/rarf/hermes-quota-plugin.git")
        self.assertIn("downstream fork", upstream["provenance_note"])
        self.assertRegex(upstream["commit"], r"^[0-9a-f]{40}$")
        self.assertRegex(upstream["tree"], r"^[0-9a-f]{40}$")
        self.assertEqual(upstream["version"], "3.0.0")
        # The only divergence: the two providers that embed Google installed-app OAuth client literals
        # (blocked by the public repository's secret scanning, unused by the fleet) are removed.
        self.assertEqual([p["id"] for p in upstream["patches"]], ["drop-google-oauth-providers"])
        self.assertEqual(
            upstream["patches"][0]["files"],
            ["quota_providers/__init__.py", "quota_providers/antigravity.py", "quota_providers/gemini.py"],
        )
        for removed in ("antigravity.py", "gemini.py"):
            self.assertFalse((PLUGIN / "quota_providers" / removed).exists())
        init = (PLUGIN / "quota_providers" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("import antigravity", init)
        self.assertNotIn("import gemini", init)
        self.assertNotIn("googleusercontent.com", "".join(
            p.read_text(encoding="utf-8", errors="ignore") for p in PLUGIN.rglob("*.py")
        ))
        self.assertEqual(upstream["license"], "MIT")
        self.assertEqual(tuple(upstream["omitted"]), OMITTED)
        on_disk = sorted(
            str(p.relative_to(PLUGIN)) for p in PLUGIN.rglob("*") if p.is_file() and "__pycache__" not in p.parts
        )
        self.assertEqual(on_disk, sorted([*upstream["files_sha256"], "UPSTREAM.json"]))
        for name, digest in upstream["files_sha256"].items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((PLUGIN / name).read_bytes()).hexdigest(), digest)
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: quota", manifest)
        self.assertIn("version: 3.0.0", manifest)

    def test_cli_command_is_registered_and_widget_half_ships(self) -> None:
        init = (PLUGIN / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("ctx.register_cli_command(", init)
        self.assertTrue((PLUGIN / "desktop" / "plugin.js").is_file())

    def test_not_baked_into_the_image(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("plugins/quota", dockerfile)


if __name__ == "__main__":
    unittest.main()
