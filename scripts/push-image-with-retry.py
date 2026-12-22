#!/usr/bin/env python3
"""Run ``docker push REF``, retrying only the registry's transient "unknown blob" failure.

Since 22 Dec 2026, about half of the Agent and Fleet image pushes to ghcr.io have failed partway
through with a bare ``unknown blob``. That text is Docker's ``distribution.ErrBlobUnknown``. On the
runners' Docker 28.0.4 (overlay2 store) the push client raises it when GHCR answers 404 to the HEAD
that Docker sends straight after GHCR accepted an upload: ``httpBlobUpload.Commit`` is a PUT and
then ``Stat``, for every layer and for the image config. In other words the registry has not yet
caught up with its own write. Docker's per-layer retry treats that error as final
(``retryOnError`` returns ``DoNotRetry``), and the config upload has no retry at all. A second push
from the same daemon finds the layers it finished with a plain HEAD; it uploads again the one whose
check failed, and any not yet sent.

This script retries only when that exact line ends the output, up to ``--attempts`` times with a
growing backoff. Any other failure (denied, manifest invalid, network, a registry-side
``blob unknown to registry``) fails at once with Docker's own exit status. Each attempt streams to
stderr for the job log. Stdout gets only the successful attempt's output, so a digest parser
reading stdout never sees a failed attempt.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time

TRANSIENT = "unknown blob"


def _push(ref: str) -> tuple[int, str]:
    proc = subprocess.Popen(["docker", "push", ref], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", bufsize=1)
    assert proc.stdout is not None
    lines = []
    for line in proc.stdout:
        sys.stderr.write(line)
        lines.append(line)
    return proc.wait(), "".join(lines)


def _transient(output: str) -> bool:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return bool(lines) and lines[-1] == TRANSIENT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ref")
    parser.add_argument("--attempts", type=int, default=4)
    parser.add_argument("--backoff-seconds", type=float, default=15.0,
                        help="wait before retry n is n times this")
    args = parser.parse_args(argv)
    if args.attempts < 1:
        parser.error("--attempts must be at least 1")
    for attempt in range(1, args.attempts + 1):
        status, output = _push(args.ref)
        if status == 0:
            sys.stdout.write(output)
            return 0
        if not _transient(output):
            print(f"::error title=docker push failed::{args.ref}: exit {status}, not retried", file=sys.stderr)
            return status
        if attempt == args.attempts:
            print(f"::error title=docker push failed::{args.ref}: '{TRANSIENT}' on all {attempt} attempts",
                  file=sys.stderr)
            return status
        wait = args.backoff_seconds * attempt
        print(f"::warning title=docker push retried::{args.ref}: '{TRANSIENT}' on attempt {attempt}; "
              f"retrying in {wait:g}s", file=sys.stderr, flush=True)
        time.sleep(wait)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
