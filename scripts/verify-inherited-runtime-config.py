#!/usr/bin/env python3
"""Fail unless the child image kept the Agent entrypoint/cmd and starts as root like it.

The Agent image starts as root: its stage2 hook does the root-only setup, then every service drops
to hermes. The child must not set another start user (a deployment may still pin one in Compose).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys


def inspect(image: str, field: str):
    output = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{json " + field + "}}", image],
        text=True,
    ).strip()
    return json.loads(output)


# How Docker records a root start: unset, or root by name or number.
ROOT_START_USERS = ("", "root", "0", "0:0", "root:root")


def main() -> int:
    agent = os.environ.get("AGENT_IMAGE", "")
    child = os.environ.get("TEST_IMAGE", "")
    if not agent or not child:
        raise SystemExit("AGENT_IMAGE and TEST_IMAGE are required")
    for field in (".Config.User", ".Config.Entrypoint", ".Config.Cmd"):
        parent = inspect(agent, field)
        current = inspect(child, field)
        print(f"{field}: parent={parent!r} child={current!r}", flush=True)
        if field == ".Config.User":
            if (current or "") not in ROOT_START_USERS:
                raise SystemExit(f"child image must start as root like the Agent image, not as {current!r}")
            continue
        if parent != current:
            raise SystemExit(f"inherited {field} mismatch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
