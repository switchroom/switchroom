"""The child-env scrub finds core's spawn policy at its current and its former module path."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "claude-subscription-directsdk"
NEW, OLD = "terminal_backends.local_env_policy", "tools.environments.local_env_policy"


def _policy():
    module = types.ModuleType("fake_policy")
    module._ALWAYS_STRIP_FOLDED = frozenset({"ALWAYS_STRIPPED"})
    module._HERMES_PROVIDER_ENV_FORCE_PREFIX = "HERMES_CUSTOM_"
    module._home_declared_key_env = lambda: set()
    module._registry_adapter_secret_env = lambda: set()
    module._is_hermes_internal_secret = lambda key: key == "INTERNAL_SECRET"
    module._is_provider_env_blocklisted = lambda key, registered: key == "OPENAI_API_KEY"
    return module


def _setup_module():
    sys.path.insert(0, str(PLUGIN))
    try:
        spec = importlib.util.spec_from_file_location("directsdk_setup_scrub_path_under_test", PLUGIN / "directsdk_setup.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(PLUGIN))


class ScrubModulePathTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {name: sys.modules.get(name) for name in (NEW, OLD)}

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value

    def _scrub(self, new, old):
        sys.modules[NEW], sys.modules[OLD] = new, old
        module = _setup_module()
        env = {"INTERNAL_SECRET": "a", "OPENAI_API_KEY": "b", "HERMES_CUSTOM_X_KEY": "c", "ALWAYS_STRIPPED": "d", "KEEP": "1"}
        return module.scrub_hermes_internal_env(env)

    def test_the_terminal_backends_module_scrubs(self) -> None:
        self.assertEqual(self._scrub(_policy(), None), {"KEEP": "1"})

    def test_the_former_tools_module_still_scrubs(self) -> None:
        self.assertEqual(self._scrub(None, _policy()), {"KEEP": "1"})

    def test_the_new_module_wins_when_both_exist(self) -> None:
        old = _policy()
        old._is_hermes_internal_secret = lambda key: False
        self.assertNotIn("INTERNAL_SECRET", self._scrub(_policy(), old))

    def test_neither_module_passes_the_env_through_with_a_warning(self) -> None:
        sys.modules[NEW] = sys.modules[OLD] = None
        module = _setup_module()
        env = {"INTERNAL_SECRET": "a"}
        with self.assertLogs(level="WARNING"):
            self.assertEqual(module.scrub_hermes_internal_env(dict(env)), env)


if __name__ == "__main__":
    unittest.main()
