"""Perplexity web search comes from Hermes' own bundled provider.

The Fleet once shipped a search-only copy at plugins/web/perplexity and pruned
the Agent image's own provider so a read-only mount could take its place. Hermes
now bundles a newer Perplexity provider at the same path, so the Fleet keeps it
in the image and ships no copy of its own.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PerplexityProviderTests(unittest.TestCase):
    def test_image_keeps_the_bundled_provider_and_ships_no_copy(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "fleet-image.yml").read_text(encoding="utf-8")
        self.assertFalse((ROOT / "plugins" / "web" / "perplexity").exists())
        self.assertNotIn("COPY plugins/web/perplexity/", dockerfile)
        self.assertNotIn("test ! -e /opt/hermes/plugins/web/perplexity", dockerfile)
        prune = dockerfile.split("RUN rm -rf /opt/hermes/plugins/linear-agent", 1)[1].split("RUN test", 1)[0]
        self.assertNotIn("/opt/hermes/plugins/web/perplexity", prune)
        self.assertIn("RUN test -f /opt/hermes/plugins/web/perplexity/provider.py", dockerfile)
        self.assertNotIn('assert not pathlib.Path("/opt/hermes/plugins/web/perplexity")', workflow)
        self.assertEqual(
            workflow.count('assert pathlib.Path("/opt/hermes/plugins/web/perplexity/provider.py").is_file()'), 2)

    def test_contract_names_no_fleet_perplexity_component(self):
        contract = json.loads((ROOT / "contracts" / "plugins.json").read_text(encoding="utf-8"))
        self.assertNotIn("perplexity-web-provider", [c["id"] for c in contract["components"]])
        web = [d for d in contract["public_base"]["default_set"] if d["id"] == "web-search"]
        self.assertEqual(len(web), 1)
        self.assertNotIn("perplexity-web-provider", web[0]["covers"])
        # Paid only when the operator supplied the key; otherwise the default backend.
        self.assertEqual(web[0]["billing"], "operator_supplied_key")
        self.assertEqual(web[0]["degrade"]["behaviour"], "default_web_backend_and_report")
        self.assertEqual(web[0]["status"], "planned")
        self.assertEqual(web[0]["starter_overlay"], "opt_in")


if __name__ == "__main__":
    unittest.main()
