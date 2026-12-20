# AGENTS.md

Instructions for humans and coding agents working in `switchroom/switchroom`.

This is the **public** Hermes Fleet distribution. It owns generic implementation, the opinionated Fleet child image, independent sidecar source, and public GHCR publication. Deployment overlays, identities, and private binaries live elsewhere.

Product decisions live in [`reference/`](reference/). Read that before changing behaviour that operators will feel.

`AGENTS.md` is the single instruction file. Beside every `AGENTS.md`, `CLAUDE.md` and `AGENT.md` are relative symlinks (target exactly `AGENTS.md`, git mode 120000); edit `AGENTS.md` only. No other instruction file (`SWITCHROOM.md`, `GEMINI.md`, `.cursorrules`, `copilot-instructions.md`, `AGENTS.override.md`) may exist. `tests/test_instruction_files.py` enforces this over `git ls-files`, and any change to an instruction file name selects it in CI. To add one: `ln -s AGENTS.md CLAUDE.md && ln -s AGENTS.md AGENT.md`.

## Where this repo sits

```text
NousResearch/hermes-agent            upstream runtime
  -> switchroom/hermes-agent         fork plus Switchroom add-ons
  -> Agent image                     pinned in release/agent-image-manifest.json
  -> switchroom/switchroom           this repo: public distro
  -> ghcr.io/switchroom/switchroom   Fleet child image, plus ghcr.io/switchroom/<sidecar>
  -> private overlay Stage A PR      .github/workflows/release-handoff.yml
  -> private candidate image and host-run rollout (outside this repo)
```

The Agent image's new home is `ghcr.io/switchroom/hermes-agent`. Until the fork publishes there, `release/agent-image-manifest.json` keeps pinning a `ghcr.io/mekenthompson/hermes-agent` digest. Deployments pin by digest, and digests published under the old `ghcr.io/mekenthompson/*` names stay valid; never delete or retag them. Publication and handoff: `docs/image-release.md`. Rollout: `docs/rollout.md`.

Old names: this repo moved from `mekenthompson/hermes-fleet`, and the fork moved from `mekenthompson/hermes-agent`, on 2026-11-18. GitHub redirects both. Never create a repository at either old name, because that breaks the redirect. `switchroom/switchroom-classic` is the archived Claude Code harness; do not build on it.

Hermes is the runtime and Switchroom is the opinionated layer on top. Do not rename `HERMES_*` variables, `hermes-<profile>` container names, or `~/.hermes` paths.

## GitHub access

The `switchroom` organization rejects fine-grained personal access tokens with a lifetime over 366 days. A long-lived token that works on other owners gets a 403 here, which is not a broken login. Use an org-approved token for `switchroom/*`. Moving a repository between owners is a web-UI action by an org owner, not something an agent can do.

## Product contract

A change ships only when **all** hold:

1. It advances a named vision outcome in `reference/vision.md` / `reference/product-spec.md`.
2. It satisfies its Job Spec, proven by that job's outcome UAT.
3. It passes every principle check in `reference/principles.md`.
4. It crosses no invariant in `reference/invariants.md`.

Else: out of scope, however clever.

Humans own the vision, principles, invariants, and ratifying the job statement. Agents consume those anchors; they never author them.

Review is a **separate fresh-process reviewer**, never the author. Unit-green, outcome UAT, and production-readiness are three gates. None implies the others. **Built, published, and deployed are different claims.**

Do not add ledgers, dashboards, confidence scores, or standalone formulation documents. Record assumptions and findings inside the spec, RFC, or post-launch review.

Do not change policy merely to make documentation agree with code. Reconcile the explanation with the intended policy.

Ceremony matches user-visible change. Not every patch is a launch. Lighter evidence does not mean optional invariants.

## Hard rules

- Pin images by immutable digest. Never teach people to run mutable tags.
- Do not add credentials, vault URIs, OAuth state, sessions, memories, logs, or live topology.
- Do not add household names, private hostnames, or real profile identities.
- Do not vendor private binaries or unpublished local CLIs. Private binaries belong in the private overlay repository, with a hashed manifest and a COPY+sha256sum install.
- Do not enable anything by default outside the reviewed default set in `contracts/plugins.json` and `reference/rfcs/default-on-distribution.md`. A default must degrade cleanly when its credential is missing, never block an agent from starting, and add no model or paid path the principal did not grant. Mark a default `shipped` only when the starter overlay actually enables it.
- Do not treat a green unittest run as publication approval. Image publication still requires the Fleet image workflow.
- Do not bounce, start, or pin live household services from this repository.

## Layout

