# Example overlay repository

Placeholder overlay for a Hermes Fleet deployment, and the Switchroom starter
overlay. Copy this directory into a new git repository. Replace image digests,
agent names, and config values. Do not copy secrets into git.

## Layout

```text
compose.yaml                 Digest-pinned Fleet child, read-only plugin mounts. No secrets.
compose.sidecars.yaml        Kokoro, Honcho, optional 1Password Connect, and the Linear webhook receiver
linear-receiver.json         Each agent's Linear workspace, app and allowed people for the receiver (no secrets)
vendor.lock.json             Exact commits for the skill pack and plugins compose mounts
fleet-config/schema.yaml     Allowlisted desired-state keys
fleet-config/defaults.yaml   Shared defaults and the starter defaults
fleet-config/agents/         One YAML file per agent
managed/                     /etc/hermes/config.yaml mounts (the rendered config goes here)
patches/series.json          This overlay's own Hermes Agent patches (none in the starter)
ops-kit/                     Opt-in host monitors, secret-reference map, upstream patch test template
vendor/                      Pinned checkouts, fetched, not committed
secrets/                     Env files and credentials, not committed
```

## Config split

- `fleet-config/defaults.yaml` — every agent. No `profile:` key.
- `fleet-config/agents/*.yaml` — one file per agent. `profile:` matches the
  filename stem.
- `managed/*.yaml` — `/etc/hermes/config.yaml` mounts. Restart-gated.
- live `/opt/data/config.yaml` — not in this repo
- secrets — runtime injection only. Never git.

`fleet-config/` is overlay desired-state for a renderer. Compose does not mount
it. Set `HERMES_FLEET_IMAGE` to an immutable `@sha256:` reference before
`docker compose config`.

## Starter defaults

The bare Fleet image turns nothing on. This overlay configures every default in
the reviewed set from `contracts/plugins.json`:

