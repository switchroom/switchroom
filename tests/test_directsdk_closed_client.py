"""claude-subscription-directsdk is vendored without downstream patches.

The closed-client, defer-prompt-cache-spec, scrub-module-path, vault-auth-env and version-probe-env patches are all
retired. Upstream leaves running requests alone on ``Client.close()`` and the client keeps accepting new ones
(hermes-official-plugins #378), declares its prompt cache spec, imports core's spawn policy from its current path, and
since 0.5.11 drops 1Password's logins and scrubs the ``--version`` probe itself
(``tests/test_directsdk_vault_auth_env.py`` keeps proving those two on the vendored bytes).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "claude-subscription-directsdk"


def _load_directsdk():
    before = set(sys.modules)
    sys.path.insert(0, str(PLUGIN))
    try:
        spec = importlib.util.spec_from_file_location("directsdk_closed_client_under_test", PLUGIN / "directsdk.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(PLUGIN))
        for name in set(sys.modules) - before:
            origin = getattr(sys.modules[name], "__file__", None) or ""
            if origin.startswith(str(PLUGIN)):
                del sys.modules[name]
    return module


UPSTREAM_CACHE_SPEC = "profile.prompt_cache_spec = 'anthropic_spec'\n"


class RetiredPatchTests(unittest.TestCase):
    """No downstream patch is recorded or present."""

    def setUp(self) -> None:
        self.upstream = json.loads((PLUGIN / "upstream.json").read_text(encoding="utf-8"))

    def test_the_vendored_files_are_the_upstream_files(self) -> None:
        self.assertEqual(self.upstream["patches"], [])
        vendored = {
            str(path.relative_to(PLUGIN)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in PLUGIN.rglob("*")
            if path.is_file() and path.name != "upstream.json" and "__pycache__" not in path.parts
            # Fleet-local instruction symlinks to AGENTS.md; tests/test_instruction_files.py guards them.
            and not (path.is_symlink() and path.name in ("CLAUDE.md", "AGENT.md"))
        }
        self.assertEqual(vendored, self.upstream["files_sha256"])
        recorded = self.upstream["upstream_files_sha256"]
        self.assertEqual(vendored, recorded)
        tree = "".join(f"{name} {digest}\n" for name, digest in sorted(recorded.items()))
        self.assertEqual(hashlib.sha256(tree.encode("utf-8")).hexdigest(), self.upstream["tree_sha256"])

    def test_the_profile_declares_its_cache_spec_as_upstream_ships_it(self) -> None:
        text = (PLUGIN / "__init__.py").read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(),
                         self.upstream["upstream_files_sha256"]["__init__.py"])
        # The live line, not a comment: one assignment, before the profile is registered.
        declared = [line for line in text.splitlines() if "prompt_cache_spec" in line and not line.lstrip().startswith("#")]
        self.assertEqual(declared, [UPSTREAM_CACHE_SPEC.rstrip("\n")])
        self.assertLess(text.index(UPSTREAM_CACHE_SPEC), text.index("register_provider(profile)"))
        self.assertNotIn("defer-prompt-cache-spec", text)

    def test_no_fleet_patch_marker_remains(self) -> None:
        for path in PLUGIN.rglob("*.py"):
            self.assertNotIn("hermes-fleet patch", path.read_text(encoding="utf-8"), path.name)

    def test_a_client_keeps_accepting_calls_after_close(self) -> None:
        sdk = _load_directsdk()
        self.assertFalse(hasattr(sdk, "ClaudeClientClosed"))
        client = sdk.Client(command="/bin/false")
        client.close()
        client.close()
        request = client._register()
        self.assertIn(request, client._requests)


if __name__ == "__main__":
    unittest.main()