```text
Dockerfile                 Fleet child only
compose.example.yaml       Synthetic example, not a production baseline
contracts/                 Public product boundaries
docs/                      Human docs for public behavior
examples/overlay-repo/     Placeholder overlay repository
plugins/                   Mounted plugin source; off in the bare image, reviewed defaults via the overlay
recipes/                   Opt-in Compose fragments (gated A2A, artifact publishing); off unless layered
release/                   Pinned Agent parent handoff
scripts/                   Build, compose, and verification wrappers
sidecars/                  Independent sidecar source and image workflows
tests/                     Public product and sidecar tests
reference/                 ProductOS: vision, principles, invariants, product spec, jobs
```

There is no `sidecars/` copy in the private overlay, and no private compose in this tree.

## What CI runs and how to reproduce it locally

Required checks: `source-checks` (aggregate of `selection`, `source-tests` and every `runtime (*)` leg), `preflight` (Fleet Image bake, only when image inputs change) and `history-root`. `main` merges through a merge queue (squash, one PR per merge) with strict up-to-date off: a PR that is behind `main` needs no update. The queue reports the required checks on its queue commit (`merge_group`): when the PR was current with `main`, the queue commit is the tree the PR's own green `CI` run already tested on that same base, so `source-checks` reuses that run (exact tree, base and selection, read from the run's proof; any doubt reruns everything), and a PR behind `main` is tested there in full. `preflight` there reports from scope alone and never bakes, because the PR head already passed its own preflight and main publish builds and scans its own candidate.

- **Preview the plan:** `python3 scripts/source-ci.py select --event pull_request --files $(git diff --name-only origin/main...)`. `units_full: true` means an unmapped path (every unit module, no real-Agent legs). `full: true` means a workflow or selector edit, a runtime input (agent manifest, scenario requirements, runners, `tests/` helpers) or an unknown change set: every leg runs. `deferred_on_pr` lists legs a Linear-plugin PR leaves to main push CI (fast lane: only the allowlisted non-authority plugin files in `FAST_LANE_FILES` plus existing tests; everything else in the plugin and any new file stays gated; pass new files with `--added`; a red push is auto-reverted).
- **Fast local gate** (what `source-tests` runs; use it instead of a whole `discover`, which takes 4 min and skips every real-Agent scenario): `plan=$(python3 scripts/source-ci.py select --event pull_request --files <paths>); python3 scripts/source-ci.py units --plan "$plan"; python3 scripts/verify-public-tree.py`.
- **Real-Agent legs**, only for the test files you touched (CI shards the rest):
  - Core at the pinned revision, depth 1, not a full clone: `git init agent-source && git -C agent-source fetch --depth 1 https://github.com/switchroom/hermes-agent "$(jq -r .revision release/agent-image-manifest.json)" && git -C agent-source checkout -q FETCH_HEAD`.
  - Scenario venv: `python3.14 -m venv .venv && .venv/bin/pip install --require-hashes --only-binary=:all: -r release/linear-scenario-requirements.txt` (add `-r tests/native-input-requirements.txt` for the input seam).
  - Kanban: `.venv/bin/python scripts/run-linear-scenarios.py --agent-source agent-source --pattern test_<file>.py`. Origin (one CI leg, no shard): `scripts/run-linear-origin-scenarios.py --agent-source agent-source`.
  - Input seam: `.venv/bin/python -I scripts/run-linear-input-scenarios.py --agent-source agent-source --shard 1/3` (no `--pattern`; about 4 min per shard). Its guard denies reads under your real `$HOME`, so keep `agent-source` and the venv outside it. Leave it to CI unless a seam file changed.
  - Worker journeys need Core's own environment, not the scenario venv: `(cd agent-source && python -m pm.build_env --source . --out ../journey-env --group dev --group test --extra all --ci)`, then `journey-env/bin/python scripts/run-linear-scenarios.py --agent-source agent-source --pattern test_linear_native_work_journey.py`.
