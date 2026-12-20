#!/usr/bin/env python3
"""Boot the candidate image through its real entrypoint, both ways a deployment may start it.

Runs on the CI runner against TEST_IMAGE, with no network:

* root start, the image default and what the Agent image does: the stage2 hook runs as root, then the
  command runs as hermes (1000:1000) with the hermes home, a group given to the container
  (`--group-add`) still held after the privilege drop, and nothing in the data directory left owned
  by another user. The boot log has none of the lines a start that cannot drop privileges prints.
* pinned start, for a deployment that sets Compose `user: "1000:1000"`: the container still boots
  and runs the command as hermes with the group.

Both run under `no-new-privileges`, which deployments set: the drop uses setuid/setgid system calls,
not a setuid binary, so it must keep working there.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Callable, Sequence

RUNTIME_UID = 1000
RUNTIME_GID = 1000
RUNTIME_HOME = "/opt/data"
# A GID no group in the image has: it reaches the agent only if the image keeps container groups.
EXTRA_GID = 4242
MARK = "CONTAINER-START-PROBE "
BOOT_TIMEOUT_SECONDS = 600

# Runs inside the container as whatever the entrypoint hands the command to.
PROBE = f"""
import json, os, pwd
home = os.environ.get("HERMES_HOME", "/opt/data")
strays = []
for root, dirs, files in os.walk(home):
    for name in dirs + files:
        path = os.path.join(root, name)
        st = os.lstat(path)
        if st.st_uid != os.getuid():
            strays.append(f"{{path}} ({{st.st_uid}}:{{st.st_gid}})")
print({MARK!r} + json.dumps({{
    "uid": os.getuid(), "gid": os.getgid(), "groups": sorted(os.getgroups()),
    "home": os.environ.get("HOME"), "passwd_home": pwd.getpwuid(os.getuid()).pw_dir,
    "strays": strays[:5],
}}), flush=True)
"""

# Printed by a start that could not drop privileges, or by the boot step for a pinned user.
ROOT_START_FORBIDDEN = (
    "s6-applyuidgid: fatal",
    "could not determine the config backend",
    "[nonroot-boot-setup]",
)
GROUP_KEPT_LINE = f"[container-groups] hermes keeps group container-{EXTRA_GID} (GID {EXTRA_GID})"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def docker_argv(image: str, *, pinned: bool) -> list[str]:
    argv = ["docker", "run", "--rm", "--network", "none", "--security-opt", "no-new-privileges",
            "--group-add", str(EXTRA_GID)]
    if pinned:
        argv += ["--user", f"{RUNTIME_UID}:{RUNTIME_GID}"]
    return [*argv, image, "python3", "-c", PROBE]


def read_probe(output: str) -> dict:
    lines = [line for line in output.splitlines() if line.startswith(MARK)]
    if len(lines) != 1:
        raise ValueError(f"expected one probe line, found {len(lines)}")
    return json.loads(lines[0][len(MARK):])


def identity_problems(probe: dict) -> list[str]:
    problems = []
    if (probe.get("uid"), probe.get("gid")) != (RUNTIME_UID, RUNTIME_GID):
        problems.append(f"command ran as {probe.get('uid')}:{probe.get('gid')}, "
                        f"expected {RUNTIME_UID}:{RUNTIME_GID}")
    if EXTRA_GID not in (probe.get("groups") or []):
        problems.append(f"group {EXTRA_GID} given to the container did not reach the command "
                        f"(groups {probe.get('groups')})")
    if probe.get("home") != RUNTIME_HOME or probe.get("passwd_home") != RUNTIME_HOME:
        problems.append(f"HOME is {probe.get('home')!r} (passwd {probe.get('passwd_home')!r}), "
                        f"expected {RUNTIME_HOME}")
    if probe.get("strays"):
        problems.append("the data directory holds entries the agent does not own: "
                        + ", ".join(probe["strays"]))
    return problems


def check_start(output: str, returncode: int, *, pinned: bool) -> list[str]:
    """Every problem with one boot; an empty list is a pass."""
    if returncode != 0:
        return [f"container exited {returncode}"]
    try:
        probe = read_probe(output)
    except (ValueError, json.JSONDecodeError) as exc:
        return [f"no usable probe result: {exc}"]
    problems = identity_problems(probe)
    if pinned:
        if "[container-groups]" in output:
            problems.append("the group step acted on a start that drops no privileges")
        return problems
    problems += [f"boot log has {line!r}" for line in ROOT_START_FORBIDDEN if line in output]
    if GROUP_KEPT_LINE not in output:
        problems.append("boot log does not show the container group being kept for hermes")
    if "preinit: info: container permissions: uid=0 (root)" not in output:
        problems.append("the image's default start is not root")
    return problems


def run_docker(argv: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(argv), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=BOOT_TIMEOUT_SECONDS, check=False)


def verify(image: str, run: Runner = run_docker) -> list[str]:
    failures = []
    for label, pinned in (("root start (image default)", False), ('pinned start (--user 1000:1000)', True)):
        result = run(docker_argv(image, pinned=pinned))
        problems = check_start(result.stdout or "", result.returncode, pinned=pinned)
        print(f"verify-container-start: {label}: {'OK' if not problems else 'FAIL'}", flush=True)
        if problems:
            failures += [f"{label}: {problem}" for problem in problems]
            print((result.stdout or "")[-6000:], flush=True)
    return failures


def main() -> int:
    image = os.environ.get("TEST_IMAGE", "")
    if not image:
        raise SystemExit("TEST_IMAGE is required")
    failures = verify(image)
    for failure in failures:
        print(f"verify-container-start: FAIL: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
