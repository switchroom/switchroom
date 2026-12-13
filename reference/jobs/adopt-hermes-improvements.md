---
title: Adopt Hermes improvements safely
job: adopt-hermes-improvements
serves: on-a-leash
outcome: An operator can use a new Hermes capability on one agent without rebuilding the setup or disturbing existing work, permissions or other agents.
stakes: full
invariants:
  - no-shared-credentials
  - one-agent-change-is-local
  - built-published-deployed-are-different
  - no-off-plan-model-call
  - public-image-has-no-deployment-identity
---

# Adopt Hermes improvements safely

## The job

**Struggling moment** · Hermes can now do something I need. Can I try it without rebuilding the setup my agents depend on?

**Job story** · When Hermes releases a new capability, I want to adopt it quickly without rebuilding my agent setup, so I can benefit from upstream innovation while preserving my existing workflows, permissions and integrations.

## Today's alternatives

Stay on the old version, try the improvement on a separate installation or redo local changes after each update.

## The bet

[GUESS] Operators will adopt useful improvements sooner if they can try one agent and safely undo the change.

## Evidence & confidence

The operator confirmed this [priority](../product-spec.md#confirmed). The [recovery trial](../../docs/starter-overlay-acceptance.md#rollout-runner) shows a failed change can be reversed. It leaves actual use of the new capability open.

## Measures of success

Measure elapsed time from upstream availability to verified use, recording any manual rework and unfinished attempts. Check the [intended-change hold rate](../product-spec.md#on-a-leash) separately. Both lack a baseline.

## Good / bad

- **Good** · I use the improvement, finish yesterday’s job and leave the other agent working.
- **Bad** · I have to recreate the agent or widen its access.
- **Silent failure** · The agent answers, but an existing tool can no longer deliver a result.

## What the job requires

- **Must** · Try the change on one agent, verify old and new work, and recover independently.
- **Won’t** · Borrow access, add an ungranted charge or silently move another agent.

## Prove it

Use two disposable agents. Repeat in Telegram, Slack and Hermes Desktop. All client checks remain open.

| Try | Verify | Boundary |
| --- | --- | --- |
| Save a draft with each agent. Upgrade one. Use the improvement and finish both drafts. | Inspect both destinations. Only the target changed and neither job needed reconstruction. | Local change |
| Try a previously denied account and an ungranted plan. | Access stays denied. Check which account and plan actually ran. | Separate credentials and granted plans |
| Interrupt a required tool, ask for a result, then restore the previous version. | The agent reports the missing result. Verify delivery after recovery and check the neighbour again. | Working tools and verified deployment |

**Fuzz seed** · Repeat after a restart with a delayed acknowledgement. Look for a second delivery or a lost draft.

## Verdict

Pass when an independent reviewer verifies the improvement, continuity, boundaries and recovery on every claimed surface.

## Abandon signal

Reconsider the job if operators still choose a fresh installation when a verified upgrade preserves everything they need.

## Production-readiness

The release operator checks [rollout limits](../../docs/rollout.md#what-it-does-not-do), restoration and actual tool access. Keep deployment details private.

## Related

[Understand what is running](understand-what-is-running.md) · [Upstream alignment](../principles.md#6-stay-close-to-upstream)
