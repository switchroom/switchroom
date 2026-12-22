"""Claude Code children never inherit a way into the 1Password vault."""

from __future__ import annotations

import sys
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


if __name__ == "__main__":
    unittest.main()
