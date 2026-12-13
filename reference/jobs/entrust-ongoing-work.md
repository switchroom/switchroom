---
title: Entrust ongoing work without losing control
job: entrust-ongoing-work
serves: works-your-projects
outcome: A principal can assign or take over approved work through Linear or chat, steer the same durable work across supported interfaces, and receive a verified result after interruptions without reconstructing progress or authorizing the same work twice.
stakes: full
invariants:
  - no-shared-credentials
  - one-agent-change-is-local
  - built-published-deployed-are-different
  - no-off-plan-model-call
  - public-image-has-no-deployment-identity
---

# Entrust ongoing work without losing control

**Job agreed. Outcome still open.** The [decision](../rfcs/durable-work-execution.md#decision-record) establishes the mandate. The [project-work amendment](../rfcs/switchroom-positioning.md#amendment-2026-11-15-linear-first-positioning) changed which outcome this job serves. It kept the same promise to the person doing the work.

## The job

**Struggling moment** · I asked for a change before leaving my desk. On my way home I spotted a mistake in the brief. If I ask again, will someone correct the existing work or start another copy?

**Job story** · When I give a specialist work that will outlast this conversation, I want to steer, hand over or stop the same work from wherever I am, so I can leave and come back to a result I can check.

## Today's alternatives

Stay in the conversation until the job finishes. Copy updates into the project by hand. On return, ask each specialist what happened before deciding whether it is safe to start again. These workarounds cost attention, but the person stays in control. A new place to monitor would cost them more.

## The bet

People will leave the work if they can find its owner, change their mind and trust the result after an interruption. Losing the ability to stop a consequential action would make the saved time worthless.

## Evidence & confidence

- The [original decision and clarification](../rfcs/durable-work-execution.md#decision-record) come from one operator who also delegates work. They establish the need to start and take over work in ordinary language.
- The [outcome review](../rfcs/durable-work-execution.md#ux-outcome-review-2026-10-26) identified cases where assignment stalled or inspection failed. It reviewed a proposed approach and source behaviour.
- [GUESS] Other people will leave work unattended once control is reliable. The [current evidence](../rfcs/durable-work-execution.md#evidence) cannot tell us that yet.

## Measures of success

Watch for a person returning through a different conversation and correcting the work without restating the brief. The [job metric](../product-spec.md#confirmed) counts recoveries without reconstruction or duplicate effects. Compare the record with the destination to test [readable issues](../product-spec.md#works-your-projects). A clear but wrong update still fails.

## Good / bad

- **Good** · A fresh reader can say who owns the work, what changed and what happens next. The correction appears where the principal asked for it.
- **Bad** · The principal has to activate an assignment again, relay a checkpoint between specialists, repeat permission, or reconcile competing copies.
- **Silent failure** · The issue closes, but yesterday’s draft is still at the destination. Another version of the same failure is a stop that appears to succeed until the work quietly resumes.

## What the job requires

**Must**

- Inspect current work on request, even when the recorded owner is stale or the link is missing. Ask for clarification only when the intended work is ambiguous.
- Treat assignment and a direct request as equal ways to begin. A request to take over authorises coordination within that scope. Inspection alone leaves ownership unchanged.
- Continue active work once. Before replacement, confirm the previous owner has stopped. Preserve the decisions and evidence. For work that is queued, blocked or already complete, explain what remains. Start only the authorised remainder.
- Keep milestones, dependencies, blockers and the next action visible. Separate deliverables can run together. When a short request grows, carry forward what is already done.
- Apply changes and stops to the work and its delegated parts. On return, check actual effects first. Hold only the uncertain action and explain what would resolve it.
- Verify delivery at the agreed destination and report it to the authorised audience. Catch up missed updates without repeating completed work.

**Won’t**

- Make a person manage internal tasks, turn every question into an issue or relay handover notes.
- Treat an old instruction as permission to undo a later stop, expand scope, incur new costs or borrow another specialist’s access.
- Infer delivery from an internal success message.

## Prove it

Use the [surface matrix and setup](../rfcs/durable-work-execution.md#surface-matrix) in a disposable project. Agree on a private draft destination with visible revision history. Give the reviewer access to the result and the issue, without the initiating conversation. The examples are test instructions, not customer quotes.

| Try this | Watch for | Boundary | Coverage |
| --- | --- | --- | --- |
| Ask a short question. Then request a draft of a launch note, pausing for the launch day. Repeat the assignment while it waits. | Only the longer job needs tracking. One owner acknowledges it. There is one draft and no extra activation. | One accountable owner | [Admission checks](../rfcs/durable-work-execution.md#evidence), client proof open |
| In another conversation say “Use Friday instead of Thursday.” Ask a fresh reader who owns it and what happens next. | The same work changes. The reader agrees with the active specialist. Open the destination and check for Friday. An unchanged draft fails even if the issue closed. | Evidence matches the claim | Worker consumption and delivery open |
| Ask who owns it, then explicitly ask another specialist to take over. Repeat with the same owner, a stale record, a blocked job and a completed draft. | Inspection never transfers ownership. The former owner stops before replacement. Only unfinished work resumes. A completed draft stays untouched. | No shared credentials | [Handoff checks](../rfcs/durable-work-execution.md#evidence), live handoff open |
| Stop while waiting, during handoff and while writing. Interrupt the owner, return, then replay the older request. Finally request a fresh resume. | No delayed work after stop, including delegated work. Unresolved effects are visible. Only the later authorised resume can continue. | Local changes, granted scope | Ordering checks only |
| Interrupt after saving but before the reply arrives. Hide the save receipt, then restore access to the destination. | Inspect the result before retrying. No second save of the same change. With an uncertain result the person sees the specific blocker and can still ask questions. | Delivery evidence, no off-plan calls | Recovery open |
| Request a separate checklist and a review dependent on the draft. Interrupt updates, then reconnect. | Independent work continues. The review waits for its input. The project catches up once with a useful checkpoint for each deliverable. | Unaffected work stays local | Project and notification proof open |

**Fuzz seed** · Change the order of the correction, handoff, stop and delayed acknowledgement. Retry from another surface with access withdrawn. Inspect both the revision history and the old owner’s activity. A quiet conversation alone proves nothing.

## Verdict

Pass only when the principal can leave, steer or stop the work and return to the verified result on every claimed route without reconstruction or duplicate effects. The fresh reader must agree with what actually happened. Missing evidence leaves the route open.

## Abandon signal

Reconsider this job if people who can reliably take back control still supervise every step because participating throughout is the progress they want.

## Production-readiness

The operator checks limits on concurrent work and retries, retained stop decisions, usable tools after recovery, and access and billing boundaries. Keep the evidence through cleanup. A missing owner, unresolved side effect or unverified neighbour blocks the affected claim. See [rollout and recovery](../rfcs/durable-work-execution.md#rollout).

## Related

[Product Spec](../product-spec.md) · [Delivery and evidence](../rfcs/durable-work-execution.md) · [Invariants](../invariants.md)
