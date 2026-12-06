# Opt-in recipes

These stay out of the starter because each reaches outside an agent's own
box, bills something or extends a trust the principal must choose: another
agent's trust, a publication target, a separate plan, a pay-per-token key or
commands that run with nobody there to approve them
([decision record](../reference/rfcs/default-on-distribution.md#opt-in-not-default)).
Without the recipe nothing changes.

## Config recipes

One name in the overlay's `fleet-config/defaults.yaml` layers the recipe's
`fleet-config.yaml` when you render; nothing else is needed:

```yaml
recipes: [coding-plans, openrouter, perplexity-search]   # any of them, or []
```

| Recipe | One line | Adds |
| --- | --- | --- |
| [Coding plans](coding-plans/) | `recipes: [coding-plans]` | Kimi Code, GLM Coding Plan and Alibaba Coding Plan as model plans, each on with its own key |
| [OpenRouter](openrouter/) | `recipes: [openrouter]` | OpenRouter as a pay-per-token plan, used only for the roles that name it, never a fallback |
| [Perplexity search](perplexity-search/) | `recipes: [perplexity-search]` | the `web-search` default: Perplexity search with your key |
| [Trusted unattended work](trusted-unattended-work/) | `recipes: [trusted-unattended-work]` | the `trusted-unattended-approvals` default: cron jobs and single-query runs approve flagged commands ([Unattended approvals](../docs/unattended-approvals.md)) |

The renderer reads them from `vendor/hermes-fleet/recipes/`, the Fleet
checkout pinned to the image's own revision. A recipe may grant only the
providers of the plans it adds and may add only the opt-in default it owns
(`contracts/plugins.json`); it never overrides what `defaults.yaml` already
says. `tests/test_recipes.py` renders the starter with each one and all
together. How plans and roles work: [Choose your plans](../docs/choose-your-plans.md).

## Compose recipes

Each is a Compose fragment you layer over the starter overlay
(`examples/overlay-repo/`). Without the fragment nothing changes.

| Recipe | Fragment | Adds |
| --- | --- | --- |
| [Gated A2A](a2a/) | `compose.a2a.yaml` | A2A between allowlisted agents on an internal network |
| [Artifact publishing](artifact-publishing/) | `compose.artifact-publishing.yaml` | a read-only origin that serves only reviewed files |

Layer one or more, from the overlay directory:

```bash
docker compose -f compose.yaml -f compose.sidecars.yaml \
  -f vendor/hermes-fleet/recipes/a2a/compose.a2a.yaml config -q
```

`vendor/hermes-fleet` is the Fleet checkout `scripts/fetch-overlay-vendor.py`
pins to the image's own revision, so the recipe matches the image you run.

Every recipe follows the same rules as the starter sidecars
([docs/sidecars.md](../docs/sidecars.md)): images pinned by digest, internal
networks joined only by the agents that opt in, no host networking,
privileged mode or Docker socket, published ports on `127.0.0.1` only, and
secrets in `secrets/` env files. `tests/test_recipes.py` enforces them.

The synthetic acceptance run for all three is recorded in
[docs/opt-in-recipes-acceptance.md](../docs/opt-in-recipes-acceptance.md).
