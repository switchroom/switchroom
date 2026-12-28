---
title: "Keep the same work when the conversation changes"
headline: "A principal can leave a draft with an agent, change the brief from another conversation and come back to the corrected version."
status: Draft
owner: "Not set"
approver: "Not set"
approval_date:
advances: "works-your-projects"
serves: "entrust-ongoing-work"
serves_link: "../../jobs/entrust-ongoing-work.md"
tracker: "Not set"
tracker_link:
---

# Overview

> [!SUMMARY]
> **This page answers:** what problem we're solving and for whom, what comes first, where we can stop, and what you need to decide.
> **Read this if you're:** anyone new to the project, and every approver.
>
> - You can leave work with an agent, but you still have to check the result yourself ([The problem](#the-problem))
> - The MVP is one disposable run of the whole journey, with synthetic work and no customer ([The MVP](#the-mvp))
> - Three phases, and we can stop after any of them. None has a date ([After the MVP](#after-the-mvp))
> - Moving work between agents was removed on 22 December 2026, and the job still asks for it (D4) ([What we need](#what-we-need))

> [!TIP] A working example, not the build
> **The working example is Switchroom's own code: merged on `main` and off in the bare image.** It has passed automated tests with synthetic inputs. Live runs in November 2026 found failures. No passing run of the whole journey is recorded. [Working example](example.md)

> [!NOTE]
> **The RFC's status: "Direction agreed. Components exercised. Customer outcome and production readiness open."** That line is from the [single-file RFC](../durable-work-execution.md#status). If it and these pages differ, the single file is the record.

## The problem

**A principal leaves a draft with an agent and can't trust what they come back to.** The Job Spec's test example, a launch note, today and after:

![Today: one task starts, but the correction, the handover and the finished draft all come back to the principal to check](flow-today.svg "Today: the work starts without you. The correction, the handover and the final check come back to you.")
![After: the same work takes the correction, one owner stops before another starts, and the draft is checked](flow-after.svg "After: the same work follows you, and someone has opened the draft before you rely on it.")

**How we know.** Today is the code on `main`, read on 24 December 2026. After is proposed. The launch note is a test example, not a customer incident ([sources](references.md#sources)).

| Stat | Meaning |
|---|---|
| 0 | passing runs of the whole journey in a real client, recorded in this repository |
| Unmeasured | interrupted work recovered without rebuilding it |
| 1 person | is both the principal and the operator behind this evidence |

> [!DETAIL] Detail: each step, today and after
> | Flow | Today | After |
> |---|---|---|
> | Leave it | An assignment or a chat request starts one task. | The same, shown through each real route. |
> | Change it | The note is saved on the task. | The active worker acts on it and the draft changes. |
> | Move it | Another agent refuses. You coordinate the pause yourself. | The first owner stops, then only the remainder starts. |
> | Come back | The closing note is the worker's own account. | A fresh reviewer has opened the draft. |

## The job

**The person who delegates the work needs to stay in control of it after leaving the conversation.**

> When I give a specialist work that will outlast this conversation, I want to steer, hand over or stop the same work from wherever I am, so I can leave and come back to a result I can check.

- **The job:** the [Job Spec](../../jobs/entrust-ongoing-work.md), `entrust-ongoing-work` (S1).
- **The outcome it moves:** [`works-your-projects`](../../product-spec.md#works-your-projects), read by the readable-issue rate. No baseline or target is set.
- **What blocks it today:** no passing run recorded on a real route, no request that moves work between agents, and no check of the draft itself.

## The MVP

**One disposable run of the whole journey, before anyone relies on it.**

| Tile | Answer | Detail |
|---|---|---|
| Who gets it, and when | No customer. Date not set | Synthetic work in an authorised disposable project. |
| What is in | Every claimed route, run from request to checked draft | Tests A1 to A13. [Acceptance criteria](plan.md#acceptance-criteria) |
| What is left out | Real work, a price and any promise to adopters | A private trial needs a named owner and explicit opt-in. |
| What must be true first | The routes to test (D2), limits and recovery (D3), and the takeover route (D4) | The operator confirms D2 and D3. D4 has no owner. |
| What it takes | Not sized | No source records an estimate. |

## After the MVP

**Three phases, no dates, and we can stop after any of them.**

| Timeline | Disposable run | After it passes | After human review |
|---|---|---|---|
| MVP: disposable acceptance | not sized | | |
| Phase 2: private trial | | not sized | |
| Phase 3: wider release | | | no commitment |

| Stop after | Who can use it | Build time | Still manual or unsolved if we stop here |
|---|---|---|---|
| MVP | Nobody new | Not sized | We know which routes work. We don't know if anyone needs fewer rescues. |
| Phase 2 | People who opted in | Not sized | One small cohort. Nothing about wider demand. |
| Phase 3 | Not agreed | Not sized | Not stated. |

**How the phases reach other products:** Hermes Kanban keeps running the work and Linear keeps the human record. Neither is replaced. [The phases on their own](plan.md#phases-on-their-own)

## Beyond this RFC

**This RFC stops at a wider release it doesn't commit to.** The [vision](../../vision.md) sets direction and carries no dates.

![This RFC on three moments: leaving the work, changing or stopping it, and coming back](rfc-stops.svg "This RFC. The first moment has code. The other two still need proof.")
![The vision on the same three moments, with no date, size or RFC](vision-goes.svg "The vision. Nothing here has a date, a size or an RFC.")

| Beyond this RFC | What this RFC leaves ready | Where it lives | What would start its RFC |
|---|---|---|---|
| Several profiles under one gateway | Not planned. The [vision](../../vision.md) says one agent per gateway. | An option in the [decision record](../durable-work-execution.md#decision-record) | Not stated |
| Trusted unsupervised turns, scored | A recovery result for each interrupted job | [North Star](../../product-spec.md#north-star) | An agreed scoring window and targets |

## What we need

**Six decisions are open. D1 to D3 are due before any trial.**

| We need | Our recommendation | Owner | Due |
|---|---|---|---|
| Who takes part, how long we score, and what result decides (D1) | Agree all three before a trial. The two-week read is a proposal. | Product owner | Before any trial |
| Which real routes can be tested (D2) | Test each claimed chat app separately. | Operator | Before any trial |
| The limit on concurrent work, and who restores service (D3) | Set both before a trial. | Operator | Before any trial |
| How far we commit now (D5) | None recorded. | Not set | Not set |
| Owners for D4 to D6: the takeover route, how far we commit, and who owns and approves this RFC | Name a person for each. | Not set | Not set |

[All decisions](decisions.md)

## Go deeper

**One page per question.**

| Page | What it answers | Read it if you're |
|---|---|---|
| [Customers](customers.md) | Who has this problem, and how do we know? | Product |
| [Design](design.md) | How does it work, and what should we challenge? | Engineering, design |
| [UI/UX](screens.md) | What will people see? | Design, product |
| [Working example](example.md) | Which code sits behind each screen, and what ran? | Engineering |
| [Plan](plan.md) | What comes when, and how do we know it works? | Engineering, the operator |
| [Decisions](decisions.md) | What's decided, and what's open? | Approvers |
| [Evidence](evidence.md) | Where does each claim come from, and what's missing? | Anyone checking a claim |
| [References](references.md) | What does this build on, and where is it? | Anyone after the original record |
| [Changelog](changelog.md) | What changed since I last read this? | Anyone coming back |
