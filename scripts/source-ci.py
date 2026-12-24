#!/usr/bin/env python3
"""Small, conservative source-CI selector and fail-closed required aggregate.

PRs compare merge-base; pushes compare the exact before/after trees. Unknown
inputs run every unit module; runtime inputs and ambiguous history run
everything. Image selection is independent.
"""
import argparse
from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
LANES = ('linear', 'acp', 'origin', 'input', 'journey')
PUBLIC = ('test_public_*.py', 'test_image_scope_and_scans.py')
COMPONENTS = {
    'linear': ('test_linear_*.py', 'test_ci_linear_scenarios.py'),
    'claude': ('test_claude_*.py',),
    'sidecars': ('test_sidecar_packages.py',
                 'test_chromium_sandbox_*.py'),
    'perplexity': ('test_perplexity_provider.py',),
    'tooling': ('test_tooling_policy_hook.py',),
    'image_extras': ('test_bot_screen_stale_lock.py', 'test_keep_container_groups.py',
                     'test_container_start.py'),
}
PREFIXES = {
    'plugins/linear/': 'linear',
    'plugins/model-providers/claude-acp/': 'claude',
    'plugins/claude-account-connectors/': 'claude',
    'plugins/web/perplexity/': 'perplexity',
    # Before 'sidecars/': the receiver's tests are test_linear_receiver.py.
    'sidecars/linear-receiver/': 'linear',
    'sidecars/': 'sidecars',
    'tests/linear_': 'linear',
    'tests/fixtures/claude_': 'claude',
}
EXACT = {'scripts/claude-acp-subscription': 'claude',
         'scripts/tooling-policy-hook': 'tooling',
         'scripts/hermes-tooling': 'tooling',
         'scripts/bot-screen-stale-lock.py': 'image_extras',
         'scripts/keep-container-groups.sh': 'image_extras',
         'scripts/verify-container-start.py': 'image_extras',
         'scripts/sidecar_image_ref.py': 'sidecars'}
SELECTOR_INPUTS = {'scripts/source-ci.py', 'tests/test_source_ci_scope.py'}
# Agent instruction files are prose, but the single-instruction-file rule is enforced by a unit
# test, so a change at any of these names (including a new, deleted or retargeted symlink) selects it.
INSTRUCTION_GUARD = 'tests/test_instruction_files.py'
INSTRUCTION_NAMES = frozenset({
    'AGENTS.md', 'CLAUDE.md', 'AGENT.md', 'SWITCHROOM.md', 'GEMINI.md', 'AGENTS.override.md',
    '.cursorrules', 'copilot-instructions.md'})
# Unmapped paths the real-Agent legs read: the pinned Core, its environments, the runners and
# any shared test helper or fixture. Only these (or an unknown change set) widen runtime.
RUNTIME_INPUTS = {
    'release/agent-image-manifest.json', 'release/linear-scenario-requirements.txt',
    'tests/native-input-requirements.txt', 'scripts/read-agent-image-manifest.py',
    'scripts/run-linear-scenarios.py', 'scripts/run-linear-input-scenarios.py',
    'scripts/run-linear-origin-scenarios.py', 'scripts/check-linear-origin-guard.py',
    'scripts/run-runtime-leg.sh',
}
RUNTIME_INPUT_PREFIXES = ('tests/',)
# Defer-CI fast lane (PR only): a change made only of these Linear plugin files, existing test
# modules and prose runs units plus the real-Agent legs of the test files it touches before
# merge; main push CI runs the component's full legs, a red push is auto-reverted, and nothing
# delivers until main is green (scripts/auto-revert.py, plugin-pin-handoff.yml, fleet-image.yml).
# An explicit allowlist of existing files with no sender, permission, identity or credential
# logic. Every other plugin file (most of it is authority code) stays fully gated before merge;
# widening this list is itself a reviewed selector change.
FAST_LANE_FILES = frozenset('plugins/linear/' + name for name in (
    'acceptance.py', 'outcome.py', 'waits.py'))
# These test modules also supply fixtures to other modules. Broaden to their
# component rather than maintaining a second, fragile per-test import graph.
SHARED_TESTS = {
    'test_linear_chat_entrust_scenarios.py', 'test_linear_content_actions.py',
    'test_linear_delegate_routing_scenarios.py', 'test_linear_delegation_entry_scenarios.py',
    'test_linear_event_data_scenarios.py', 'test_linear_intake_scenarios.py',
    'test_linear_existing_work_scenarios.py', 'test_linear_isolation_scenarios.py',
    'test_linear_namespace_dispositions.py', 'test_linear_native_bridge_scenarios.py',
    'test_linear_native_input_seam.py', 'test_linear_native_delivery_seam.py',
    'test_linear_native_prompt_scenarios.py',
    'test_linear_native_frontdoor_scenarios.py', 'test_linear_origin_native.py',
    'test_linear_origin_provider_native.py', 'test_linear_plugin.py',
    'test_linear_scope_effect_scenarios.py', 'test_linear_specialist_authorization.py',
    'test_linear_status_follows_work_scenarios.py',
    'test_claude_acp_connector_hydration.py', 'test_linear_ci_wait_scenarios.py',
    'test_kokoro_voice_provider.py',
}


# The real-Agent runtime matrix, as (lane, shard). CI's `runtime` job lists exactly these legs
# (tests/test_source_ci_scope.py holds the two equal) and the Agent repository's
# fleet-integration workflow reads them from `source-ci.py legs`, so both run the same proofs
# through scripts/run-runtime-leg.sh. The origin proof (32 tests, about 2.5 min whole) is one
# leg: split three ways each slice spent as long on runner setup as on its tests, and the extra
# two runner slots per run waited behind contended hosted runners for nothing. It still ends well
# inside the slowest leg (input and kanban slices, 5 to 6 min).
RUNTIME_LEGS = (
    ('input', '1/3'), ('input', '2/3'), ('input', '3/3'),
    ('kanban', '1/3'), ('kanban', '2/3'), ('kanban', '3/3'),
    ('origin', ''),
    ('native', ''),
)
# A pin PR (release/pin-agent-<sha>) changes only these. Its runtime legs can be reused from the
# Agent repository's fleet-integration push run of the pinned revision; see find_pin_reuse.
PIN_MANIFEST = 'release/agent-image-manifest.json'
PIN_UPSTREAM = re.compile(r'^plugins/[^/]+/UPSTREAM\.json$')
AGENT_REPOSITORY = 'switchroom/hermes-agent'
FLEET_WORKFLOW = 'fleet-integration.yml'
FLEET_WORKFLOW_PATH = '.github/workflows/' + FLEET_WORKFLOW
FLEET_PASS_JOB = 'Fleet integration pass'
FLEET_SCHEMA = 'fleet-integration/v1'


