#!/usr/bin/env python3
"""Print the week's top words misaki could not pronounce (HF-906).

A stdlib client for GET /tts/unknown-words, meant for a weekly scheduled job
on an agent that already has the sidecar settings in its environment:

    HERMES_KOKORO_SIDECAR_URL    e.g. http://kokoro-sidecar:8126
    HERMES_KOKORO_SIDECAR_TOKEN  the shared X-Voice-Token secret

Prints a short plain-text list. Prints nothing when no word fell back to
espeak, so a no-agent scheduler sends no message on a quiet week. Exits
non-zero (with a one-line reason, never the token) when the sidecar cannot be
read, so a failure is visible rather than silent.

    python3 unknown_words_report.py [--days 7] [--limit 20]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def fetch(url: str, token: str, days: int, limit: int, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/tts/unknown-words?days={int(days)}&limit={int(limit)}",
        headers={"X-Voice-Token": token},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def render(report: dict) -> str:
    words = report.get("words") or []
    if not words:
        return ""
    lines = [
        f"Voice: top words the speech engine had to guess, last {report.get('days')} days",
        f"({report.get('distinctWords')} distinct words, {report.get('fallbacks')} guesses since {report.get('since')})",
        "",
    ]
    width = max(len(str(w["count"])) for w in words)
    for i, item in enumerate(words, 1):
        lines.append(f"{i:>2}. {item['word']}  x{str(item['count']).rjust(width)}")
    lines += [
        "",
        "Reply with any that sound wrong; each fix is an overrides.json entry with a round-trip test.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print the top words misaki could not pronounce.")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args(argv)
    url = os.environ.get("HERMES_KOKORO_SIDECAR_URL", "").strip()
    token = os.environ.get("HERMES_KOKORO_SIDECAR_TOKEN", "").strip()
    if not url or not token:
        print("unknown-words report: HERMES_KOKORO_SIDECAR_URL/TOKEN not set", file=sys.stderr)
        return 2
    try:
        report = fetch(url, token, args.days, args.limit)
    except urllib.error.HTTPError as exc:
        print(f"unknown-words report: sidecar returned HTTP {exc.code}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"unknown-words report: sidecar unreachable ({type(exc).__name__})", file=sys.stderr)
        return 1
    text = render(report)
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
