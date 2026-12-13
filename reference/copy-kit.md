---
title: Switchroom copy kit
description: What we can tell a self-hoster, where the evidence ends and which words to use.
last_reviewed: 2026-12-14
---

# Switchroom copy kit

## Positioning statement

For people who want their own custom Hermes agent, Switchroom is a self-hosted distribution tuned for work that outlasts a chat. Keep your choice of models, skills and chat apps. Switchroom brings a separate workspace, access controls and Linear tracking together in one starter setup.

## The wedge

[Keeping the chat open](jobs/entrust-ongoing-work.md#todays-alternatives) is easy for a quick question. Now imagine leaving a checkout fix running overnight. In the morning, can you see what changed, correct the brief from your phone and step into the browser if a site asks you to sign in?

You can assemble a setup yourself. Switchroom makes those choices together and keeps each agent’s access separate. The trade is manual setup on your own host. Start with one agent. Add another when its job needs different tools or permissions.

## The pillars

| Name | Customer-facing claim | Product outcome or job |
| --- | --- | --- |
| Follow the work | Ask in Slack, add a detail in Telegram and follow the same Linear issue. | [works-your-projects](product-spec.md#works-your-projects) |
| Separate specialists | Give the writer the release notes without giving it the developer’s repository login. | [standing-team](product-spec.md#standing-team) |
| Choose the lead | Use Grok for chat and a different plan for coding. | [subscription-honest](product-spec.md#subscription-honest) |
| Step in | Take over a sign-in on Bot Desktop and hand the browser back to your agent. | [Entrust ongoing work](jobs/entrust-ongoing-work.md#the-job) |

## Proof points

**Follow the work.** On 14 December 2026 the [native scenarios](rfcs/durable-work-execution.md#evidence) passed at Switchroom `b8cc583`. [Chat requests](../docs/linear-setup.md#part-1-chat-started-work) require an authorised app per agent. Direct assignments also need the receiver. [Real client journeys](jobs/entrust-ongoing-work.md#prove-it) remain open. Label the website examples as illustrations.

**Separate specialists.** The [15 November acceptance record](https://github.com/switchroom/switchroom/commit/c6ee6ad3fef9227cf9ad8b96896d51c4875ccd8e) covers [disposable containers at 689fea0](../docs/starter-overlay-acceptance.md#short-rerun-of-voice-and-the-skill-pack). Both had independent gateways. The second could not reach the first agent’s voice service. No real account or vault was tested. [Working tools and independent access](jobs/understand-what-is-running.md#prove-it) still need a live check.

**Choose the lead.** On 14 December 2026 all 18 [starter plan checks](../tests/test_starter_overlay_plans.py) passed at `b8cc583` with the [pinned Agent](https://github.com/switchroom/switchroom/blob/b8cc583278ce544f64bc1f4517211e874b4dda40/release/agent-image-manifest.json). The tests change the main provider while preserving the other roles. They use synthetic logins. The [contract](../contracts/plugins.json) still marks model roles as planned. We have no live billing result and no separate ratified job for model selection.

- Grok is a main model choice. SuperGrok is the subscription. Set [`primary_plan: grok`](../docs/choose-your-plans.md#switch-the-lead-plan) for that agent. Claude is the starter default. ChatGPT and Nous Portal can also lead. Nous Portal covers models only.
- Claude DirectSDK is experimental. Claude uses its own plan login without an API-key fallback. Connector acceptance covers reads. [Coding plans and OpenRouter](../recipes/README.md) require explicit configuration. OpenRouter bills per token and cannot be a fallback.

**Step in.** First mount and enable both browser plugins in the overlay. The starter leaves them unconfigured. [Camoufox on Bot Desktop](../docs/camoufox.md#the-plugins) gives the agent a visible Firefox-based browser alongside Chromium. It can follow a link into a new tab and pick up the tab a person hands back. During Take over, Switchroom refuses new Camoufox tool calls and browser vault writes. An in-flight call can finish. This does not pause the entire agent. [Site limits](../docs/camoufox.md#known-limits) still apply.

On 14 December 2026 at [b40ba3a](https://github.com/switchroom/switchroom/tree/b40ba3ae6094970b8f6dc653c2c819684cb87946), 22 [desktop plugin checks](../tests/test_camoufox_desktop_plugin.py) and 44 [tab checks](../tests/test_camoufox_tabs.py) passed. The [Connect mapping](../tests/test_starter_overlay_defaults.py) and [optional service](../tests/test_starter_overlay_sidecars.py) checks also passed with synthetic configuration. [1Password Connect](../examples/overlay-repo/README.md#secrets) requires a distinct token and permitted vault access per agent. The starter also supports per-agent environment files.

These checks cover controls and configuration. No live vault, external sign-in or site coverage rate was tested here. Both capabilities remain `planned` in the starter contract. For the [working-tool check](jobs/understand-what-is-running.md#prove-it), use an authorised test site, take over, check that the next Camoufox call is refused and verify the agent resumes on the intended tab. This journey remains open.

**Operator evidence for isolation.** In the [15 November record](https://github.com/switchroom/switchroom/commit/b2b4f2d0f57a3dde992c823aff02764611752466) the [disposable rollout](../docs/starter-overlay-acceptance.md#rollout-runner) restored the failed agent to `06a0797` and left the controller untouched. All 26 [runner tests](../tests/test_rollout_runner.py) passed on 14 December at `b8cc583` with simulated Docker. [The operator job](jobs/understand-what-is-running.md#prove-it) goes further. A healthy container cannot establish tool access or successful delivery.

To repeat the plan and runner checks, use the [scenario environment](../AGENTS.md#what-ci-runs-and-how-to-reproduce-it-locally) with PyYAML installed. Use the revision cited with each result. Point to its pinned checkout. Check that no cases were skipped.

```sh
HERMES_AGENT_SOURCE="$PWD/agent-source" python -m unittest discover -s tests -p test_starter_overlay_plans.py
python -m unittest discover -s tests -p test_rollout_runner.py
python -m unittest discover -s tests -p test_camoufox_desktop_plugin.py
python -m unittest discover -s tests -p test_camoufox_tabs.py
python -m unittest discover -s tests -p test_starter_overlay_defaults.py -k test_connect_supplies_only
python -m unittest discover -s tests -p test_starter_overlay_sidecars.py -k test_onepassword_connect_is_optional
```

**Leave out** · Describe the controls precisely. Avoid claims of superior security, access to every website or an instant stop. No promises of unattended completion, automatic choice of the best model, universal compatibility, savings, instant setup or provider endorsement. No claims about adoption or customer outcomes from synthetic data. A private deployment cannot establish what a fresh install does.

## Copy to reuse

- **Homepage** · “Your own agent. Built on Hermes.”
- **Standfirst** · You choose the models, skills and chat apps. Switchroom sets up Hermes for long-running work, with an isolated workspace per agent and progress you can follow in Linear.
- **What it is** · Switchroom is an opinionated, self-hosted distribution of Hermes Agent by Nous Research. It is independent, open source and in early access. Setup is manual.
- **Examples** · Let the visitor try a developer, writer and analyst on the same launch. Show a correction, a limit on access and a browser hand-back. Label the stories as fictional. Pressing a key should keep the instrument in reach.
- **Repository** · Run your own Hermes agent for work that outlasts a chat. Link to [setup and limits](../README.md#how-a-deployment-actually-uses-it).
- **Support** · “Which agent did you ask, what were you expecting and what reached the destination?” Ask for a redacted description. Keep credentials and private work out of public reports.