def leg_name(lane, shard):
    return f'{lane} {shard}' if shard else lane


def inventory():
    return sorted(str(p.relative_to(ROOT)) for p in (ROOT / 'tests').glob('test_*.py'))


def _lanes_for(tests):
    lanes = {lane: False for lane in LANES}
    for path in tests:
        name = Path(path).name
        if fnmatch.fnmatch(name, 'test_linear_*scenarios.py'):
            lanes['linear'] = True
        if fnmatch.fnmatch(name, 'test_linear_origin*_native.py'):
            lanes['origin'] = True
        if name in {'test_claude_acp_context.py', 'test_plugin_core_imports.py', 'test_slack_threads_core_parity.py'}:
            lanes['acp'] = True
        if fnmatch.fnmatch(name, 'test_linear_native_*seam.py'):
            lanes['input'] = True
        if name in {'test_linear_native_work_journey.py', 'test_linear_worker_questions.py'}:
            lanes['journey'] = True
    return lanes


def is_runtime_input(path):
    """Positive allowlist of inputs the real-Agent legs consume outside a mapped component."""
    return path in RUNTIME_INPUTS or path.startswith(RUNTIME_INPUT_PREFIXES)


# Events whose change set is known: a push or merge queue entry diffs base..head, a PR base...head.
PR_LIKE_EVENTS = ('pull_request', 'merge_group')
RANGE_EVENTS = ('push', *PR_LIKE_EVENTS)
QUEUE_PROOF_PR = 'merge_group'


def select(paths, full=False, reason='changed paths', event='push', added=()):
    """`units_full` runs every unit module; `runtime_full` also runs every real-Agent leg.

    An unmapped path broadens units only. Runtime broadens only for a listed runtime input,
    a selector or workflow input, or an unknown change set (`full`).
    """
    available = inventory()
    tests = set()
    units_full = runtime_full = full
    for path in paths:
        if path in SELECTOR_INPUTS or path.startswith('.github/'):
            units_full = runtime_full = True
        elif path in available:
            tests.add(path)
            if Path(path).name in SHARED_TESTS:
                group = 'linear' if Path(path).name.startswith('test_linear_') else 'claude'
                tests.update(p for p in available if any(fnmatch.fnmatch(Path(p).name, pat) for pat in COMPONENTS[group]))
        elif Path(path).name in INSTRUCTION_NAMES:
            tests.add(INSTRUCTION_GUARD)
        elif path.endswith('.md') and not is_runtime_input(path):
            continue
        else:
            component = EXACT.get(path)
            for prefix, name in PREFIXES.items():
                if path.startswith(prefix):
                    component = name
                    break
            if component is not None:
                patterns = COMPONENTS[component] + PUBLIC
                tests.update(p for p in available if any(fnmatch.fnmatch(Path(p).name, pat) for pat in patterns))
            elif is_runtime_input(path):
                units_full = runtime_full = True
            else:
                units_full = True
    lanes = {lane: True for lane in LANES} if runtime_full else _lanes_for(tests)
    if any(p.startswith('plugins/') and p.endswith('.py') for p in paths):
        lanes['acp'] = True  # the Core-import guard reads every plugin against the pinned Core
    if units_full:
        tests = set(available)
    if runtime_full:
        reason = 'full: requested, uncertain or runtime input'
    elif units_full:
        reason = 'units_full: unmapped non-runtime input; real-Agent legs scoped'
    deferred = [] if full else deferrable_lanes(paths, lanes, added)
    # A merge queue entry tests what its PR tested, so it defers the same legs to main push.
    if event in PR_LIKE_EVENTS and deferred:
        lanes = {lane: lanes[lane] and lane not in deferred for lane in LANES}
        reason = 'fast lane: real-Agent legs ' + ', '.join(deferred) + ' run after merge on main push'
    return {'tests': sorted(tests), **lanes,
            'runtime': any(lanes[k] for k in LANES),
            'full': runtime_full, 'units_full': units_full, 'runtime_full': runtime_full,
            'deferred_on_pr': deferred, 'reason': reason}


def fast_lane_eligible(paths, added=()):
    """Only Linear plugin behaviour, existing test modules and prose may defer real-Agent legs.

    A test module or plugin file added (or renamed/deleted) by the change is not yet proven and
    stays gated, as does every plugin file outside FAST_LANE_FILES and everything else
    (image inputs, the agent pin, workflows, the selector, runners, helpers, other code).
    """
    available = set(inventory()) - set(added)
    def plugin(p):
        # Only an allowlisted file that already existed and still exists.
        return p in FAST_LANE_FILES and p not in added and (ROOT / p).is_file()
    def prose(p):
        return p.endswith('.md') and not is_runtime_input(p)
    return bool(paths) and any(plugin(p) for p in paths) and all(
        plugin(p) or p in available or prose(p) for p in paths)


def deferrable_lanes(paths, lanes, added=()):
    """Lanes a fast-lane PR skips: those selected only by the component, not by a touched test."""
    if not fast_lane_eligible(paths, added):
        return []
    touched = _lanes_for(p for p in paths if p in set(inventory()))
    return sorted(lane for lane in LANES if lanes[lane] and not touched[lane])


