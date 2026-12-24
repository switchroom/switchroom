#!/usr/bin/env python3
"""Fail the image build when the baked Honcho plugin needs Agent core APIs that are missing.

The plugin is copied from plastic-labs/honcho and imports Agent modules at load
time (``from agent.skill_commands import ...``). If the Agent core in the parent
image does not provide a name, the memory provider would fail to import at
runtime. This check resolves every module-level absolute ``from <core module>
import <name>`` in the plugin against the core source tree by AST, without
importing anything, and exits non-zero listing each missing module or name.
Imports inside functions (lazy, optional seams) are not load-time requirements
and are ignored. Optional provider hooks the plugin defines (``on_profile_*``,
``read_config_fields``) are called by core only when present, so they need no
check here.

It also fails when the plugin's tools or their arguments change. Only
``honcho_conclude`` deletes memories, and deployments that ask a person first
match on its name and arguments in ``approvals.tools``. After a rename, or with
a second tool that deletes, such a rule matches nothing and deletions go through
unasked.
"""
from __future__ import annotations

import ast
import runpy
import sys
from pathlib import Path

CORE_ROOTS = ("agent", "hermes_cli", "tools", "hermes_constants", "hermes_state_common")

# Every tool of plugin 1.3.3 with its arguments. Before changing this list, check that the
# ``approvals.tools`` rules still match every way to delete a memory.
TOOLS = {
    "honcho_chat": {"query", "reasoning_level", "scope", "workspace"},
    "honcho_search": {"max_tokens", "peer", "query"},
    "honcho_profile": {"card", "peer"},
    "honcho_conclude": {"conclusion", "delete_ids", "list", "peer", "query"},
}
# 1.3.2, the version to roll back to, differs only in this argument.
TOOLS_1_3_2 = TOOLS | {"honcho_conclude": {"conclusion", "delete_id", "list", "peer", "query"}}


def _module_file(core: Path, module: str) -> Path | None:
    base = core.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _defined_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
    return names


def find_missing(plugin: Path, core: Path) -> list[str]:
    missing: list[str] = []
    for source in sorted(plugin.glob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in tree.body:
            if not (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module):
                continue
            if node.module.split(".")[0] not in CORE_ROOTS:
                continue
            target = _module_file(core, node.module)
            if target is None:
                missing.append(f"{source.name}:{node.lineno} module {node.module} not found in core")
                continue
            defined = _defined_names(target)
            missing.extend(
                f"{source.name}:{node.lineno} {node.module}.{alias.name} not defined in core"
                for alias in node.names
                if alias.name not in defined and alias.name != "*"
            )
    return missing


def tool_problems(plugin: Path) -> list[str]:
    """How the baked plugin's tools differ from the reviewed ones; empty when they do not."""
    provider = ast.parse((plugin / "__init__.py").read_text(encoding="utf-8"))
    returned = {ast.unparse(node.value) for function in ast.walk(provider)
                if isinstance(function, ast.FunctionDef) and function.name == "get_tool_schemas"
                for node in ast.walk(function) if isinstance(node, ast.Return) and node.value}
    if returned != {"[]", "list(ALL_TOOL_SCHEMAS)"}:
        return [f"get_tool_schemas() no longer returns just ALL_TOOL_SCHEMAS: {sorted(returned)}"]
    schemas = runpy.run_path(str(plugin / "tool_schemas.py"))["ALL_TOOL_SCHEMAS"]
    found = {schema["name"]: set(schema["parameters"]["properties"]) for schema in schemas}
    if found in (TOOLS, TOOLS_1_3_2):
        return []
    return [f"{name}: {sorted(found[name]) if name in found else 'missing'}, "
            f"reviewed: {sorted(TOOLS[name]) if name in TOOLS else 'no such tool'}"
            for name in sorted(found.keys() | TOOLS.keys()) if found.get(name) != TOOLS.get(name)]


def main(argv: list[str]) -> int:
    plugin = Path(argv[1] if len(argv) > 1 else "/opt/hermes/plugins/memory/honcho")
    core = Path(argv[2] if len(argv) > 2 else "/opt/hermes")
    if not plugin.is_dir() or not core.is_dir():
        print(f"honcho plugin core-seam check: missing directory {plugin} or {core}", file=sys.stderr)
        return 2
    missing = find_missing(plugin, core)
    if missing:
        print("honcho plugin requires Agent core APIs that are missing; review the plugin pin or the core pin:", file=sys.stderr)
        for line in missing:
            print(f"  {line}", file=sys.stderr)
        return 1
    changed = tool_problems(plugin)
    if changed:
        print("honcho plugin tools changed; an approvals.tools rule that asks before a memory is deleted may no longer "
              "match. Review the rules, then update TOOLS:", file=sys.stderr)
        for line in changed:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("honcho plugin core seams: all module-level Agent imports resolve; tools and arguments as reviewed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
