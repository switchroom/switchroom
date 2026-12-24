---
title: Plan
---

# Plan

> [!SUMMARY]
> **This page answers:** what comes when, how we'll know it works, and what could move it.
> **Read this if you're:** in engineering, or the operator.
> **Details Overview steps 3 and 4:** the MVP and what follows.
>
> - No phase has a date or a size. Evidence opens each one ([Phases and dates](#phases-and-dates))
> - We can stop after the disposable run and still know which routes work ([Phases on their own](#phases-on-their-own))
> - Thirteen tests a person runs; no passing run on a real route is recorded ([Acceptance criteria](#acceptance-criteria))
> - Nobody outside the project sees anything until a private trial has a named owner ([What customers see](#what-customers-see))

## Phases and dates

**No date is set for any phase.** This is a proposed order for closing evidence gaps. Publishing source doesn't open a trial.

| Timeline | Before the run | Disposable run | Private trial | Wider release |
|---|---|---|---|---|
| Settle D2 to D4 | not sized | | | |
| Run A1 to A13 on each claimed route | | not sized | | |
| Agree D1, before any trial | | not sized | | |
| Two-week read of real work | | | proposed | |
| Human review before widening | | | | no commitment |

| Date | The gate that sets it |
|---|---|
| Disposable run: not set | The operator confirms the routes (D2), limits and recovery (D3). The takeover route is chosen (D4). |
| Private trial: not set | D1 is agreed. Every claimed journey passes, tools still work and neighbours are unaffected. An owner is named, people opt in and a readiness review is done. |
| Wider release: not set | A person reviews measured outcomes, limits and recovery evidence. |

The RFC asks for D1, D2 and D3 before any trial. This draft asks for D2 to D4 earlier, because the disposable run needs routes, limits and a takeover route to test.

> [!DETAIL] Detail: the delivery sequence, and where each step stands
> The [original sequence](../durable-work-execution.md#revised-delivery-sequence) has five steps. It is guidance, not permission to run anything.
>
> | Step | What it asks for | Where it stands on 24 December 2026 |
> |---|---|---|
> | 1. Make ordinary inspection work | Read an issue from each claimed chat, with the right identity. | Code merged and tested at the backend. No passing run on a real route is recorded. |
> | 2. Complete admission and control | Assignment and a Stop at the same moment can't leave a worker running. | Code merged and tested at the backend. |
> | 3. Connect both entry points | Linear and chat start, continue or take over the same work. | Start and continue merged. Takeover merged, then removed. |
> | 4. Exercise whole journeys | Real Linear, Telegram, Slack and Desktop, through to the delivered result. | No passing run recorded. This is the MVP. |
> | 5. Release and close honestly | Check the running behaviour and the neighbours. | Not recorded. |

## Phases on their own

**Each phase answers one question, and none is sized.**

| Phase | Build time | Delivers | Done when | Needs first | If we pause here |
|---|---|---|---|---|---|
| MVP: disposable acceptance | Not sized | An answer to "does the whole journey work on each route?" | A1 to A13 pass on every claimed route. | D2, D3 and D4 | We know which routes to claim. Nobody new depends on it. |
| Phase 2: private trial | Not sized | An answer to "do people need fewer rescues?" | The decision threshold is met (D1). The window and threshold aren't set. | The MVP, D1, a named owner, opt-in and a readiness review | Not stated for the people who opted in. Exposure is recorded privately. |
| Phase 3: wider release | Not sized | Not agreed | Not agreed | Human review of phase 2 | Nothing in this RFC is left. |

## Acceptance criteria

**Thirteen tests. All are open: passing component tests don't count.** The thirteen are this draft's mapping of the RFC's gap table and the Job Spec's checks, not a list the RFC sets. Run them with the Job Spec's [setup](../../jobs/entrust-ongoing-work.md#prove-it), on every route in the detail below.

| # | Who | Does this | Sees this | Where to look | Ships |
|---|---|---|---|---|---|
| A1 | Principal | Assigns a draft, then repeats the assignment while it waits | One owner acknowledges it. One draft, no second activation. A wait is explained. guards: hard: assigned and nothing starts | Linear issue, draft | MVP |
| A2 | Principal | Asks a short question, then asks for a draft | Only the longer job is tracked. | Chat, Linear | MVP |
| A3 | Principal, on a container whose label differs from its profile | Asks who owns the issue | The issue is read and ownership stays put. Another agent's profile is refused. | Each claimed chat | MVP |
| A4 | Principal, in another conversation | Says "Use Friday instead of Thursday." | The same work changes and the draft says Friday. guards: soft: the correction has to be repeated | Draft, revision history | MVP |
| A5 | Principal | Asks another specialist to take over: active, stale, blocked and finished work | The first owner stops before the second writes. Only the remainder runs. A finished draft is untouched. | Both agents' activity, draft | MVP, once D4 is decided |
| A6 | Principal | Stops while waiting, during a takeover and while writing, then restarts | No delayed work, including delegated work. Only a later resume continues it. | Linear, revision history | MVP |
| A7 | Operator | Interrupts after the save, before the reply | The result is inspected first and saved once. If unclear, the blocker is named. guards: silent: the change happens twice | Revision history | MVP |
| A8 | Operator | Interrupts authorised work and brings the agent back | Processes, Git and outside actions are checked before it continues. | Work record | MVP |
| A9 | Principal | Asks for a checklist and a review that needs the draft, interrupts updates, then reconnects | The checklist continues and the review waits. Total work stays inside the bound. The project catches up once. | Linear project | MVP |
| A10 | Operator | Runs two coding writers, then makes one workspace fail | Each starts from the approved commit. The failed one writes nothing. | Git history | MVP |
| A11 | Fresh reviewer | Reads the closed issue, then opens the destination | They agree on owner, result and what remains. Required checks passed. guards: silent: the issue closes on yesterday's draft | Issue, destination | MVP |
| A12 | Operator | Cleans up the workspace | Commits, findings and checkpoints are still there. | Repository, issue | MVP |
| A13 | Someone using an unrelated agent | Works through the whole run | Nothing changes. Their access and tools stay as they were. | Their agent | MVP |

> [!DETAIL] Detail: the routes each test runs on
> Save the entry point, running revision, original request, changed brief, observed owner, revision history, result and missing evidence in the private trial record.
>
> | Start | Follow up | Needs | Still open |
> |---|---|---|---|
> | Linear assignment | Telegram, Slack and Hermes Desktop separately | [App and receiver](../../../docs/linear-setup.md#part-2-assign-from-linear) | Real assignment to final delivery, with delayed duplicates |
> | Telegram, Slack and Hermes Desktop separately | Linear, the same chat, then each other chat | [Chat-started work](../../../docs/linear-setup.md#part-1-chat-started-work), and the receiver for events from Linear | The worker acts on the correction. A queued message alone fails. |
> | Each authorised chat, with another owner active | Ask to take over, then stop and restart | Not set: the setup guide's section was removed with the code (D4) | The first worker has stopped before the second writes. |

> [!DETAIL] Detail: where the original thirteen gaps went
> Each row of the [original table](../durable-work-execution.md#capability-and-proof-gaps) is tested here.
>
> | Original requirement | Test |
> |---|---|
> | Single owner across chat and Linear | A1, A4 |
> | Assignment reaches execution | A1 |
> | Chat takeover after inspection | A3, A5 |
> | Native identity in the deployed layout | A3 |
> | Bounded parallel work | A9 |
> | Safe workspaces | A10 |
> | Durable resume | A8 |
> | Persistent stop | A6 |
> | Ambiguous external effects | A7 |
> | Delivery catch-up | A9 |
> | Evidence survives cleanup | A12 |
> | Honest completion | A11 |
> | Surface parity and isolation | Every test on every route, and A13 |

## What customers see

**Nobody new sees anything in the MVP.** No price, revenue prediction or paid group exists.

| Phase | Audience | Flag state | Commitments | Exit criteria | Rollback |
|---|---|---|---|---|---|
| Disposable acceptance | Nobody: synthetic work, configured routes only | Linear on in the disposable setup | None | Every claimed journey, working tools and unaffected neighbours | On uncertainty, stop admission and keep the evidence |
| Private trial | Opted-in people, with a named owner | Not set | Not set | The two-week decision, recorded privately | Revert the affected configuration if a guardrail fails |
| Wider release | Not agreed | Not agreed | No date or price | Human review of outcomes, limits and recovery | Not set |

> [!DETAIL] Detail: how to roll back
> 1. Stop new admissions and save the stop decision.
> 2. Reconcile active workers and outside actions.
> 3. Revert only compatible policy or code, where authorised.
> 4. Keep current databases, links, Git evidence and artifacts. Never restore an old database blindly.
>
> A source revert doesn't undo an external merge or deployment. Those need their own authorised recovery. The work record must show the failed boundary and the next action.

> [!DETAIL] Detail: Launch Readiness Check
> No private trial starts until every line is a yes:
>
> - [ ] A1 to A13 pass on each claimed route
> - [ ] An owner is named and people have opted in
> - [ ] The cohort, scoring window and decision threshold are agreed (D1)
> - [ ] Retries are bounded and the limit on concurrent work is set (D3)
> - [ ] Someone is named to restore service (D3)
> - [ ] Stop decisions survive, and tools work after recovery
> - [ ] Access and billing boundaries are checked
> - [ ] The approval is recorded

## The working example

**The code is merged, and its tests ran on 24 December 2026.** That run closes no acceptance test. [Working example](example.md) maps each screen to its code and what ran.

## What could move the dates

**The takeover decision (D4) comes first.**

- **D4 restores a request.** That is new work with no size. Keeping the manual steps means A5 tests those instead.
- **A Hermes gap.** If no existing control can stop the old worker and start the new one safely, name that gap before promising a transfer.
- **A route fails.** Hold that route. One working chat proves nothing about the next.
- **The draft branches merge first.** They change what a reply in Linear does, so the run should use the revision that will be claimed.
- **No interruptions happen in a trial.** Then there is no recovery result to read.