def changed_paths(repo, event, base, head, added=None):
    """None means uncertain. Renames and copies route by both paths, deletes by the old path.

    `added` (a set) collects paths that did not exist at base: additions and rename/copy targets.
    """
    if event not in RANGE_EVENTS:
        return None
    if not all(re.fullmatch(r'[0-9a-f]{40}', value or '') and value != '0' * 40 for value in (base, head)):
        return None
    # A merge queue commit sits directly on its queue base, so its own range is two-dot.
    args = [base + '...' + head] if event == 'pull_request' else [base, head]
    try:
        raw = subprocess.check_output(['git', '-C', str(repo), 'diff', '--name-status',
                                       '-z', '--find-renames', *args, '--'], stderr=subprocess.PIPE)
        fields = raw.decode('utf-8').split('\0')
        if fields.pop() != '':
            return None
        paths = []
        while fields:
            status = fields.pop(0)
            width = 2 if status[:1] in ('R', 'C') else 1
            if status[:1] not in ('A', 'M', 'D', 'T', 'R', 'C') or len(fields) < width:
                return None
            names = [fields.pop(0) for _ in range(width)]
            if not all(names):
                return None
            if added is not None and status[:1] in ('A', 'R', 'C'):
                added.add(names[-1])
            paths.extend(names)
        return paths
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        return None


def gate(plan, needs):
    if not isinstance(plan, dict) or type(plan.get('runtime')) is not bool:
        return False
    reused = plan.get('reused_from') is not None
    runtime_reused = plan.get('runtime_reused_from') is not None
    if (reused or runtime_reused) and plan['runtime']:
        return False
    if reused and runtime_reused:
        return False
    required = {'selection': True, 'source-tests': not reused, 'runtime': plan['runtime']}
    if set(needs) != set(required):
        return False
    for job, selected in required.items():
        state = needs[job].get('result')
        if state != ('success' if selected else 'skipped'):
            return False
    return True


WORKFLOW_PATH = '.github/workflows/ci.yml'
PROOF_TITLE = 'source-ci-reuse-proof'
PROOF_PATH = 'scripts/source-ci.py'
SHA_RE = r'[0-9a-f]{40}'
POSITIVE_ID = r'[1-9][0-9]*'
GITHUB_TIMESTAMP = '%Y-%m-%dT%H:%M:%SZ'


COVERAGE_RE = r'[0-9a-f]{64}'


def source_proof(plan, *, repository, pr, base, head, tested, tree, run_id, attempt, coverage=None):
    """`coverage` is given only by a queue entry that reused its PR's run: that run's own coverage."""
    if coverage is None:
        covered = {key: plan[key] for key in ('tests', 'runtime', *LANES)}
        if plan.get('runtime_reused_from') is not None:
            covered['runtime_proof'] = plan['runtime_proof']
        coverage = hashlib.sha256(json.dumps(covered, separators=(',', ':')).encode()).hexdigest()
    return {'version': 1, 'repository': repository, 'pr': pr, 'base': base, 'head': head,
            'tested': tested, 'tree': tree, 'run_id': run_id, 'attempt': attempt,
            'coverage': coverage}


def emit_queue_proof(plan):
    """Record what this successful source-checks job proved for a merge queue commit on main.

    The queue commit is the exact commit main fast-forwards to, so the proof binds that SHA, its
    tree, the queue base and this run and attempt. An entry that reused its PR's green run of the
    identical tree (find_queue_pr_reuse) records the coverage that run proved, so the main push
    reuses this queue run exactly as it reuses one that ran the tests itself.
    """
    coverage = None
    if plan.get('reused_from') is not None:
        coverage = plan.get('proved_coverage')
        if not (isinstance(coverage, str) and re.fullmatch(COVERAGE_RE, coverage)):
            return
    try:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
        group = event['merge_group']
        repository = os.environ['GITHUB_REPOSITORY']
        if group['base_ref'] != 'refs/heads/main' or not group['head_ref'].startswith('refs/heads/gh-readonly-queue/main/'):
            return
        run_id = os.environ['GITHUB_RUN_ID']
        attempt = os.environ['GITHUB_RUN_ATTEMPT']
        base, head = group['base_sha'], group['head_sha']
        tested, tree = subprocess.check_output(
            ['git', '-C', str(ROOT), 'show', '-s', '--format=%H%n%T', 'HEAD'],
            text=True, stderr=subprocess.PIPE, timeout=10,
        ).splitlines()
        if (tested != os.environ['GITHUB_SHA'] or tested != head
                or not all(isinstance(sha, str) and re.fullmatch(SHA_RE, sha) for sha in (tested, tree, base, head))
                or not all(re.fullmatch(POSITIVE_ID, value) for value in (run_id, attempt))):
            return
        proof = source_proof(plan, repository=repository, pr=QUEUE_PROOF_PR, base=base, head=head,
                             tested=tested, tree=tree, run_id=run_id, attempt=attempt, coverage=coverage)
        print(f'::notice file={PROOF_PATH},line=1,title={PROOF_TITLE}::' + json.dumps(proof, separators=(',', ':')))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'reuse: could not record merge queue source proof ({type(exc).__name__})', file=sys.stderr)


def emit_pr_proof(plan):
    """Record what this successful source-checks job proved for a same-repository PR to main."""
    if os.environ.get('GITHUB_EVENT_NAME') == 'merge_group':
        emit_queue_proof(plan)
        return
    if plan.get('reused_from'):
        return
    if os.environ.get('GITHUB_EVENT_NAME') != 'pull_request':
        return
    try:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
        pr = event['pull_request']
        repository = os.environ['GITHUB_REPOSITORY']
        if pr['base']['ref'] != 'main' or any(pr[side]['repo']['full_name'] != repository
                                             for side in ('base', 'head')):
            return
        number = str(pr['number'])
        run_id = os.environ['GITHUB_RUN_ID']
        attempt = os.environ['GITHUB_RUN_ATTEMPT']
        base, head = (pr[side]['sha'] for side in ('base', 'head'))
        tested, tree, parents = subprocess.check_output(
            ['git', '-C', str(ROOT), 'show', '-s', '--format=%H%n%T%n%P', 'HEAD'],
            text=True, stderr=subprocess.PIPE, timeout=10,
        ).splitlines()
        if (tested != os.environ['GITHUB_SHA'] or parents.split() != [base, head]
                or not all(re.fullmatch(SHA_RE, sha) for sha in (tested, tree, base, head))
                or not all(re.fullmatch(POSITIVE_ID, value) for value in (number, run_id, attempt))):
            return
        proof = source_proof(plan, repository=repository, pr=number, base=base, head=head,
                             tested=tested, tree=tree, run_id=run_id, attempt=attempt)
        print(f'::notice file={PROOF_PATH},line=1,title={PROOF_TITLE}::' + json.dumps(proof, separators=(',', ':')))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f'reuse: could not record PR source proof ({type(exc).__name__})', file=sys.stderr)


