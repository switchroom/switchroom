"""HF-757: the baked Honcho plugin moves profiles onto the shipped SDK and stops deriving Kanban briefs."""
from __future__ import annotations

import importlib.util
import logging
import sys
import types
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SESSION_FIXTURE = FIXTURES / "honcho_plugin_f7dafc6_session_excerpt.py"
INIT_FIXTURE = FIXTURES / "honcho_plugin_f7dafc6_session_init_excerpt.py"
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
observation = _load("patch_honcho_kanban_observation", "patch-honcho-kanban-observation.py")


def _exec(source: str, namespace: dict) -> dict:
    # The excerpts' relative imports need the plugin package; the tests inject those names instead.
    body = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("from ."))
    exec(compile(body, "honcho_excerpt", "exec"), namespace)
    return namespace


class _Cfg:
    """Stand-in for honcho.session.SessionPeerConfig: records the two observation flags."""

    def __init__(self, observe_me=None, observe_others=None):
        self.observe_me, self.observe_others = observe_me, observe_others

    def flags(self):
        return self.observe_me, self.observe_others


def _fake_honcho_session_module():
    honcho = types.ModuleType("honcho")
    session = types.ModuleType("honcho.session")
    session.SessionPeerConfig = _Cfg
    honcho.session = session
    return {"honcho": honcho, "honcho.session": session}


class _SdkSession:
    def __init__(self):
        self.added, self.configured = [], []

    def add_peers(self, pairs):
        self.added.extend((peer, cfg.flags()) for peer, cfg in pairs)

    def set_peer_configuration(self, peer, cfg):
        self.configured.append((peer, cfg.flags()))


def _manager_class(session_source: str):
    return _exec(session_source, {"logging": logging})["HonchoSessionManager"]


class _Provider:
    """The pinned provider's session init over the pinned manager's real peer-join code."""

    def __init__(self, init_source: str, session_source: str):
        manager_class = _manager_class(session_source)

        class Manager(manager_class):
            def __init__(self, honcho=None, config=None, scopes=None, **_runtime):
                self.sdk = _SdkSession()

            def _authed_call(self, what, fn):
                return fn()

            def _sdk_session(self, session_id):
                return self.sdk

            def get_or_create(self, key):
                return SimpleNamespace(key=key, messages=[])

        namespace = {"logger": logging.getLogger("hf757"), "get_honcho_client": lambda cfg: object(),
                     "HonchoSessionManager": Manager}
        provider_class = _exec(init_source.split("        # The provider is not")[0], namespace)["HonchoMemoryProvider"]
        self.provider = provider_class()
        self.provider._session_key = None
        self.provider._resolve_scopes = lambda **kwargs: []
        self.provider._resolve_session_key = lambda cfg, session_id, **kwargs: session_id

    def joined(self, existing=False, **init_kwargs):
        """(user flags, ai flags) the session's peers join with, and set on an existing session."""
        self.provider._do_session_init(SimpleNamespace(), "s1", **init_kwargs)
        manager = self.provider._manager
        manager._configure_session_peers("s1", "user", "ai", existing=existing)
        return dict(manager.sdk.added), dict(manager.sdk.configured)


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


class KanbanObservation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pinned_init = INIT_FIXTURE.read_text(encoding="utf-8")
        cls.pinned_session = SESSION_FIXTURE.read_text(encoding="utf-8")
        cls.init = observation.patch_source(cls.pinned_init)
        cls.session = observation.patch_session(cls.pinned_session)

    def _run(self, init, session, **kwargs):
        sys.modules.update(_fake_honcho_session_module())
        try:
            prov = _Provider(init, session)
            return prov.joined(**kwargs)
        finally:
            for name in ("honcho", "honcho.session"):
                sys.modules.pop(name, None)

    def test_pinned_plugin_observes_kanban_briefs(self):
        added, _ = self._run(self.pinned_init, self.pinned_session, platform="kanban")
        self.assertEqual(added["user"], (True, False))

    def test_kanban_session_joins_the_user_peer_unobserved(self):
        added, configured = self._run(self.init, self.session, existing=True, platform="kanban", user_id="uid:1000")
        self.assertEqual(added["user"], (False, False))
        self.assertEqual(configured["user"], (False, False))

    def test_kanban_session_keeps_the_ai_peer_observing_itself(self):
        added, configured = self._run(self.init, self.session, existing=True, platform="kanban")
        self.assertEqual(added["ai"], (True, False))
        self.assertEqual(configured["ai"], (True, False))

    def test_other_platforms_keep_upstream_observation(self):
        for platform in ("cli", "telegram", "slack", "a2a", None):
            with self.subTest(platform=platform):
                kwargs = {} if platform is None else {"platform": platform}
                added, _ = self._run(self.init, self.session, **kwargs)
                self.assertEqual(added, {"user": (True, False), "ai": (True, False)})

    def test_patch_is_idempotent(self):
        self.assertEqual(observation.patch_source(self.init), self.init)
        self.assertEqual(observation.patch_session(self.session), self.session)

    def test_fails_closed_when_the_pin_moves(self):
        with self.assertRaises(SystemExit):
            observation.patch_source(self.pinned_init.replace("runtime_user_peer_name_alt=", "alt="))
        with self.assertRaises(SystemExit):
            observation.patch_session(self.pinned_session.replace("peers = (user_peer, assistant_peer)", "peers = ()"))

    def test_main_patches_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            (plugin / "__init__.py").write_text(self.pinned_init, encoding="utf-8")
            (plugin / "session.py").write_text(self.pinned_session, encoding="utf-8")
            self.assertEqual(observation.main(["x", str(plugin / "__init__.py")]), 0)
            self.assertEqual((plugin / "__init__.py").read_text(encoding="utf-8"), self.init)
            self.assertEqual((plugin / "session.py").read_text(encoding="utf-8"), self.session)


if __name__ == "__main__":
    unittest.main()
