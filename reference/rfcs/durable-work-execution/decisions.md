---
title: Decisions
---

# Decisions

> [!SUMMARY]
> **This page answers:** what's decided, what's still open, and how we'll know it worked.
> **Read this if you're:** an approver.
> **Details Overview step 6:** what we need.
>
> - Six decisions are open; three are due before any trial and three have no owner ([Decision log](#decision-log))
> - The headline measure is interrupted work recovered without rebuilding it, and it has no baseline ([Success measures](#success-measures))
> - Who is told what isn't recorded ([Who's told what](#whos-told-what-and-when))

## Decision log

**Six open, five decided.** Open decisions come first. This draft framed D4 to D6 from gaps in the RFC and the code. They aren't in the RFC's decision record.

| ID | Decision | Our recommendation | Owner | Due | Status |
|---|---|---|---|---|---|
| D1 | Who takes part in a trial, how long do we score, and what result decides? | Agree all three first. The two-week read is a proposal. | Product owner | Before any trial | [open] |
| D2 | Which real routes can be tested? | Test Telegram, Slack and Hermes Desktop separately. | Operator | Before any trial | [open] |
| D3 | What is the limit on concurrent work, and who can restore service? | Set one bound that covers workers and delegates. | Operator | Before any trial | [open] |
| D4 | How does work move between two agents, now the request is removed? | None recorded. The choices: restore a request, keep the manual steps, or change the Job Spec. | Not set | Not set | [open] |
| D5 | How far do we commit now: the disposable run, or a private trial too? | None recorded. The choices: the disposable run only, or a private trial too, which needs a named owner, opt-in and a readiness review. | Not set | Not set | [open] |
| D6 | Who owns this RFC, and who approves it? | Name both. The record names neither a rollout owner nor a release approver. | Not set | Not set | [open] |
| D7 | Where does the work live? | Linear is the human record. Each gateway's Kanban runs the work. | The principal | 20 September 2026 | [decided] |
| D8 | How many profiles per gateway? | One to start. Several is a later option. | The principal | 20 September 2026 | [decided] |
| D9 | How far may an agent go alone? | End to end inside standing permission, including merge and deployment where granted. New scope, cost, privileges or uncertain recovery comes back to a person. | The principal | 20 September 2026 | [decided] |
| D10 | Does a takeover request need a second confirmation? | No. The request authorises the coordination within scope. | The principal | 26 October 2026 | [decided] |
| D11 | Do we add a second executor, scheduler or shared database? | No. Use Hermes Kanban and native controls. | The principal | 20 September 2026, restated 26 October | [decided] |

**D4 conflicts with the job as written.** The [Job Spec](../../jobs/entrust-ongoing-work.md#what-the-job-requires) says a request to take over authorises coordination. [#717](https://github.com/switchroom/switchroom/pull/717) removed that request on 22 December 2026 as an approved cut. It says that was safe because no running agent had it switched on, and gives no reason for the cut. Neither the Job Spec nor this RFC changed with it.

Approving a plan doesn't start implementation or authorise disruptive tests. That needs its own permission.

## Success measures

**The headline is interrupted work recovered without rebuilding it. Nothing is measured yet.**

| Measure | Today | Target | Where it's read |
|---|---|---|---|
| **Behaviour:** someone who missed the conversation finds the owner, the corrected result and what remains, from the issue. | Not measured | Not set | A fresh reader, at the destination |
| **Headline metric:** interrupted approved outcomes recovered without reconstruction or duplicate effects, divided by all interrupted approved outcomes. | Not measured | Not set | Private trial record. Compare like routes; record unknown results separately. |
| **Outcome:** readable-issue rate for `works-your-projects`. | Not measured | Not set | Issue compared with actual work |
| **First two weeks (proposed):** interrupted jobs needing help against those completed unaided. | No trial | Not set | Every disagreement between issue and destination is investigated |
| **Commercial mechanism, a guess:** people who recover work unaided return with another project. | No evidence | Not set | Repeat delegation, at a later 90-day review |
| **Guardrail:** the [five invariants](design.md#lines-we-hold). | Not checked on a trial | No failures | Readiness check |

## Who's told what, and when

**No communication plan is recorded.** The operating rules say who hears about a piece of work.

| Who | What | When |
|---|---|---|
| The conversation that asked | Acknowledgement, significant changes, decisions and the final result | As they happen, with bounded updates during long work |
| Readers of the Linear issue | Milestones, blockers, review outcomes and completion evidence | As they happen |
| Trial participants | Not set | Not set |
| Public adopters | Nothing about this RFC. Check claims against the [copy kit](../../copy-kit.md#proof-points). | Not set |
