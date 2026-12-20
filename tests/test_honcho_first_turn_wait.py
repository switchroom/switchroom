"""The baked Honcho plugin starts its first-turn recall but does not hold the turn for it."""
from __future__ import annotations

import hashlib
import importlib.util
import tempfile
import threading
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
# Byte-for-byte dialectic.py of the plugin revision the Dockerfile pins. To refresh after a pin move:
# copy hermes-plugin-honcho/dialectic.py from that revision, re-cut the __init__.py excerpt beside it,
# and update the hash and both file names. The plugin is MIT licensed; honcho_plugin_1502534_LICENSE is its notice.
DIALECTIC = FIXTURES / "honcho_plugin_1502534_dialectic.py"
DIALECTIC_SHA256 = "6ee9dca1a27ec069bda23b9903d3b28a09f5164cc63718c298e3ca18deb0f6ac"
INIT_EXCERPT = FIXTURES / "honcho_plugin_1502534_init_excerpt.py"

_spec = importlib.util.spec_from_file_location(
    "patch_honcho_first_turn_wait", ROOT / "scripts" / "patch-honcho-first-turn-wait.py")
patcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(patcher)


def _without_plugin_imports(source: str) -> str:
    # The fixtures' import lines need the Agent tree and the rest of the plugin; the test supplies those names.
    return "\n".join(line for line in source.splitlines() if not line.startswith(("from agent", "from .")))


def _provider(dialectic_source: str, *, resumed: bool = False):
    """A HonchoMemoryProvider built from the fixtures whose Honcho server never answers until released.

    ``joins`` records every timeout the plugin passed to ``Thread.join`` (the turn-blocking waits) without
    sleeping for it, so the unpatched 2.0 s wait is observable in a fast test.
    """
    joins: list[float | None] = []
    release = threading.Event()

    class _Thread(threading.Thread):
        def join(self, timeout=None):
            joins.append(timeout)
            super().join(timeout=0.0 if timeout == 0 else 0.02)

    mixin_ns: dict = {"spawn_context_thread": lambda target, *, name, owner: _Thread(target=target, name=name, daemon=True)}
    exec(compile(_without_plugin_imports(dialectic_source), "honcho_dialectic", "exec"), mixin_ns)
    init_ns: dict = {
        "DialecticMixin": mixin_ns["DialecticMixin"],
        "MemoryProvider": object,
        "extract_user_instruction_from_skill_message": lambda message: message,
    }
    exec(compile(_without_plugin_imports(INIT_EXCERPT.read_text(encoding="utf-8")), "honcho_init_excerpt", "exec"), init_ns)

    class Provider(init_ns["HonchoMemoryProvider"]):
        def __init__(self):
            self._config = types.SimpleNamespace(timeout=30.0, auto_recall=True, dialectic_cadence=2)
            self._prefetch_lock = threading.Lock()
            self._prefetch_thread = None
            self._prefetch_thread_started_at = 0.0
            self._prefetch_result, self._prefetch_result_fired_at = "", -999
            self._last_dialectic_turn, self._dialectic_empty_streak = -999, 0
            self._turn_count = 0
            self._hermes_resumed = resumed
            self._first_turn_seen, self._first_recall_done, self._recall_waited_turn = None, False, None
            self._cron_skipped = self._api_author_pending = False
            self._init_thread = None
            self.asked: list[str] = []
            self.reasons: list[str] = []

        def _run_dialectic(self, query):  # the slow Honcho .chat() call
            self.asked.append(query)
            release.wait(10)
            return "ANSWER"

        _is_trivial_prompt = staticmethod(lambda query: False)
        _session_ready = lambda self: True  # noqa: E731
        _start_session_init_background = _refresh_agent_model_header = _show_cli_status = lambda self, *a: None
        _credits_notice = _auth_notice = _migration_notice = lambda self: ""

        def _log_injection(self, reason, payload=""):
            self.reasons.append(reason)
            return payload

    def answer_arrives(provider) -> None:
        release.set()
        threading.Thread.join(provider._prefetch_thread, 10)
        assert not provider._prefetch_thread.is_alive()

    return Provider(), joins, answer_arrives


