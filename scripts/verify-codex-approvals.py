#!/usr/bin/env python3
"""Fail the image build when the bundled Codex would let a model approve its own escalations.

Codex 0.180.0 made `auto_review` the default approvals reviewer for workspace-write sessions on the
OpenAI provider: a model, not a person, then decides whether a command may leave the sandbox.
/etc/codex/config.toml sets the reviewer to `user`, which `codex exec` answers by refusing. This check
asks the real binary what a workspace-write thread resolves to: no login, no network, no model call.

Usage: verify-codex-approvals.py [codex executable]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

TIMEOUT_SECONDS = 60.0


def resolved_thread(codex: str, timeout: float = TIMEOUT_SECONDS) -> dict:
    """The settings Codex reports for a new workspace-write thread with an empty user config."""
    with tempfile.TemporaryDirectory() as tmp:
        home, cwd = Path(tmp, "codex-home"), Path(tmp, "work")
        home.mkdir()
        cwd.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "OPENAI_"))}
        process = subprocess.Popen(
            [codex, "-c", 'sandbox_mode="workspace-write"', "app-server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=cwd,
            env={**env, "HOME": tmp, "CODEX_HOME": str(home)},
        )
        assert process.stdin is not None and process.stdout is not None
        timer = threading.Timer(timeout, process.kill)
        timer.start()
        try:
            for message in (
                {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "fleet-image-check", "version": "1"}}},
                {"method": "initialized"},
                {"id": 2, "method": "thread/start", "params": {"cwd": str(cwd)}},
            ):
                process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                try:
                    reply = json.loads(line)
                except ValueError:
                    continue
                if isinstance(reply, dict) and reply.get("id") == 2:
                    if not isinstance(reply.get("result"), dict):
                        raise RuntimeError(f"codex refused to start a thread: {reply.get('error')}")
                    return reply["result"]
        except BrokenPipeError:
            pass
        finally:
            timer.cancel()
            process.kill()
            process.communicate()
    raise RuntimeError("codex app-server ended without answering thread/start")


def problem(thread: dict) -> str | None:
    sandbox = thread.get("sandbox")
    kind = sandbox.get("type") if isinstance(sandbox, dict) else sandbox
    if kind != "workspaceWrite":
        return f"the check did not get a workspace-write thread (sandbox {kind!r})"
    if thread.get("approvalsReviewer") != "user":
        return (f"a workspace-write session resolves to approvals reviewer {thread.get('approvalsReviewer')!r}, not 'user'; "
                "review /etc/codex/config.toml (docker/codex/config.toml) against this Codex release")
    return None


def main(argv: list[str]) -> int:
    codex = argv[1] if len(argv) > 1 else "/usr/local/bin/codex"
    try:
        found = problem(resolved_thread(codex))
    except (OSError, RuntimeError) as exc:
        found = str(exc)
    if found:
        print(f"verify-codex-approvals: {found}", file=sys.stderr)
        return 1
    print("verify-codex-approvals: workspace-write escalations are never approved by a model")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
