#!/usr/bin/env python3
"""Fail the image checks when the bundled Claude Code has a built-in tool that the claude-acp deny list lacks.

The deny list is the only barrier for some built-in tools: Claude Code runs them without a permission
request, so the provider's permission handler never sees them. This starts the real binary the way
claude-agent-acp does, reads the tool list it reports, and compares it with the list in client.py: no
login, no network, no model call. A tool that Anthropic switches on per account does not show here.

Usage: verify-claude-native-tools.py CLIENT_PY [claude executable]
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from typing import Any

TIMEOUT_SECONDS = 60.0


def load_client(path: str) -> Any:
    spec = importlib.util.spec_from_file_location("claude_acp_tool_review", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reported_tools(claude: str, deny: list[str], timeout: float = TIMEOUT_SECONDS) -> set[str]:
    """The tools a new session starts with. The prompt goes nowhere: the API address is a closed local port."""
    with tempfile.TemporaryDirectory() as home:
        env = {"HOME": home, "CLAUDE_CONFIG_DIR": home, "PATH": os.environ.get("PATH", ""), "DISABLE_AUTOUPDATER": "1",
               "CLAUDE_CODE_ENTRYPOINT": "sdk-ts", "ANTHROPIC_API_KEY": "not-a-key", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9"}
        process = subprocess.Popen(
            [claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--permission-prompt-tool", "stdio", "--permission-mode", "default",
             *(["--disallowedTools", ",".join(deny)] if deny else [])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=home, env=env)
        assert process.stdin is not None and process.stdout is not None
        timer = threading.Timer(timeout, process.kill)
        timer.start()
        try:
            process.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": "tool list"}}) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and (message.get("type"), message.get("subtype")) == ("system", "init"):
                    return set(message["tools"])
        except BrokenPipeError:
            pass
        finally:
            timer.cancel()
            process.kill()
            process.communicate()
    raise RuntimeError("Claude Code ended without reporting its tools")


def problem(everything: set[str], left: set[str], deny: set[str], kept: set[str]) -> str | None:
    if "Bash" not in everything:
        return f"the check did not get Claude Code's full tool list: {sorted(everything)}"
    if unknown := sorted(everything - deny - kept):
        return f"built-in tools missing from _NATIVE_TOOL_DENY: {', '.join(unknown)}"
    if left != kept:
        return f"with the deny list a session must keep only {sorted(kept)}, but it has {sorted(left)}"
    return None


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        client = load_client(argv[1])
        claude = argv[2] if len(argv) == 3 else str(client._CLAUDE_CODE_EXECUTABLE)
        deny = list(client._NATIVE_TOOL_DENY)
        everything = reported_tools(claude, [])
        found = problem(everything, reported_tools(claude, deny), set(deny), set(client._DISCOVERY_TOOLS))
    except (OSError, RuntimeError, KeyError, TypeError) as exc:
        found = f"{type(exc).__name__}: {exc}"
    if found:
        print(f"verify-claude-native-tools: {found}", file=sys.stderr)
        return 1
    print(f"verify-claude-native-tools: all {len(everything)} built-in tools are denied or reviewed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