| Default | Turned on by | Off when |
| --- | --- | --- |
| `doctrine-config` | ownership-and-judgement system prompt, smart approvals with cron, unattended and single-query runs denied ([Unattended approvals](../../docs/unattended-approvals.md)), queue-first busy input, verify-on-stop, follow-through guidance on every model (execution guidance, tool-use enforcement, intent-ack continuation) | never |
| `trusted-unattended-approvals` | cron jobs and single-query runs (Kanban workers) approve flagged commands; unattended turns stay denied. Opt-in: only with `recipes: [trusted-unattended-work]` ([recipe](../../recipes/trusted-unattended-work/)) | the recipe is not layered |
| `gateway-per-agent` | `gateway.multiplex_profiles: false` | never |
| `secrets-connect` | 1Password Connect for this agent's secrets ([Secrets](#secrets)) | `OP_CONNECT_HOST` or `OP_CONNECT_TOKEN` unset: the env file is used |
| `coding-clis` | Claude Code, Codex, Grok and OpenCode from the image, each on this agent's own login | a CLI has no login (setup check, `--check-files`) |
| `claude-subscription-directsdk` | main model provider, no API-key fallback | no Claude login in `CLAUDE_CONFIG_DIR`, or the login was not checked ([Logins](#logins)) |
| `claude-acp-connectors` | Claude ACP provider plus `claude-account-connectors` | the same |
| `model-roles` | each task role (main, coding, fast, approvals, compression) on its lead subscription plan, then the other granted plans ([Choose your plans](../../docs/choose-your-plans.md)) | no granted plan has its login |
| `linear` | Linear plugin with a token file, bound to the app's user and workspace IDs ([Linear setup](../../docs/linear-setup.md) steps 4 and 5) | `LINEAR_TOKEN_FILE`, `LINEAR_VIEWER_ID` or `LINEAR_ORGANIZATION_ID` unset, or the token file missing or not checked |
| `voice` | Kokoro voice replies. The CPU server has no transcription; the GPU sidecar adds it ([docs/sidecars.md](../../docs/sidecars.md)) | `HERMES_KOKORO_SIDECAR_URL` or `HERMES_KOKORO_SIDECAR_TOKEN` unset, or the sidecar does not answer or was not checked: text-only, no hosted speech |
| `honcho-memory` | `memory.provider: honcho` | `HONCHO_BASE_URL` unset |
| `web-search` | Perplexity search, opt-in: only with `recipes: [perplexity-search]` ([recipe](../../recipes/perplexity-search/)) | the recipe is not layered, or `PERPLEXITY_API_KEY` unset |
| `quota` | the quota plugin, pinned in `vendor.lock.json` | never (not fetched: absent and reported) |
| `session-reset-policy` | `session_reset` idle after 240 minutes, through the pinned `hermes-session-reset-policy` plugin | never (not fetched: absent and reported) |
| `security-guidance` | the `security-guidance` plugin in the Hermes image | never |
| `disk-cleanup` | `plugins/disk-cleanup` with `session_end_mode: report_only` | never (not fetched: absent and reported) |
| `shared-skill-pack` | `skills/` mounted read-only at `/opt/data/skills/switchroom-shared`, inside the skills directory Hermes searches | never (not fetched, or the agent cannot write its own skills directory: reported) |

A default whose variable is not set is rendered off, so the agent still
starts. `granted_providers` in `defaults.yaml` lists the model providers you
granted; no model role uses anything else. An agent file may narrow that
list, never widen it. `primary_plan` picks the plan for the main model; see
[Choose your plans](../../docs/choose-your-plans.md). The starter grants four
subscription plans: Claude, ChatGPT, SuperGrok and Nous Portal, each on the
agent's own login. Coding plans, OpenRouter and Perplexity search are opt-in:
one name each under `recipes:` in `defaults.yaml`
([recipes](../../recipes/README.md)).

Notes on the newer defaults:

- **Voice off.** Text-only replies and no hosted speech: the `tts` toolset is
  disabled, automatic voice replies are off, and `tts.provider` names a local
  command engine that never succeeds. Hermes' own default engine, `edge`, is a
  hosted service, so leaving `tts.provider` unset would not be off. The
  renderer refuses, and the setup check reports as a problem, a voice-off
  config that leaves a hosted engine.
- **Skill pack.** Hermes walks `/opt/data/skills` recursively and reads
  `skills.external_dirs` only from the agent's own `config.yaml`, never from
  the managed file, so the pack is mounted inside the agent's skills
  directory. With `--check-files` the setup check walks that directory the
  way Hermes does and reports the pack off if Hermes would not find it.
  Docker would create `/opt/data/skills` as root on a fresh state volume to
  hold the pack's mount point, and the agent could then no longer save its
  own skills. So each agent has a one-shot `<agent>-skills-init` service: the
  agent's own image, as the agent user, with no network, that only runs
  `mkdir -p /opt/data/skills/switchroom-shared` on the state volume and exits.
  The agent starts after it, the mount point already exists, and the skills
  directory stays the agent's while the pack stays read-only. The setup check
  reports the pack off if the agent cannot write that directory. A state
  volume an older starter already created keeps its root-owned directory:
  remove the volume, or `chown` that one directory to the agent user once.
- **Voice.** On only when the sidecar is configured and answers its health
  route, which only the agent's own network can see, so a host render leaves
  it off as not checked; render again inside the container with
  `--check-files`. The CPU server has no transcription, and voice on must
  name `stt.provider: kokoro_sidecar`, so nothing falls back to a hosted
  service.

- **Session reset.** Hermes core no longer rotates conversations on a timer;
  it only reads `session_reset` through the community
  [`hermes-session-reset-policy`](https://github.com/fastfinge/hermes-session-reset-policy)
  plugin (MIT), pinned by commit. The setup check reports values that plugin
  would silently ignore.
- **Quota.** The [quota plugin](https://github.com/mekenthompson/hermes-quota-plugin)
  (MIT, a public fork of `rarf/hermes-quota-plugin`), pinned by commit. It
  makes no model calls; its optional Agent Monitor stays off.
- **Disk cleanup.** The plugin treats a missing mode as `cleanup`, so the
  renderer refuses a config without `report_only` and the setup check flags it
  as a problem. At session end it only counts candidates. The plugin also
  registers `/disk-cleanup quick` and `/disk-cleanup deep`, gateway slash
  commands any allowed chat user can run, which delete tracked files
  upstream. The Fleet copy has a small recorded patch
  (`plugins/disk-cleanup/UPSTREAM.json`) that refuses both, deleting nothing,
  unless `plugins.config.disk-cleanup.allow_manual_delete: true` is set. The
  starter defaults never set it and the renderer refuses it in
  `defaults.yaml`. One agent's own file may set it; the setup check then
  prints a `warning:` line. The model has no tool for either command. The
  plugin is mounted from `vendor/`, so if that was never fetched it is
  absent and the setup check reports it.
- **Nous Portal.** Models only. `compose.yaml` sets
  `TOOL_GATEWAY_DOMAIN: invalid` for every agent so a Nous login never routes
  a tool to the Nous Tool Gateway; the `nous` plan stays off without it.
- **Coding CLIs.** The image already installs them. The overlay declares the
  expected set under `_switchroom`, a top-level key Hermes ignores, so the
  setup check can report each login.

## Pinned sources

`compose.yaml` mounts the skill pack and every plugin the starter turns on,
read-only, from `vendor/`. `scripts/fetch-overlay-vendor.py` fills `vendor/` at
exactly the commits `vendor.lock.json` pins and refuses a checkout at any other
commit or with local changes:

| Entry | Commit | Licence | Provides |
| --- | --- | --- | --- |
| `hermes-fleet` | the image's revision | MIT | skill pack, `plugins/` |
| `hermes-quota-plugin` | `41fea5a9e1c57e2eae43e9b0e2b4c9f80dfd6f2a` | MIT | `quota` |
| `hermes-session-reset-policy` | `493df020496d2782d3fe15308cc3b6672c2224c4` | MIT | `session-reset-policy` |

The Fleet checkout follows the image, so the skills and Fleet plugins come
from the same release as the image you run. A source that was never fetched
mounts as an empty directory: that default is absent, the setup check reports
it, and the agent still starts.

## Logins

The Claude defaults and Linear need a file inside the agent container: the
Claude login (`$CLAUDE_CONFIG_DIR/.credentials.json`, written by `claude`
when you log in) and the Linear token file. A variable naming the place is
not a login, so the renderer turns these defaults on only when it can see the
file, and the setup check makes the same decision with the same check:

- Rendered on the host (no `--check-files`), they render off with
  `off: the Claude login was not checked; run with --check-files ...`. The
  agent still starts, with no Claude provider and no Linear plugin half on.
- After logging in inside the container, render again there with
  `--check-files` (step 7 of the quick start). A login that is missing or
  empty keeps them off with `no Claude login found in CLAUDE_CONFIG_DIR`,
  and `coding-clis.claude` uses the same check. An empty Linear token file is
  reported as `is empty`, a missing one as `does not exist`.

Voice works the same way for its sidecar: a host render cannot reach it, so
voice stays text-only until the in-container render sees it answer.

This is a render-time gate, not a start-time one, on purpose: the managed
config is a reviewed, read-only file that only changes when you render it, and
an agent with a missing login still starts cleanly.

## Secrets

Each agent reads its variables from `secrets/<agent>.env`, which compose loads
as the agent's env file. That file is the fallback, and on its own it is a
complete setup.

To use 1Password Connect instead:

1. Start Connect with `--profile onepassword` (see `compose.sidecars.yaml` and
   [docs/sidecars.md](../../docs/sidecars.md)), with the Connect server's
   `1password-credentials.json` in `secrets/`.
2. Give each agent its own Connect token: put
   `OP_CONNECT_HOST=http://onepassword-connect-api:8080` and that agent's
   `OP_CONNECT_TOKEN` in its env file. Never share a token between agents.
3. Inside the agent container, map each variable Connect should supply. Hermes
   reads these settings only from the agent's own `config.yaml`, never from the
   managed file this overlay renders, and references never go in git:

   ```bash
   hermes secrets onepassword setup --binary-path /usr/local/bin/op
   hermes secrets onepassword set PERPLEXITY_API_KEY '<1Password secret reference>'
   ```

4. List the mapped names in `_switchroom.connect_provides` under
   `secrets-connect` in `defaults.yaml`. While Connect is set, those names
   count as present for the other defaults, so the env file no longer needs
   them.

The setup check says which source is active: `secrets-connect: on` for
Connect, `secrets-connect: off: using the env file: ...` otherwise. With
`--check-files` it also requires the `op` binary and a mapping for every
listed name. It prints names, never values or references.

## Workspace ownership

Each agent has a separate named volume at `/opt/data/workspace`. Before first
boot a short-lived helper gives the empty, root-owned mount point to the agent
(default UID and GID 1000). It runs as root with only the ownership capability,
a read-only root filesystem, no network and only that workspace mounted.
It leaves populated workspaces and non-root owners alone.

If the setup check reports a workspace problem, check the mount is writable
and compare its owner with the agent's actual user. Back up existing data
before repairing a mismatched mount point. Preserve the ownership of files
inside it. Recreating the agent alone keeps the same volume.

## Quick start

The published Fleet image runs as UID and GID `1000:1000` inside the
container. Leave `HERMES_UID` and `HERMES_GID` unset in your shell and
Compose `.env` file, even if your host account uses different IDs. These
overrides can change the user that prepares the skills directory without
changing the image's runtime user. In a fresh install with `1301:1302`,
the skills helper failed before the agent started.

If a skills helper fails with a permission error, check the resolved
`user` for that service in `docker compose config`. Clear any overrides
and compare the owners of the state and workspace volumes with the image
user before retrying. Back up any existing work before correcting ownership.
Keep the agent unprivileged.

From a checkout of this repository:

```bash
# 1. Copy the overlay into your own repository.
SWITCHROOM_SOURCE="$PWD"
cp -r examples/overlay-repo ~/my-fleet-overlay

# 2. Pull the digest set in HERMES_FLEET_IMAGE before inspecting it.
docker pull "$HERMES_FLEET_IMAGE"
# Fetch the pinned sources. Use the revision of the image you run.
python3 scripts/fetch-overlay-vendor.py \
  --overlay ~/my-fleet-overlay \
  --fleet-revision "$(docker image inspect --format \
    '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$HERMES_FLEET_IMAGE")"

# 3. Write the agent's runtime env file outside git. Leave out any line you
#    do not have; that default turns itself off.
mkdir -p ~/my-fleet-overlay/secrets
cat > ~/my-fleet-overlay/secrets/ops.env <<'EOF'
CLAUDE_CONFIG_DIR=/opt/data/.claude
LINEAR_TOKEN_FILE=/opt/data/secrets/linear-token
LINEAR_VIEWER_ID=replace-with-viewer.id
LINEAR_ORGANIZATION_ID=replace-with-organization.id
HERMES_KOKORO_SIDECAR_URL=http://voice:8880/v1
HERMES_KOKORO_SIDECAR_TOKEN=replace-me
HONCHO_BASE_URL=http://honcho:8000
# Only with recipes: [perplexity-search] in defaults.yaml.
PERPLEXITY_API_KEY=replace-me
EOF

# 4. Render the agent's managed config into the file compose mounts.
#    --report prints one line per default.
python3 scripts/render-overlay-config.py \
  --fleet-config ~/my-fleet-overlay/fleet-config \
  --agent ops \
  --env-file ~/my-fleet-overlay/secrets/ops.env \
  --output ~/my-fleet-overlay/managed/ops.yaml \
  --report

# 5. Run the setup check against the rendered config.
python3 scripts/switchroom-doctor.py \
  --config ~/my-fleet-overlay/managed/ops.yaml \
  --env-file ~/my-fleet-overlay/secrets/ops.env \
  --no-process-env

# 6. Check the compose files, then start the agents and sidecars.
cd ~/my-fleet-overlay
docker compose -f compose.yaml -f compose.sidecars.yaml config -q
docker compose -f compose.yaml -f compose.sidecars.yaml up -d

# 7. Log in inside the agent (for example `claude` for the Claude login), then
#    render again inside the container, where the login and the voice
#    sidecar are visible (both compose files, so it joins the agent's sidecar
#    networks), and restart the agent. The image's own Python runs both scripts.
docker compose -f compose.yaml -f compose.sidecars.yaml run --rm --no-deps -T --entrypoint python3 \
  -v ./vendor/hermes-fleet:/opt/switchroom/fleet:ro \
  -v ./fleet-config:/opt/switchroom/fleet-config:ro \
  ops /opt/switchroom/fleet/scripts/render-overlay-config.py \
  --fleet-config /opt/switchroom/fleet-config --agent ops \
  --process-env --check-files --report > managed/ops.yaml.new \
  && mv managed/ops.yaml.new managed/ops.yaml
docker compose -f compose.yaml -f compose.sidecars.yaml up -d --force-recreate ops

# 8. Run the file checks as the agent, including a temporary workspace write.
docker compose -f compose.yaml -f compose.sidecars.yaml run --rm --no-deps -T --entrypoint python3 \
  -v ./vendor/hermes-fleet:/opt/switchroom/fleet:ro \
  -v "$SWITCHROOM_SOURCE/scripts/switchroom-doctor.py:/opt/switchroom/fleet/scripts/switchroom-doctor.py:ro" \
  ops /opt/switchroom/fleet/scripts/switchroom-doctor.py --config /etc/hermes/config.yaml --check-files
```

Step 8 uses the setup script from this checkout so the workspace check also
runs with older images. The pinned plugin sources remain unchanged. Look
for `workspace: writable` before handing the agent work.

The renderer and the setup check read YAML with PyYAML or, inside the agent
container, with the `ruamel.yaml` the Hermes image ships; they need nothing
the image lacks. They never print a value, and write `${NAME}` references
that Hermes expands at start. With `--check-files` they look at login files
only to see that a login exists. `secrets/` and `vendor/` are in `.gitignore`.

The setup check prints `<default>: on` or `<default>: off: <reason>` for every
default in the contract. Missing credentials are reported, not fatal: it exits
0. It exits 1 for a failed workspace write or a contract problem, such as a provider outside
`--granted` or disk cleanup in a deleting mode. Inside the agent container, add
`--check-files` to also require the login files, the mounted plugins, the skill
pack and the 1Password mapping. That mode adds one `coding-clis.<cli>` line per
CLI; a login file is evidence of a login, not proof that it still works.

## Ops kit (opt-in)

Not part of the default set and off until you turn each one on. Nothing in
`compose.yaml` runs them.

| Piece | Files | Turn on | Docs |
| --- | --- | --- | --- |
| Host monitors: ownership audit, memory pressure alert, storage monitor | `ops-kit/monitors.json` (every monitor `"enabled": false`), `ops-kit/systemd/`, `ops-kit/crontab.example` | install on the Docker host, set `"enabled": true`, enable a timer | [docs/monitors.md](../../docs/monitors.md) |
| Daily upstream patch test | `patches/series.json` (no patches), `ops-kit/upstream-patch-test.yml` | copy the template into `.github/workflows/` and set `SWITCHROOM_FLEET_REVISION` | [docs/upstream-patch-test.md](../../docs/upstream-patch-test.md) |
| 1Password secret-reference audit | `ops-kit/secret-reference-map.json` (synthetic), `ops-kit/secret-reference-map.schema.json` | replace the names with yours and run the audit | [docs/secret-reference-audit.md](../../docs/secret-reference-audit.md) |

All of them are report-only. Alerts go to stdout or to a webhook you name;
there is no built-in chat. The upstream patch test never pins an image or
starts a rollout, and the secret audit never resolves a reference.

## Turning a default off for one agent

One line under `defaults:` in that agent's file. `agents/worker.yaml` turns
voice off and lists the line for every other default:

```yaml
defaults:
  voice: false
```

Opting out of `model-roles` hands model selection back to the agent's own
`values` (`model.provider`, `model.default`).
