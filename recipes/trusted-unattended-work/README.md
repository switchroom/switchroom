# Trusted unattended work (opt-in)

Adds the reviewed `trusted-unattended-approvals` default: cron jobs and
single-query runs (`hermes chat -q`, which Kanban workers use) run a flagged
command instead of refusing it, because nobody is there to approve it. The
starter leaves it off. Read [Unattended approvals](../../docs/unattended-approvals.md)
first: it says what each setting governs and when this is the wrong choice.

## Turn it on

One line in your overlay's `fleet-config/defaults.yaml`:

```yaml
recipes: [trusted-unattended-work]
```

Re-render. The setup check then reports `trusted-unattended-approvals: on`.

## What it does and does not do

- **Two settings only.** `approvals.cron_mode: approve` and
  `approvals.single_query_mode: approve`. `approvals.unattended_mode` stays
  `deny`, so a Kanban wake, a background-process notification, a delegation
  result, a webhook or an `api_server` turn still refuses flagged commands.
- **Not a bypass of the floors.** The hardline blocklist, your
  `approvals.deny` globs and commands the scanner could not read to the end
  are still refused.
- **No guardian review.** In these runs the smart-approval guardian is not
  asked: a flagged command, or an action a plugin sends for approval, runs
  without a prompt.
- **One line per agent to opt out.** `trusted-unattended-approvals: false`
  under `defaults:` in `fleet-config/agents/<name>.yaml`; that agent keeps the
  doctrine's `deny`.

Remove `trusted-unattended-work` from `recipes:` and re-render to turn it off.
