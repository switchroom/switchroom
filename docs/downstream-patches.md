# Downstream patches

Build-time changes the Fleet image makes to third-party source it does not own.
Each entry says what is patched, which upstream report tracks the real fix, and
when the patch comes out. A patch whose removal condition is met should be
removed in its own small PR.

## Honcho plugin: no first-turn wait for the recall answer

`scripts/patch-honcho-first-turn-wait.py` sets `_FIRST_TURN_DIALECTIC_CAP` in
the pinned plugin's `dialectic.py` from 2.0 to 0.0.

- **What the plugin does.** On the first turn of a freshly built agent (a new
  chat, the first message after a restart, or a chat whose cached agent was
  dropped) it starts one Honcho `.chat()` request in a background thread and
  holds the turn for up to 2.0 s waiting for the answer. An answer that misses
  the wait is kept and injected on the next turn.
- **Why it is patched.** On a self-hosted Honcho server, over seven days, 4 of
  about 600 `.chat()` requests answered within 2.0 s (fastest 1.8 s, median
  10 s). The turn waited the full 2.0 s and received the answer one turn
  later, as it would with no wait. More than a third of chat turns in that
  period ran on a freshly built agent.
- **What changes.** The request still starts on that turn; the turn does not
  wait for it. An answer that is already there (the session-start prewarm) is
  still injected on the first turn. Session init keeps its own 3.0 s budget.
  Nothing else in the plugin changes.
- **Why not a setting.** The plugin has no key for this wait. `timeout` can
  shorten it, but it is also the HTTP timeout of every Honcho request and the
  threshold for treating a recall thread as dead.
- **Fail closed.** The bake stops if the constant line is not the reviewed one
  or the cap is used anywhere other than the two known wait budgets.
  `tests/test_honcho_first_turn_wait.py` runs the patched pinned source.
- **Upstream report.** To be filed with plastic-labs/honcho (text in the pull
  request that added this patch); replace this line with the issue link.
- **Remove when** the plugin makes the wait configurable or stops blocking the
  turn on it; then set the supported key in config instead.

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
