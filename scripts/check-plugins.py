#!/usr/bin/env python3
"""Hold every plugin we write to Hermes' own plugin checker.

  check-plugins.py --agent-source DIR   validate and doctor each plugin against that Agent checkout
  check-plugins.py --base REV           the lists in check-plugins.json may only shrink since REV

A plugin on hermes_sdk must also pass `validate --require-sdk`, which includes what
`plugins manifest --check` compares. A new plugin must be on hermes_sdk. Use a clean Agent
checkout, never an installed Hermes: there a mounted plugin counts as shipped with core.

check-plugins.json:
  copied     other people's code, with its source. Not checked here.
  old_style  our plugins that may still use register(ctx). A converted plugin still named passes.
  sdk_gap    our plugins that need a Hermes hook hermes_sdk does not offer. Their register(ctx) may
             use only the calls in SDK_GAP_CALLS, so the list cannot carry anything else.
  imports    Hermes names a plugin may use although Hermes does not promise to keep them
             (or, on the SDK, although they are not in hermes_sdk). Unused names never fail.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LISTS = "scripts/check-plugins.json"
SDK_GAP_CALLS = frozenset({"register_platform_handler"})
NOT_SDK = re.compile(r"\S+:\d+ (\S+): only public hermes_sdk imports are allowed")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def plugin_dirs(root: Path) -> list[str]:
    """Tracked or new plugin folders. A nested checkout, such as the Agent source, is not ours."""
    files = map(Path, git(root, "ls-files", "--cached", "--others", "--exclude-standard").splitlines())
    return sorted({f.parent.as_posix() for f in files
                   if f.name in ("plugin.yaml", "plugin.yml") and f.parts[0] != "tests" and (root / f).is_file()})


def growth(base: dict, head: dict) -> list[str]:
    problems = [f"{name}: old_style may only shrink; build the plugin on hermes_sdk"
                for name in sorted(set(head["old_style"]) - set(base["old_style"]))]
    problems += [f"{name}: is our own plugin, so it cannot move to copied"
                 for name in sorted(set(head["copied"]) & set(base["old_style"]))]
    problems += [f"{name}: is in old_style, so it cannot move to sdk_gap"
                 for name in sorted(set(head.get("sdk_gap", {})) & set(base["old_style"]))]
    for name, entry in sorted(head["imports"].items()):
        # A count, so that a name Hermes moves can be replaced by its new one.
        before = len(base["imports"].get(name, {"names": []})["names"])
        if len(entry["names"]) > before:
            problems.append(f"{name}: imports may only shrink, {before} -> {len(entry['names'])}")
    return problems


def sdk_gap_problems(directory: Path) -> list[str]:
    """``register(ctx)`` of an sdk_gap plugin: only ``ctx.<call in SDK_GAP_CALLS>(...)``, ctx never passed on."""
    tree = ast.parse((directory / "__init__.py").read_text(encoding="utf-8"))
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "register"]
    if len(functions) != 1 or len(functions[0].args.args) != 1:
        return ["an sdk_gap plugin needs one top-level register(ctx)"]
    ctx = functions[0].args.args[0].arg
    allowed = {id(n.func.value) for n in ast.walk(functions[0])
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in SDK_GAP_CALLS}
    other = [n.lineno for n in ast.walk(functions[0])
             if isinstance(n, ast.Name) and n.id == ctx and id(n) not in allowed]
    return [f"__init__.py:{line} an sdk_gap register(ctx) may only call {', '.join(sorted(SDK_GAP_CALLS))}"
            for line in other]


def inspect(directory: str) -> None:
    """Child process: import one plugin with the Agent on PYTHONPATH and print what Hermes says."""
    from hermes_cli.plugin_dev import doctor_plugin
    from hermes_cli.plugin_sdk.admission import _imports, declares_sdk
    from hermes_cli.plugin_validate import validate_plugin_dir
    from hermes_cli.plugin_validate_core_override import _python_files
    from hermes_cli.plugin_validate_private_imports import private_attribute_findings, private_import_findings
    import ast

    path = Path(directory)
    sdk = (path / "__init__.py").is_file() and (declares_sdk(path) or any(
        module.partition(".")[0] == "hermes_sdk"
        for file, rel in _python_files(path)
        for _line, module, _name in _imports(ast.parse(file.read_text(encoding="utf-8-sig")), rel)))
    report = validate_plugin_dir(path, require_sdk=sdk)
    errors, names = [], {hit.split(" ", 1)[1] for hit in private_import_findings(path) + private_attribute_findings(path)}
    for check, ok, detail in report.checks:
        if not ok:
            match = NOT_SDK.fullmatch(detail) if check == "Python SDK" else None
            names.add(match[1]) if match else errors.append(f"{check}: {detail}")
    errors += [f"doctor: {f.message}" for f in doctor_plugin(directory).findings if f.level == "error"]
    print("\n" + json.dumps({"sdk": sdk, "errors": errors, "names": sorted(names)}))


def run_child(directory: Path, agent: Path) -> dict:
    # Hermes may still be writing to its home in the background when the check ends.
    with tempfile.TemporaryDirectory(prefix="check-plugins-", ignore_cleanup_errors=True) as home:
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "HERMES_HOME": home, "TMPDIR": home,
               "LANG": "C.UTF-8", "PYTHONPATH": str(agent), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            done = subprocess.run([sys.executable, __file__, "--inspect", str(directory)],
                                  cwd=home, env=env, capture_output=True, text=True, timeout=180)
            if done.returncode == 0:
                return json.loads(done.stdout.splitlines()[-1])
            reason = (done.stderr or done.stdout)[-1500:]
        except (subprocess.TimeoutExpired, ValueError, IndexError) as exc:
            reason = str(exc)
    return {"sdk": False, "errors": [f"the check did not finish: {reason}"], "names": []}


def judge(name: str, found: dict, lists: dict) -> list[str]:
    allowed = set(lists["imports"].get(name, {"names": []})["names"])
    problems = list(found["errors"])
    if not found["sdk"] and name not in lists["old_style"] and name not in lists.get("sdk_gap", {}):
        problems.append("a new plugin must be built on hermes_sdk (export plugin = Plugin(), no register(ctx))")
    problems += [f"new Hermes import outside {'hermes_sdk' if found['sdk'] else 'its public plugin API'}: {target}"
                 for target in found["names"] if target not in allowed]
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--agent-source", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--inspect", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inspect:
        inspect(args.inspect)
        return 0
    if not (args.agent_source or args.base):
        parser.error("give --agent-source, --base or both")
    lists = json.loads((args.root / LISTS).read_text(encoding="utf-8"))
    failed = False
    if args.base:
        # An unknown base is an error; a base from before this file existed has nothing to compare.
        if git(args.root, "ls-tree", "--name-only", args.base, "--", LISTS).strip():
            for problem in growth(json.loads(git(args.root, "show", f"{args.base}:{LISTS}")), lists):
                failed = True
                print(f"FAIL  {problem}")
    if args.agent_source:
        agent = args.agent_source.resolve(strict=True)
        names = [name for name in plugin_dirs(args.root) if name not in lists["copied"]]
        if not names:
            raise SystemExit("no plugins found")
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
            results = list(pool.map(lambda name: run_child(args.root.resolve() / name, agent), names))
        for name, found in zip(names, results):
            problems = judge(name, found, lists)
            if name in lists.get("sdk_gap", {}):
                problems += sdk_gap_problems(args.root / name)
            failed |= bool(problems)
            kept = f", {len(found['names'])} kept Hermes import(s): {', '.join(found['names'])}" if found["names"] else ""
            print(f"{'FAIL' if problems else 'ok  '}  {name} ({'hermes_sdk' if found['sdk'] else 'old style'}{kept})")
            for problem in problems:
                print(f"        {problem}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