def gh_api(path):
    # Leave time within the selection job for the normal plan after a slow lookup.
    if path.endswith('/logs'):  # An Actions job log is plain text; gh refuses its colour codes unless allowed.
        return subprocess.check_output(['gh', 'api', '--allow-escape-sequences', path], text=True,
                                       encoding='utf-8', errors='replace', stderr=subprocess.PIPE, timeout=20)
    return json.loads(subprocess.check_output(['gh', 'api', path], text=True, stderr=subprocess.PIPE, timeout=20))


NOTICE_LINE = re.compile(r'^\S+ ##\[notice\](.*)$', re.M)
MAX_JOB_LOG = 8 * 1024 * 1024


def job_records(api, repository, job_id, accept):
    """JSON objects `accept` recognises among the `::notice` lines one Actions job logged.

    The Actions job log is the record transport: a fine-grained token cannot be granted Checks
    access, so nothing here reads check runs or their annotations. A notice keeps only its message
    in the log, so the caller's `accept` identifies a record by its content. Raises on an
    unreadable log.
    """
    text = api(f'repos/{repository}/actions/jobs/{job_id}/logs')
    if not isinstance(text, str) or len(text) > MAX_JOB_LOG:
        raise ValueError('unreadable GitHub Actions job log')
    records = []
    for match in NOTICE_LINE.finditer(text.lstrip('\ufeff').replace('\r\n', '\n')):
        try:
            record = json.loads(match[1])
        except ValueError:
            continue
        if isinstance(record, dict) and accept(record):
            records.append((match[1], record))
    return records


def git_out(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True, stderr=subprocess.PIPE, timeout=60).strip()


def complete_action_page(response, field):
    items = response[field]
    count = response['total_count']
    if not isinstance(items, list) or len(items) >= 100 or type(count) is not int or count != len(items):
        raise ValueError(f'incomplete GitHub Actions {field} page')
    return items


def action_job_matches(job, repository, head, run_id, attempt):
    job_id = job['id']
    api_repo = f'{os.environ.get("GITHUB_API_URL", "https://api.github.com")}/repos/{repository}'
    return (type(job_id) is int and job_id > 0
            and type(job['run_id']) is int and job['run_id'] == run_id
            and type(job['run_attempt']) is int and job['run_attempt'] == attempt
            and job['head_sha'] == head
            and job['run_url'] == f'{api_repo}/actions/runs/{run_id}'
            and job['url'] == f'{api_repo}/actions/jobs/{job_id}')


