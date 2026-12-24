---
title: Working example
---

# Working example

> [!SUMMARY]
> **This page answers:** which code sits behind each screen, what has run, and what engineering should review or replace.
> **Read this if you're:** in engineering, or about to run it.
> **Details Overview steps 3 and 4:** the MVP and what follows.
>
> - The code is Switchroom's own, merged on `main` ([What it is](#what-it-is-and-what-it-isnt))
> - Six of seven screens have code that ran in automated tests; none has a recorded passing run in a real client on current code ([Where it stands](#where-it-stands))
> - The takeover code the RFC tested on 14 December is no longer in the tree ([What's missing](#whats-missing))

## What it is, and what it isn't

**It's the product's own code, merged and off in the bare image. It isn't proof that the job is done.**

| | What that means |
|---|---|
| **It is** | The Linear plugin in `plugins/linear/` and its tests, on `main` at [`23ae0e0`](https://github.com/switchroom/switchroom/commit/23ae0e06af). |
| **Where it lives** | On `main`. Draft branches that would change it are listed [below](#behind-the-screens). |
| **It's for** | Anyone checking what each screen does before a disposable run. |
| **It isn't** | A deployment. Built, published and deployed are different claims, and this page makes only the first. |
| **What holds** | The [acceptance criteria](plan.md#acceptance-criteria). Engineering may change how the code meets them. |

## Where it stands

**Tests pass with synthetic inputs. The real routes are open.**

| Stat | What it is |
|---|---|
| 6 of 7 | screens with code on `main` that ran in tests |
| 0 of 7 | screens with a recorded passing run in a real client, on current code |
| 160 | scenarios passed on 14 December 2026; 59 of them tested code since removed |

## From screen to code

**Six rows ran in CI on 24 December 2026 (S7). The seventh has no code.** That run tested `0ba4d50`, the last commit of #753's branch, not the merged `23ae0e0`. The plugin and its Linear tests are identical in both; the pinned agent manifest differs. "Journey" is `tests/test_linear_native_work_journey.py`: a real worker process with a synthetic model and a synthetic Linear.

| Screen on UI/UX | Tag | Branch | What ran |
|---|---|---|---|
| [Assign an issue](screens.md#starting-the-work) | [built, off] | `main`, [#288](https://github.com/switchroom/switchroom/pull/288) · `bridge.py` | [Admission suite](../../../tests/test_linear_guarded_admission_scenarios.py), and a journey from assignment to a real file change |
| [Ask in chat](screens.md#starting-the-work) | [built, off] | `main`, [#277](https://github.com/switchroom/switchroom/pull/277) · `chat.py` | [Chat suite](../../../tests/test_linear_chat_entrust_scenarios.py), and a journey that reuses a chat's task |
| [Ask where it stands](screens.md#steering-the-work) | [built, off] | `main`, [#225](https://github.com/switchroom/switchroom/pull/225) · `chat.py` | [Front-door suite](../../../tests/test_linear_native_frontdoor_scenarios.py), including a mismatched deployment label |
| [Change the brief](screens.md#steering-the-work) | [built, off] | `main` · `bridge.py`; [#226](https://github.com/switchroom/switchroom/pull/226) and `native_input.py` for replies in Linear | [Bridge suite](../../../tests/test_linear_native_bridge_scenarios.py), and a journey where the same worker acts on the note |
| [Stop the work](screens.md#steering-the-work) | [built, off] | `main`, [#268](https://github.com/switchroom/switchroom/pull/268) · `bridge.py` | A journey where Stop ends the worker, blocks its later effect and survives a restart |
| [Read the result](screens.md#reading-the-result) | [built, off] | `main`, [#686](https://github.com/switchroom/switchroom/pull/686), [#753](https://github.com/switchroom/switchroom/pull/753) · `checkpoints.py`, `presence.py` | [Reporting](../../../tests/test_linear_reporting_contract_scenarios.py) and [session](../../../tests/test_linear_visible_session_scenarios.py) suites. How Linear displays it was not tested. |
| [Ask another specialist](screens.md#moving-the-work) | [proposed] | None. Removed by [#717](https://github.com/switchroom/switchroom/pull/717) | A journey where an operator blocks the first worker by hand and a second finishes only the remainder |

## Behind the screens

**Three draft branches would change these screens.** All were open on 24 December 2026.

| Branch | What it does | Phase |
|---|---|---|
| `feat/linear-remove-conversation-v2` ([#756](https://github.com/switchroom/switchroom/pull/756)) | Removes the live chat with an agent inside Linear. A reply goes to the task. | Not set |
| `feat/linear-remove-project-updates-and-plan-v2` ([#757](https://github.com/switchroom/switchroom/pull/757)) | Removes automatic project updates and the plan section. | Not set |
| `feat/linear-size-limit-v2` ([#763](https://github.com/switchroom/switchroom/pull/763)) | Ships those two with three more changes, including a fix for Stop on work in triage. | Not set |

> [!DETAIL] Detail: repeat the 14 December run
> Check out `b8cc583`, the tested revision. The takeover suite doesn't exist on `main`. Use the [pinned source and scenario environment](../../../AGENTS.md#what-ci-runs-and-how-to-reproduce-it-locally), with the environment active and the checkout in `agent-source`, then run from the Switchroom root:
>
> ```sh
> for suite in guarded_admission chat_entrust takeover reporting_contract
> do
>   python scripts/run-linear-scenarios.py --agent-source agent-source \
>     --pattern "test_linear_${suite}_scenarios.py" || exit 1
> done
> ```

## What engineering should challenge

**The joins between parts, because each part passes alone.**

- **A saved note isn't a changed draft.** The tests use a synthetic model. Does a real one act on the correction?
- **Stop ends the worker.** Does it end a background effect already sent outside Hermes?
- **Done trusts the worker.** The plugin asks for evidence in the closing note. It doesn't open the draft.
- **One owner, two gateways.** With the request removed, what proves the first worker has stopped?

## What's missing

**One screen has no code, and no screen has a recorded passing run in a real client on current code.**

- **Takeover on request.** The suite that passed 59 scenarios on 14 December was deleted with the code on 22 December, as an approved cut ([#717](https://github.com/switchroom/switchroom/pull/717)). That change says it was safe because no running agent had it switched on. It gives no reason for the cut.
- **A passing live run.** Live runs on 3 November 2026 found failures, and [#288](https://github.com/switchroom/switchroom/pull/288), [#289](https://github.com/switchroom/switchroom/pull/289) and [#291](https://github.com/switchroom/switchroom/pull/291) answered them. The code from #289 and #291 has since been removed. No live run of the code at `23ae0e0` is recorded.
- **Telegram, Slack and Hermes Desktop.** The automated tests stop at the backend.
- **A picture.** None is kept in this repository.
- **The destination.** No test opens a delivered draft at a real destination and compares it with the brief.
