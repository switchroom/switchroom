---
title: Customers
---

# Customers

> [!SUMMARY]
> **This page answers:** who has this problem, how we know, and what they need.
> **Read this if you're:** in product or design.
> **Details Overview steps 1 and 2:** the problem and the job.
>
> - The clearest example is a test case, not a customer's story ([The problem](#the-problem-in-one-real-example))
> - One person asked, as both principal and operator ([Who asked](#who-asked-and-how-strongly))
> - We have no count, frequency or market estimate ([How many](#how-many-and-whats-at-stake))
> - People need to find the owner, change their mind and trust the result ([What customers need](#what-customers-need))

## The problem in one real example

**This is the Job Spec's test example, not a customer incident.** The struggling moment behind it comes from the [Job Spec](../../jobs/entrust-ongoing-work.md#the-job) (S1).

You ask an agent to draft a launch note and leave your desk. On the way home you spot a mistake in the brief. From another conversation you say "Use Friday instead of Thursday." If you ask again, will someone correct the existing work or start another copy? Later the issue closes. You open the destination and yesterday's draft is still there.

The words in quotation marks are a test instruction, not a customer quote.

## Who asked, and how strongly

**One person asked, wearing two hats.** The same person is the principal who delegates and the operator who runs the host. Confidence is 2 out of 4, directional ([customer model](../../product-spec.md#the-customer-model), S2).

| Customer | Role | Date | Source | Strength | What they asked for |
|---|---|---|---|---|---|
| The principal | Delegates the work | 20 September 2026 | Alignment interview (S3) | Agreed the job | Work that carries on inside standing permission |
| The principal | Delegates the work | 26 October 2026 | Clarification (S3) | Made it explicit | Start, continue or take over an issue in ordinary language, with no second confirmation |

## How many, and what's at stake

**No number exists for how many people have this problem.** The gaps are listed, not estimated.

| Measure | Number | Source |
|---|---|---|
| People interviewed | 1 | S2 |
| Interrupted jobs that needed a rescue | Not measured | S2 |
| Independent adopters observed | None | S2 |
| Revenue, price or paid group | None approved | [User Success Modes](../durable-work-execution.md#user-success-modes) |

What's at stake is attention. Someone who has to check every handover may as well do the coordination themselves ([North Star](../../product-spec.md#north-star)).

## What customers need

**They need one piece of work that follows them, and a result they can check.**

> When I give a specialist work that will outlast this conversation, I want to steer, hand over or stop the same work from wherever I am, so I can leave and come back to a result I can check.

This RFC serves the [Job Spec](../../jobs/entrust-ongoing-work.md). **Primary person:** the principal. **Also affected:** the operator, who has to preserve access, stop decisions and evidence across an interruption.

| Struggle | Where it breaks | Workaround today | Evidence |
|---|---|---|---|
| **A. Inspection.** You ask about an issue from chat. | In October the agent could mistake its deployment label for a local profile and refuse to read the issue. | Look it up yourself. | October review (S4). Fixed in code since; see [Working example](example.md#from-screen-to-code). |
| **B. Assignment.** You assign work in Linear. | In October the task was created blocked and needed a second activation. | Activate it yourself. | October review (S4). Live delegations failed another way on 3 November (S9), and [#288](https://github.com/switchroom/switchroom/pull/288) changed how they start. |
| **Takeover.** You ask another specialist to carry on. | The agent refuses an issue delegated elsewhere. | Coordinate the pause yourself, then link what remains. | Code on `main`, 24 December 2026 (S6) |
| **Trust.** The issue says Done. | Nothing compares the draft with the brief. | Open the draft. | Code on `main`, 24 December 2026 (S6) |

A and B are failure paths found by reading a plan and source. They aren't observations of how often people hit them.

> [!DETAIL] Detail: today's alternatives
> | Alternative | What it costs |
> |---|---|
> | Stay in the conversation until the job finishes | Attention, but you keep control. |
> | Copy updates into the project by hand | Attention, and a second record to keep right. |
> | Ask each specialist what happened when you return | You work out whether it is safe to start again. |
> | A new place to monitor | More than any of the above. |

## Asked for, but not in this work

**No source records a request this work leaves out.** What we chose not to build is on [Design](design.md#what-we-deliberately-dont-build).
