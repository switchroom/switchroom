"""kokoro-voice: streamed PCM speech against a fake Fleet sidecar.

The plugin opts into Hermes' streaming voice path (``streams_pcm``) only when
the sidecar's /healthz lists "pcm"; an older sidecar keeps whole-file OGG.
The fake sidecar here speaks real HTTP over loopback, chunked like the real
one, so the plugin's own urllib client is what is under test.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kokoro-voice" / "__init__.py"
TOKEN = "fake-token"


def sdk_modules(is_silent=None, strip_silence_marker=None) -> dict[str, types.ModuleType]:
    """Stand-ins for the parts of ``hermes_sdk`` the plugin uses: the unit lane has no Agent source.
    ``test_plugin_core_imports`` resolves the real names against the pinned Agent."""

    class TTSProvider:  # the pinned Agent base: class attributes, overridable
        streams_pcm = False
        stream_sample_rate = None

    class Plugin:
        def __init__(self) -> None:
            self.providers: list = []
            self.handlers: list = []

        def provider(self, provider):
            self.providers.append(provider)
            return provider

        def on(self, hook, **options):
            def declare(handler):
                self.handlers.append((hook, handler, options))
                return handler
            return declare

    def module(name, **attrs):
        made = types.ModuleType(name)
        vars(made).update(attrs)
        return made

    return {
        "hermes_sdk": module("hermes_sdk", Plugin=Plugin, HookContext=object, ModelOutput=object),
        "hermes_sdk.hooks": module("hermes_sdk.hooks", model=types.SimpleNamespace(output="transform_llm_output")),
        "hermes_sdk.platform": module("hermes_sdk.platform", is_silent=is_silent, strip_silence_marker=strip_silence_marker),
        "hermes_sdk.providers": module("hermes_sdk.providers", TTSProvider=TTSProvider,
                                       TranscriptionProvider=type("TranscriptionProvider", (), {})),
    }


def load_plugin():
    spec = importlib.util.spec_from_file_location("public_kokoro_voice", PLUGIN)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {**sdk_modules(), spec.name: module}):
        spec.loader.exec_module(module)
    return module


class FakeSidecar:
    """A loopback stand-in for the Fleet sidecar's /healthz and /tts."""

    def __init__(self) -> None:
        self.formats: list[str] | None = ["ogg", "pcm"]
        self.pcm = bytes(range(256)) * 40  # 10240 bytes, even
        self.blocks = [self.pcm[:1001], self.pcm[1001:5000], self.pcm[5000:]]  # odd split on purpose
        self.truncate = False
        self.busy_first = 0
        self.refuse_pcm = False
        self.health_hits = 0
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def _json(self, status: int, body: dict) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802
                with fake.lock:
                    fake.health_hits += 1
                body = {"ok": True, "status": "ready", "stt": True, "tts": True}
                if fake.formats is not None:
                    body.update(formats=fake.formats, pcmSampleRate=24000)
                self._json(200, body)

            def do_POST(self) -> None:  # noqa: N802
                if self.headers.get("X-Voice-Token") != TOKEN:
                    self._json(401, {"ok": False, "reason": "unauthorized"})
                    return
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with fake.lock:
                    fake.requests.append(payload)
                    busy = fake.busy_first > 0
                    fake.busy_first -= 1
                if busy:
                    self._json(503, {"ok": False, "reason": "busy"})
                    return
                if payload.get("format") == "ogg":
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/ogg")
                    self.send_header("Content-Length", "8")
                    self.end_headers()
                    self.wfile.write(b"OggSdata")
                    return
                if fake.refuse_pcm:
                    self._json(400, {"ok": False, "reason": "unsupported-format", "detail": "pcm"})
                    return
                self.protocol_version = "HTTP/1.1"
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "audio/pcm;rate=24000;encoding=s16le;channels=1")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.send_header("X-Voice-Sample-Rate", "24000")
                self.end_headers()
                for block in fake.blocks:
                    self.wfile.write(b"%x\r\n" % len(block) + block + b"\r\n")
                    self.wfile.flush()
                if not fake.truncate:
                    self.wfile.write(b"0\r\n\r\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class KokoroVoiceStreamingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plugin = load_plugin()
        self.sidecar = FakeSidecar()
        self.addCleanup(self.sidecar.close)
        env = mock.patch.dict("os.environ", {"HERMES_KOKORO_SIDECAR_URL": self.sidecar.url,
                                             "HERMES_KOKORO_SIDECAR_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        sleeps = mock.patch.object(self.plugin.time, "sleep", lambda _s: None)
        sleeps.start()
        self.addCleanup(sleeps.stop)
        self.provider = self.plugin.KokoroProvider()

    def test_streams_when_the_sidecar_advertises_pcm(self) -> None:
        self.assertIs(self.provider.streams_pcm, True)
        self.assertEqual(self.provider.stream_sample_rate, 24000)

    def test_older_sidecar_falls_back_to_whole_file(self) -> None:
        self.sidecar.formats = None  # today's /healthz: no formats key
        self.assertIs(self.provider.streams_pcm, False)
        self.assertIsNone(self.provider.stream_sample_rate)

    def test_openai_compatible_server_never_streams(self) -> None:
        with mock.patch.dict("os.environ", {"HERMES_KOKORO_SIDECAR_URL": self.sidecar.url + "/v1"}):
            self.assertIs(self.provider.streams_pcm, False)

    def test_unreachable_sidecar_does_not_stream(self) -> None:
        self.sidecar.close()
        self.assertIs(self.provider.streams_pcm, False)

    def test_capability_is_cached_between_replies(self) -> None:
        for _ in range(5):
            self.assertTrue(self.provider.streams_pcm)
            self.assertEqual(self.provider.stream_sample_rate, 24000)
        self.assertEqual(self.sidecar.health_hits, 1)

    def test_stream_yields_the_exact_pcm_in_whole_samples(self) -> None:
        chunks = list(self.provider.stream("Hello there.", format="pcm", voice="bf_emma", speed=1.3))
        self.assertEqual(b"".join(chunks), self.sidecar.pcm)
        self.assertTrue(all(len(c) % 2 == 0 and c for c in chunks))
        self.assertEqual(self.sidecar.requests[-1],
                         {"text": "Hello there.", "voice": "bf_emma", "speed": 1.3, "format": "pcm"})

    def test_stream_uses_the_default_voice_and_speed(self) -> None:
        list(self.provider.stream("Hi.", format="pcm"))
        self.assertEqual(self.sidecar.requests[-1]["voice"], "af_heart")
        self.assertEqual(self.sidecar.requests[-1]["speed"], 1.1)

    def test_truncated_stream_raises_instead_of_ending_quietly(self) -> None:
        self.sidecar.truncate = True
        with self.assertRaisesRegex(RuntimeError, "ended early"):
            list(self.provider.stream("Hi.", format="pcm"))

    def test_busy_sidecar_is_retried(self) -> None:
        self.sidecar.busy_first = 2
        self.assertEqual(b"".join(self.provider.stream("Hi.", format="pcm")), self.sidecar.pcm)
        self.assertEqual(len(self.sidecar.requests), 3)

    def test_sidecar_without_pcm_stops_streaming(self) -> None:
        self.assertTrue(self.provider.streams_pcm)
        self.sidecar.refuse_pcm = True
        self.sidecar.formats = None  # rolled back to an older image
        with self.assertRaisesRegex(RuntimeError, "unsupported-format"):
            list(self.provider.stream("Hi.", format="pcm"))
        self.assertFalse(self.provider.streams_pcm)

    def test_only_pcm_is_streamed(self) -> None:
        with self.assertRaises(NotImplementedError):
            list(self.provider.stream("Hi.", format="opus"))

    def test_concurrent_streams_each_get_their_own_audio(self) -> None:
        # Hermes prefetches up to three sentences at once.
        results: dict[int, bytes] = {}
        errors: list[BaseException] = []

        def run(i: int) -> None:
            try:
                results[i] = b"".join(self.provider.stream(f"Sentence {i}.", format="pcm"))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(results, {i: self.sidecar.pcm for i in range(3)})

    def test_whole_file_synthesis_is_unchanged(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = self.provider.synthesize("Hello.", str(Path(tmp) / "reply.mp3"))
            self.assertTrue(path.endswith(".ogg"))
            self.assertEqual(Path(path).read_bytes(), b"OggSdata")
        self.assertEqual(self.sidecar.requests[-1]["format"], "ogg")


if __name__ == "__main__":
    unittest.main()
