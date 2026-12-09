"""camofox reads ``browser.camofox`` through Core's merged config, so a managed-scope ``user_id`` wins (HF-936).

Core's ``read_raw_config()`` returns only the profile ``config.yaml``; the managed scope
(``/etc/hermes/config.yaml``) never reaches it. A fleet agent whose ``browser.camofox.user_id`` is set
only in the managed file therefore fell through to per-task ``hermes_<digest>`` cookie jars.

Without a Hermes checkout the two loaders are stand-ins that model exactly that split. Set
``HERMES_AGENT_SOURCE`` to a Hermes checkout to run the same assertions against the real loader.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "camofox"
MANAGED = {"browser": {"camofox": {"user_id": "managed-main", "managed_persistence": True},
                       "command_timeout": 77}}
PROFILE = {}  # the profile config.yaml carries no browser.camofox block


def _cfg_get(cfg, *keys, default=None):
    for key in keys:
        if not isinstance(cfg, dict) or key not in cfg:
            return default
        cfg = cfg[key]
    return cfg


def _stand_ins() -> dict:
    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    def merged():
        out = {"browser": {k: dict(v) if isinstance(v, dict) else v for k, v in PROFILE.get("browser", {}).items()}}
        for key, value in MANAGED["browser"].items():
            out["browser"][key] = {**out["browser"].get(key, {}), **value} if isinstance(value, dict) else value
        return out

    config = module("hermes_cli.config", cfg_get=_cfg_get,
                    read_raw_config=lambda: dict(PROFILE), load_config_readonly=merged)
    return {
        "hermes_cli": module("hermes_cli", config=config),
        "hermes_cli.config": config,
        "agent": module("agent"),
        "agent.secret_scope": module("agent.secret_scope", get_secret=lambda name, default=None: os.environ.get(name, default)),
        "hermes_constants": module("hermes_constants", get_hermes_home=lambda: Path(os.environ.get("HERMES_HOME", "/tmp")),
                                   hermes_home_key=lambda: os.environ.get("HERMES_HOME", "")),
    }


def _load(name: str):
    key = f"camofox_hf936_{name}"
    for k in [k for k in sys.modules if k == key]:
        del sys.modules[k]
    spec = importlib.util.spec_from_file_location(key, PLUGIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


class ManagedConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home, managed = Path(self.tmp.name, "home"), Path(self.tmp.name, "managed")
        home.mkdir()
        managed.mkdir()
        env = {"HERMES_HOME": str(home)}
        for name in ("CAMOFOX_USER_ID", "CAMOFOX_SESSION_KEY", "CAMOFOX_URL"):
            env[name] = ""
        patches = [mock.patch.dict(os.environ, env)]
        self.real = os.environ.get("HERMES_AGENT_SOURCE", "")
        if self.real:
            (home / "config.yaml").write_text("{}\n")
            (managed / "config.yaml").write_text(
                "browser:\n  command_timeout: 77\n  camofox:\n    user_id: managed-main\n"
                "    managed_persistence: true\n")
            patches[0] = mock.patch.dict(os.environ, {**env, "HERMES_MANAGED_DIR": str(managed)})
            patches.append(mock.patch.object(sys, "path", [self.real, *sys.path]))
        else:
            patches.append(mock.patch.dict(sys.modules, _stand_ins()))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        if self.real:
            for k in [k for k in sys.modules if k == "hermes_cli" or k.startswith("hermes_cli.")]:
                self.addCleanup(sys.modules.pop, k, None)
        self.client = _load("camofox_client")

    def test_managed_only_user_id_is_honoured(self):
        cfg = self.client.get_camofox_config()
        self.assertEqual(cfg.get("user_id"), "managed-main")
        identity = self.client._camofox_identity_override("task-1", cfg)
        self.assertIsNotNone(identity, "a managed-only user_id must not fall through to a hermes_<digest> jar")
        self.assertEqual(identity["user_id"], "managed-main")

    def test_other_managed_keys_and_timeout_are_honoured(self):
        self.assertIs(self.client.get_camofox_config().get("managed_persistence"), True)
        self.assertEqual(self.client.get_command_timeout(), 77)

    def test_env_still_wins_over_managed_user_id(self):
        with mock.patch.dict(os.environ, {"CAMOFOX_USER_ID": "from-env"}):
            identity = self.client._camofox_identity_override("t", self.client.get_camofox_config())
        self.assertEqual(identity["user_id"], "from-env")

    def test_policy_and_tools_use_the_merged_loader(self):
        policy = _load("camofox_policy")
        self.assertEqual(policy._browser_cfg("command_timeout"), 77)
        for name in ("camofox_client", "camofox_policy", "camofox_tools"):
            text = (PLUGIN / f"{name}.py").read_text()
            self.assertIn("import load_config_readonly as read_raw_config", text, name)


if __name__ == "__main__":
    unittest.main()
