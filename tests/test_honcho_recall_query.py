"""The baked Honcho plugin's automatic recall asks about the user's message, in the current chat."""
from __future__ import annotations

import hashlib
import importlib.util
import logging
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
# Verbatim source of the plugin revision the Dockerfile pins (1.3.2 at 1502534); refresh with the pin.
DIALECTIC = FIXTURES / "honcho_plugin_1502534_dialectic.py"
DIALECTIC_SHA256 = "6ee9dca1a27ec069bda23b9903d3b28a09f5164cc63718c298e3ca18deb0f6ac"
SESSION_CONTEXT = FIXTURES / "honcho_plugin_1502534_session_context_excerpt.py"
PREWARM = FIXTURES / "honcho_plugin_1502534_prewarm_excerpt.py"
PIN = "sha=1502534a38ebde5fb5769eaa7c996718c252ba00;"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


patcher = _load("patch_honcho_recall_query", "patch-honcho-recall-query.py")
first_turn = _load("patch_honcho_first_turn_wait", "patch-honcho-first-turn-wait.py")


class HonchoAuthError(Exception):
    pass


def _exec(source: str, namespace: dict) -> dict:
    # The fixtures' plugin-relative imports need the rest of the plugin; the test supplies those names.
    body = "\n".join(line for line in source.splitlines() if not line.startswith(("from agent", "from .")))
    exec(compile(body, "honcho_fixture", "exec"), namespace)
    return namespace


class _Peer:
    def __init__(self, calls: list):
        self.calls = calls

    def chat(self, query, **kwargs):
        self.calls.append((query, kwargs))
        return "ANSWER"


def _manager(session_context_source: str, *, session_id: str = "telegram-123"):
    """A session manager built from the pinned ``dialectic_query``, talking to a peer that records each chat."""
    ns = _exec(session_context_source, {"HonchoAuthError": HonchoAuthError, "logging": logging})
    calls: list = []

    class Manager(ns["SessionContextMixin"]):
        def _cached_session(self, key):
            return types.SimpleNamespace(key=key, honcho_session_id=session_id)

        def _resolve_peer_id(self, session, peer):
            return "user-peer"

        def _get_or_create_peer(self, peer_id):
            return _Peer(calls)

        def _authed_call(self, label, fn):
            return fn()

    return Manager(), calls


def _provider(dialectic_source: str, manager, *, cold: bool):
    ns = _exec(dialectic_source, {"spawn_context_thread": None})
    provider = ns["DialecticMixin"]()
    provider._manager, provider._session_key = manager, "telegram:123"
    provider._config = types.SimpleNamespace(dialectic_reasoning_level="low")
    provider._last_dialectic_turn = -999 if cold else 4
    return provider


def _baked(dialectic: str) -> str:
    """dialectic.py as the image bakes it: the first-turn patch, then this one (Dockerfile order)."""
    return patcher.patch_dialectic(first_turn.patch_dialectic(dialectic))


