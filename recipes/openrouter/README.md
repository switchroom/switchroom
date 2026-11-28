# OpenRouter (opt-in)

Adds OpenRouter as a model plan. OpenRouter bills **pay per token**, not a
subscription, so the starter never turns it on and it is never a fallback.

## Turn it on

One line in your overlay's `fleet-config/defaults.yaml`:

```yaml
recipes: [openrouter]
```

Set `OPENROUTER_API_KEY` in that agent's env file (or map it in 1Password),
never in git, then name OpenRouter as the lead plan for the roles that should
use it:

```yaml
# fleet-config/agents/<name>.yaml
roles:
  coding: openrouter
```

or `primary_plan: openrouter` for the main chat model. Re-render.

## What it does and does not do

- **Only the roles that name it.** A role another plan leads never falls back
  to OpenRouter, even when every subscription plan is logged out. Then that
  role stays off and Hermes keeps its own setting.
- **Vision stays on your main model.** Hermes' image-reading side task
  otherwise tries OpenRouter whenever its key exists. So while OpenRouter is on
  and does not lead the main role, the renderer sets
  `auxiliary.vision.provider: main` (an agent may set its own in `values`).
- **The key is yours to scope.** Hermes itself picks OpenRouter for anything
  left on its own `auto` setting once `OPENROUTER_API_KEY` is set, for example
  when model roles are off for an agent. Set the key only in the env files of
  agents that should use it.
- **No key, off.** Without `OPENROUTER_API_KEY` the plan stays off, even for a
  role that names it.
- **Models.** [`fleet-config.yaml`](fleet-config.yaml) lists the model per
  role. Change one line to pick another OpenRouter model.

Remove `openrouter` from `recipes:` and re-render to turn it off.
[Choose your plans](../../docs/choose-your-plans.md) has the whole model.
