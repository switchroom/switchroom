# Switchroom product reference

**Try one decision.** An agent says it finished a document. The issue is closed. You open the document and find yesterday’s draft. Would you count that turn as trusted?

No. The person asked for the document to change. Here is how to follow that decision through Switchroom’s [ProductOS](https://github.com/mekenthompson/ProductOS/tree/0ce9d6c39e3e40df091c5e42dd7d90ee67c0b549) records.

| Question | Where to look | What to check |
| --- | --- | --- |
| What should improve? | [Product Spec](product-spec.md#works-your-projects) | Can someone follow the work from the issue alone, and does the issue agree with the result? |
| What did the person hire us to do? | [Entrust ongoing work](jobs/entrust-ongoing-work.md#prove-it) | Change the brief midway. Inspect the destination after an interruption. |
| How far have we got? | [Delivery RFC](rfcs/durable-work-execution.md#evidence), or its [page set](rfcs/durable-work-execution/index.md) | Compare a passing component check with the client journey still to prove. |
| What may we tell an adopter? | [Copy kit](copy-kit.md#proof-points) | Match the claim to the audience, version and evidence. |
| Can I adopt a new Hermes capability safely? | [Upgrade job](jobs/adopt-hermes-improvements.md#prove-it) | Try the improvement, finish existing work and verify the other agent still works. |
| Did my change actually reach one agent? | [Operator job draft](jobs/understand-what-is-running.md#prove-it) | See why a healthy process alone leaves this question open. |

The example above is a test case. No customer incident or outcome is implied.

## Before changing behaviour

Read the human-owned [vision](vision.md), [principles](principles.md) and [invariants](invariants.md). The [shipping rule](../AGENTS.md#product-contract) requires a named outcome, proof of the job, every principle check and intact invariants. A separate reviewer checks the evidence.

The [job index](product-spec.md#the-job-index) separates confirmed work from drafts. An outcome can matter without a funded job. No public strategy allocation, adoption figure or release approval follows from a merged change.

## Why these choices

- [Successor decision](rfcs/successor-vision.md) explains why the principal’s unsupervised work became the measure of success.
- [Positioning history](rfcs/switchroom-positioning.md) records the move to projects and a choice of plans. The vision preserves earlier wording. Use the [copy kit](copy-kit.md) for the current website and repository.
- [Starter defaults](rfcs/default-on-distribution.md) explains which capabilities the starter can enable. Check the [contract](../contracts/plugins.json) and [acceptance runs](../docs/starter-overlay-acceptance.md) before calling one shipped.

The product lives at [switchroom/switchroom](https://github.com/switchroom/switchroom). ProductOS supplies the method. Reading or running Switchroom requires no ProductOS installation.