class PatchedRecall(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dialectic = _baked(DIALECTIC.read_text(encoding="utf-8"))
        cls.session_context = patcher.patch_session_context(SESSION_CONTEXT.read_text(encoding="utf-8"))

    def _ask(self, message: str, *, cold: bool = False):
        manager, calls = _manager(self.session_context)
        provider = _provider(self.dialectic, manager, cold=cold)
        self.assertEqual(provider._run_dialectic(message), "ANSWER")
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_recall_quotes_the_message_and_names_the_chat(self):
        query, kwargs = self._ask("what did we decide about the roof?")
        self.assertTrue(query.startswith("Given what's been discussed in this session so far"))
        self.assertIn("<user_message>\nwhat did we decide about the roof?\n</user_message>", query)
        self.assertIn("Do not answer it", query)
        self.assertEqual(kwargs, {"reasoning_level": "low", "session": "telegram-123"})

    def test_cold_recall_keeps_the_cold_question_and_adds_the_message(self):
        query, kwargs = self._ask("hello again", cold=True)
        self.assertTrue(query.startswith("Who is this person?"))
        self.assertIn("<user_message>\nhello again\n</user_message>", query)
        self.assertEqual(kwargs["session"], "telegram-123")

    def test_no_message_sends_the_fixed_question_alone(self):
        for message in ("", "   "):
            with self.subTest(repr(message)):
                query, kwargs = self._ask(message, cold=True)
                self.assertEqual(query, _provider(self.dialectic, None, cold=True)._dialectic_prompt(True))
                self.assertEqual(kwargs["session"], "telegram-123")

    def test_long_message_is_clipped(self):
        query, _ = self._ask("word " * 2000)
        quoted = query.split("<user_message>\n", 1)[1].split("\n</user_message>", 1)[0]
        self.assertLessEqual(len(quoted), patcher_limit() + 2)
        self.assertTrue(quoted.endswith(" …"))

    def test_tool_path_stays_unscoped_and_an_explicit_scope_wins(self):
        manager, calls = _manager(self.session_context)
        manager.dialectic_query("telegram:123", "q", reasoning_level="medium", apply_injection_cap=False)
        manager.dialectic_query("telegram:123", "q", scope="repo-x", recall_session=True)
        self.assertEqual(calls[0][1], {"reasoning_level": "medium"})
        self.assertEqual(calls[1][1], {"reasoning_level": "low", "scope": "repo-x"})

    def test_a_session_without_an_id_is_not_named(self):
        manager, calls = _manager(self.session_context, session_id="")
        manager.dialectic_query("telegram:123", "q", recall_session=True)
        self.assertEqual(calls[0][1], {"reasoning_level": "low"})

    def test_prewarm_sends_no_message_of_its_own(self):
        patched = patcher.patch_init(PREWARM.read_text(encoding="utf-8"))
        spawned: list = []
        ns = _exec(patched, {"DialecticMixin": type("DialecticMixin", (), {}), "MemoryProvider": object,
                             "logger": logging.getLogger("test")})
        provider = ns["HonchoMemoryProvider"]()
        provider._auto_recall = lambda: True
        provider._hermes_resumed, provider._session_key = False, "telegram:123"
        provider._spawn_dialectic = lambda query, **kw: spawned.append((query, kw["thread_name"]))
        provider._prewarm()
        self.assertEqual(spawned, [("", "honcho-prewarm-dialectic")])


def patcher_limit() -> int:
    ns = _exec(_baked(DIALECTIC.read_text(encoding="utf-8")), {"spawn_context_thread": None})
    return ns["DialecticMixin"]._RECALL_MESSAGE_MAX_CHARS


class PinnedPluginBeforeThePatch(unittest.TestCase):
    """Guards the fixtures: the pinned plugin really drops the message and the session."""

    def test_fixture_is_the_pinned_dialectic_module(self):
        self.assertEqual(hashlib.sha256(DIALECTIC.read_bytes()).hexdigest(), DIALECTIC_SHA256)

    def test_unpatched_plugin_sends_a_fixed_question_without_the_session(self):
        manager, calls = _manager(SESSION_CONTEXT.read_text(encoding="utf-8"))
        provider = _provider(DIALECTIC.read_text(encoding="utf-8"), manager, cold=False)
        provider._run_dialectic("what did we decide about the roof?")
        provider._run_dialectic("and the gutters?")
        self.assertEqual(calls[0], calls[1])
        self.assertNotIn("roof", calls[0][0])
        self.assertEqual(calls[0][1], {"reasoning_level": "low"})


class Patcher(unittest.TestCase):
    def setUp(self):
        self.dialectic = DIALECTIC.read_text(encoding="utf-8")
        self.session_context = SESSION_CONTEXT.read_text(encoding="utf-8")
        self.prewarm = PREWARM.read_text(encoding="utf-8")

    def test_idempotent(self):
        for fn, source in ((patcher.patch_dialectic, self.dialectic),
                           (patcher.patch_session_context, self.session_context),
                           (patcher.patch_init, self.prewarm)):
            with self.subTest(fn.__name__):
                once = fn(source)
                self.assertNotEqual(once, source)
                self.assertEqual(fn(once), once)

    def test_first_turn_patch_still_applies_and_checks_out_after_this_one(self):
        either_order = first_turn.patch_dialectic(patcher.patch_dialectic(self.dialectic))
        self.assertEqual(either_order, _baked(self.dialectic))
        first_turn.check_uses({"dialectic.py": either_order,
                               "__init__.py": "self._first_turn_wait(self._FIRST_TURN_DIALECTIC_CAP)"})

    def test_fails_closed_when_upstream_reshapes_a_spot(self):
        cases = (
            (patcher.patch_dialectic, self.dialectic.replace("peer=\"user\",\n            )", "peer=\"user\", x=1,\n            )")),
            (patcher.patch_dialectic, self.dialectic + "\n\ndef later():\n    pass\n"),
            (patcher.patch_session_context, self.session_context.replace("        if scope:\n            kwargs", "        if scope is not None:\n            kwargs")),
            (patcher.patch_session_context, self.session_context.replace("        timeout: float | None = None,\n    ) -> str:", "        timeout: float = 30.0,\n    ) -> str:")),
            (patcher.patch_init, self.prewarm.replace("                _PREWARM_QUERY,\n", "                query=_PREWARM_QUERY,\n")),
            (patcher.patch_init, self.prewarm + "\nX = _PREWARM_QUERY\n"),
        )
        for i, (fn, source) in enumerate(cases):
            with self.subTest(i), self.assertRaises(SystemExit):
                fn(source)

    def test_main_patches_all_three_files_or_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            files = {"dialectic.py": self.dialectic, "session_context.py": self.session_context, "__init__.py": self.prewarm}
            for name, text in files.items():
                (plugin / name).write_text(text, encoding="utf-8")
            (plugin / "session_context.py").write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                patcher.main(["x", str(plugin)])
            self.assertEqual((plugin / "dialectic.py").read_text(encoding="utf-8"), self.dialectic)
            self.assertEqual((plugin / "__init__.py").read_text(encoding="utf-8"), self.prewarm)

            (plugin / "session_context.py").write_text(self.session_context, encoding="utf-8")
            self.assertEqual(patcher.main(["x", str(plugin)]), 0)
            self.assertIn("recall_session=True", (plugin / "dialectic.py").read_text(encoding="utf-8"))
            self.assertIn('kwargs["session"]', (plugin / "session_context.py").read_text(encoding="utf-8"))
            self.assertEqual(patcher.main(["x", str(plugin)]), 0)  # a second run changes nothing

    def test_dockerfile_patches_the_pinned_plugin_before_the_final_plugin_check(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn(PIN, text, "plugin pin moved: refresh the fixtures")
        install = text.index("hermes-plugin-honcho/.")
        first = text.index("patch-honcho-first-turn-wait.py /opt/hermes/plugins/memory/honcho ")
        run = text.index("patch-honcho-recall-query.py /opt/hermes/plugins/memory/honcho ")
        verify = text.index("verify-honcho-plugin-core-seams.py /opt/hermes/plugins/memory/honcho /opt/hermes")
        self.assertLess(install, first)
        self.assertLess(first, run)
        self.assertLess(run, verify)

    def test_patch_is_registered_with_its_removal_condition(self):
        entry = (ROOT / "docs" / "downstream-patches.md").read_text(encoding="utf-8")
        self.assertIn("scripts/patch-honcho-recall-query.py", entry)
        section = entry.split("scripts/patch-honcho-recall-query.py", 1)[1]
        self.assertIn("**Remove when**", section)
        self.assertIn("plastic-labs/honcho/issues/1645", section)


if __name__ == "__main__":
    unittest.main()
