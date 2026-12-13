---
title: Switchroom product spec
description: Who relies on Switchroom, what progress means and how to tell whether work held up.
anchors: [vision.md, principles.md, invariants.md]
last_reviewed: 2026-12-14
---

# Switchroom

## The product, in one line

Switchroom is an opinionated way to run your own Hermes agent for work that outlasts a chat, with a separate workspace per agent and a Linear issue you can come back to.

## North Star

**Trusted unsupervised turns (TUTR).** When I leave work with an agent, how often do I get the result without coming back to rescue it?

Divide trusted turns by all unsupervised principal turns in the same window. A turn qualifies only if it finishes without rescue, uses only granted tools and makes no off-plan model call. A failed unattended turn stays in the denominator. Exclude supervised turns. A missing receipt cannot establish success.

Read Telegram, Slack and Hermes Desktop separately against the same bar. The [vision](vision.md#north-star) sets the measure. The scoring window, treatment of incomplete observations and targets still need agreement before publishing a rate. **Unmeasured** across all three surfaces.

Someone who has to check every handoff may as well do the coordination themselves. Our bet is that people who can leave the work will come back with the next job. We have no public retention or revenue evidence for that bet.

## Outcomes

The [ProductOS template](https://github.com/mekenthompson/ProductOS/blob/0ce9d6c39e3e40df091c5e42dd7d90ee67c0b549/templates/product-spec.md#outcomes) normally caps this list at four. Switchroom keeps five. The [successor decision](rfcs/successor-vision.md) named four conditions for trust. The [project-work amendment](rfcs/switchroom-positioning.md#amendment-2026-11-15-linear-first-positioning) added `works-your-projects` to ask whether a person can follow a project across several specialists. A reachable, isolated team can still leave that person chasing updates.

All five baselines are unmeasured. No numeric targets or dates have been agreed. The checks below say what counts for an individual case.

### works-your-projects

I can leave a job, come back through a different conversation and tell where it stands.

- **Signal** · Readable-issue rate. Of active issues with agent work, count those where a fresh reader can name the owner, latest checkpoint and next action from the issue alone and all three agree with actual work. A reliable handoff saves a rescue.
- **Guardrail** · A transcript dump makes the reader reconstruct the job. A completion comment cannot establish delivery.

### standing-team

I can return to the specialist who knows this work.

- **Signal** · Independently addressable specialists divided by all in scope. Each must answer as itself, recall its own context and authenticate independently. Otherwise the principal has to brief it again.
- **Guardrail** · A second name on a shared identity fails the check.

### on-a-leash

I can change one specialist while the others keep working.

- **Signal** · Intended-change hold rate. Count intended changes where the target matches intent and every in-scope neighbour keeps its previous intended state and working tools. Divide by all intended changes. A broken neighbour can force intervention on unrelated work.
- **Guardrail** · Check what is running. Building or publishing an image cannot establish what reached a specialist.

### there-when-you-reach

I can pick up where I left off after a restart or move.

- **Signal** · First-class surface hold rate. After a move, restart or runtime change, divide the surfaces on which the specialist still completes the job by all claimed surfaces. Keep untested surfaces visible. Check separately what share of previously working tools still complete their task. Losing either can force a rescue.
- **Guardrail** · Run the checks on every claimed surface. A surviving file or a reply elsewhere proves little about the path the principal used.

### subscription-honest

I can choose the plan an agent uses and know when the work cannot run on it.

- **Signal** · Off-plan model-call rate. Divide turns billed to any ungranted model path by all turns in the same window. An off-plan call disqualifies an unsupervised turn from the trusted count.
- **Guardrail** · Never borrow another specialist’s login or switch silently to a metered route. The principal must grant any paid route and explicitly opt the specific account into overage before it can exceed its plan.

## The customer model

**Last revised · 14 December 2026.** The [original interview](rfcs/successor-vision.md#context) described a team a person could text. The [later decision](rfcs/switchroom-positioning.md#amendment-2026-11-15-linear-first-positioning) identified the harder part as following several projects without reading every conversation. Confidence **2/4**, directional. The principal and operator evidence comes from the same person. The public-adopter case remains a guess.

**Who we’re trying to reach.** Someone who wants their own agent, has chosen Hermes for the freedom to customise it and now wants to give it a longer job. The question to answer is whether they can leave it with the work and still step in. A team becomes useful when the next specialist needs different access. This is the [positioning choice](rfcs/switchroom-positioning.md#amendment-14-december-2026-start-with-one-hermes-agent), not a finding about how many people want it.

**Who does the work and pays.** The principal already pays for model access. When work outlasts a conversation, they chase several agents for updates. The operator runs the host and loses time checking which change landed, recovering broken neighbours and restoring access. The same person can do both jobs. [GUESS] A technical self-hoster will take on that operating cost to get stronger separation than a shared installation offers.

**Why switch?** [GUESS] Someone comfortable with a single Hermes setup will keep it while short tasks fit in chat. The cost changes when they have to chase updates, separate a second agent’s access or take over a browser mid-task. The starter separates access and supports tracking in Linear. Browser takeover requires mounting and enabling both Camoufox plugins in the overlay. It still takes a host, individual logins and time to set up. At the next adopter walkthrough, ask which part they already do easily and watch them try the rest before assuming the trade is worthwhile.

**What they do.** The principal describes switching conversations and asking a specialist to take over. The operator checks the host when the release story sounds too good. They want to leave work running but worry about a lost instruction, a broken tool or an unexpected bill. Their familiar workaround is to stay in the thread or maintain a private setup. These are interview reports, with no independent observation of public adoption.

**How they describe it.** The [interview notes](https://github.com/switchroom/switchroom/blob/b8cc583278ce544f64bc1f4517211e874b4dda40/reference/product-spec.md#the-customer-model) give us “what’s running” and “the plan we already pay for”. The original operator could champion and approve the change. We have no evidence about who can veto adoption elsewhere.

**What could change our minds**

| Belief | Evidence today | Next check and disconfirming result |
| --- | --- | --- |
| A readable issue saves a rescue. | [Work review](rfcs/durable-work-execution.md#ux-outcome-review-2026-10-26), single source | At the next handoff, have a fresh reader locate the result. Revisit if they still need the original chat despite an accurate issue. |
| Independent operation justifies setup effort. | [Operator decision](rfcs/successor-vision.md), single source | At the next disposable rollout, let an operator use existing tools first. If those answer the whole question, document that route. |
| [GUESS] Public adopters want to change plans by role. | [Plan options](../docs/choose-your-plans.md) establish capability only | At the next adopter walkthrough, ask what they last switched and why. Drop the pitch if a single plan covers the work. |
| [GUESS] The same specialist can do the job from every promised surface. | [Known gaps](../docs/linear-native-execution.md#evidence-boundaries) | In the next acceptance run, send the same correction from each surface. A missed correction rules out parity. |

These checks are proposed for the product owner and the operator doing acceptance. No adopter study is scheduled.

## How it functions, at a high level

Hermes supplies the agent, model choice, skills and native chat. Switchroom gives each agent its own workspace, gateway and credentials, with [optional 1Password Connect](../examples/overlay-repo/README.md#secrets). Its starter lets you [choose a plan for each role](../docs/choose-your-plans.md#route-each-task-to-a-plan), so Grok can handle chat while another model codes. With [Linear configured](../docs/linear-setup.md), longer work has an owner and checkpoints on the issue while Hermes runs the task. With both plugins enabled on [Bot Desktop](../docs/camoufox.md#the-plugins), a person can take over a Firefox-based browser for a step such as sign-in and hand the tab back. The [copy kit](copy-kit.md#proof-points) gives the evidence and limits for each claim.

## The job index

### Confirmed

**[works-your-projects](#works-your-projects)** · [Entrust ongoing work](jobs/entrust-ongoing-work.md). Watch whether the principal can leave and return without rebuilding the brief. Divide interrupted approved outcomes recovered without reconstruction or duplicate effects by all interrupted approved outcomes. Check the issue against the recovered result to see whether readable-issue rate moves too. Both measures are unmeasured. The job is agreed. Full outcome acceptance remains open.

**[on-a-leash](#on-a-leash)** · [Adopt Hermes improvements safely](jobs/adopt-hermes-improvements.md). Measure time to verified use alongside the intended-change hold rate. The operator confirmed the priority on 14 December 2026. Full upgrade and recovery acceptance remains open.

### Pending

**[on-a-leash](#on-a-leash)** · [Understand what is running](jobs/understand-what-is-running.md) is a draft awaiting human ratification. The proposed leading measure asks what share of changes a fresh reviewer can assess unaided. A correct diagnosis of failure counts as a successful read and a failed change.

The other outcomes have no confirmed standalone Job Spec. They still constrain the work. A supported model or a passing test does not create a customer job.

## Evidence & confidence

**2/4 for the link to trust.** The interviews establish the struggle. The [container trials](../docs/starter-overlay-acceptance.md) show that parts can work in isolation. Neither establishes how often someone leaves work unattended. Raise confidence when independent principals both understand the issue and finish without rescue. Lower it if issues get easier to read while people still reconstruct the work.

## Related

[Vision](vision.md) · [Principles](principles.md) · [Invariants](invariants.md) · [Current claims](copy-kit.md) · [ProductOS measurement chain](https://github.com/mekenthompson/ProductOS/blob/0ce9d6c39e3e40df091c5e42dd7d90ee67c0b549/anchors/measurement-chain.md)
