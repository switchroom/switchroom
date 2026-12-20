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
- **Upstream report.**
  [plastic-labs/honcho#1781](https://github.com/plastic-labs/honcho/issues/1781).
- **Remove when** the plugin makes the wait configurable or stops blocking the
  turn on it; then set the supported key in config instead.

## Honcho plugin: automatic recall asks about the user's message, in this chat

`scripts/patch-honcho-recall-query.py` changes three spots in the pinned
plugin: `_run_dialectic` in `dialectic.py`, `dialectic_query` in
`session_context.py`, and the session-start prewarm in `__init__.py`.

- **What the plugin does.** Every `dialecticCadence` turns it asks Honcho's
  chat endpoint (`peer.chat`) about the user and injects the answer (first
  600 characters) into the next turn. `_run_dialectic(query)` receives the
  user's message and ignores it: it sends one of two fixed questions ("Who is
  this person? ..." before a first answer, then "Given what's been discussed
  in this session so far ..."). `dialectic_query` names no session, so the
  server reads no chat history and "this session" names nothing.
- **Why it is patched.** Honcho's prefetch searches stored conclusions by the
  meaning of the question, so a fixed question gets the same conclusions
  every time. On a self-hosted server, 258 of 646 recall requests in one week
  were byte-identical. The injected text was a rewrite of the profile card the
  system prompt already holds.
- **What changes.** The fixed question goes out with the user's message
  appended (first 2,000 characters, in `<user_message>` tags, with "do not
  answer it"), and the plugin's Honcho session id is passed as `session`.
  With a session named, the server adds up to
  `DIALECTIC_SESSION_HISTORY_MAX_TOKENS` (default 4,096) tokens of this chat's
  recent messages, and its message search looks inside this chat; stored
  conclusions are still searched across the workspace. The prewarm (no user
  message yet) sends the cold question alone, as before. The `honcho_chat`
  tool is unchanged and stays unscoped; an explicit `scope` always wins,
  because the SDK refuses a session together with a scope. Cadence, the
  600-character cap and the turn the answer lands on are unchanged: the answer
  asked on turn N is still injected on turn N+1.
- **Why not a setting.** The plugin has no key for either (plugin 1.3.0
  removed `contextCadence`, `dialecticDynamic` and the query rewrite).
- **Fail closed.** The bake stops unless each spot is exactly the reviewed
  source, `_run_dialectic` is still the last method of `dialectic.py`, and
  `_PREWARM_QUERY` has only its definition and the prewarm use.
  `tests/test_honcho_recall_query.py` runs the patched pinned source.
- **Upstream report.** Comment on
  [plastic-labs/honcho#1645](https://github.com/plastic-labs/honcho/issues/1645)
  (text in the pull request that added this patch).
- **Remove when** the plugin sends the turn's message and the session (or a
  scope) on its automatic recall, or offers a supported key for it.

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
