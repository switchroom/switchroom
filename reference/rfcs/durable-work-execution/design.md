---
title: Design
---

# Design

> [!SUMMARY]
> **This page answers:** how it works, and what we'd most like challenged.
> **Read this if you're:** in design or engineering.
> **Details Overview steps 3 and 4:** the MVP and what follows.
>
> - Hermes Kanban runs the work and Linear shows it to people. Nothing new is added ([How it works](#how-it-works-today-and-proposed))
> - The choice to challenge first is how work moves between two agents, now that the request is gone ([Decisions to challenge](#decisions-to-challenge))
> - The dangerous failure is silent: the issue closes on yesterday's draft ([How it fails](#how-it-fails-for-the-user))
> - The bet is that a readable issue means fewer rescues, and nothing has measured it ([Risks](#risks))

## How it works, today and proposed

**One gateway owns the task from start to finish, and Linear is where people read about it.** The proposal keeps every part and proves the joins.

![The system today: an assignment or a chat request reaches the Linear plugin, which admits one task per issue and hands it to Hermes Kanban; a takeover request is refused, and the draft is not read back](system-today.svg "1. Today. Two problems, numbered where they happen.")

![The system proposed: the same parts, with each route shown to work, one takeover route that stops the first specialist, and the draft opened and compared with the brief](system-proposed.svg "2. Proposed. The same parts in the same places. Dashed boxes are not proven.")

**How we know.** "Today" is `switchroom/switchroom` on `main` at `23ae0e0`, read on 24 December 2026: `plugins/linear/bridge.py`, `chat.py`, `store.py` and `presence.py` (S6). [What we still need to check](evidence.md#assumptions-and-gaps) is on Evidence.

| Part | Today | Proposed |
|---|---|---|
| Starting | An assignment or a chat request starts one task per issue. | The same, shown through each claimed route. |
| Changing the brief | The note is saved on the task. Tests show a worker reading it. | A worker acts on a note sent from each real chat app. |
| Moving to another agent | Refused. Coordinate the pause by hand, then link what remains. | One supported route (D4). |
| Stopping | Stop ends the worker and holds after a restart, in tests. | The same, including background effects outside Hermes. |
| Finishing | Done needs a closing note or evidence link from the worker. | A fresh reviewer has opened the destination. |

**The same launch note, for the principal.** What they do, what they see and what runs behind it.

![The journey today: the principal assigns the note, changes the day from another chat, is refused when asking another specialist to take over, and opens the draft to check it](journey-today.svg "3. Today. Two of the four steps end with the principal doing the checking.")

![The journey proposed: the same four steps, with the correction acted on, one owner at a time and a draft someone has checked](journey-proposed.svg "4. Proposed. Each screen box names its card on UI/UX. Dashed boxes are not proven.")

**What we store.** The picture shows the main records. The plugin store links and reports. It never grants permission to run.

![The main records: the Linear issue people read, the plugin store that links it to a task and queues reports, and the Hermes Kanban task that runs the work](data.svg "5. Today, and unchanged. The Kanban task is the only record that runs work.")

Five smaller tables in `store.py` aren't drawn: `metadata`, `specialist_scope_fence`, `chat_outbox` (updates waiting to reach a chat), `refusals` and `issue_notices`.

**The states of a piece of work.** Linear follows the task's own state.

![The states of a task: ready, running, then done, or stopped or blocked; it can also wait on a check, sit in review or have a report held](states.svg "6. Today, and unchanged. A stopped task stays stopped until someone resumes it.")

The six pictures are drawn by `diagrams.py`, beside this page's markdown.

> [!DETAIL] Detail: the solution space
> **Must** preserve the earliest unfinished step, the latest authorised instruction and an accountable owner.
>
> **Must never** infer access from a forwarded message, revive stopped work on reconnect or repeat an uncertain action.
>
> **Free to vary:** how milestones are worded, when updates are batched and how a person finds evidence.

## Decisions to challenge

**Six choices. The takeover route is the one still open.** No source says how hard each is to undo, so the door labels are the drafter's reading.

| Decision | Door | Why | The alternative we considered |
|---|---|---|---|
| Linear is the human record; each gateway's Kanban runs the work (D7) | [one-way] | Work history and links build up in both places. | A second executor. It adds another place to stop or resume the work. |
| One profile per gateway (D8) | [two-way] | Smaller first delivery. | Several specialist profiles under one gateway. The record calls it a future-compatible option, not part of this delivery. |
| A takeover request needs no second confirmation (D10) | [two-way] | The request is already the permission. | Ask again, or require a set phrase. |
| Use what Hermes has before adding anything (D11) | [two-way] | Less to run and supervise. | A new scheduler, queue, dashboard, ledger or shared board. |
| How work moves between agents (D4) | [two-way] | The built-in request was removed on 22 December 2026. The Job Spec still asks for takeover. | Restore it, keep the manual steps, or change the job. |
| Linear is off in the bare image and on in the starter | [two-way] | A chat-only installation gains no tracker it didn't configure. | Off everywhere, which was the rule until 15 November 2026. |

> [!DETAIL] Detail: competing solutions
> | Solution | Where it falls short |
> |---|---|
> | Manual coordination | Keeps you in control and works well for a short request. |
> | A tracker alone | Shows the work. Can't tell whether an interrupted action happened. |
> | A second executor | Another place to stop or resume the work. |

## How it fails for the user

**The dangerous failure is silent: the issue closes on yesterday's draft, or the change happens twice.**

| Failure | What the person experiences | Suspected cause | How we detect it |
|---|---|---|---|
| Hard | I assign work and nothing starts. | Admission stalls. | Look for actual execution or an explained wait. Hold the affected route. |
| Soft | I have to repeat my correction. | The note reached the issue but missed the owner. | Compare the next revision with the brief. Fix delivery before expanding. |
| Silent | The issue closes on yesterday's draft, or the change happens twice. | A receipt stands in for opening the draft, or a retry repeats an effect. | Check the destination and revision history. Stop affected work and reconcile. |
| Adoption | I keep a parallel list and constantly ask for updates. | The owner or next step is hard to find. | Ask a fresh reader to reconstruct the state. |

**Stop or pivot:** reconsider the job if people who can reliably take back control still supervise every step, because taking part is the progress they want ([abandon signal](../../jobs/entrust-ongoing-work.md#abandon-signal)).

## Lines we hold

**Five invariants, and the principle checks that go with them.** A failed check blocks expansion.

| Principle or invariant | The yes/no check |
|---|---|
| [`no-shared-credentials`](../../invariants.md#no-shared-credentials) | Do both specialists keep separate access? |
| [`one-agent-change-is-local`](../../invariants.md#one-agent-change-is-local) | Are unrelated agents unchanged? |
| [`built-published-deployed-are-different`](../../invariants.md#built-published-deployed-are-different) | Do we name the build, the publication and the running revision separately? |
| [`no-off-plan-model-call`](../../invariants.md#no-off-plan-model-call) | Did every model call use a granted plan? |
| [`public-image-has-no-deployment-identity`](../../invariants.md#public-image-has-no-deployment-identity) | Do deployment identities and live evidence stay private? |
| [Principles](../../principles.md#applying-the-principles) | Can you delegate without a second activation? Does a short question stay a conversation? |
| Independent evidence | Has someone who didn't do the work opened the destination? |

## Risks

**One bet carries the design, and one risk can't be undone.**

**[LB]** A guess: a readable issue reduces rescues. Compare issue accuracy with actual recovery at the first trial review and again after 90 days. If people still need to relay the brief, revisit the handover.

**[S]** The native work history can support useful updates. The component tests give partial evidence.

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| An external effect happens twice | Not known | May be irreversible | Hold ambiguous actions and inspect the destination before resuming. |

## Spec

**One owner per deliverable, and nothing restarts by accident.** The full text is the [operating contract](../durable-work-execution.md#operating-contract).

- **Ownership:** one deliverable per issue. A follow-up steers the owner. It doesn't start another.
- **Reading is always allowed:** an old or missing link never stops an authorised person reading the issue.
- **Takeover:** the old worker has stopped before the new one starts, and its evidence is kept.
- **Limits:** independent work runs side by side inside one bound for workers and delegates (D3).
- **Recovery:** check real processes, Git and outside actions before resuming. An unclear outcome becomes a visible blocker.
- **Reporting:** milestones, blockers and results. Not routine tool use.

> [!DETAIL] Detail: ownership, workspaces, authorisation and recovery rules
> | Area | Rule |
> |---|---|
> | Projects | Work with several milestones is a finite project, not one large issue. Several projects may share a repository, never a writer's workspace. |
> | Crossing gateways | Handovers use linked issues. The first owner stays accountable for the overall result. |
> | Newer decisions | A human edit or Stop is never overwritten by a delayed event. |
> | Identity | The public agent name, the local profile and the Linear app stay distinct. A deployment label is never read as a profile. |
> | Delegates | Flat at first, with bounded scope. Their results are kept on the owning task. |
> | Coding writers | Each has its own workspace from an approved base commit. If isolation fails, the write doesn't happen. |
> | Review | A fresh process that didn't write the change, looking at the actual commits. |
> | Maintenance | Starts narrow: repair failing checks and broken tests without weakening them. Dependency and security updates are proposals. |
> | Done | Agreed at the start for each destination. Merged work needs its checks; deployed work needs a live check; an investigation needs its findings delivered. |
> | Checkpoints | Progress, decisions, branch, evidence and next action. A transcript isn't a handover. |
> | Stop | Saved before the workers under it are stopped. A restart never revives stopped work. |
> | Missed updates | Caught up without running finished work again. |

> [!DETAIL] Detail: what the October review found, and the smallest next step it named
> This is the record of 26 October 2026 at `b12dddd`, not today. Each finding is in full in the [original table](../durable-work-execution.md#ux-outcome-review-2026-10-26).
>
> | Outcome | Verdict then |
> |---|---|
> | Read an issue from a normal conversation | Failed the demonstrated container case |
> | Assign in Linear and let it work | Incomplete: needed a second activation |
> | Ask in chat to work on an issue | Partial |
> | Take over an existing issue | Incomplete: no demonstrated route |
> | Steer the same work from another surface | Partial: a saved comment isn't proof |
> | Stop, restart and resume | Incomplete |
> | Follow longer work and projects | Direction fits |
> | Keep working around a narrow failure | Direction fits |
> | Trust the completed release | Not accepted end to end |

## What we deliberately don't build

**No second place to run, stop or watch the work.**

- A new scheduler, distributed queue, dashboard, ledger, retry framework, transfer ticket or shared board.
- A plugin that classifies phrases or owns execution. The agent decides the route from the request and the current state.
- Several overlapping ways to take over. Choose one, document it and exercise it.
- An issue for every tool call or delegate.
