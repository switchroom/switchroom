"""kokoro-voice reply audio: the opt-in ``transform_llm_output`` hook, against a fake Fleet sidecar.

The hook appends a Kokoro clip to an app chat's reply as a bare ``MEDIA:<path>`` line (no ``[[audio_as_voice]]``).
Core pieces the hook reads (config, text cleanup, the turn's surface, the audio directory) are
stand-ins; the sidecar is real HTTP over loopback, so the plugin's own client is under test.
"""

from __future__ import annotations

import contextvars
import importlib.util
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.test_kokoro_voice_provider import TOKEN, FakeSidecar

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kokoro-voice" / "__init__.py"
REPLY = "The deploy finished cleanly. Three agents restarted and all of them report healthy."


def _module(name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


class ReplyAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config: dict = {"plugins": {"config": {"kokoro-voice": {"reply_audio": {"enabled": True}}}}}
        self.surface: contextvars.ContextVar = contextvars.ContextVar("surface_turn", default=None)
        self.audio_dir = Path(tempfile.mkdtemp(prefix="reply-audio-"))
        self.sidecar = FakeSidecar()
        self.addCleanup(self.sidecar.close)
        self.valid_hooks = ("transform_llm_output", "post_llm_call")
        self.origin = None  # core's turn_origin(): None for a turn a person submitted
        silence = ("[SILENT]", "SILENT", "NO_REPLY", "NO REPLY")

        def is_silent(text):  # stand-in for core's marker detector: exact marker, padding ignored
            return isinstance(text, str) and " ".join(text.split()).upper().replace("[ ", "[").replace(" ]", "]") in silence

        def strip_trailing(text):  # stand-in: a marker closing a real reply on its own line
            head, _, tail = text.rstrip().rpartition("\n")
            return head.rstrip() if head.strip() and is_silent(tail) else text

        tts = _module("agent.tts_provider", TTSProvider=type("TTSProvider", (), {}))
        stt = _module("agent.transcription_provider", TranscriptionProvider=type("TranscriptionProvider", (), {}))
        modules = {
            "agent": _module("agent"),
            "agent.tts_provider": tts,
            "agent.transcription_provider": stt,
            "hermes_cli": _module("hermes_cli"),
            "hermes_cli.config": _module("hermes_cli.config", load_config_readonly=lambda: self.config),
            "hermes_cli.plugins": _module("hermes_cli.plugins", VALID_HOOKS=self.valid_hooks),
            "hermes_cli.plugin_session": _module("hermes_cli.plugin_session", turn_origin=lambda: self.origin),
            "gateway.response_filters": _module(
                "gateway.response_filters",
                is_intentional_silence_response=is_silent, strip_trailing_silence_marker=strip_trailing),
            "speech": _module("speech"),
            "speech.synthesis": _module("speech.synthesis"),
            # Hermes' own cleanup is a deterministic strip; keep it observable and non-trivial.
            "speech.synthesis.text_normalize": _module(
                "speech.synthesis.text_normalize",
                prepare_spoken_text=lambda text, max_chars=4000: text.replace("**", "").strip(),
            ),
            "gateway": _module("gateway"),
            "gateway.session_surface": _module("gateway.session_surface", _surface_turn=self.surface),
            "tools": _module("tools"),
            "tools.tts_tool": _module("tools.tts_tool", _default_output_dir=lambda: str(self.audio_dir)),
        }
        patched = mock.patch.dict(sys.modules, modules)
        patched.start()
        self.addCleanup(patched.stop)
        spec = importlib.util.spec_from_file_location("public_kokoro_reply_audio", PLUGIN)
        assert spec and spec.loader
        self.plugin = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.plugin
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(self.plugin)
        env = mock.patch.dict("os.environ", {"HERMES_KOKORO_SIDECAR_URL": self.sidecar.url,
                                             "HERMES_KOKORO_SIDECAR_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)

    def run_hook(self, text: str = REPLY, platform: str = "desktop"):
        return self.plugin.reply_audio_transform(response_text=text, platform=platform, session_id="s", turn_id="t")

    def test_app_reply_gets_a_pure_append_audio_tag(self) -> None:
        result = self.run_hook()
        self.assertIsNotNone(result)
        self.assertTrue(result.startswith(REPLY))  # pure append: the streamed text stays a prefix
        suffix = result[len(REPLY):]
        self.assertRegex(suffix, r"^\n\nMEDIA:" + str(self.audio_dir) + r"/reply_[0-9_a-f]+\.ogg$")
        path = Path(suffix.rsplit("MEDIA:", 1)[1])
        self.assertEqual(path.read_bytes(), b"OggSdata")
        self.assertEqual(self.sidecar.requests[-1]["format"], "ogg")
        self.assertNotIn("[[audio_as_voice]]", result)

    def test_spoken_text_comes_from_hermes_cleanup(self) -> None:
        self.run_hook("**Done.** It worked.")
        self.assertEqual(self.sidecar.requests[-1]["text"], "Done. It worked.")

    def test_off_by_default_and_when_disabled(self) -> None:
        for config in ({}, {"plugins": {"config": {"kokoro-voice": {}}}},
                       {"plugins": {"config": {"kokoro-voice": {"reply_audio": {"enabled": False}}}}},
                       {"plugins": {"config": {"kokoro-voice": {"reply_audio": {"enabled": "yes"}}}}},
                       {"plugins": {"config": {"kokoro-voice": {"reply_audio": True}}}}):
            self.config = config
            self.assertIsNone(self.run_hook())
        self.assertEqual(self.sidecar.requests, [])

    def test_unreadable_config_reads_as_off(self) -> None:
        def broken():
            raise OSError("config unreadable")

        sys.modules["hermes_cli.config"].load_config_readonly = broken
        self.assertIsNone(self.run_hook())
        self.assertEqual(self.sidecar.requests, [])

    def test_only_the_app_surface_is_spoken(self) -> None:
        for platform in ("telegram", "slack", "discord", "a2a", "cron", "kanban", "subagent", "tool",
                         "oneshot", "cli", "tui", "api_server", "local", "acp", "", None):
            self.assertIsNone(self.run_hook(platform=platform), platform)
        self.assertEqual(self.sidecar.requests, [])
        self.assertIsNotNone(self.run_hook(platform="Desktop"))

    def test_voice_and_live_turns_are_skipped(self) -> None:
        for committed in ({"voice_turn": True}, {"surface": "voice-live"}):
            self.surface.set(committed)
            self.assertIsNone(self.run_hook(), committed)
        self.assertEqual(self.sidecar.requests, [])
        self.surface.set({"surface": "desktop"})  # a typed turn
        self.assertIsNotNone(self.run_hook())

    def test_voice_turn_seen_through_a_hook_worker_context(self) -> None:
        """Core runs bounded hooks on a worker under a copy of the caller's context."""
        self.surface.set({"voice_turn": True})
        outcome: dict = {}
        context = contextvars.copy_context()  # taken on the caller's thread, as Core does
        worker = threading.Thread(target=lambda: context.run(
            lambda: outcome.setdefault("result", self.run_hook())))
        worker.start()
        worker.join()
        self.assertIsNone(outcome["result"])

    def _client(self, **label) -> None:
        self.surface.set({"surface": "desktop", "client": label})

    def test_desktop_and_webapp_clients_are_skipped_by_default(self) -> None:
        for label in ({"name": "hermes-desktop", "kind": "desktop"}, {"name": "hermes-webapp", "kind": "webapp"}):
            self._client(**label)
            self.assertIsNone(self.run_hook(), label)
        self.assertEqual(self.sidecar.requests, [])

    def test_mobile_and_unlabelled_clients_get_audio_by_default(self) -> None:
        self._client(name="hermes-mobile", kind="mobile")
        self.assertIsNotNone(self.run_hook())
        self._client(name="some-client")  # a label with no kind
        self.assertIsNotNone(self.run_hook())
        self.surface.set(None)  # a client that announced nothing
        self.assertIsNotNone(self.run_hook())

    def test_clients_option_selects_kinds(self) -> None:
        settings = self.config["plugins"]["config"]["kokoro-voice"]["reply_audio"]
        settings["clients"] = ["desktop", "Webapp"]
        self._client(name="hermes-desktop", kind="desktop")
        self.assertIsNotNone(self.run_hook())
        self._client(name="hermes-mobile", kind="mobile")
        self.assertIsNone(self.run_hook())
        for junk in ([], ["nonsense"], "desktop", 5):  # unusable values fall back to the default
            settings["clients"] = junk
            self.assertIsNotNone(self.run_hook(), junk)
            self._client(name="hermes-desktop", kind="desktop")
            self.assertIsNone(self.run_hook(), junk)
            self._client(name="hermes-mobile", kind="mobile")

    def test_client_read_through_the_core_accessor_when_present(self) -> None:
        sys.modules["gateway.session_surface"].surface_turn_client = lambda: {"name": "hermes-desktop", "kind": "desktop"}
        self.assertIsNone(self.run_hook())

    def test_silent_replies_are_left_untouched(self) -> None:
        for text in ("[SILENT]", "  [SILENT]\n", "[ SILENT ]", "\n\n  NO_REPLY  \n", "no_reply",
                     "Done, nothing to add.\n\n[SILENT]"):
            self.assertIsNone(self.run_hook(text), repr(text))
        self.assertEqual(self.sidecar.requests, [])
        self.assertIsNotNone(self.run_hook("The word silent appears in this sentence."))

    def test_silence_check_failing_leaves_the_reply_alone(self) -> None:
        sys.modules.pop("gateway.response_filters")
        self.assertIsNone(self.run_hook())

    def test_turns_hermes_started_are_left_untouched(self) -> None:
        for origin in ("kanban_wake", "process_notification", "delegation_result", "something_new"):
            self.origin = origin
            self.assertIsNone(self.run_hook(), origin)
        self.assertEqual(self.sidecar.requests, [])
        self.origin = None
        self.assertIsNotNone(self.run_hook())

    def test_kanban_wake_is_skipped_even_for_an_unlabelled_client(self) -> None:
        self.origin = "kanban_wake"
        self.surface.set(None)
        self.assertIsNone(self.run_hook("Task t_1 finished: all green."))

    def test_unclassifiable_turn_is_left_untouched(self) -> None:
        def broken():
            raise RuntimeError("no turn bound")

        sys.modules["hermes_cli.plugin_session"].turn_origin = broken
        self.assertIsNone(self.run_hook())

    def test_human_mobile_and_unknown_client_turns_still_get_audio(self) -> None:
        self._client(name="hermes-mobile", kind="mobile")
        self.assertIsNotNone(self.run_hook())
        self.surface.set(None)
        self.assertIsNotNone(self.run_hook())

    def test_empty_reply_and_existing_audio_are_skipped(self) -> None:
        for text in ("", "   \n", None, 5):
            self.assertIsNone(self.run_hook(text), repr(text))
        for text in (REPLY + "\n\n[[audio_as_voice]]\nMEDIA:/opt/data/cache/audio/tts_1.ogg",
                     REPLY + "\nMEDIA:/opt/data/cache/audio/tts_1.mp3",
                     "[[audio_as_voice]] " + REPLY,
                     REPLY + "\nMEDIA: /tmp/x.OGG"):
            self.assertIsNone(self.run_hook(text), text)
        self.assertEqual(self.sidecar.requests, [])

    def test_an_image_media_tag_does_not_block_audio(self) -> None:
        self.assertIsNotNone(self.run_hook(REPLY + "\nMEDIA:/opt/data/cache/screenshots/a.png"))

    def test_missing_sidecar_settings_leave_the_reply_alone(self) -> None:
        for name in ("HERMES_KOKORO_SIDECAR_URL", "HERMES_KOKORO_SIDECAR_TOKEN"):
            with mock.patch.dict("os.environ", {name: ""}):
                self.assertIsNone(self.run_hook(), name)

    def test_sidecar_failure_leaves_the_reply_alone(self) -> None:
        self.sidecar.close()
        self.assertIsNone(self.run_hook())
        self.assertEqual(list(self.audio_dir.iterdir()), [])

    def test_sidecar_refusal_leaves_the_reply_alone(self) -> None:
        self.sidecar.busy_first = 99  # 503 busy on every request
        self.assertIsNone(self.run_hook())
        self.assertEqual(list(self.audio_dir.iterdir()), [])

    def test_non_ogg_audio_is_refused(self) -> None:
        with mock.patch.object(self.plugin, "_post", return_value=(200, b"RIFFwav")):
            self.assertIsNone(self.run_hook())

    def test_a_hung_sidecar_is_cut_off_at_the_bound(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(self.plugin.KokoroProvider, "render_ogg", lambda *_a, **_k: release.wait(30)), \
                mock.patch.object(self.plugin, "SYNTH_TIMEOUT_S", 0.2):
            started = self.plugin.time.monotonic()
            self.assertIsNone(self.run_hook())
            self.assertLess(self.plugin.time.monotonic() - started, 5)
        self.assertEqual(list(self.audio_dir.iterdir()), [])

    def test_the_bound_is_twenty_seconds_and_reaches_the_http_call(self) -> None:
        self.assertEqual(self.plugin.SYNTH_TIMEOUT_S, 20.0)
        with mock.patch.object(self.plugin, "_post", return_value=(200, b"OggSdata")) as post:
            self.assertIsNotNone(self.run_hook())
        self.assertEqual(post.call_args.kwargs["timeout"], 20.0)

    def test_long_replies_are_capped_at_a_sentence_boundary(self) -> None:
        sentence = "This sentence has exactly seven words."  # 6 words + period token = 6
        text = " ".join([sentence] * 60)  # 360 words
        self.assertIsNotNone(self.run_hook(text))
        spoken = self.sidecar.requests[-1]["text"]
        limit = int(self.plugin.DEFAULT_MAX_SECONDS * self.plugin.WORDS_PER_SECOND)
        self.assertEqual(limit, 150)
        self.assertLessEqual(len(spoken.split()), limit)
        self.assertGreater(len(spoken.split()), limit - 12)
        self.assertTrue(spoken.endswith("."))
        self.assertTrue(text.startswith(spoken))

    def test_cap_follows_max_seconds_and_clamps(self) -> None:
        text = " ".join(f"w{i}" for i in range(500))  # no sentence ends: word boundary cut
        settings = self.config["plugins"]["config"]["kokoro-voice"]["reply_audio"]
        for configured, words in ((10, 25), (1, 12), (9999, 300), ("x", 150), (True, 150)):
            settings["max_seconds"] = configured
            self.run_hook(text)
            self.assertEqual(len(self.sidecar.requests[-1]["text"].split()), words, configured)

    def test_the_reply_text_itself_is_never_truncated(self) -> None:
        text = " ".join(["word"] * 400) + "."
        result = self.run_hook(text)
        self.assertTrue(result.startswith(text))

    def test_register_adds_one_hook_without_hold_stream(self) -> None:
        ctx = mock.Mock()
        self.plugin.register(ctx)
        ctx.register_hook.assert_called_once_with("transform_llm_output", self.plugin.reply_audio_transform)
        self.assertEqual(ctx.register_hook.call_args.kwargs, {})
        ctx.register_tts_provider.assert_called_once()
        ctx.register_transcription_provider.assert_called_once()

    def test_register_skips_the_hook_when_core_lacks_it(self) -> None:
        sys.modules["hermes_cli.plugins"].VALID_HOOKS = ("post_llm_call",)
        ctx = mock.Mock()
        self.plugin.register(ctx)
        ctx.register_hook.assert_not_called()

    def test_synthesize_still_writes_the_requested_ogg(self) -> None:
        target = self.audio_dir / "x.mp3"
        written = self.plugin.KokoroProvider().synthesize("Hello.", str(target))
        self.assertEqual(Path(written), self.audio_dir / "x.ogg")
        self.assertEqual(Path(written).read_bytes(), b"OggSdata")


if __name__ == "__main__":
    unittest.main()
