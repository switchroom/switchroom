"""TTS -> STT round trip for every pronunciation override (HF-906).

Every overrides.json entry has `heard`: the transcriptions that prove the
word came out right. Two layers:

  * OverrideTableCoverageTests (always runs, stdlib only): every entry has a
    usable `heard` list, so an override cannot land without a round-trip
    expectation.
  * OverrideRoundTripTests (needs the real models): speaks "The word is
    <match>." and any `say` sentences of the entry through the sidecar's own
    synthesis path (normalisation, overrides, misaki, Kokoro, OGG/Opus),
    transcribes the audio with the
    sidecar's own faster-whisper path and requires one `heard` form in the
    transcript. Skipped unless VOICE_ROUNDTRIP=1, because it needs the model
    weights (downloaded into VOICE_MODEL_CACHE on first use). Runs on CPU when
    no GPU is present.

Run the round trip in the image, with weights in a cache volume:

    docker run --rm -e VOICE_ROUNDTRIP=1 -e VOICE_STT_DEVICE=cpu \
      -e VOICE_STT_COMPUTE_TYPE=int8 -e VOICE_STT_MODEL=<model> \
      -v <cache>:/models --entrypoint python3 <image> \
      -m unittest -v test_override_roundtrip
"""

from __future__ import annotations

import json
import os
import re
import unittest

import text_normalize

SENTENCE = "The word is {}."


def canon(text: str) -> str:
    """Lower-case, read a '.' that starts a word ('.env') as 'dot', keep only
    letters and digits."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\.(?=[a-z])", "dot", text.lower()))


def sentences(entry: dict) -> list:
    """The fixed sentence, plus any `say` sentences the entry adds (a word can
    survive the fixed sentence and still fail in real use: dotenv did)."""
    return [SENTENCE.format(entry["match"])] + list(entry.get("say") or [])


def _entries() -> list:
    with open(text_normalize.OVERRIDES_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)["entries"]


class CanonTests(unittest.TestCase):
    def test_canon_forms(self) -> None:
        self.assertEqual(canon("Load the .env file."), "loadthedotenvfile")
        self.assertEqual(canon("Check the DOT ENV Loader."), "checkthedotenvloader")
        self.assertEqual(canon("We use Postgres SQL here."), "weusepostgressqlhere")
        # The HF-906 failure: ".10" must NOT read as dotenv.
        self.assertNotIn("dotenv", canon("Load the .10 file."))
        self.assertNotIn("dotenv", canon("Load the .end file."))


class OverrideTableCoverageTests(unittest.TestCase):
    def test_every_entry_has_a_round_trip_expectation(self) -> None:
        entries = _entries()
        self.assertTrue(entries)
        for entry in entries:
            with self.subTest(match=entry.get("match")):
                heard = entry.get("heard")
                self.assertIsInstance(heard, list, "missing `heard` list")
                self.assertTrue(heard, "empty `heard` list")
                for form in heard:
                    self.assertIsInstance(form, str)
                    self.assertTrue(form)
                    # Stored already canonical, so the comparison is exact.
                    self.assertEqual(form, canon(form))
                for text in entry.get("say") or []:
                    self.assertIsInstance(text, str)
                    self.assertRegex(
                        text, r"(?i)(?<![\w/])" + re.escape(entry["match"]) + r"(?![\w/])",
                        "a `say` sentence must contain the word",
                    )


@unittest.skipUnless(
    os.environ.get("VOICE_ROUNDTRIP") == "1",
    "set VOICE_ROUNDTRIP=1 with model weights available to run the TTS->STT round trip",
)
class OverrideRoundTripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import server

        cls.server = server
        server._load_tts()
        if server._tts is None:
            raise RuntimeError(f"TTS failed to load: {server._tts_error}")
        if server._g2p is None:
            raise RuntimeError("misaki G2P failed to load; overrides would not apply")
        if not server._tts_overrides:
            raise RuntimeError("no pronunciation overrides loaded")
        if server._tts_overrides_rejected:
            raise RuntimeError(f"overrides rejected: {server._tts_overrides_rejected}")
        server._load_model()
        if server._model is None:
            raise RuntimeError(f"STT failed to load: {server._model_error}")

    def _say_and_hear(self, text: str) -> str:
        ogg, _meta = self.server._run_synthesis(text, self.server.TTS_VOICE)
        wav = self.server._transcode_to_wav(ogg)
        return self.server._run_inference(wav, "en")["text"]

    def test_every_override_round_trips(self) -> None:
        failures = []
        for entry in _entries():
            for text in sentences(entry):
                heard = self._say_and_hear(text)
                ok = any(form in canon(heard) for form in entry["heard"])
                print(f"round-trip {'PASS' if ok else 'FAIL'}: {text!r} -> {heard!r}", flush=True)
                if not ok:
                    failures.append(f"{text!r}: heard {heard!r}, want one of {entry['heard']}")
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
