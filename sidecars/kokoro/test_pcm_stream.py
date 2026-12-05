"""POST /tts format "pcm": raw 24kHz int16 PCM streamed per synthesized batch.

Drives the REAL server.Handler over a real loopback socket with a real HTTP
client; only Kokoro is replaced, by a stub that returns known samples and can
be held mid-reply. Needs numpy (the sidecar's own TTS dependency), so it skips
where numpy is missing and runs in the sidecar image.

Run: python3 -m unittest discover -s sidecars/kokoro -p 'test_*.py'
"""

from __future__ import annotations

import http.client
import json
import threading
import unittest
import wave
import io
from http.server import ThreadingHTTPServer
from unittest import mock

import server

try:
    import numpy as np
except ImportError:  # pragma: no cover - the sidecar image always has numpy
    np = None

TOKEN = "s3cret"


class StubKokoro:
    """Each create() returns 0.1s of a constant level that identifies the call.

    `hold_after` makes the call after that many calls block until `release`
    is set, so a test can read the first block while synthesis is mid-reply.
    `fail_on` raises on that call number (1-based).
    """

    def __init__(self, hold_after: int | None = None, fail_on: int | None = None,
                 reject_voice: str | None = None) -> None:
        self.calls = 0
        self.hold_after = hold_after
        self.fail_on = fail_on
        self.reject_voice = reject_voice
        self.release = threading.Event()
        self.lock = threading.Lock()

    def create(self, text, voice, speed, lang="en-us", is_phonemes=False):  # noqa: ANN001
        with self.lock:
            self.calls += 1
            call = self.calls
        if self.reject_voice and voice == self.reject_voice:
            raise ValueError(f"Voice {voice} not found in available voices")
        if self.hold_after is not None and call > self.hold_after:
            self.release.wait(10)
        if self.fail_on == call:
            raise RuntimeError("stub synthesis failure")
        return np.full(2400, 0.01 * call, dtype=np.float32), 24000


class PacedPcmStream(server.PcmStream):
    """A PcmStream that counts the blocks the handler has taken, so a stub
    can render in lockstep with the reader instead of racing ahead."""

    def __init__(self) -> None:
        super().__init__()
        self.taken = 0
        self.cond = threading.Condition()

    def next(self, timeout: float):
        item = super().next(timeout)
        with self.cond:
            self.taken += 1
            self.cond.notify_all()
        return item

    def cancel(self) -> None:
        super().cancel()
        with self.cond:
            self.cond.notify_all()

    def wait_taken(self, count: int, timeout: float = 5.0) -> None:
        with self.cond:
            self.cond.wait_for(lambda: self.taken >= count or self.cancelled, timeout)


class PacedStubKokoro(StubKokoro):
    """Call 1 renders at once; call 2 waits for `release`; call k waits until
    the handler has taken block k-1 (or the stream is cancelled)."""

    def __init__(self, streams: list) -> None:
        super().__init__(hold_after=1)
        self.streams = streams

    def create(self, text, voice, speed, lang="en-us", is_phonemes=False):  # noqa: ANN001
        with self.lock:
            call = self.calls + 1
        if call > 1 and self.streams:
            self.streams[0].wait_taken(call - 1)
        return super().create(text, voice, speed, lang, is_phonemes)


def expected_pcm(calls: int) -> bytes:
    """The PCM the stub produces for `calls` pieces, with the 120ms seams."""
    pad = np.zeros(int(server.TTS_SAMPLE_RATE * 0.12), dtype=np.float32)
    blocks = []
    for i in range(1, calls + 1):
        if i > 1:
            blocks.append(pad)
        blocks.append(np.full(2400, 0.01 * i, dtype=np.float32))
    return server._float_to_pcm16(np.concatenate(blocks))


# Three sentences that _split_text keeps as three pieces at a 20-char cap.
TEXT = "First one here. Second one here. Third one here."


