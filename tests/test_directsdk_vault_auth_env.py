"""Claude Code children never inherit a way into the 1Password vault."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_directsdk_scrub_module_path import NEW, OLD, _setup_module  # noqa: E402


class VaultAuthEnvTests(unittest.TestCase):
    def test_every_1password_login_is_dropped_without_cores_help(self) -> None:
        env = {"OP_CONNECT_HOST": "h", "OP_CONNECT_TOKEN": "t", "op_connect_token": "t", "OP_SESSION": "s",
               "OP_SESSION_example": "s", "OP_SERVICE_ACCOUNT_TOKEN": "t", "OP_FORMAT": "json", "PATH": "/bin"}
        with mock.patch.dict(sys.modules, {NEW: None, OLD: None}):
            module = _setup_module()
            self.assertEqual(module.drop_api_credentials(env), {"OP_FORMAT": "json", "PATH": "/bin"})

    def test_the_version_probe_child_receives_none(self) -> None:
        """Runs a real child: the probe is spawned from Hermes' own environment by most callers."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {NEW: None, OLD: None}):
            seen, cli = Path(tmp) / "env", Path(tmp) / "claude"
            cli.write_text(f"#!/bin/sh\nenv > '{seen}'\necho '9.9.9 (Claude Code)'\n")
            cli.chmod(0o755)
            env = {"PATH": f"{tmp}{os.pathsep}{os.defpath}", "HOME": tmp, "OP_CONNECT_HOST": "h", "OP_CONNECT_TOKEN": "t",
                   "OP_SESSION_example": "s", "OP_SERVICE_ACCOUNT_TOKEN": "t", "ANTHROPIC_API_KEY": "k"}
            before = dict(env)
            self.assertEqual(_setup_module()._resolve(None, env), [str(cli)])
            names = {line.partition("=")[0] for line in seen.read_text().splitlines()}
        self.assertIn("HOME", names)
        self.assertEqual({n for n in names if n.startswith(("OP_", "ANTHROPIC_"))}, set())
        self.assertEqual(env, before)


if __name__ == "__main__":
    unittest.main()
