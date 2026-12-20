"""Excerpt of the pinned plastic-labs/honcho hermes-plugin-honcho __init__.py at 1502534 (plugin 1.3.2): the
gateway-turn filter, verbatim, before the HF-657 patch. ``# [...]`` marks elided source. The plugin is MIT
licensed; honcho_plugin_1502534_LICENSE is its notice."""

from __future__ import annotations

import re

from agent.memory_manager import sanitize_context

# [...]


# Gateway-internal notifications arrive through the same user-role channel as genuine
# user messages; they are execution metadata and must never become durable memory.
# Deliberately anchored: a human discussing one of these strings mid-message is valid input.
# Bot Mode and hosted rooms deliver whole-turn harnesses starting with "[Group chat:"
# or "[Discussion:". The user side is dropped; the agent's reply is kept (#1566).
_INTERNAL_GATEWAY_TURN_RE = re.compile(
    # A shared session prefixes every turn with "[sender] ", notices included.
    r"^\s*(?:\[[^\[\]\n]{1,200}\]\s+)?(?:"
    r"\[ASYNC (?:DELEGATION )?[A-Z ]*(?:COMPLETE|FAILED)[^\]]*\]|"
    r"\[CONTEXT COMPACTION[^\]]*\]|"
    r"\[CONTEXT SUMMARY\]:?|"
    r"\[PRIOR CONTEXT[^\]]*\]|"
    r"\[Your active task list was preserved across context compression\]|"
    r"\[IMPORTANT: Background process (?:proc_\w+|\d+) |"
    r"\[IMPORTANT: \d+ background processes completed|"
    r"\[IMPORTANT: Watch[- ]pattern|"
    r"\[Background process (?:proc_\w+|\d+) heartbeat #|"
    r"\[(?:Group chat|Discussion):|"
    r"\[Heartbeat — recurring instruction|"
    # Cron output Hermes admits into Bot Chat as an inbound turn, with no author (#1672).
    r"\[Cronjob \"[^\n]*\" output\b[^\n]*scheduled job, not the user|"
    r"A background fan-out of \d+ subagent\(s\) you dispatched earlier has finished\.|"
    r"A background subagent you dispatched earlier has finished\."
    r")",
    re.IGNORECASE,
)


def _is_internal_gateway_turn(text: str) -> bool:
    """Return True for machine-generated gateway notifications and harnesses."""
    return bool(_INTERNAL_GATEWAY_TURN_RE.match(text or ""))
