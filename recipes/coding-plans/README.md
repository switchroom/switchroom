# Coding plans (opt-in)

Adds three coding-plan subscriptions as model plans: Kimi Code, the GLM Coding
Plan from Z.ai, and the Alibaba Cloud Coding Plan. The starter never turns them
on. Each is a flat-rate plan you buy from that lab; Hermes reaches it with the
plan's key.

## Turn it on

One line in your overlay's `fleet-config/defaults.yaml`:

```yaml
recipes: [coding-plans]
```

Then set each plan's key in that agent's env file (or map it in 1Password),
never in git:

| Plan | Hermes provider | Set |
| --- | --- | --- |
| `kimi` | `kimi-coding` | `KIMI_API_KEY` (an `sk-kimi-` key) and `KIMI_BASE_URL=https://api.kimi.com/coding` |
| `glm` | `zai` | `GLM_API_KEY` and `GLM_BASE_URL=https://api.z.ai/api/coding/paas/v4` (China plan: `https://open.bigmodel.cn/api/coding/paas/v4`) |
| `alibaba` | `alibaba-coding-plan` | `ALIBABA_CODING_PLAN_API_KEY`; `ALIBABA_CODING_PLAN_BASE_URL` may stay unset |

Re-render. The models each plan uses per role are in
[`fleet-config.yaml`](fleet-config.yaml).

## What it does and does not do

- **A plan without its key stays off.** Nothing routes to it and nothing else
  changes.
- **The plan's own endpoint, or off.** A coding-plan key bills the plan only on
  that plan's endpoint; the same lab's general API bills per token. So Kimi
  and GLM need their base-URL variable set to the plan endpoint, and the
  renderer and setup check refuse any other value. Alibaba's provider already
  defaults to its plan endpoint.
- **Leads nothing by itself.** Your lead plans stay as they are. To put a
  coding plan in charge of a role, name it:

  ```yaml
  # fleet-config/agents/<name>.yaml
  roles:
    coding: glm
  ```

  Once its key is set, a coding plan joins the other roles' fallback chains
  like any subscription plan, after the plans listed before it.
- **No credentials copied.** The recipe names variables only; each agent reads
  its own key.

Remove `coding-plans` from `recipes:` and re-render to turn it off.
[Choose your plans](../../docs/choose-your-plans.md) has the whole model.
