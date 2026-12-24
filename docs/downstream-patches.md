# Downstream patches

Build-time changes the Fleet image makes to third-party source it does not own.
Each entry says what is patched, which upstream report tracks the real fix, and
when the patch comes out. A patch whose removal condition is met should be
removed in its own small PR.

## Removed: Honcho plugin gateway turn filter (HF-657)

`scripts/patch-honcho-gateway-turn-filter.py` replaced the plugin's
machine-generated-turn filter so gateway-injected turns were not synced as the
human's messages. Stock 1.3.2 covers it; aligned to stock (21 Dec 2026). Plugin
1.3.2 asks Hermes which turns it started and filters the remaining gateway
wrapper forms itself.

## Removed: Honcho plugin SDK floor (HF-757)

`scripts/patch-honcho-sdk-floor.py` raised the plugin's `honcho-ai` requirement
floor to the SDK this image ships. Stock 1.3.2 covers it; aligned to stock (21
Dec 2026).

## Removed: Honcho plugin first-turn recall wait

`scripts/patch-honcho-first-turn-wait.py` removed the plugin's 2 s first-turn
wait for the recall answer
([plastic-labs/honcho#1781](https://github.com/plastic-labs/honcho/issues/1781)).
Dropped to align to stock (21 Dec 2026). Stock 1.3.2 still waits up to 2 s on a
session's first turn; the upstream issue stays open. With the faster recall
server settings, the answer may now arrive within that wait.

## Not adopted: Honcho plugin recall query

A patch that added the user's message and the chat's session to the plugin's
automatic recall question was drafted but never shipped. Stock 1.3.2 still asks
a fixed question
([plastic-labs/honcho#1645](https://github.com/plastic-labs/honcho/issues/1645));
dropped to stay on stock (21 Dec 2026) while stock recall is measured.

## Removed: Honcho plugin core-import repoint

`scripts/patch-honcho-core-imports.py` repointed plugin imports that a Hermes
storage refactor had moved
([plastic-labs/honcho#1615](https://github.com/plastic-labs/honcho/issues/1615)).
Hermes restored them on its side
([NousResearch/hermes-agent#157478](https://github.com/NousResearch/hermes-agent/pull/157478),
in v0.23.3: `agent.skill_commands` re-exports
`extract_user_instruction_from_skill_message`), and plugin 1.3.0 dropped the
`hermes_state_common` import. The unpatched 1.3.0 plugin loads against the
pinned core; `verify-honcho-plugin-core-seams.py` still fails the bake if a
future core move breaks a plugin import.

## Removed: Kanban observation patch (HF-757)

`scripts/patch-honcho-kanban-observation.py` stopped Honcho deriving the user
side of Kanban worker sessions by matching `platform == "kanban"`. Current
Hermes starts Kanban workers with `platform="cli"` (the `kanban` value is the
policy source, `gateway/session_kanban.py`), so the patch never fired: live
operations data showed the dispatcher peer observed in 610 sessions. Kanban
runs write as their own `runtime_kanban-dispatcher-*` peer, never as the
human, so the only cost is deriver spend. Removed rather than re-keyed; the
fix belongs upstream (the plugin already skips cron by context).
