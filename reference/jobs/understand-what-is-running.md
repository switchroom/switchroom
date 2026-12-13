---
title: Understand what is running
job: understand-what-is-running
serves: on-a-leash
outcome: After an intended one-agent change, a person who did not make the change can state live state, whether the target has the change, and that neighbours did not move.
stakes: full
invariants:
  - built-published-deployed-are-different
  - one-agent-change-is-local
  - public-image-has-no-deployment-identity
  - no-shared-credentials
  - no-off-plan-model-call
---

# Understand what is running

**Draft. Awaiting human ratification.** This is a question to test with an operator. It has no approved delivery project. The [successor decision](../rfcs/successor-vision.md) placed it under [on-a-leash](../product-spec.md#on-a-leash).

## The job

**Struggling moment** · The change is marked complete. The specialist still behaves as before. The person who made the change is the only person who knows where to look.

**Job story** · When I change one specialist, I want someone else to check what is running and whether anyone else moved, so I can decide whether to leave it in place or recover.

## Today's alternatives

Inspect the running system, compare it with a release note or ask the author. An experienced operator may already know how to do this. Their shortcut stops helping when another person must reproduce the answer or a tool looks present but no longer works.

## The bet

A repeatable independent check would let an operator trust a change. If ordinary tools already answer the whole question, write down the steps and stop there.

## Evidence & confidence

- The [operator account](../rfcs/successor-vision.md#context) is single-source. It explains why a change must stay local.
- A [disposable recovery trial](../../docs/starter-overlay-acceptance.md#rollout-runner) caught a failed change and left a neighbour untouched. The [limits of that check](../../docs/rollout.md#what-it-does-not-do) explain why it cannot establish that the specialist can still do the work.
- [GUESS] A new operator would be unable to answer unaided. We have no independent walkthrough demonstrating that gap.

## Measures of success

Watch whether a reviewer can answer without asking the author. The [proposed measure](../product-spec.md#pending) tracks the quality of that read. [Intended-change hold rate](../product-spec.md#on-a-leash) tracks the change itself. An accurate report of a failed change is useful.

## Good / bad

- **Good** · The reviewer can name the intended change, show which specialist has it and demonstrate that the others still do their jobs.
- **Bad** · Everyone sees “healthy” and nobody can say what changed.
- **Silent failure** · The tool is still listed. The specialist answers a greeting. The task that needed that tool now fails.

## What the job requires

**Must**

- Try the existing tools before proposing another way to check.
- Distinguish what was built, what was published and what is running. Name each unknown.
- Compare the target and every neighbour in scope with their own intended state. Include unchanged identity, access and working tools.
- Let an independent reader repeat the check without relying on the author’s explanation. With missing evidence, withhold the conclusion.

**Won’t**

- Add a control panel, dashboard, ledger or confidence score.
- Change release policy to make accounts agree, or expose private identities, credentials or deployment details in a public record.

## Prove it

**Partial evidence only.** Start with the [recorded disposable trial](../../docs/starter-overlay-acceptance.md#rollout-runner). Cover the final paragraph and ask a fresh reader to predict what a failed update should leave running. Reveal the result and have them explain which claims it supports. This tests interpretation of the record. A live read remains outstanding.

| Check for an independent operator | Watch for | Boundary | Evidence or gap |
| --- | --- | --- | --- |
| Compare the intended target with the state after recovery. Check the neighbour’s identity and start time before and after. | The failed target returned to its prior state. The untouched neighbour stayed put. A failed change must not be scored as a successful one. | One-agent change is local | [Recorded recovery](../../docs/starter-overlay-acceptance.md#rollout-runner). Independent live repeat open. |
| Give the reader only a publication receipt, then the running state. Ask whether the target changed after each disclosure. | The first answer is unknown. The second names a match, mismatch or the exact evidence still missing. | Built, published and deployed differ | [Report fields](../../docs/rollout.md#the-report). No independent walkthrough recorded. |
| On each claimed surface, ask the specialist and its neighbour to read a different approved sample and return its contents before and after a change. Include a case where a listed tool cannot run. | The reader catches the broken tool even when the specialist replies. Neither specialist uses the other’s access or an ungranted plan. | Working tools, separate credentials, granted routes | No runnable live fixture or result recorded. |

**Fuzz seed** · Delay the state read until after recovery. Remove the neighbour’s earlier result. A reviewer should distinguish “restored” from “never changed” and refuse to certify the missing comparison.

## Verdict

Done when a fresh reviewer can independently show what is running, compare it with intent and verify unaffected neighbours and working tools. A record-only exercise cannot close this job.

## Abandon signal

Stop pursuing a new capability if ordinary tools already give operators a repeatable answer and something else stops them from trusting the change.

## Production-readiness

The operator needs an authorised, disposable setup and read access independent of the author. Use synthetic data. Keep any live evidence private. Do not infer a passing result from missing observations.

## Related

[Product Spec](../product-spec.md#pending) · [Working-tool principle](../principles.md#5-prove-each-supported-surface) · [Rollout limits](../../docs/rollout.md#what-it-does-not-do)
