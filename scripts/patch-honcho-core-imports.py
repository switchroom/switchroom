#!/usr/bin/env python3
"""Point the pinned Honcho plugin at the Agent core's current home for one name.

Nous main replaced the session store with the persistence interface and moved the
shared message rules into ``session_rules.turns``. The pinned plastic-labs plugin
(1.3.0, Honcho v3.8.0 commit f7dafc6) still imports the old location:

- ``agent.skill_commands.extract_user_instruction_from_skill_message`` now lives in
  ``session_rules.turns`` with the same signature.

Plugin 1.3.0 no longer imports ``hermes_state_common`` (the ``client.py`` title-source
repoint this script used to make), so only ``__init__.py`` is patched.

Each replacement is exact and the script fails closed when the expected line is
missing, so a plugin pin that already changed these imports stops the bake for review
instead of being patched blindly. Drop this script once upstream ships the same fix.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPLACEMENTS = {
    "__init__.py": (
        "from agent.skill_commands import extract_user_instruction_from_skill_message\n",
        "from session_rules.turns import extract_user_instruction_from_skill_message\n",
    ),
}


def patch(plugin_dir: Path) -> None:
    for name, (old, new) in REPLACEMENTS.items():
        path = plugin_dir / name
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise SystemExit(f"{path}: expected exactly one {old.strip()!r}; review the Honcho plugin pin")
        path.write_text(text.replace(old, new), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: patch-honcho-core-imports.py <honcho-plugin-dir>")
    patch(Path(sys.argv[1]))
