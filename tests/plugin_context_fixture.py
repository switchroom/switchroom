"""Hermes' real settings-key contract, for tests that run with or without Hermes (HF-793).

Why this exists: ``claude-account-connectors`` called ``ctx.get_config('model', ...)`` for months while
its tests passed, because the tests' fake context returned the default for any key. Hermes core
rejects that key (``model`` is a reserved settings root), so the plugin failed to load on a real
gateway. ``hermes_sdk.testing.FakeSettings`` rejects it as well, but only where Hermes is installed; the
static guard in ``tests/test_plugin_context_fixture.py`` also catches it in a plain checkout.

The contract is core's ``hermes_cli.plugins_state._plugin_relative_segments``:

* the key is a string of dot-separated segments, each matching ``[A-Za-z0-9][A-Za-z0-9_-]{0,127}``;
* no ``/`` or ``\\``;
* the first segment, compared case-insensitively, is not one of
  ``model``, ``plugins``, ``security``, ``settings`` (these are core config roots, so a plugin may
  not use them as the root of its own key).

Violations raise ``ValueError`` (core also logs ``Rejected config path ...``).

Validator source, in order of preference:

1. the real function, when ``hermes_cli`` is importable in the test environment (a Hermes checkout
   on ``PYTHONPATH``, or the Agent image). ``VALIDATOR_SOURCE`` then reads ``hermes_cli``;
2. otherwise the faithful copy below, so a plain public checkout (CI) still enforces the contract.

``tests/test_plugin_context_fixture.py`` fails when the copy and the real function disagree, so the
copy cannot silently drift in any environment that has core.
"""

from __future__ import annotations

import re
from typing import Callable

# ---- faithful copy of hermes_cli/plugins_state.py (do not "improve"; mirror core) -----------------
_PLUGIN_SETTING_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_PLUGIN_SETTING_RESERVED_ROOTS = frozenset({"model", "plugins", "security", "settings"})


def _vendored_relative_segments(key: str) -> tuple[str, ...]:
    if not isinstance(key, str):
        raise ValueError("Expected a plugin-relative config key string")
    segments = tuple(key.split("."))
    invalid = not key or "/" in key or "\\" in key or segments[0].lower() in _PLUGIN_SETTING_RESERVED_ROOTS
    if invalid or not all(_PLUGIN_SETTING_SEGMENT_RE.fullmatch(segment) for segment in segments):
        raise ValueError(
            "Expected a plugin-relative config key such as 'endpoint' or "
            "'retry.policy'; global, cross-plugin, and traversal paths are forbidden"
        )
    return segments


# ---- the real validator when core is importable ---------------------------------------------------
def _real_relative_segments() -> Callable[[str], tuple[str, ...]] | None:
    try:
        from hermes_cli.plugins_state import _plugin_relative_segments
    except Exception:  # noqa: BLE001 - any import failure means "core is not in this environment"
        return None
    return _plugin_relative_segments


REAL_RELATIVE_SEGMENTS = _real_relative_segments()
VALIDATOR_SOURCE = "hermes_cli" if REAL_RELATIVE_SEGMENTS is not None else "vendored copy"
plugin_relative_segments: Callable[[str], tuple[str, ...]] = REAL_RELATIVE_SEGMENTS or _vendored_relative_segments
