"""Count the words misaki cannot phonemize (the pronunciation feedback loop).

misaki's English G2P looks every word up in its lexicon. A word it does not
know goes to the espeak fallback, which guesses from spelling; those guesses
are where the fleet's mispronunciations come from ("dotenv" -> "dote-env").
This module counts those words so the worst offenders can be reviewed and
fixed in overrides.json.

Privacy: it stores single WORDS and counts, never the reply text. A token is
kept only if it looks like a plain word (letters, with inner apostrophes or
hyphens). Anything with a digit, a slash, a dot or other punctuation is
dropped, so ticket keys, tokens, URLs, paths and numbers never land in the
file. Counts are bucketed per UTC day and buckets older than the retention
window are pruned.

Stdlib only, thread-safe, and it never raises into the synthesis path: a
counting fault must never cost a voice reply.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import tempfile
import threading
import time
from typing import Callable, Dict, List, Optional

# A plain word: starts and ends with a letter, may contain ' or - inside.
_WORD_RE = re.compile(r"^[A-Za-z](?:[A-Za-z'\u2019-]*[A-Za-z])?$")
MIN_LEN = 2
MAX_LEN = 40


def clean_word(raw: object) -> Optional[str]:
    """Return the counting key for a fallback token, or None to drop it."""
    if not isinstance(raw, str):
        return None
    word = raw.strip()
    if not (MIN_LEN <= len(word) <= MAX_LEN):
        return None
    if not _WORD_RE.match(word):
        return None
    return word.replace("\u2019", "'").lower()


def _today(now: float) -> str:
    return _dt.datetime.fromtimestamp(now, tz=_dt.timezone.utc).strftime("%Y-%m-%d")


class UnknownWords:
    """Per-day counts of words that fell back to espeak, persisted as JSON."""

    def __init__(
        self,
        path: Optional[str],
        retention_days: int = 35,
        max_words_per_day: int = 5000,
        flush_interval_s: float = 60.0,
        clock: Callable[[], float] = time.time,
        log: Callable[[str], None] = lambda _msg: None,
    ) -> None:
        self.path = path or None
        self.retention_days = max(1, int(retention_days))
        self.max_words_per_day = max(1, int(max_words_per_day))
        self.flush_interval_s = max(0.0, float(flush_interval_s))
        self._clock = clock
        self._log = log
        self._lock = threading.Lock()
        self._days: Dict[str, Dict[str, int]] = {}
        self._dirty = False
        self._last_flush = clock()
        self._load()

    # ── persistence ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            self._log(f"unknown-words: ignoring unreadable {self.path} ({type(exc).__name__})")
            return
        days = doc.get("days") if isinstance(doc, dict) else None
        if not isinstance(days, dict):
            return
        for day, counts in days.items():
            if not isinstance(day, str) or not isinstance(counts, dict):
                continue
            kept = {}
            for word, n in counts.items():
                key = clean_word(word)
                if key and isinstance(n, int) and n > 0:
                    kept[key] = kept.get(key, 0) + n
            if kept:
                self._days[day] = kept
        self._prune(self._clock())

    def _prune(self, now: float) -> None:
        cutoff = _today(now - self.retention_days * 86400)
        for day in [d for d in self._days if d < cutoff]:
            del self._days[day]
            self._dirty = True

    def flush(self) -> bool:
        """Write the counts atomically. Returns True when a write happened."""
        if not self.path:
            return False
        with self._lock:
            if not self._dirty:
                return False
            self._prune(self._clock())
            doc = {"version": 1, "days": {d: dict(c) for d, c in self._days.items()}}
            self._dirty = False
            self._last_flush = self._clock()
        try:
            folder = os.path.dirname(self.path) or "."
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".unknown-words.", dir=folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh, sort_keys=True, separators=(",", ":"))
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return True
        except OSError as exc:
            with self._lock:
                self._dirty = True
            self._log(f"unknown-words: flush failed ({type(exc).__name__}: {exc})")
            return False

    # ── counting ───────────────────────────────────────────────────────
    def record(self, raw: object) -> bool:
        """Count one fallback token. Never raises. True when it was counted."""
        try:
            key = clean_word(raw)
            if key is None:
                return False
            now = self._clock()
            due = False
            with self._lock:
                day = self._days.setdefault(_today(now), {})
                if key not in day and len(day) >= self.max_words_per_day:
                    return False
                day[key] = day.get(key, 0) + 1
                self._dirty = True
                due = now - self._last_flush >= self.flush_interval_s
            if due:
                self.flush()
            return True
        except Exception:  # noqa: BLE001 — counting must never fail synthesis
            return False

    def top(self, days: int = 7, limit: int = 25) -> dict:
        """The most frequent unknown words over the last `days` UTC days."""
        days = max(1, min(int(days), self.retention_days))
        limit = max(1, min(int(limit), 500))
        now = self._clock()
        since = _today(now - (days - 1) * 86400)
        totals: Dict[str, int] = {}
        with self._lock:
            for day, counts in self._days.items():
                if day < since:
                    continue
                for word, n in counts.items():
                    totals[word] = totals.get(word, 0) + n
        ranked: List[tuple] = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
        return {
            "days": days,
            "since": since,
            "distinctWords": len(totals),
            "fallbacks": sum(totals.values()),
            "words": [{"word": w, "count": n} for w, n in ranked[:limit]],
        }


class CountingFallback:
    """Wrap misaki's espeak fallback and count each word it is asked for.

    misaki calls `fallback(token)` with an MToken for every out-of-lexicon
    word and expects `(phonemes, rating)` back; the wrapper only reads
    `token.text` and returns the inner result unchanged.
    """

    def __init__(self, inner, counter: UnknownWords) -> None:
        self._inner = inner
        self._counter = counter

    def __call__(self, token):
        self._counter.record(getattr(token, "text", None))
        return self._inner(token)