- **Flakes:** known flaky real-Agent tests live only in `tests/ci-quarantine.json`; the runner retries those once with a `::warning::`. Anything else that fails twice is a bug: fix the test's race with a bounded wait-until on the condition, never product code to suit an old Core.
- **Workflow shape is tested:** edit `tests/test_source_ci_scope.py`, `tests/test_ci_linear_scenarios.py`, `tests/test_release_handoff_workflow.py` and `tests/test_image_scope_and_scans.py` together with `ci.yml`, `source-ci.py`, the runners or `fleet-image-change-scope.py`.
- **Main push CI** reuses the green merge queue run of the exact same commit (the queue fast-forwards `main` to the commit it tested), or else the PR's green run when the merged tree is identical and the PR was current with main; a nightly run covers everything. Never wait on or poll a pipeline by hand.
- **Core-import guard:** `tests/test_plugin_core_imports.py` statically reads every public plugin's `tools`, `agent`, `gateway` and `hermes_cli` imports (and imported names) and checks each resolves against the pinned Agent source, following Core's move shims. An import in a `try`/`except ImportError` may be missing only if its handler imports something that resolves or the module is in `OPTIONAL_MISSING` with a reason. It skips unless `HERMES_AGENT_SRC` points at the Core checkout, so it runs only in the `acp` real-Agent leg (any change to a `plugins/**.py` file selects that leg). Fix a failure by updating the plugin to Core's new path, never by widening `OPTIONAL_MISSING`.
- **Agent pin PRs** (only `release/agent-image-manifest.json` and `plugins/<name>/UPSTREAM.json`) reuse the real-Agent legs from the Agent repository's green `fleet-integration.yml` push run of the pinned revision when it ran this same switchroom tree (or one whose later changes select no real-Agent leg); units still run, anything else runs the full matrix. Both sides run the legs through `scripts/run-runtime-leg.sh` and the matrix in `RUNTIME_LEGS` (`scripts/source-ci.py`).

If you change the Dockerfile or anything it copies, also expect `.github/workflows/fleet-image.yml` to bake. Keep `scripts/fleet-image-change-scope.py` in sync with every `COPY` source.

## How a change reaches the fleet

Image and plugin bundle are delivered as a pair: a Fleet image holds the runtime, and plugin source is mounted beside it from a pinned bundle. They move on separate lanes.

- **Plugins** (`plugins/**`) are mounted source, not image content: merge, green main CI, then Plugin pin handoff (`plugin-pin-handoff.yml`) opens the private bundle pin PR. No image bake; do not touch the Dockerfile for a plugin fix. After the pin merges, a host bundle lane (configured in the private fleet repo, not defined here; the 30-minute per-agent restart spacing is its setting, not checkable from this repo) mounts the new bytes and restarts the agents whose plugin code changed. A merged plugin change is live only after that restart: verify mounted bytes then, not at merge.
- **Image inputs** (`scripts/fleet-image-change-scope.py`): PR preflight bake, merge, Fleet Image publish (waits on exact-SHA main CI), Release Handoff, private Stage A commit, then the private pipeline. A host auto-roller (configured in the private fleet repo; its cadence is a host setting that changes, currently a temporary speed-run mode, so read the live timer rather than trusting this line) then rolls the newest published Fleet image to the agents. It is outside this repo, so a merge reaches live agents without a manual rollout; do not start a second one. A `Candidate-Purpose: measurement` trailer keeps a candidate from auto-rolling. Rolls are batched hourly; a PR labelled `release:urgent` (here, or an Agent PR, whose pin PR inherits the label) skips only that batching once its image is published (`docs/image-release.md`, "Urgent releases").
- **Agent pins:** Bot-opened `release: pin Agent` PRs change only `release/agent-image-manifest.json` and `plugins/<name>/UPSTREAM.json`; their CI is described above. Never hand-edit `release/agent-image-manifest.json`.
- Nothing in this repository deploys or needs a human approval; the auto-roller and bundle lane are host lanes outside it. Merging is therefore a delivery decision, so hold a merge that must not reach live agents.

## Pull requests

- Small, one topic. A branch behind `main` is fine: the merge queue tests it on current `main`. Update it only to resolve a real conflict. Never force-push a shared branch.
- Merge by entering the queue: `gh pr merge <n> --auto --match-head-commit <reviewed sha>` (no method flag; the queue squashes). Bots arm the same way.
- Independent cold review before merge, by a fresh session that did not write the change. Reviewers are read-only.
- Merge only when required CI is green on the exact reviewed head.
- Before any commit, scan the diff for household names, emails, chat IDs, and profile registries. `python3 scripts/verify-public-tree.py` and `tests/test_public_product.py` catch some of it, not all.
- PRs land by squash or rebase. Do not force-push `main`.
- Do not add reviewers, do not merge on failed CI, do not publish from a PR.

## Image changes

The child must keep:

- Digest-pinned Agent parent
- A root start like the Agent image (no final `USER`), with `hermes` rebound to 1000:1000: the Agent's boot hook runs as root and every service drops to `hermes`. A start pinned by Compose `user: "1000:1000"` must keep booting (`scripts/verify-container-start.py` boots both).
- Inherited Agent entrypoint and command
- No Docker socket, no host network, no privileged mode

If you add a tool, pin it (version + sha256 or lockfile) and prove it in `fleet-image.yml` on both preflight and publish.

## Docs

Update `README.md` when the public product shape changes. Keep this file honest about the public/private split. Overlay layout and Hermes config layers: `docs/overlay-repository.md` and `examples/overlay-repo/`. Product scope and jobs live in `reference/`. `SECURITY.md` is the vulnerability path.
