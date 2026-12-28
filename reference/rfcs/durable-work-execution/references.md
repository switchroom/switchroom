---
title: References
---

# References

> [!SUMMARY]
> **This page answers:** what this RFC builds on, what it replaces, and where to open each thing.
> **Read this if you're:** new to the work, or after the original record.
>
> - The single-file RFC stays, and still holds the full contract and review ([Earlier plans](#earlier-plans-and-artifacts))
> - The research is one person's interview and clarification ([Research](#research-and-what-customers-saw))
> - Ten sources carry the claims ([Sources](#sources))

## Earlier plans and artifacts

**Nothing is replaced. The single-file RFC remains the record these pages summarise.**

| Reference | What it is | Standing | What this RFC takes from it, or leaves |
|---|---|---|---|
| [Single-file RFC](../durable-work-execution.md) | The decision, operating contract, October review and evidence | Kept in place; other pages link into it | Everything, summarised |
| [The same RFC at `01a3946`](https://github.com/switchroom/switchroom/blob/01a394622492949053248048396386cea96d0d6c/reference/rfcs/durable-work-execution.md#ux-outcome-review-2026-10-26) | The decision and review at their original revision | Historical | Problem evidence |
| [Starter defaults](../default-on-distribution.md) | Which capabilities the starter turns on | Current | Linear is off in the bare image |
| [Positioning](../switchroom-positioning.md#amendment-2026-11-15-linear-first-positioning) | Moved this job to `works-your-projects` | Current | The outcome. The job must still meet `there-when-you-reach` and `on-a-leash`. |

## Research and what customers saw

**One alignment interview and one clarification. No customer has seen a design.**

| Reference | What it is | Date | Used for |
|---|---|---|---|
| [Decision record](../durable-work-execution.md#decision-record) | Alignment interview that ratified the job (S3) | 20 September 2026 | [Decisions](decisions.md) |
| [Clarification](../durable-work-execution.md#user-clarification-2026-10-26) | Assignment, chat and takeover made explicit (S3) | 26 October 2026 | [Customers](customers.md) |
| [Outcome review](../durable-work-execution.md#ux-outcome-review-2026-10-26) | A source and plan review, not an acceptance run (S4) | 26 October 2026 | [Design](design.md) |

## Tracker

**Deployment work stays in a private tracker, so none is linked here.**

| Issue | What it covers | Status |
|---|---|---|
| Not public | Rollout identities, budgets and live evidence | Not stated |

## Code and the product record

**The code is `plugins/linear/` on `main`, and the product record sits beside these pages.**

| Reference | What it is | State |
|---|---|---|
| [Implementation notes](../../../docs/linear-native-execution.md) | What the integration does and its limits | Current, except on takeover: its last section describes the removed request, and its opening gives takeover as part of the target |
| [Setup guide](../../../docs/linear-setup.md) | Chat-started work and assignment from Linear | Current |
| [Plugin contract](../../../contracts/plugins.json) | Default state of each plugin | Linear: `default_enabled` is false |
| [Starter acceptance](../../../docs/starter-overlay-acceptance.md) | Runs of the starter setup | Linear was tested only while off |
| [#288](https://github.com/switchroom/switchroom/pull/288), [#289](https://github.com/switchroom/switchroom/pull/289), [#291](https://github.com/switchroom/switchroom/pull/291) | Changes after the 3 November live run | Merged. The code from #289 and #291 was later removed ([#426](https://github.com/switchroom/switchroom/pull/426), [#423](https://github.com/switchroom/switchroom/pull/423)). |
| [#717](https://github.com/switchroom/switchroom/pull/717) | Removed takeover between agents | Merged 22 December 2026 |
| [#753](https://github.com/switchroom/switchroom/pull/753) | Session link and steps on a delegated issue | Merged 24 December 2026 |

## Sources

**Ten sources: product records, one review, two test runs, two sets of live findings and the code.**

> [!DETAIL] Detail: all sources
> | ID | Claim it supports | Source | Date | Confidence |
> |---|---|---|---|---|
> | S1 | The job, its bar, its tests and its abandon signal | [Job Spec](../../jobs/entrust-ongoing-work.md) | Read 24 December 2026 | Job agreed; outcome open |
> | S2 | Who the customer is, and that every measure is unmeasured | [Product Spec](../../product-spec.md#the-customer-model) | 14 December 2026 | 2 out of 4 |
> | S3 | What was decided and clarified | [Decision record](../durable-work-execution.md#decision-record) | 20 September and 26 October 2026 | One person |
> | S4 | Failure paths A and B, and the nine verdicts | [October review](../durable-work-execution.md#ux-outcome-review-2026-10-26) at `b12dddd` | 26 October 2026 | Source review; no frequency |
> | S5 | 160 component scenarios passed | [Switchroom `b8cc583`](https://github.com/switchroom/switchroom/tree/b8cc583278ce544f64bc1f4517211e874b4dda40) with [pinned Hermes `8dc92f0`](https://github.com/switchroom/switchroom/blob/b8cc583278ce544f64bc1f4517211e874b4dda40/release/agent-image-manifest.json) | 14 December 2026 | Local run, synthetic inputs |
> | S6 | What the code does today | `main` at [`23ae0e0`](https://github.com/switchroom/switchroom/commit/23ae0e06af) | 24 December 2026 | Read, not run |
> | S7 | The suites on Working example passed | [CI run for #753](https://github.com/switchroom/switchroom/actions/runs/51471220712) | 24 December 2026 | Logs read; synthetic inputs. Tested `0ba4d50`, before the merge |
> | S8 | Takeover was removed as an approved cut, and why that was safe | [#717](https://github.com/switchroom/switchroom/pull/717) | 22 December 2026 | Merged change |
> | S9 | A live acceptance run found failures in delegation, takeover and chat-started work | [#288](https://github.com/switchroom/switchroom/pull/288), [#289](https://github.com/switchroom/switchroom/pull/289), [#291](https://github.com/switchroom/switchroom/pull/291) and the [delegation tests](../../../tests/test_linear_delegation_entry_scenarios.py) | 3 November 2026 | Reported in the changes; no full run record |
> | S10 | Live re-tests found three gaps in chat-started work | [#295](https://github.com/switchroom/switchroom/pull/295) | 4 November 2026 | Reported in the change |

## Related

**The durable home of the job is the Job Spec.**

- [Job Spec](../../jobs/entrust-ongoing-work.md): the job this RFC serves.
- [Product Spec](../../product-spec.md#works-your-projects): the `works-your-projects` outcome this RFC advances.
- [Vision](../../vision.md), [principles](../../principles.md) and [invariants](../../invariants.md): the lines it must hold.
- [ProductOS](https://github.com/mekenthompson/ProductOS/tree/47c57ce5e64f0ee380bfcde21e15c109f034a1a9): the method behind this page format, at a branch commit that isn't on its `main` yet.