class PatchedPlugin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = patcher.patch_dialectic(DIALECTIC.read_text(encoding="utf-8"))

    def test_first_turn_starts_the_recall_without_waiting_and_the_next_turn_gets_it(self):
        provider, joins, answer_arrives = _provider(self.source)
        provider.on_turn_start(1, "what did we decide about the roof?")
        self.assertEqual(joins, [0.0])
        self.assertTrue(provider._prefetch_thread.is_alive(), "the recall request must still be started")
        self.assertEqual(provider._prefetch_thread.name, "honcho-prefetch-first")
        self.assertEqual(provider.prefetch("what did we decide about the roof?"), "")
        self.assertEqual(provider.reasons, ["fetched-but-empty"])
        self.assertEqual(joins, [0.0], "prefetch must not wait again on the same turn")

        answer_arrives(provider)
        provider.on_turn_start(2, "and the gutters?")
        self.assertEqual(provider.prefetch("and the gutters?"), "ANSWER")
        self.assertEqual(provider.reasons[-1], "injected")
        self.assertEqual(provider.asked, ["what did we decide about the roof?"])
        self.assertEqual(joins, [0.0])

    def test_rebuilt_agent_on_a_continuing_chat_does_not_wait_either(self):
        for how in ("process first sees turn 5", "Hermes resumed the session"):
            with self.subTest(how):
                provider, joins, answer_arrives = _provider(self.source, resumed=how.startswith("Hermes"))
                provider.on_turn_start(5, "carry on with the report")
                self.assertEqual(joins, [0.0])
                self.assertEqual(provider._prefetch_thread.name, "honcho-resume-dialectic")
                self.assertTrue(provider._prefetch_thread.is_alive())
                self.assertEqual(provider.prefetch("carry on with the report"), "")

                answer_arrives(provider)
                provider.on_turn_start(6, "thanks")
                self.assertEqual(provider.prefetch("thanks"), "ANSWER")

    def test_prewarm_that_already_landed_is_still_injected_on_turn_one(self):
        provider, joins, _ = _provider(self.source)
        provider._prefetch_result, provider._prefetch_result_fired_at = "PREWARM", 0
        provider.on_turn_start(1, "hello again")
        self.assertEqual(provider.prefetch("hello again"), "PREWARM")
        self.assertEqual(provider.asked, [])
        self.assertEqual(joins, [])

    def test_session_init_keeps_its_own_budget(self):
        provider, _, _ = _provider(self.source)
        self.assertEqual(provider._first_turn_wait(provider._FIRST_TURN_BASE_TIMEOUT), 3.0)
        self.assertEqual(provider._first_turn_wait(provider._FIRST_TURN_DIALECTIC_CAP), 0.0)


class PinnedPluginBeforeThePatch(unittest.TestCase):
    """Guards the fixtures: the pinned plugin really holds the turn, on both paths."""

    def test_fixture_is_the_pinned_dialectic_module(self):
        self.assertEqual(hashlib.sha256(DIALECTIC.read_bytes()).hexdigest(), DIALECTIC_SHA256)

    def test_unpatched_plugin_waits_two_seconds(self):
        source = DIALECTIC.read_text(encoding="utf-8")
        for turn, thread_name in ((1, "honcho-prefetch-first"), (5, "honcho-resume-dialectic")):
            with self.subTest(turn=turn):
                provider, joins, answer_arrives = _provider(source)
                provider.on_turn_start(turn, "what did we decide about the roof?")
                self.assertEqual(joins, [2.0])
                self.assertEqual(provider._prefetch_thread.name, thread_name)
                answer_arrives(provider)


