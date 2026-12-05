"""Tests for the pronunciation feedback loop (unknown_words.py, HF-906).

Pins three contracts:

  1. Only plain words are counted. Anything that could carry reply content
     beyond a single word (digits, paths, URLs, tokens, ticket keys) is
     dropped, and the store holds words and counts, never text.
  2. Counts persist atomically, survive a reload, and old days are pruned.
  3. GET /tts/unknown-words is authenticated and returns the top list.

The last class drives the REAL misaki G2P with the counting fallback and is
skipped unless misaki is installed (it is in the sidecar image, where CI runs
this suite).

Run: python3 -m unittest discover -s sidecars/kokoro -p 'test_*.py'
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import server
import unknown_words as uw

DAY = 86400.0
T0 = 1_796_000_000.0  # a fixed UTC instant


class _Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class CleanWordTests(unittest.TestCase):
    def test_plain_words_are_kept_lower_cased(self) -> None:
        self.assertEqual(uw.clean_word("Kubernetes"), "kubernetes")
        self.assertEqual(uw.clean_word("dotenv"), "dotenv")
        self.assertEqual(uw.clean_word("  Tailscale "), "tailscale")
        self.assertEqual(uw.clean_word("o'neill"), "o'neill")
        self.assertEqual(uw.clean_word("O\u2019Neill"), "o'neill")
        self.assertEqual(uw.clean_word("re-deploy"), "re-deploy")

    def test_anything_beyond_a_plain_word_is_dropped(self) -> None:
        for raw in (
            "sk-abc123XYZ",  # token-like
            "HF-906",  # ticket key
            "k8s",
            "/etc/hosts",
            "example.com",
            "https://x.y",
            "a",  # too short
            "x" * 41,  # too long
            "-lead",
            "trail-",
            "two words",
            "",
            None,
            42,
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(uw.clean_word(raw))


class UnknownWordsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "sub", "unknown-words.json")
        self.clock = _Clock()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _store(self, **kw) -> uw.UnknownWords:
        kw.setdefault("flush_interval_s", 3600)
        return uw.UnknownWords(self.path, clock=self.clock, **kw)

    def test_counts_rank_and_ties_break_alphabetically(self) -> None:
        s = self._store()
        for w in ["dotenv", "Dotenv", "nginx", "kubectl", "kubectl", "dotenv", "sk-123"]:
            s.record(w)
        top = s.top(days=7, limit=10)
        self.assertEqual(
            top["words"],
            [
                {"word": "dotenv", "count": 3},
                {"word": "kubectl", "count": 2},
                {"word": "nginx", "count": 1},
            ],
        )
        self.assertEqual(top["distinctWords"], 3)
        self.assertEqual(top["fallbacks"], 6)
        self.assertEqual(s.top(limit=1)["words"], [{"word": "dotenv", "count": 3}])

    def test_window_only_includes_recent_days(self) -> None:
        s = self._store()
        s.record("oldword")
        self.clock.now += 10 * DAY
        s.record("newword")
        self.assertEqual([w["word"] for w in s.top(days=7)["words"]], ["newword"])
        self.assertEqual(
            sorted(w["word"] for w in s.top(days=30)["words"]), ["newword", "oldword"]
        )

    def test_flush_is_atomic_json_of_words_only_and_reloads(self) -> None:
        s = self._store()
        s.record("Grafana")
        s.record("Grafana")
        self.assertTrue(s.flush())
        self.assertFalse(s.flush())  # nothing new
        with open(self.path, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(list(doc["days"].values()), [{"grafana": 2}])
        self.assertEqual(
            [n for n in os.listdir(os.path.dirname(self.path))], ["unknown-words.json"]
        )
        again = self._store()
        self.assertEqual(again.top()["words"], [{"word": "grafana", "count": 2}])

    def test_record_flushes_when_interval_elapsed(self) -> None:
        s = self._store(flush_interval_s=60)
        s.record("first")
        self.assertFalse(os.path.exists(self.path))
        self.clock.now += 61
        s.record("second")
        self.assertTrue(os.path.exists(self.path))

    def test_retention_prunes_old_days(self) -> None:
        s = self._store(retention_days=3)
        s.record("ancient")
        s.flush()
        self.clock.now += 5 * DAY
        s.record("fresh")
        s.flush()
        with open(self.path, encoding="utf-8") as fh:
            days = json.load(fh)["days"]
        self.assertEqual([list(c) for c in days.values()], [["fresh"]])

    def test_per_day_cap_counts_known_words_only(self) -> None:
        s = self._store(max_words_per_day=2)
        self.assertTrue(s.record("alpha"))
        self.assertTrue(s.record("beta"))
        self.assertFalse(s.record("gamma"))
        self.assertTrue(s.record("alpha"))
        self.assertEqual(s.top()["distinctWords"], 2)

    def test_corrupt_or_hostile_file_is_ignored_or_sanitised(self) -> None:
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(self._store().top()["words"], [])
        day = "2026-11-28"  # inside the window of T0
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"days": {day: {"ok": 2, "sk-secret123": 9, "neg": -1}}}, fh)
        words = self._store(retention_days=3650).top(days=3650)["words"]
        self.assertEqual(words, [{"word": "ok", "count": 2}])

    def test_unwritable_path_never_raises(self) -> None:
        blocker = os.path.join(self.tmp.name, "file")
        with open(blocker, "w") as fh:
            fh.write("x")
        s = uw.UnknownWords(os.path.join(blocker, "x.json"), clock=self.clock, flush_interval_s=0)
        self.assertTrue(s.record("word"))  # flush failed inside, count kept
        self.assertFalse(s.flush())
        self.assertEqual(s.top()["words"], [{"word": "word", "count": 1}])

    def test_memory_only_when_no_path(self) -> None:
        s = uw.UnknownWords(None, clock=self.clock, flush_interval_s=0)
        s.record("word")
        self.assertFalse(s.flush())
        self.assertEqual(s.top()["fallbacks"], 1)


class CountingFallbackTests(unittest.TestCase):
    def test_counts_token_text_and_returns_inner_result_unchanged(self) -> None:
        store = uw.UnknownWords(None)
        seen = []

        def inner(tok):
            seen.append(tok)
            return ("fˈOni", 1)

        class Tok:
            text = "Coolify"

        tok = Tok()
        fb = uw.CountingFallback(inner, store)
        self.assertEqual(fb(tok), ("fˈOni", 1))
        self.assertIs(seen[0], tok)
        self.assertEqual(store.top()["words"], [{"word": "coolify", "count": 1}])

    def test_counter_fault_never_blocks_the_fallback(self) -> None:
        store = uw.UnknownWords(None)
        store._lock = None  # any use raises inside record(); must be swallowed
        fb = uw.CountingFallback(lambda tok: ("x", 1), store)

        class Tok:
            text = "word"

        self.assertFalse(store.record("word"))
        self.assertEqual(fb(Tok()), ("x", 1))


class UnknownWordsEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_token = server.SHARED_TOKEN
        self._orig_counter = server._unknown_counter
        server.SHARED_TOKEN = "s3cret"
        self.counter = uw.UnknownWords(None)
        for w in ["dotenv", "dotenv", "nginx"]:
            self.counter.record(w)
        server._unknown_counter = self.counter
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        server.SHARED_TOKEN = self._orig_token
        server._unknown_counter = self._orig_counter

    def _get(self, path: str, token: str | None = "s3cret"):
        req = urllib.request.Request(self.base + path)
        if token is not None:
            req.add_header("X-Voice-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_requires_token(self) -> None:
        self.assertEqual(self._get("/tts/unknown-words", token=None)[0], 401)
        self.assertEqual(self._get("/tts/unknown-words", token="wrong")[0], 401)

    def test_returns_top_words(self) -> None:
        status, body = self._get("/tts/unknown-words?days=7&limit=1")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["words"], [{"word": "dotenv", "count": 2}])
        self.assertEqual(body["distinctWords"], 2)
        self.assertEqual(body["days"], 7)

    def test_bad_query_and_disabled(self) -> None:
        self.assertEqual(self._get("/tts/unknown-words?days=x")[0], 400)
        server._unknown_counter = None
        status, body = self._get("/tts/unknown-words")
        self.assertEqual((status, body["reason"]), (404, "unknown-words-off"))

    def test_weekly_report_client_end_to_end(self) -> None:
        import contextlib
        import io

        import unknown_words_report as report

        env = {"HERMES_KOKORO_SIDECAR_URL": self.base, "HERMES_KOKORO_SIDECAR_TOKEN": "s3cret"}
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            self.assertEqual(report.main(["--days", "7", "--limit", "5"]), 0)
        text = out.getvalue()
        self.assertIn("1. dotenv  x2", text)
        self.assertIn("2. nginx  x1", text)
        self.assertNotIn("s3cret", text)

        env["HERMES_KOKORO_SIDECAR_TOKEN"] = "wrong"
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stderr(err):
            self.assertEqual(report.main([]), 1)
        self.assertIn("HTTP 401", err.getvalue())
        self.assertNotIn("wrong", err.getvalue())

    def test_weekly_report_is_silent_on_a_quiet_week(self) -> None:
        import unknown_words_report as report

        self.assertEqual(report.render({"days": 7, "words": []}), "")

    def test_healthz_still_unauthenticated_and_other_paths_404(self) -> None:
        self.assertIn(self._get("/healthz", token=None)[0], (200, 503))
        self.assertEqual(self._get("/nope")[0], 404)


@unittest.skipUnless(
    importlib.util.find_spec("misaki") is not None, "misaki not installed (runs in the image)"
)
class RealMisakiFallbackTests(unittest.TestCase):
    """The counter sees exactly the words misaki cannot find, and the
    phonemes misaki produces are unchanged by the wrapper."""

    def test_counts_only_out_of_lexicon_words(self) -> None:
        from misaki import en, espeak

        plain = en.G2P(trf=False, british=False, fallback=espeak.EspeakFallback(british=False))
        store = uw.UnknownWords(None)
        counted = en.G2P(
            trf=False,
            british=False,
            fallback=uw.CountingFallback(espeak.EspeakFallback(british=False), store),
        )
        text = "Load the dotenv file and restart nginx, token sk-abc123XYZ, then go home."
        self.assertEqual(counted(text)[0], plain(text)[0])
        words = {w["word"] for w in store.top()["words"]}
        self.assertIn("dotenv", words)
        self.assertIn("nginx", words)
        for common in ("load", "the", "file", "restart", "token", "then", "home"):
            self.assertNotIn(common, words)
        self.assertFalse(any(any(c.isdigit() for c in w) for w in words))


if __name__ == "__main__":
    unittest.main()