@unittest.skipIf(np is None, "numpy is part of the sidecar image")
class PcmStreamTests(unittest.TestCase):
    def setUp(self) -> None:
        patches = [
            mock.patch.object(server, "SHARED_TOKEN", TOKEN),
            mock.patch.object(server, "TTS_MAX_CHARS", 20),
            mock.patch.object(server, "TTS_REQUEST_TIMEOUT_S", 5.0),
            mock.patch.object(server, "_g2p", None),
            mock.patch.object(server, "_norm", None),
            mock.patch.object(server, "_wedged", False),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def use(self, stub: StubKokoro) -> StubKokoro:
        p = mock.patch.object(server, "_tts", stub)
        p.start()
        self.addCleanup(p.stop)
        return stub

    def post(self, payload: dict, token: str = TOKEN) -> http.client.HTTPResponse:
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/tts", body=json.dumps(payload).encode(),
                     headers={"Content-Type": "application/json", "X-Voice-Token": token})
        return conn.getresponse()

    def test_streams_every_block_as_raw_pcm(self) -> None:
        self.use(StubKokoro())
        response = self.post({"text": TEXT, "format": "pcm"})
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader("Content-Type").startswith("audio/pcm"))
        self.assertEqual(response.getheader("X-Voice-Sample-Rate"), "24000")
        self.assertEqual(response.getheader("Transfer-Encoding"), "chunked")
        self.assertIsNone(response.getheader("Content-Length"))
        self.assertEqual(response.read(), expected_pcm(3))

    def test_first_block_leaves_before_the_rest_is_synthesized(self) -> None:
        stub = self.use(StubKokoro(hold_after=1))
        response = self.post({"text": TEXT, "format": "pcm"})
        self.assertEqual(response.status, 200)
        first = response.read1(65536)
        # Only the first piece exists yet; the second create() is still held.
        self.assertEqual(first, expected_pcm(1))
        self.assertLessEqual(stub.calls, 2)
        stub.release.set()
        self.assertEqual(first + response.read(), expected_pcm(3))

    def test_pcm_matches_the_samples_the_ogg_path_encodes(self) -> None:
        self.use(StubKokoro())
        pcm = self.post({"text": TEXT, "format": "pcm"}).read()
        self.use(StubKokoro())
        with mock.patch.object(server, "_wav_to_ogg_opus", lambda wav: b"OggS" + wav):
            response = self.post({"text": TEXT})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "audio/ogg")
            body = response.read()
        self.assertTrue(body.startswith(b"OggS"))
        with wave.open(io.BytesIO(body[4:])) as wav:
            self.assertEqual(wav.getframerate(), 24000)
            self.assertEqual(wav.readframes(wav.getnframes()), pcm)

    def test_ogg_is_still_the_default_with_its_headers(self) -> None:
        self.use(StubKokoro())
        with mock.patch.object(server, "_wav_to_ogg_opus", lambda wav: b"OggS"):
            response = self.post({"text": TEXT, "format": "ogg"})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Length"), "4")
            self.assertEqual(response.getheader("X-Voice-Hard-Cuts"), "0")
            self.assertEqual(response.read(), b"OggS")

    def test_rejection_before_audio_is_a_json_400_for_both_formats(self) -> None:
        for fmt in ("pcm", "ogg"):
            self.use(StubKokoro(reject_voice="nope"))
            response = self.post({"text": TEXT, "format": fmt, "voice": "nope"})
            self.assertEqual(response.status, 400, fmt)
            self.assertEqual(json.loads(response.read())["reason"], "synthesis-rejected")

    def test_failure_before_audio_is_a_json_500(self) -> None:
        self.use(StubKokoro(fail_on=1))
        response = self.post({"text": TEXT, "format": "pcm"})
        self.assertEqual(response.status, 500)
        self.assertEqual(json.loads(response.read())["reason"], "synthesis-failed")

    def test_failure_mid_reply_is_a_truncated_body_not_a_short_one(self) -> None:
        self.use(StubKokoro(fail_on=2))
        response = self.post({"text": TEXT, "format": "pcm"})
        self.assertEqual(response.status, 200)
        with self.assertRaises(http.client.IncompleteRead):
            response.read()

    def test_reader_that_goes_away_stops_synthesis(self) -> None:
        # Lockstep: piece k is only rendered once the handler has taken piece
        # k-1 off the stream (or the stream is cancelled). Without it the stub
        # renders all 12 pieces instantly into the unbounded queue before the
        # handler's first failing write, and the call count races.
        streams: list[PacedPcmStream] = []

        def make_stream() -> PacedPcmStream:
            stream = PacedPcmStream()
            streams.append(stream)
            return stream

        stub = PacedStubKokoro(streams)
        self.use(stub)
        with mock.patch.object(server, "PcmStream", make_stream):
            response = self.post({"text": TEXT * 4, "format": "pcm"})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read1(65536), expected_pcm(1))
            response.close()
            stub.release.set()
            # The handler notices the closed socket on a write, cancels, and
            # the lane stops at the next block instead of rendering all 12.
            self.assertTrue(server._tts_sem.acquire(timeout=5), "TTS lane never freed")
            server._tts_sem.release()
        self.assertEqual(len(streams), 1)
        self.assertTrue(streams[0].cancelled, "the handler never cancelled the stream")
        # Lockstep keeps the lane at most one piece ahead of the handler, and
        # a dead loopback socket fails within a couple of writes.
        self.assertLess(stub.calls, 8)

    def test_pcm_needs_the_token(self) -> None:
        self.use(StubKokoro())
        response = self.post({"text": TEXT, "format": "pcm"}, token="wrong")
        self.assertEqual(response.status, 401)

    def test_other_formats_are_still_refused(self) -> None:
        self.use(StubKokoro())
        response = self.post({"text": TEXT, "format": "mp3"})
        self.assertEqual(response.status, 400)
        self.assertEqual(json.loads(response.read())["reason"], "unsupported-format")

    def test_healthz_advertises_pcm(self) -> None:
        self.use(StubKokoro())
        with mock.patch.object(server, "_model", object()):
            conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
            self.addCleanup(conn.close)
            conn.request("GET", "/healthz")
            health = json.loads(conn.getresponse().read())
        self.assertTrue(health["ok"])
        self.assertEqual(health["formats"], ["ogg", "pcm"])
        self.assertEqual(health["pcmSampleRate"], 24000)


class SynthesisErrorTests(unittest.TestCase):
    def test_kokoro_rejections_stay_caller_errors(self) -> None:
        # kokoro-onnx 0.5 asserted, 0.6 raises ValueError; both are a 400.
        self.assertEqual(server._synthesis_error(AssertionError("Voice x not found"))[0], 400)
        self.assertEqual(server._synthesis_error(ValueError("Voice x not found"))[0], 400)
        self.assertEqual(server._synthesis_error(RuntimeError("boom"))[0], 500)
        self.assertEqual(server._synthesis_error(server.FutureTimeout())[1]["reason"], "timeout")


if __name__ == "__main__":
    unittest.main()
