# Choose your plans

Switchroom runs your agents on the AI subscriptions you already pay for. The
starter overlay knows four plans:

| Plan | Hermes provider | Login, inside the agent container |
| --- | --- | --- |
| `claude` | `claude-subscription-directsdk-experimental` and `claude-acp` | Claude Code login in `CLAUDE_CONFIG_DIR` (`claude login`) |
| `chatgpt` | `openai-codex` | `hermes auth add openai-codex --type oauth` |
| `grok` | `xai-oauth` (SuperGrok) | `hermes auth add xai-oauth --type oauth` |
| `nous` | `nous` (Nous Portal) | `hermes auth add nous --type oauth` (a device code you approve in the browser) |

`hermes model` and picking the plan does the same login. Hermes keeps the
ChatGPT, SuperGrok and Nous Portal logins in its own `auth.json` under
`HERMES_HOME`, one per agent: log each agent in on its own, never copy an
`auth.json` or a Claude login between agents. Hermes' anonymous Nous guest
identity is not a plan login.

**Nous Portal powers models only.** A Nous login also entitles Hermes' Nous
Tool Gateway, and Hermes sends a tool nobody configured in the agent's own
`config.yaml` (image and video generation, web search, browser, speech) to
it. The managed file cannot pin those, so the starter `compose.yaml` sets
`TOOL_GATEWAY_DOMAIN: invalid` for every agent: Hermes builds every gateway
address from that domain, and `invalid` never resolves, so nothing reaches
the gateway. The `nous` plan stays off, with the reason, when an agent lacks
that setting or sets any `<VENDOR>_GATEWAY_URL`. With the gateway off, give
an agent that leads on Nous its own web search (the
[Perplexity recipe](../recipes/perplexity-search/) or a backend in its own
values); otherwise Hermes may pick the gateway for web search and the call
fails rather than silently using it.

### Opt-in plans

Coding plans and OpenRouter are not in the starter. Each is one line in
`fleet-config/defaults.yaml` ([recipes](../recipes/README.md)), and each is a
key you set in that agent's env file, held to the same rule: no key, the
plan stays off.

| Plan | Recipe | Hermes provider | Key |
| --- | --- | --- | --- |
| `kimi` | `recipes: [coding-plans]` | `kimi-coding` | `KIMI_API_KEY`, with `KIMI_BASE_URL` on the Kimi Code endpoint |
| `glm` | `recipes: [coding-plans]` | `zai` | `GLM_API_KEY`, with `GLM_BASE_URL` on the GLM Coding Plan endpoint |
| `alibaba` | `recipes: [coding-plans]` | `alibaba-coding-plan` | `ALIBABA_CODING_PLAN_API_KEY` |
| `openrouter` | `recipes: [openrouter]` | `openrouter` | `OPENROUTER_API_KEY` |

A coding-plan key bills its plan only on the plan's own endpoint, so the
renderer refuses a Kimi or GLM base URL that points anywhere else.
OpenRouter is pay per token: it leads only a role you name it for and is
never another plan's fallback. Gemini and GitHub Copilot are not offered:
Hermes has no subscription login for either.

A starter plan is used only when **both** hold:

1. its provider is in `granted_providers` in `fleet-config/defaults.yaml`
   (an agent file may narrow that list, never widen it), and
2. its login really exists inside that agent's container. The renderer and
   the setup check look with `--check-files`; on the host, without it, a
   plan stays off.

A plan without both is left out of every role. Nothing is half on, and there
is no API-key fallback: an API key stored for `openai-codex`, `xai-oauth` or
`nous` is never counted as a plan login, and the setup check warns if one
sits next to a plan login, because Hermes could bill that key instead.

## Switch the lead plan

The lead plan picks the main chat model. One line in
`fleet-config/defaults.yaml`, under `model-roles`:

```yaml
    primary_plan: chatgpt   # claude, chatgpt, grok or nous (or an opt-in plan)
```

or for one agent only, one line in `fleet-config/agents/<name>.yaml`:

```yaml
primary_plan: grok
```

This changes the main model only. Every other role keeps its own plan.

## Route each task to a plan

Each task role has its own lead plan:

| Role | What it drives in Hermes |
| --- | --- |
| `main` | the chat model (`model`, `fallback_providers`); follows `primary_plan` |
| `coding` | delegated subagents (`delegation`) |
| `fast` | titles, profile blurbs and group-chat routing (`auxiliary.title_generation`, `profile_describer`, `group_router`) |
| `approvals` | the smart-approval classifier (`auxiliary.approval`) |
| `compression` | context compression (`auxiliary.compression`) |

Set them under `model-roles.roles` in `defaults.yaml`, or override some for
one agent:

```yaml
# fleet-config/agents/<name>.yaml
roles:
  coding: chatgpt
  approvals: grok
```

Each plan's model for each role is listed under `model-roles.plans` in
`defaults.yaml`. A plan may only list its own providers, so a ChatGPT role
can never reach a Claude or xAI API account. When a lab ships a better model,
change that one line.

## Fallbacks

A role uses its lead plan's models first, then the models of the other plans
in the order `plans` lists them, skipping every plan that is not granted or
not logged in. With only one plan logged in, every role uses that plan and
has no cross-plan fallback. A recipe's plans come after the starter's.
OpenRouter is the exception: it is only ever a lead, never a fallback.

## Check what is on

```bash
python3 scripts/switchroom-doctor.py --config <rendered>.yaml --env-file <agent>.env --check-files
```

prints, after the `model-roles` line, one line per plan and per role:

```text
model-roles: on
model-roles.plan.claude: on
model-roles.plan.chatgpt: on
model-roles.plan.grok: off: no SuperGrok login in /opt/data/auth.json; run hermes auth add xai-oauth --type oauth inside the agent container
model-roles.main: on: chatgpt openai-codex/gpt-6-sol, then claude claude-subscription-directsdk-experimental/opus, then claude claude-acp/sonnet
model-roles.coding: on: claude claude-subscription-directsdk-experimental/opus, then claude claude-acp/sonnet, then chatgpt openai-codex/gpt-6-sol
...
```

`render-overlay-config.py --report` prints the same lines. Re-render after
logging a plan in or out; until then the setup check reports a role whose
plan lost its login as off.

To turn model routing off for one agent and choose its models yourself, set
`model-roles: false` under `defaults:` in that agent's file, then set
`model.provider` and `model.default` in its `values`.
