---
title: Switchroom copy kit
description: What we can tell a self-hoster, where the evidence ends and which words to use.
last_reviewed: 2026-12-14
---

# Switchroom copy kit

## Positioning statement

For people running several projects who lose the thread across chats, Switchroom is an open-source distribution of Hermes Agent. It gives each specialist its own workspace, access and model choices. Connect Linear to follow longer work on the issue.

## The wedge

[Keeping a chat open](jobs/entrust-ongoing-work.md#todays-alternatives) works for a short task. It gets expensive when the person who steps away is the only one who knows what happened. Show the difference with a correction made halfway through a job. Can someone else find the owner, the correction and the delivered result?

## The pillars

| Name | Customer-facing claim | Product outcome |
| --- | --- | --- |
| Follow the work | Start a job in chat and follow checkpoints on its Linear issue. | [works-your-projects](product-spec.md#works-your-projects) |
| Separate specialists | Give each specialist its own gateway, workspace and credentials. | [standing-team](product-spec.md#standing-team) |
| Choose the lead | Use Grok for chat and a different plan for coding. | [subscription-honest](product-spec.md#subscription-honest) |
| Check a change | See which agent failed an update and whether it rolled back. | [on-a-leash](product-spec.md#on-a-leash) |

## Proof points

**Follow the work.** On 14 December 2026 the [native scenarios](rfcs/durable-work-execution.md#evidence) passed at Switchroom `b8cc583`. [Chat requests](../docs/linear-setup.md#part-1-chat-started-work) require an authorised app per agent. Direct assignments also need the receiver. [Real client journeys](jobs/entrust-ongoing-work.md#prove-it) remain open. Label the website examples as illustrations.

**Separate specialists.** The [15 November acceptance record](https://github.com/switchroom/switchroom/commit/c6ee6ad3fef9227cf9ad8b96896d51c4875ccd8e) covers [disposable containers at 689fea0](../docs/starter-overlay-acceptance.md#short-rerun-of-voice-and-the-skill-pack). Both had independent gateways. The second could not reach the first agent’s voice service. No real account or vault was tested. [Working tools and independent access](jobs/understand-what-is-running.md#prove-it) still need a live check.

**Choose the lead.** On 14 December 2026 all 18 [starter plan checks](../tests/test_starter_overlay_plans.py) passed at `b8cc583` with the [pinned Agent](https://github.com/switchroom/switchroom/blob/b8cc583278ce544f64bc1f4517211e874b4dda40/release/agent-image-manifest.json). The tests change the main provider while preserving the other roles. They use synthetic logins. The [contract](../contracts/plugins.json) still marks model roles as planned. We have no live billing result and no separate ratified job for model selection.

- Grok is a main model choice. SuperGrok is the subscription. Set [`primary_plan: grok`](../docs/choose-your-plans.md#switch-the-lead-plan) for that agent. Claude is the starter default. ChatGPT and Nous Portal can also lead. Nous Portal covers models only.
- Claude DirectSDK is experimental. Claude uses its own plan login without an API-key fallback. Connector acceptance covers reads. [Coding plans and OpenRouter](../recipes/README.md) require explicit configuration. OpenRouter bills per token and cannot be a fallback.

**Check a change.** In the [15 November record](https://github.com/switchroom/switchroom/commit/b2b4f2d0f57a3dde992c823aff02764611752466) the [disposable rollout](../docs/starter-overlay-acceptance.md#rollout-runner) restored the failed agent to `06a0797` and left the controller untouched. All 26 [runner tests](../tests/test_rollout_runner.py) passed on 14 December at `b8cc583` with simulated Docker. [The operator job](jobs/understand-what-is-running.md#prove-it) goes further. A healthy container cannot establish tool access or successful delivery.

To repeat the plan and runner checks, use the [scenario environment](../AGENTS.md#what-ci-runs-and-how-to-reproduce-it-locally) with PyYAML installed. Point to the pinned checkout. Check that no cases were skipped.

```sh
HERMES_AGENT_SOURCE="$PWD/agent-source" python -m unittest discover -s tests -p test_starter_overlay_plans.py
python -m unittest discover -s tests -p test_rollout_runner.py
```

**Leave out** · No promises of unattended completion, automatic choice of the best model, universal compatibility, savings, instant setup or provider endorsement. No claims about adoption or customer outcomes from synthetic data. A private deployment cannot establish what a fresh install does.

## Copy to reuse

- **Homepage** · “Your own team of AI agents.” Follow immediately with self-hosting, the chat entry point and Linear. [Published version](https://github.com/switchroom/switchroom-web/blob/d00d1a2f3ec24ca1e9fff7f9d05ba680210fd490/src/pages/index.astro).
- **Repository** · “Hermes agents that work your projects, not just your chats.” Give technical readers the [setup and limits](../README.md#how-a-deployment-actually-uses-it).
- **Standfirst** · Run specialist Hermes agents on your own hardware. Give each its own access, pick a model for the work and follow the project in Linear.
- **What it is** · Switchroom is an independent, self-hosted distribution of Hermes Agent by Nous Research. It is open source and in early access. Setup is manual.
- **Support** · “Which agent did you ask, what were you expecting and what reached the destination?” Ask for a redacted description. Keep credentials and private work out of public reports.
