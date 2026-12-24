---
title: UI/UX
---

# UI/UX

> [!SUMMARY]
> **This page answers:** what people will see, and where design should push back.
> **Read this if you're:** in design or product.
> **Details Overview steps 3 and 4:** the MVP and what follows.
>
> - Seven moments, all in Linear or a chat app you already use ([How to read these screens](#how-to-read-these-screens))
> - Six have code on `main`; taking over from another agent has none ([How to read these screens](#how-to-read-these-screens))
> - There are no pictures yet: this repository keeps none from its live runs ([How to read these screens](#how-to-read-these-screens))

## How to read these screens

**Switchroom adds no screen of its own, so each card describes what appears in Linear or chat.** Quoted text is copied from `bridge.py` and `chat.py` in `plugins/linear/` at `23ae0e0`. How Linear and each chat app lay it out hasn't been checked. "Built, off" means merged and off in the bare image; the starter turns it on once the agent has its own Linear authorisation.

| Screen | Status | Job it serves |
|---|---|---|
| Assign an issue in Linear | built, off | Leave the work without a second step. |
| Ask in chat for longer work | built, off | Start from wherever you are. |
| Ask where it stands | built, off | Know the owner and the next step. |
| Change the brief from another conversation | built, off | Correct the same work. |
| Stop the work | built, off | Take back control. |
| Read the result on the issue | built, off | Check without the chat. |
| Ask another specialist to take over | proposed | Move the work once, with one owner. |

**No picture yet, on any card.** Live runs happened on 3 November 2026 ([Evidence](evidence.md#assumptions-and-gaps)), but this repository keeps no picture from them. A picture would take one delegation in a disposable Linear project, and the same request sent through Telegram, Slack and Hermes Desktop.

## Starting the work

**Two ways in, and both start one task.**

### [built, off] Assign an issue in Linear

| | |
|---|---|
| Job it does | Leave the work without a second step. |
| Today | The agent answers in its Linear session: "On it: the agent is working on this now; updates appear here." While it waits for a worker: "On it: this is queued for the next free worker and shows In Progress once one picks it up; updates appear here." |
| Proposed | The same, shown through a real assignment and a delayed duplicate event. |
| Interaction guidance | Assigning twice starts nothing twice. While the first session is still open, the second one says: "The agent is already working on this, so nothing new was started." |
| Worth challenging | Whether a queued wait should say why, and for how long. |

### [built, off] Ask in chat for longer work

| | |
|---|---|
| Job it does | Start from wherever you are. |
| Today | The agent creates the issue, or uses the one you name, and starts one task. A short question creates nothing. |
| Proposed | The same, shown from Telegram, Slack and Hermes Desktop separately. |
| Interaction guidance | You never manage task IDs, board names or activation steps. |
| Worth challenging | How the agent tells a short question from work worth tracking. |

## Steering the work

**Ask, correct or stop, always on the same task.**

### [built, off] Ask where it stands

| | |
|---|---|
| Job it does | Know the owner and the next step. |
| Today | The agent reads the issue and the actual task. Asking never changes the owner. |
| Proposed | The same, on a container whose deployment label differs from its profile. |
| Interaction guidance | An old or missing link never blocks reading. |
| Worth challenging | Whether a fresh reader needs the chat at all. |

### [built, off] Change the brief from another conversation

| | |
|---|---|
| Job it does | Correct the same work. |
| Today | The agent saves your note on the existing task. If the work is paused: "Follow-up saved. Work stays paused until an authorized resume." In chat the agent may put that in its own words. |
| Proposed | The next revision says Friday, from every chat app we claim. |
| Interaction guidance | Say whether the note was saved. Never imply the draft has changed. |
| Worth challenging | Should you be told when the worker has read the note, not only when it's saved? |

### [built, off] Stop the work

| | |
|---|---|
| Job it does | Take back control. |
| Today | "Stopped. The agent won't continue this until someone asks it to resume." |
| Proposed | The same, with any background effect still in flight named. |
| Interaction guidance | An unresolved part is reported. It isn't hidden behind "Stopped". |
| Worth challenging | What to say when an action outside Hermes can't be recalled. |

## Reading the result

**The issue carries the result, so nobody needs the chat.**

### [built, off] Read the result on the issue

| | |
|---|---|
| Job it does | Check without the chat. |
| Today | Checkpoints while it runs, a link to the agent's session, and a closing note with **Delivered**, **Evidence** and **Remaining**. A note missing those parts is marked "Closing note incomplete". |
| Proposed | The issue agrees with the draft, because a fresh reviewer opened it. |
| Interaction guidance | Milestones, blockers and results. A transcript dump makes the reader rebuild the job. |
| Worth challenging | How the issue shows that someone checked the destination. |

## Moving the work

**The one card with no code behind it.**

### [proposed] Ask another specialist to take over

| | |
|---|---|
| Job it does | Move the work once, with one owner. |
| Today | "This issue is delegated to another agent, so nothing was started here and that agent was not touched". You coordinate the pause, then link what remains. |
| Proposed | The first specialist stops. The second says who has it now and what remains, then does only that. |
| Interaction guidance | A finished draft stays untouched. An unconfirmed stop holds the takeover. |
| Worth challenging | Whether a request in chat should do this at all (D4). |

## What each system sees

**No new interface. Three systems exchange what they already do.**

| System | Asks | Gets back |
|---|---|---|
| Linear | Sends an assignment, a reply or a Stop through the webhook receiver | Status, checkpoints and the closing note |
| Telegram, Slack and Hermes Desktop | Pass your request to the agent, which calls the plugin's `linear` tool | The issue, the task's state, or a refusal with its reason |
| Hermes Kanban | Receives one task per issue, keyed on the issue | The task's state and history |