def find_queue_reuse(repository, sha, before, plan, api=gh_api, log=lambda m: print(m, file=sys.stderr), *,
                     delegated_plan=None):
    """URL of the green merge queue CI run of this exact pushed commit, else None.

    A merge queue fast-forwards main to the queue commit its CI tested, so the push SHA is that
    run's head SHA. The newest such run must be green with a single successful source-checks job
    whose one proof names this repository, the queue, base `before`, this commit and its tree, and
    the same coverage this push would select. Missing or uncertain evidence runs the normal selection.
    """
    if not all(re.fullmatch(SHA_RE, v or '') and v != '0' * 40 for v in (sha, before)):
        log('queue reuse: no exact before/after range')
        return None
    try:
        run_page = api(f'repos/{repository}/actions/workflows/ci.yml/runs'
                       f'?event=merge_group&head_sha={sha}&per_page=100')
        runs = []
        for candidate in complete_action_page(run_page, 'workflow_runs'):
            head_repository = candidate['head_repository']['full_name']
            if (candidate['repository']['full_name'] != repository
                    or not re.fullmatch(SHA_RE, candidate['head_sha'])
                    or not all(isinstance(value, str) and value for value in
                               (head_repository, candidate['path'], candidate['event'], candidate['head_branch']))):
                raise ValueError('incomplete GitHub Actions workflow run identity')
            if (candidate['head_sha'] == sha and candidate['path'] == WORKFLOW_PATH
                    and candidate['event'] == 'merge_group'
                    and candidate['head_branch'].startswith('gh-readonly-queue/main/')
                    and head_repository == repository):
                runs.append(candidate)
        if not runs:
            log(f'queue reuse: no merge queue CI run for {sha}')
            return None
        run = max(runs, key=lambda r: (datetime.strptime(r['created_at'], GITHUB_TIMESTAMP), int(r['id'])))
        if run.get('status') != 'completed' or run.get('conclusion') != 'success':
            log(f'queue reuse: newest merge queue CI run {run.get("html_url")} is {run.get("status")}/{run.get("conclusion")}')
            return None
        run_id, attempt = run['id'], run['run_attempt']
        if not all(type(value) is int and value > 0 for value in (run_id, attempt)):
            log('queue reuse: missing a valid run or attempt ID')
            return None
        job_page = api(f'repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
        jobs = complete_action_page(job_page, 'jobs')
        aggregate = [j for j in jobs if j['name'] == 'source-checks']
        if (len(aggregate) != 1 or aggregate[0].get('status') != 'completed'
                or aggregate[0].get('conclusion') != 'success'
                or not action_job_matches(aggregate[0], repository, sha, run_id, attempt)):
            log(f'queue reuse: source-checks of {run.get("html_url")} is not a single success of that run')
            return None
        proofs = job_records(api, repository, aggregate[0]['id'], lambda record: 'coverage' in record)
        if len(proofs) != 1 or len(proofs[0][0]) > 1024:
            log(f'queue reuse: no single source proof for {run.get("html_url")}')
            return None
        proof = proofs[0][1]
        tree = api(f'repos/{repository}/git/commits/{sha}')['tree']['sha']
        if not re.fullmatch(SHA_RE, tree):
            return None
        identity = dict(repository=repository, pr=QUEUE_PROOF_PR, base=before, head=sha,
                        tested=sha, tree=tree, run_id=str(run_id), attempt=str(attempt))
        if proof != source_proof(plan, **identity):
            alternate = delegated_plan() if delegated_plan is not None else None
            if alternate is None or proof != source_proof(alternate, **identity):
                log(f'queue reuse: source proof does not cover this push in {run.get("html_url")}')
                return None
        log(f'queue reuse: commit {sha} already proved by merge queue run {run.get("html_url")}')
        return run.get('html_url') or str(run_id)
    except Exception as exc:  # Any surprise in an optimisation must fall back, never fail selection.
        log(f'queue reuse: lookup failed ({type(exc).__name__}); running the normal selection')
        return None


def pr_run_proof(repository, pr, sha, before, plan, api, log, *, delegated_plan=None, label='reuse', what='push'):
    """(URL, coverage) of PR `pr`'s green CI run that proved the exact tree of commit `sha`, else None.

    `sha` is the main push commit or the merge queue commit and `before` its single parent. The
    PR head must have that same tree and contain `before`; the newest CI run of that head must be
    green, name only this PR against main, and carry one proof that it tested the merge of
    `before` and the head, with this tree and the coverage `plan` (or `delegated_plan`) selects.
    Raises on malformed API data; the callers turn that into "run the normal selection".
    """
    def say(message):
        log(f'{label}: {message}')
    if any(pr[side]['repo']['full_name'] != repository for side in ('base', 'head')):
        say(f'PR #{pr["number"]} does not have both branches in {repository}')
        return None
    head = pr['head']['sha']
    if not re.fullmatch(SHA_RE, head):
        return None
    trees = [api(f'repos/{repository}/git/commits/{c}')['tree']['sha'] for c in (sha, head)]
    if not re.fullmatch(SHA_RE, trees[0]) or trees[0] != trees[1]:
        say(f'tree of {sha} differs from PR #{pr["number"]} head {head}')
        return None
    status = api(f'repos/{repository}/compare/{before}...{head}').get('status')
    if status not in ('ahead', 'identical'):
        say(f'{before} is not an ancestor of PR head {head} ({status})')
        return None
    branch = (pr.get('head') or {}).get('ref')
    if not isinstance(branch, str) or not branch:
        return None
    run_page = api(f'repos/{repository}/actions/workflows/ci.yml/runs'
                   f'?event=pull_request&head_sha={head}&per_page=100')
    runs = []
    # A run with missing identity may be newer than the one we would otherwise reuse.
    for candidate in complete_action_page(run_page, 'workflow_runs'):
        head_repository = candidate['head_repository']['full_name']
        if (candidate['repository']['full_name'] != repository
                or not re.fullmatch(SHA_RE, candidate['head_sha'])
                or not all(isinstance(value, str) and value for value in
                           (head_repository, candidate['path'], candidate['event'], candidate['head_branch']))):
            raise ValueError('incomplete GitHub Actions workflow run identity')
        if (candidate['head_sha'] == head and candidate['path'] == WORKFLOW_PATH
                and candidate['event'] == 'pull_request' and candidate['head_branch'] == branch
                and head_repository == repository):
            runs.append(candidate)
    if not runs:
        say(f'no PR CI run for {head}')
        return None
    run = max(runs, key=lambda r: (datetime.strptime(r['created_at'], GITHUB_TIMESTAMP), int(r['id'])))
    if run.get('status') != 'completed' or run.get('conclusion') != 'success':
        say(f'newest PR CI run {run.get("html_url")} is {run.get("status")}/{run.get("conclusion")}')
        return None
    # GitHub may clear run associations after merge. If so, the branch must have exactly
    # one PR across every state, including closed PRs against other bases.
    associated = run.get('pull_requests')
    if not isinstance(associated, list):
        say(f'PR association missing for {run.get("html_url")}')
        return None
    if associated:
        if len(associated) != 1 or associated[0].get('number') != pr['number'] or (
                (associated[0].get('base') or {}).get('ref') != 'main'):
            say(f'{run.get("html_url")} does not name only PR #{pr["number"]} against main')
            return None
    else:
        branch_label = quote(f'{repository.split("/", 1)[0]}:{branch}', safe=':')
        listed = api(f'repos/{repository}/pulls?state=all&head={branch_label}&per_page=100')
        if not isinstance(listed, list) or [p.get('number') for p in listed] != [pr['number']]:
            say(f'branch {branch} is not unique to PR #{pr["number"]}')
            return None
    # The run must have tested this PR against main, not a stacked parent branch the PR was
    # later retargeted from (GitHub clears run.pull_requests once a PR merges, so read the
    # PR's own retarget events). Any retarget at or after the run's creation: no reuse.
    events = api(f'repos/{repository}/issues/{int(pr["number"])}/events?per_page=100')
    if not isinstance(events, list) or len(events) >= 100:
        say(f'cannot read every event of PR #{pr["number"]}')
        return None
    started_at = datetime.strptime(run['created_at'], GITHUB_TIMESTAMP)
    if any(datetime.strptime(e['created_at'], GITHUB_TIMESTAMP) >= started_at
           for e in events if e['event'] == 'base_ref_changed'):
        say(f'PR #{pr["number"]} was retargeted after {run.get("html_url")} started')
        return None
    run_id, attempt = run['id'], run['run_attempt']
    if not all(type(value) is int and value > 0 for value in (run_id, attempt)):
        say('missing a valid run or attempt ID')
        return None
    job_page = api(f'repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
    jobs = complete_action_page(job_page, 'jobs')
    aggregate = [j for j in jobs if j['name'] == 'source-checks']
    if (len(aggregate) != 1 or aggregate[0].get('status') != 'completed'
            or aggregate[0].get('conclusion') != 'success'):
        say(f'source-checks of {run.get("html_url")} is not a single success')
        return None
    job = aggregate[0]
    if not action_job_matches(job, repository, head, run_id, attempt):
        say('source-checks job does not match the PR run and attempt')
        return None
    # The proof is the one notice emit_pr_proof printed in that job's own Actions log.
    proofs = job_records(api, repository, job['id'], lambda record: 'coverage' in record)
    if len(proofs) != 1:
        say(f'no single source proof for {run.get("html_url")}')
        return None
    message, proof = proofs[0]
    if len(message) > 1024:
        say(f'invalid source proof in {run.get("html_url")}')
        return None
    tested = proof['tested']
    identity = dict(repository=repository, pr=str(pr['number']), base=before, head=head,
                    tested=tested, tree=trees[0], run_id=str(run_id), attempt=str(attempt))
    expected = source_proof(plan, **identity)
    if (not re.fullmatch(SHA_RE, tested) or not re.fullmatch(COVERAGE_RE, proof['coverage'])
            or dict(proof, coverage=expected['coverage']) != expected):
        say(f'source proof does not cover this {what} in {run.get("html_url")}')
        return None
    merge = api(f'repos/{repository}/git/commits/{tested}')
    if (merge['sha'] != tested or merge['tree']['sha'] != trees[0]
            or [parent['sha'] for parent in merge['parents']] != [before, head]):
        say(f'tested merge commit {tested} does not match this {what} and PR')
        return None
    if proof != expected:
        alternate = delegated_plan() if delegated_plan is not None else None
        if alternate is None or proof != source_proof(alternate, **identity):
            say(f'source proof does not cover this {what} in {run.get("html_url")}')
            return None
    say(f'tree {trees[0]} already proved by PR #{pr["number"]} run {run.get("html_url")}')
    return (run.get('html_url') or str(run['id'])), proof['coverage']


def find_reuse(repository, sha, before, plan, api=gh_api, log=lambda m: print(m, file=sys.stderr), *,
               delegated_plan=None):
    """URL of a green PR CI run that already proved this push's exact tree, else None.

    The newest run must have a successful source-checks job. Its proof must identify
    the merged PR and show that it tested this tree with the same selection against
    the exact pre-push base. A pin can instead prove its units here and its runtime
    in the independently validated Agent run and attempt. Missing or uncertain
    evidence runs the normal selection.
    """
    if not all(re.fullmatch(SHA_RE, v or '') and v != '0' * 40 for v in (sha, before)):
        log('reuse: no exact before/after range')
        return None
    try:
        candidates = api(f'repos/{repository}/commits/{sha}/pulls?per_page=100')
        if not isinstance(candidates, list) or len(candidates) >= 100:
            log(f'reuse: cannot read every PR of {sha} in one page')
            return None
        merged = [pr for pr in candidates
                  if pr['merged_at'] and pr['merge_commit_sha'] == sha and pr['base']['ref'] == 'main']
        if len(merged) != 1:
            log(f'reuse: {len(merged)} merged PRs for {sha}')
            return None
        proved = pr_run_proof(repository, merged[0], sha, before, plan, api, log, delegated_plan=delegated_plan)
        return None if proved is None else proved[0]
    except Exception as exc:  # Any surprise in an optimisation must fall back, never fail selection.
        log(f'reuse: lookup failed ({type(exc).__name__}); running the normal selection')
        return None


QUEUE_REF = re.compile(r'refs/heads/gh-readonly-queue/main/pr-([1-9][0-9]*)-([0-9a-f]{40})')
QUEUE_PR_LABEL = 'queue entry reuse'


def find_queue_pr_reuse(repository, sha, base, queue_ref, plan, api=gh_api,
                        log=lambda m: print(m, file=sys.stderr)):
    """(URL, coverage) of the green PR CI run that already proved this merge queue entry, else None.

    A queue entry squashes its PR onto the queue base. When the PR is current with that base, the
    entry's tree is the tree the PR's own CI run tested (the merge of that same base and the PR
    head), with the same workflow files and the same selection, so running it again proves nothing
    new. Every one must hold: the queue ref names main, an open PR against main and this base; the
    queue commit is a single commit on that base; and that PR's newest green run proved exactly
    this tree against exactly this base with the coverage this entry selects (pr_run_proof).
    A PR behind main, a stacked queue entry and any doubt or API error run the normal selection.
    """
    if not all(re.fullmatch(SHA_RE, v or '') and v != '0' * 40 for v in (sha, base)):
        log(f'{QUEUE_PR_LABEL}: no exact queue base and commit')
        return None
    try:
        match = QUEUE_REF.fullmatch(queue_ref or '')
        if match is None or match[2] != base:
            log(f'{QUEUE_PR_LABEL}: {queue_ref!r} is not a main queue ref on base {base}')
            return None
        number = int(match[1])
        commit = api(f'repos/{repository}/git/commits/{sha}')
        if commit['sha'] != sha or [parent['sha'] for parent in commit['parents']] != [base]:
            log(f'{QUEUE_PR_LABEL}: {sha} is not a single commit on queue base {base}')
            return None
        pr = api(f'repos/{repository}/pulls/{number}')
        if (pr['number'] != number or pr['state'] != 'open' or pr['merged_at'] is not None
                or pr['base']['ref'] != 'main'):
            log(f'{QUEUE_PR_LABEL}: PR #{number} is not an open PR against main')
            return None
        return pr_run_proof(repository, pr, sha, base, plan, api, log, label=QUEUE_PR_LABEL, what='queue entry')
    except Exception as exc:  # Any surprise in an optimisation must fall back, never fail selection.
        log(f'{QUEUE_PR_LABEL}: lookup failed ({type(exc).__name__}); running the normal selection')
        return None


def is_pin_only(paths):
    """A pin change set: the Agent manifest plus, optionally, plugin UPSTREAM.json records."""
    return bool(paths) and PIN_MANIFEST in paths and all(
        p == PIN_MANIFEST or PIN_UPSTREAM.match(p) for p in paths)


def find_pin_reuse(repo, repository, base, tested, agent_repository=AGENT_REPOSITORY, api=gh_api,
                   git=git_out, log=lambda m: print(m, file=sys.stderr)):
    """URL, ID and attempt of the Agent fleet-integration run that already proved this pin.

    `base` is the PR or push base and `tested` is the exact commit CI checked out. Every one must hold:
    tested differs from base only in pin files; the newest fleet-integration run (that workflow
    file, push event, main branch of the Agent repository itself, newest attempt) for exactly the
    pinned revision completed green with its aggregate and every RUNTIME_LEGS leg job green; its
    one result record (a notice in the aggregate job's Actions log, mirroring the
    `fleet-integration-result` artifact) names that run, that revision, this repository, and every leg a success;
    and the switchroom commit it ran is in this history with the recorded tree, and that tree is
    the base tree, or an ancestor of base whose diff to base, apart from an edit to the existing
    manifest, selects no real-Agent leg at all.
    Any doubt or API error answers None, which runs the full matrix.
    """
    if not all(re.fullmatch(SHA_RE, v or '') and v != '0' * 40 for v in (base, tested)):
        log('pin reuse: no exact base/merge commits')
        return None
    try:
        tested_paths = changed_paths(repo, 'push', base, tested)
        if not is_pin_only(tested_paths or []):
            log(f'pin reuse: merge commit changes more than pin files: {tested_paths}')
            return None
        revision = json.loads(git(repo, 'show', f'{tested}:{PIN_MANIFEST}'))['revision']
        if not (isinstance(revision, str) and re.fullmatch(SHA_RE, revision)):
            log('pin reuse: pinned revision is not an exact commit')
            return None
        run_page = api(f'repos/{agent_repository}/actions/workflows/{FLEET_WORKFLOW}/runs'
                       f'?event=push&branch=main&head_sha={revision}&per_page=100')
        runs = []
        for candidate in complete_action_page(run_page, 'workflow_runs'):
            head_repository = candidate['head_repository']['full_name']
            if (candidate['repository']['full_name'] != agent_repository
                    or not re.fullmatch(SHA_RE, candidate['head_sha'])
                    or not all(isinstance(value, str) and value for value in
                               (head_repository, candidate['path'], candidate['event'], candidate['head_branch']))):
                raise ValueError('incomplete GitHub Actions workflow run identity')
            if (candidate['head_sha'] == revision and candidate['path'] == FLEET_WORKFLOW_PATH
                    and candidate['event'] == 'push' and candidate['head_branch'] == 'main'
                    and head_repository == agent_repository):
                runs.append(candidate)
        if not runs:
            log(f'pin reuse: no fleet-integration push run for Agent {revision}')
            return None
        run = max(runs, key=lambda r: (datetime.strptime(r['created_at'], GITHUB_TIMESTAMP), int(r['id'])))
        url = run.get('html_url') or ''
        if run.get('status') != 'completed' or run.get('conclusion') != 'success':
            log(f'pin reuse: newest fleet-integration run {url} is {run.get("status")}/{run.get("conclusion")}')
            return None
        run_id, attempt = run['id'], run['run_attempt']
        if not all(type(value) is int and value > 0 for value in (run_id, attempt)):
            log('pin reuse: missing a valid run or attempt ID')
            return None
        job_page = api(f'repos/{agent_repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
        jobs = complete_action_page(job_page, 'jobs')
        want = [FLEET_PASS_JOB] + [f'fleet leg ({leg_name(*leg)})' for leg in RUNTIME_LEGS]
        proofs = {}
        for name in want:
            found = [job for job in jobs if job['name'] == name]
            if (len(found) != 1 or found[0].get('status') != 'completed' or found[0].get('conclusion') != 'success'
                    or not action_job_matches(found[0], agent_repository, revision, run_id, attempt)):
                log(f'pin reuse: job {name!r} of {url} is not a single success of the exact run and attempt')
                return None
            proofs[name] = found[0]['id']
        if len(set(proofs.values())) != len(proofs):
            log(f'pin reuse: jobs in {url} share a job ID')
            return None
        # The pass job also prints its result record (mirroring the fleet-integration-result
        # artifact) as one notice in its own Actions job log. Another repository's artifact
        # downloads do not accept this repository's workflow token; an unreadable log runs everything.
        notes = job_records(api, agent_repository, proofs[FLEET_PASS_JOB],
                            lambda record: record.get('schema') == FLEET_SCHEMA)
        if len(notes) != 1:
            log(f'pin reuse: {url} has no single result record')
            return None
        message, result = notes[0]
        if len(message) > 65536:
            raise ValueError('invalid fleet integration result record')
        if not all(type(result.get(key)) is int for key in ('run_id', 'run_attempt')):
            raise ValueError('fleet result lacks exact run identity')
        agent = api(f'repos/{agent_repository}/git/commits/{revision}')
        agent_tree = agent['tree']['sha']
        if agent['sha'] != revision or not re.fullmatch(SHA_RE, agent_tree):
            raise ValueError('invalid Agent revision or tree')
        legs = {leg_name(*leg): 'success' for leg in RUNTIME_LEGS}
        expected = {'schema': FLEET_SCHEMA, 'result': 'success', 'event': 'push', 'ref': 'refs/heads/main',
                    'agent_repository': agent_repository, 'agent_commit': revision, 'agent_tree': agent_tree,
                    'run_id': run_id, 'run_attempt': attempt, 'workflow': FLEET_WORKFLOW_PATH,
                    'switchroom_repository': repository, 'legs': legs, 'scope': 'success'}
        wrong = sorted(k for k, v in expected.items() if result.get(k) != v)
        if result.get('ran_legs') is not True:
            wrong.append('ran_legs')
        if wrong:
            log(f'pin reuse: result artifact of {url} disagrees on {wrong}')
            return None
        commit, tree = result.get('switchroom_commit'), result.get('switchroom_tree')
        if not all(isinstance(v, str) and re.fullmatch(SHA_RE, v) for v in (commit, tree)):
            log(f'pin reuse: result artifact of {url} has no exact switchroom commit and tree')
            return None
        if git(repo, 'rev-parse', '--verify', '--quiet', f'{commit}^{{tree}}') != tree:
            log(f'pin reuse: switchroom {commit} is unknown here or its tree is not {tree}')
            return None
        if git(repo, 'rev-parse', f'{base}^{{tree}}') != tree:
            # Main moved since the Agent run. Still proven only if that switchroom commit is an
            # ancestor of base and nothing since then is a real-Agent input by the same rules
            # that scope PR runtime legs (the pin PR still runs every unit module).
            if subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', commit, base],
                              capture_output=True, timeout=60).returncode != 0:
                log(f'pin reuse: switchroom {commit} of {url} is not an ancestor of base {base}')
                return None
            added = set()
            since = changed_paths(repo, 'push', commit, base, added=added)
            # An earlier pin that merged after the Agent run checked out switchroom moved the
            # manifest, which this pin PR overwrites again (the Agent run rewrote its revision too).
            # Every other path, UPSTREAM.json records included, still selects by the usual rules.
            rest = None if since is None else [p for p in since if p != PIN_MANIFEST or p in added]
            moved = select(rest or [], full=rest is None, event='push')
            if rest is None or moved['runtime'] or moved['runtime_full']:
                log(f'pin reuse: switchroom changed real-Agent inputs since {commit}: {since}')
                return None
            log(f'pin reuse: switchroom moved since {commit} only in the manifest or non-runtime paths {since}')
        log(f'pin reuse: Agent {revision} with switchroom tree {tree} already proved by {url}')
        return url or str(run_id), run_id, attempt
    except Exception as exc:  # Any uncertainty runs the complete pin suite.
        log(f'pin reuse: lookup failed ({type(exc).__name__}); running the full matrix')
        return None


def pin_reused_plan(plan, proof):
    """Units as selected; every real-Agent leg reused from the Agent repository's run."""
    url, run_id, attempt = proof
    return {**plan, **{lane: False for lane in LANES}, 'runtime': False, 'deferred_on_pr': [],
            'full': False, 'runtime_full': False, 'runtime_reused_from': url,
            'runtime_proof': f'{run_id}/{attempt}',
            'reason': 'pin: real-Agent legs reused from fleet integration ' + url + '; units run'}


def reused_plan(url, proved_coverage=None):
    """Nothing runs: `url` already proved this tree. A queue entry also carries what that run covered."""
    plan = {'tests': [], **{lane: False for lane in LANES}, 'runtime': False, 'full': False,
            'units_full': False, 'runtime_full': False, 'deferred_on_pr': [], 'reused_from': url,
            'reason': 'reused: identical tree already green in ' + url}
    if proved_coverage is not None:
        plan['proved_coverage'] = proved_coverage
    return plan


def run_units(plan):
    # Match `python -m unittest` import semantics for tests.* shared fixtures.
    sys.path.insert(0, str(ROOT))
    paths = plan['tests']
    if not isinstance(paths, list) or len(paths) != len(set(paths)) or any(p not in inventory() for p in paths):
        raise ValueError('invalid selected test inventory')
    if not paths:
        print('No source unit modules applicable; global policy checks still run.')
        return 0
    suite = unittest.TestSuite()
    for path in paths:
        print('Selected unit module: ' + path, flush=True)
        suite.addTests(unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern=Path(path).name))
    if not suite.countTestCases():
        raise ValueError('selected inventory collected zero tests')
    # Real-Agent proofs run separately with their existing non-skipping runners.
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    choose = sub.add_parser('select')
    choose.add_argument('--files', nargs='*', default=None, help='explicit paths for local routing proof')
    choose.add_argument('--added', nargs='*', default=[], help='with --files: which of them are new files')
    choose.add_argument('--event', default='push')
    choose.add_argument('--base', default='')
    choose.add_argument('--head', default='')
    choose.add_argument('--repo', type=Path, default=ROOT)
    choose.add_argument('--github-output', type=Path)
    choose.add_argument('--reuse-repository', default='',
                        help='owner/repo: look up a green PR run of the identical push tree or the '
                             'Agent fleet-integration run for a pin-only change')
    choose.add_argument('--tested', default='', help='pull_request or merge_group: the commit CI checked out')
    choose.add_argument('--queue-ref', default='',
                        help='merge_group: the queue entry ref; with --reuse-repository, reuse the green '
                             'run of its PR when that run tested the identical tree on the same base')
    choose.add_argument('--agent-repository', default=AGENT_REPOSITORY)
    sub.add_parser('legs', help='the runtime matrix as JSON, for the Agent fleet-integration workflow')
    for command in ('gate', 'units'):
        runner = sub.add_parser(command)
        runner.add_argument('--plan', required=True)
        if command == 'gate':
            runner.add_argument('--needs', required=True)
            runner.add_argument('--record-pr-proof', action='store_true')
    args = parser.parse_args()
    if args.command == 'select':
        added = set(args.added)
        paths = args.files if args.files is not None else changed_paths(args.repo, args.event, args.base, args.head, added)
        plan = select(paths or [], full=paths is None or args.event not in RANGE_EVENTS,
                      event=args.event, added=added)
        pin = args.reuse_repository and args.files is None and is_pin_only(paths or [])

        def verified_pin_plan(tested):
            proof = find_pin_reuse(args.repo, args.reuse_repository, args.base, tested, args.agent_repository)
            return pin_reused_plan(plan, proof) if proof is not None else None

        # A fast-lane PR deferred legs to this push, so its run cannot stand in for it.
        if (args.event == 'push' and args.reuse_repository and args.files is None and paths is not None
                and not plan['deferred_on_pr']):
            delegated_plan = (lambda: verified_pin_plan(args.head)) if pin else None
            reuse = (find_queue_reuse(args.reuse_repository, args.head, args.base, plan, delegated_plan=delegated_plan)
                     or find_reuse(args.reuse_repository, args.head, args.base, plan, delegated_plan=delegated_plan))
            if reuse is not None:
                plan = reused_plan(reuse)
        if args.event in PR_LIKE_EVENTS and pin:
            plan = verified_pin_plan(args.tested) or plan
        # A queue entry of a PR that is current with main is the tree its PR run already proved,
        # with the same selection (a fast-lane entry defers the same legs its PR deferred).
        if (args.event == 'merge_group' and args.reuse_repository and args.queue_ref and args.files is None
                and paths is not None and args.tested == args.head):
            proved = find_queue_pr_reuse(args.reuse_repository, args.head, args.base, args.queue_ref, plan)
            if proved is not None:
                plan = reused_plan(proved[0], proved_coverage=proved[1])
        encoded = json.dumps(plan, separators=(',', ':'))
        print(encoded)
        if args.github_output:
            with args.github_output.open('a') as stream:
                stream.write('plan=' + encoded + '\n')
                for key in (*LANES, 'runtime'):
                    stream.write(f'{key}={str(plan[key]).lower()}\n')
                stream.write(f"reused={str(plan.get('reused_from') is not None).lower()}\n")
                stream.write(f"runtime_reused={str(plan.get('runtime_reused_from') is not None).lower()}\n")
        return 0
    if args.command == 'legs':
        print(json.dumps([{'lane': lane, 'shard': shard, 'name': leg_name(lane, shard)}
                          for lane, shard in RUNTIME_LEGS], separators=(',', ':')))
        return 0
    plan = json.loads(args.plan)
    if args.command == 'units':
        return run_units(plan)
    passed = gate(plan, json.loads(args.needs))
    print('Source CI aggregate: ' + ('PASS' if passed else 'FAIL'))
    if passed and args.record_pr_proof:
        emit_pr_proof(plan)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