class Patcher(unittest.TestCase):
    def setUp(self):
        self.dialectic = DIALECTIC.read_text(encoding="utf-8")
        self.init = INIT_EXCERPT.read_text(encoding="utf-8")

    def test_changes_only_the_cap(self):
        patched = patcher.patch_dialectic(self.dialectic)
        before, after = self.dialectic.splitlines(), patched.splitlines()
        changed = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
        self.assertEqual(changed, [(
            "    _FIRST_TURN_BASE_TIMEOUT, _FIRST_TURN_DIALECTIC_CAP = 3.0, 2.0",
            "    _FIRST_TURN_BASE_TIMEOUT, _FIRST_TURN_DIALECTIC_CAP = 3.0, 0.0",
        )])
        self.assertEqual(patcher.patch_dialectic(patched), patched)

    def test_main_patches_a_plugin_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            (plugin / "dialectic.py").write_text(self.dialectic, encoding="utf-8")
            (plugin / "__init__.py").write_text(self.init, encoding="utf-8")
            self.assertEqual(patcher.main(["x", str(plugin)]), 0)
            self.assertIn("_FIRST_TURN_DIALECTIC_CAP = 3.0, 0.0\n", (plugin / "dialectic.py").read_text(encoding="utf-8"))
            self.assertEqual((plugin / "__init__.py").read_text(encoding="utf-8"), self.init)
            self.assertEqual(patcher.main(["x", str(plugin)]), 0)  # a second run changes nothing

    def test_fails_closed_when_upstream_changes_the_cap(self):
        for label, source in (
            ("different value", self.dialectic.replace("= 3.0, 2.0", "= 3.0, 1.0")),
            ("constant gone", self.dialectic.replace("_FIRST_TURN_DIALECTIC_CAP", "_FIRST_TURN_RECALL_CAP")),
            ("split onto its own line", self.dialectic.replace(
                "    _FIRST_TURN_BASE_TIMEOUT, _FIRST_TURN_DIALECTIC_CAP = 3.0, 2.0",
                "    _FIRST_TURN_BASE_TIMEOUT = 3.0\n    _FIRST_TURN_DIALECTIC_CAP = 2.0")),
            ("used inside dialectic.py", self.dialectic + "\nX = DialecticMixin._FIRST_TURN_DIALECTIC_CAP\n"),
        ):
            with self.subTest(label), self.assertRaises(SystemExit):
                patcher.patch_dialectic(source)

    def test_fails_closed_when_upstream_uses_the_cap_another_way(self):
        gate = self.init + "\n        if self._FIRST_TURN_DIALECTIC_CAP:\n            pass\n"
        unused = self.init.replace("self._first_turn_wait(self._FIRST_TURN_DIALECTIC_CAP)", "2.0")
        for label, init in (("new use", gate), ("no use left", unused)):
            with self.subTest(label), self.assertRaises(SystemExit):
                patcher.check_uses({"dialectic.py": self.dialectic, "__init__.py": init})
        patcher.check_uses({"dialectic.py": self.dialectic, "__init__.py": self.init})

    def test_a_failed_check_leaves_the_plugin_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            with self.assertRaises(SystemExit):
                patcher.main(["x", str(plugin)])  # no dialectic.py
            (plugin / "dialectic.py").write_text(self.dialectic, encoding="utf-8")
            (plugin / "__init__.py").write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                patcher.main(["x", str(plugin)])
            self.assertEqual((plugin / "dialectic.py").read_text(encoding="utf-8"), self.dialectic)

    def test_dockerfile_patches_the_pinned_plugin_before_the_final_plugin_check(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("sha=1502534a38ebde5fb5769eaa7c996718c252ba00;", text, "plugin pin moved: refresh the fixtures")
        install = text.index("hermes-plugin-honcho/.")
        run = text.index("patch-honcho-first-turn-wait.py /opt/hermes/plugins/memory/honcho ")
        verify = text.index("verify-honcho-plugin-core-seams.py /opt/hermes/plugins/memory/honcho /opt/hermes")
        self.assertLess(install, run)
        self.assertLess(run, verify)

    def test_patch_is_registered_with_its_removal_condition(self):
        entry = (ROOT / "docs" / "downstream-patches.md").read_text(encoding="utf-8")
        self.assertIn("scripts/patch-honcho-first-turn-wait.py", entry)


if __name__ == "__main__":
    unittest.main()
