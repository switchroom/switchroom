# Downstream patches

Build-time changes the Fleet image makes to third-party source it does not own.
Each entry says what is patched, which upstream report tracks the real fix, and
when the patch comes out. A patch whose removal condition is met should be
removed in its own small PR.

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
