"""The closed-client, defer-prompt-cache-spec and scrub-module-path downstream patches are retired; the recorded
patches are vault-auth-env and version-probe-env.

Until upstream 0.4.0 a call on a closed ``Client`` raised ``RuntimeError('Claude client is closed')``, which Hermes'
error classifier filed as an unknown error, so the cached closed client was never evicted. The fleet carried
``ClaudeClientClosed(ConnectionError, RuntimeError)`` as a recorded patch. Upstream now leaves running requests
alone on ``Client.close()`` and the client keeps accepting new ones (hermes-official-plugins #378), so the refusal,
and with it the patch, no longer exists. These tests keep it that way: no recorded patch, no marker, no refusal.

defer-prompt-cache-spec commented out the one line by which the profile tells core which prompt-cache rules this route
follows (``profile.prompt_cache_spec = 'anthropic_spec'``), because the Agent pinned at the time had no
``prompt_caching.declared_cache_spec``. The pinned Agent has it now, so ``__init__.py`` is the upstream file again:
core times this route's cache by Anthropic's rules (a read restarts the 5m or 1h tier the reply proved, and the window
ends) instead of an assumed 30-minute renewal on a ``process://`` host that never goes cold. The pinned-core side of
that seam is checked in ``tests/test_plugin_core_imports.py``.

scrub-module-path tried ``terminal_backends.local_env_policy`` before upstream's ``tools.environments.local_env_policy``.
Core's move shim still serves the old path, so the upstream import is the scrub; ``tests/test_plugin_core_imports.py``
proves on the pinned Core that it resolves and strips Hermes' credentials.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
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
    """Only the vault-auth-env and version-probe-env patches are recorded; the closed-client, defer-prompt-cache-spec and scrub-module-path patches stay retired."""

    def setUp(self) -> None:
        self.upstream = json.loads((PLUGIN / "upstream.json").read_text(encoding="utf-8"))

    def test_only_the_recorded_patches_are_present(self) -> None:
        patches = self.upstream["patches"]
        self.assertEqual([p["id"] for p in patches], ["vault-auth-env", "version-probe-env"])
        for patch in patches:
            self.assertEqual(patch["files"], ["directsdk_setup.py"])
        vendored = {
            str(path.relative_to(PLUGIN)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in PLUGIN.rglob("*")
            if path.is_file() and path.name != "upstream.json" and "__pycache__" not in path.parts
            # Fleet-local instruction symlinks to AGENTS.md; tests/test_instruction_files.py guards them.
            and not (path.is_symlink() and path.name in ("CLAUDE.md", "AGENT.md"))
        }
        self.assertEqual(vendored, self.upstream["files_sha256"])
        recorded = self.upstream["upstream_files_sha256"]
        self.assertEqual(set(recorded), set(vendored))
        self.assertEqual(sorted(n for n in vendored if vendored[n] != recorded[n]), ["directsdk_setup.py"])
        tree = "".join(f"{name} {digest}\n" for name, digest in sorted(recorded.items()))
        self.assertEqual(hashlib.sha256(tree.encode("utf-8")).hexdigest(), self.upstream["tree_sha256"])

    def test_removing_the_patch_blocks_restores_the_upstream_bytes(self) -> None:
        text = (PLUGIN / "directsdk_setup.py").read_text(encoding="utf-8")
        restored = text
        # Both patches only add lines, so their blocks restore to nothing.
        for patch, upstream in (("vault-auth-env", ""), ("version-probe-env", "")):
            block = re.compile(
                rf"^[^\n]*hermes-fleet patch: {patch}\n.*?^[^\n]*end hermes-fleet patch: {patch}\n", re.S | re.M)
            restored, count = block.subn(lambda _m, upstream=upstream: upstream, restored, count=1)
            self.assertEqual(count, 1, patch)
        self.assertEqual(hashlib.sha256(restored.encode("utf-8")).hexdigest(),
                         self.upstream["upstream_files_sha256"]["directsdk_setup.py"])

    def test_the_profile_declares_its_cache_spec_as_upstream_ships_it(self) -> None:
        text = (PLUGIN / "__init__.py").read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(),
                         self.upstream["upstream_files_sha256"]["__init__.py"])
        # The live line, not a comment: one assignment, before the profile is registered.
        declared = [line for line in text.splitlines() if "prompt_cache_spec" in line and not line.lstrip().startswith("#")]
        self.assertEqual(declared, [UPSTREAM_CACHE_SPEC.rstrip("\n")])
        self.assertLess(text.index(UPSTREAM_CACHE_SPEC), text.index("register_provider(profile)"))
        self.assertNotIn("defer-prompt-cache-spec", text)

    def test_no_other_fleet_patch_marker_remains(self) -> None:
        for path in PLUGIN.rglob("*.py"):
            if "tests" in path.parts or path.name == "directsdk_setup.py":
                continue
            self.assertNotIn("hermes-fleet patch", path.read_text(encoding="utf-8"), path.name)
        setup = (PLUGIN / "directsdk_setup.py").read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r"(?<!end )hermes-fleet patch: ([\w-]+)", setup))),
                         ["vault-auth-env", "version-probe-env"])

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
