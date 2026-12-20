#!/usr/bin/env python3
"""Stop the pinned Honcho plugin holding an agent's first turn for a recall answer.

On the first turn of a freshly built agent the plugin starts one dialectic
(``.chat()``) request in a background thread and then joins that thread for up
to ``_FIRST_TURN_DIALECTIC_CAP`` seconds (2.0) before the turn may go on. An
answer that misses the cap is not lost: the thread keeps running, publishes
into the pending-result slot, and the next turn's ``prefetch()`` injects it.

Measured on a self-hosted Honcho server over seven days, 4 of about 600
``.chat()`` requests answered inside the cap (median 10 s). The turn therefore
paid the full 2.0 s and got the answer one turn later anyway. The plugin has no
setting for this wait: ``timeout`` can shorten it, but that key is also the
HTTP timeout of every Honcho request and the "is this thread dead" threshold.

This script sets the cap to 0.0 in the plugin's ``dialectic.py``. The request
is still started, the join returns at once, and the answer lands for the next
turn exactly as it does today. Session init keeps its own 3.0 s budget
(``_FIRST_TURN_BASE_TIMEOUT``): the peer card it fetches goes into the system
prompt, which is built once.

It fails closed when the pinned plugin no longer has the expected shape: the
constant line must be the known one, and every other mention of the cap must be
the known ``self._first_turn_wait(self._FIRST_TURN_DIALECTIC_CAP)`` wait budget,
so a pin that starts using the cap any other way stops the bake for review.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CAP = "_FIRST_TURN_DIALECTIC_CAP"
_DEFINITION_RE = re.compile(
    r"^(?P<head>    _FIRST_TURN_BASE_TIMEOUT, _FIRST_TURN_DIALECTIC_CAP = \d+\.\d+, )(?P<cap>\d+\.\d+)$",
    re.MULTILINE,
)
_REVIEWED_CAP = "2.0"
_PATCHED_CAP = "0.0"
_KNOWN_USE = f"self._first_turn_wait(self.{CAP})"


def patch_dialectic(source: str) -> str:
    """Return ``dialectic.py`` with the first-turn dialectic cap set to zero."""
    matches = list(_DEFINITION_RE.finditer(source))
    if len(matches) != 1 or source.count(CAP) != 1:
        raise SystemExit(f"honcho plugin: expected one {CAP} definition in dialectic.py; review the pin")
    match = matches[0]
    if match["cap"] == _PATCHED_CAP:
        return source  # already patched
    if match["cap"] != _REVIEWED_CAP:
        raise SystemExit(f"honcho plugin: {CAP} is {match['cap']}, not the reviewed {_REVIEWED_CAP}; review the pin")
    return source[: match.start("cap")] + _PATCHED_CAP + source[match.end("cap"):]


def check_uses(sources: dict[str, str]) -> None:
    """Fail unless every use of the cap outside ``dialectic.py`` is the known join budget."""
    uses = 0
    for name, text in sorted(sources.items()):
        if name == "dialectic.py":
            continue
        known = text.count(_KNOWN_USE)
        if text.count(CAP) != known:
            raise SystemExit(f"honcho plugin: {name} uses {CAP} in a way this patch has not reviewed; review the pin")
        uses += known
    if uses == 0:
        raise SystemExit(f"honcho plugin: no {_KNOWN_USE} found; review the pin")


def main(argv: list[str]) -> int:
    plugin = Path(argv[1] if len(argv) > 1 else "/opt/hermes/plugins/memory/honcho")
    dialectic = plugin / "dialectic.py"
    if not dialectic.is_file():
        raise SystemExit(f"honcho plugin: {dialectic} not found; review the pin")
    check_uses({path.name: path.read_text(encoding="utf-8") for path in plugin.glob("*.py")})
    dialectic.write_text(patch_dialectic(dialectic.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"patched {dialectic}: {CAP} = {_PATCHED_CAP}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
