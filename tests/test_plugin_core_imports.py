"""Every Core import a public plugin makes must resolve against the pinned Agent source.

Core moves modules between releases (tools.interrupt folded into tools.context). A plugin
that still imports the old path fails at call time, and some plugins turn that into a quiet
``no_execution`` instead of an error. This reads the plugin sources statically and checks each
import of a package in CORE_PACKAGES (and each imported name) against the
Core checkout the real-Agent lane supplies in HERMES_AGENT_SRC.

An import inside a ``try`` with an ImportError handler is an optional path: it may be missing,
but only when the handler imports a module that does resolve, or the module is listed in
OPTIONAL_MISSING with the reason it degrades cleanly.
"""
from __future__ import annotations

import ast
import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = os.environ.get("HERMES_AGENT_SRC", "")
CORE_PACKAGES = ("tools", "agent", "gateway", "hermes_cli", "hermes_sdk", "hermes_constants", "hermes_yaml",
                 "bots", "browser", "cron", "model_tools", "persistence", "speech")

SHIM = re.compile(r"moved to ``([\w.]+)``")

# Modules a plugin may import when present and must survive without.
OPTIONAL_MISSING: set[str] = set()


def module_file(core: Path, dotted: str, _depth: int = 0) -> Path | None:
    """The file that provides ``dotted``, following Core's generated move shims.

    A shim package (``tools/environments/__init__.py``: "moved to ``terminal_backends``") also
    serves its old submodules, so ``tools.environments.local_env_policy`` is the moved package's
    ``local_env_policy``.
    """
    parts = dotted.split(".")
    base = core.joinpath(*parts)
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            moved = SHIM.search(candidate.read_text(encoding="utf-8")[:300])
            if moved and _depth < 4:
                return module_file(core, moved.group(1), _depth + 1)
            return candidate
    for cut in range(len(parts) - 1, 0, -1):
        package = core.joinpath(*parts[:cut], "__init__.py")
        if package.is_file():
            moved = SHIM.search(package.read_text(encoding="utf-8")[:300])
            if moved and _depth < 4:
                return module_file(core, ".".join([moved.group(1), *parts[cut:]]), _depth + 1)
    return None


def defined_names(path: Path) -> set[str] | None:
    """Top-level names a module binds, or None when it cannot be known statically."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    names: set[str] = set()
    for node in tree.body:
        for sub in ast.walk(node) if isinstance(node, (ast.If, ast.Try)) else (node,):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(sub.name)
            elif isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
                for target in targets:
                    names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                for alias in sub.names:
                    if alias.name == "*":
                        return None
                    names.add((alias.asname or alias.name).split(".")[0])
        if isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
            return None
    return names


def catches_import_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return handler.type is None or any(
        isinstance(k, ast.Name) and k.id in ("ImportError", "ModuleNotFoundError", "Exception")
        for k in kinds)


def core_imports(tree: ast.AST):
    """Yield (module, names, line, optional, fallbacks) for each Core import."""
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def fallback_modules(node: ast.AST) -> list[str]:
        cur = node
        while cur in parents:
            parent = parents[cur]
            if isinstance(parent, ast.Try) and cur in parent.body and any(
                    catches_import_error(h) for h in parent.handlers):
                found = []
                for handler in parent.handlers:
                    for sub in ast.walk(handler):
                        if isinstance(sub, ast.ImportFrom) and sub.module:
                            found.append(sub.module)
                        elif isinstance(sub, ast.Import):
                            found.extend(a.name for a in sub.names)
                return found
            cur = parent
        return []

    def optional(node: ast.AST) -> bool:
        cur = node
        while cur in parents:
            parent = parents[cur]
            if isinstance(parent, ast.Try) and cur in parent.body and any(
                    catches_import_error(h) for h in parent.handlers):
                return True
            cur = parent
        return False

    def in_import_handler(node: ast.AST) -> bool:
        # The legacy path inside the handler is the fallback, not a requirement.
        cur = node
        while cur in parents:
            cur = parents[cur]
            if isinstance(cur, ast.ExceptHandler) and catches_import_error(cur):
                return True
        return False

    for node in ast.walk(tree):
        if in_import_handler(node):
            continue
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] in CORE_PACKAGES:
                yield (node.module, [a.name for a in node.names], node.lineno,
                       optional(node), fallback_modules(node), True)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in CORE_PACKAGES:
                    yield (alias.name, [], node.lineno, optional(node), fallback_modules(node), False)


@unittest.skipUnless(SOURCE, "real Agent source is supplied by the integration lane")
class PluginCoreImportTests(unittest.TestCase):
    def check_tree(self, plugins: Path, label: str) -> int:
        core = Path(SOURCE)
        checked = 0
        problems: list[str] = []
        for path in sorted(plugins.rglob("*.py")):
            if "tests" in path.relative_to(plugins).parts:
                continue
            rel = path.relative_to(plugins.parent)
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
            for module, names, line, optional, fallbacks, from_form in core_imports(tree):
                checked += 1
                where = f"{label}{rel}:{line}"
                target = module_file(core, module)
                if target is None:
                    if not optional:
                        problems.append(f"{where}: {module} does not exist in Core")
                    elif module not in OPTIONAL_MISSING and not any(
                            module_file(core, f) for f in fallbacks
                            if f.split(".")[0] in CORE_PACKAGES):
                        problems.append(f"{where}: optional {module} is missing and no fallback import resolves")
                    continue
                if not from_form:
                    continue
                known = defined_names(target)
                for name in names:
                    if known is None or name in known or module_file(core, f"{module}.{name}"):
                        continue
                    if optional:
                        continue
                    problems.append(f"{where}: {module} has no {name}")
        self.assertEqual(problems, [])
        return checked

    def test_public_plugin_core_imports_resolve(self):
        self.assertGreater(self.check_tree(ROOT / "plugins", ""), 50)

    def test_guard_catches_a_removed_module_and_a_missing_name(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plugins = Path(tmp) / "plugins" / "demo"
            plugins.mkdir(parents=True)
            (plugins / "gone.py").write_text("from tools.interrupt import acting_for_tid\n")
            (plugins / "renamed.py").write_text("from tools.context import no_such_name\n")
            (plugins / "fine.py").write_text(
                "try:\n    from tools.context import acting_for_tid\n"
                "except ImportError:\n    from tools.interrupt import acting_for_tid\n")
            with self.assertRaises(AssertionError) as caught:
                self.check_tree(Path(tmp) / "plugins", "")
        text = str(caught.exception)
        self.assertIn("gone.py:1: tools.interrupt does not exist", text)
        self.assertIn("renamed.py:1: tools.context has no no_such_name", text)
        self.assertNotIn("fine.py", text)

    def test_a_shim_package_serves_its_old_submodules(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            core = Path(tmp)
            (core / "tools" / "environments").mkdir(parents=True)
            (core / "terminal_backends").mkdir()
            (core / "tools" / "environments" / "__init__.py").write_text(
                'try:  # Generated shim\n    """``tools.environments`` moved to ``terminal_backends``."""\nfinally:\n    pass\n')
            (core / "terminal_backends" / "local_env_policy.py").write_text("X = 1\n")
            self.assertEqual(module_file(core, "tools.environments.local_env_policy"),
                             core / "terminal_backends" / "local_env_policy.py")
            self.assertIsNone(module_file(core, "tools.environments.gone"))


DIRECTSDK_PROFILE = ROOT / "plugins" / "claude-subscription-directsdk" / "__init__.py"


def declared_cache_spec_value(plugin_init: Path) -> str | None:
    """The value of the plugin's ``profile.prompt_cache_spec = '<spec>'`` assignment, or None when it has none."""
    for node in ast.walk(ast.parse(plugin_init.read_text(encoding="utf-8-sig"))):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(target := node.targets[0], ast.Attribute) and target.attr == "prompt_cache_spec"
                and isinstance(target.value, ast.Name) and target.value.id == "profile"
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            return node.value.value
    return None


def cache_spec_seam_problems(core: Path, spec: str) -> list[str]:
    """Why Core would ignore a provider profile's ``prompt_cache_spec = spec``; empty when Core reads it.

    The declaration is a plain attribute, so a Core without the seam drops it silently: the route then stays on the
    OpenAI-spec clock (a read renews an assumed 30 minutes) and its ``process://`` URL reads as a local host whose
    cache never goes cold. That silence is why the pin is checked here instead of at run time.
    """
    problems: list[str] = []
    base = core / "providers" / "base.py"
    fields = {node.target.id for node in ast.walk(ast.parse(base.read_text(encoding="utf-8-sig")))
              if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)} if base.is_file() else set()
    if "prompt_cache_spec" not in fields:
        problems.append("providers/base.py: ProviderProfile has no prompt_cache_spec field")
    caching = module_file(core, "agent.prompt_caching")
    tree = ast.parse(caching.read_text(encoding="utf-8-sig")) if caching else ast.Module(body=[], type_ignores=[])
    if not any(isinstance(node, ast.FunctionDef) and node.name == "declared_cache_spec" for node in tree.body):
        problems.append("agent.prompt_caching has no declared_cache_spec")
    accepted = next((node.value for node in tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "_CACHE_SPECS" for t in node.targets)), None)
    values = {e.value for e in getattr(accepted, "elts", []) if isinstance(e, ast.Constant)}
    if spec not in values:
        problems.append(f"agent.prompt_caching._CACHE_SPECS does not accept {spec!r}")
    clock = module_file(core, "agent.prompt_cache_clock")
    reads = clock is not None and any(
        isinstance(node, ast.ImportFrom) and node.module == "agent.prompt_caching"
        and any(alias.name == "declared_cache_spec" for alias in node.names)
        for node in ast.walk(ast.parse(clock.read_text(encoding="utf-8-sig"))))
    if not reads:
        problems.append("agent.prompt_cache_clock does not read declared_cache_spec")
    return problems


class DeclaredCacheSpecTests(unittest.TestCase):
    """The DirectSDK profile declares the cache rules its route follows, and the pinned Core reads the declaration."""

    def test_the_vendored_profile_declares_the_anthropic_spec(self):
        self.assertEqual(declared_cache_spec_value(DIRECTSDK_PROFILE), "anthropic_spec")

    @unittest.skipUnless(SOURCE, "real Agent source is supplied by the integration lane")
    def test_the_pinned_core_reads_the_declaration(self):
        self.assertEqual(cache_spec_seam_problems(Path(SOURCE), declared_cache_spec_value(DIRECTSDK_PROFILE)), [])

    def test_guard_catches_a_core_without_the_seam(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            core = Path(tmp)
            for package in ("providers", "agent"):
                (core / package).mkdir()
            (core / "providers" / "base.py").write_text("class ProviderProfile:\n    prompt_cache_max_ttl: str | None = None\n")
            (core / "agent" / "prompt_caching.py").write_text("_CACHE_SPECS = ('openai_spec',)\n")
            (core / "agent" / "prompt_cache_clock.py").write_text("from agent.prompt_caching import TTL_SECONDS\n")
            self.assertEqual(cache_spec_seam_problems(core, "anthropic_spec"), [
                "providers/base.py: ProviderProfile has no prompt_cache_spec field",
                "agent.prompt_caching has no declared_cache_spec",
                "agent.prompt_caching._CACHE_SPECS does not accept 'anthropic_spec'",
                "agent.prompt_cache_clock does not read declared_cache_spec",
            ])
            (core / "providers" / "base.py").write_text("class ProviderProfile:\n    prompt_cache_spec: str | None = None\n")
            (core / "agent" / "prompt_caching.py").write_text(
                "_CACHE_SPECS = ('anthropic_spec', 'openai_spec')\n\n\ndef declared_cache_spec(provider, base_url=''):\n    return None\n")
            (core / "agent" / "prompt_cache_clock.py").write_text(
                "from agent.prompt_caching import TTL_SECONDS, declared_cache_spec\n")
            self.assertEqual(cache_spec_seam_problems(core, "anthropic_spec"), [])


DIRECTSDK = ROOT / "plugins" / "claude-subscription-directsdk"
SCRUB_PROBE = r"""
import importlib.util, json, logging, sys
core, plugin = sys.argv[1:3]
sys.path[:0] = [core, plugin]
warnings = []
class Record(logging.Handler):
    def emit(self, record):
        warnings.append(record.getMessage())
logging.getLogger().addHandler(Record(logging.WARNING))
spec = importlib.util.spec_from_file_location("directsdk_setup_scrub_probe", plugin + "/directsdk_setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)
env = {"GITHUB_TOKEN": "s", "OPENAI_API_KEY": "s", "TELEGRAM_BOT_TOKEN": "s", "SLACK_BOT_TOKEN": "s",
       "HERMES_CUSTOM_EXAMPLE_API_KEY": "s", "PATH": "/usr/bin", "LANG": "C.UTF-8"}
print(json.dumps({"env": sorted(setup.scrub_hermes_internal_env(env)), "warnings": warnings,
                  "unavailable": setup._scrub_unavailable_logged}))
"""


class DirectSDKScrubOnPinnedCoreTests(unittest.TestCase):
    """The vendored plugin's child-env scrub is live on the pinned Core, not quietly off.

    ``scrub_hermes_internal_env`` imports Core's spawn policy from ``tools.environments.local_env_policy``
    (upstream bytes; Core's move shim serves it from ``terminal_backends``). If that import ever fails, the plugin
    logs one warning and hands Hermes' whole environment to every Claude Code child, so this runs the real import
    against the pinned Core and fails loudly instead.
    """

    @unittest.skipUnless(SOURCE, "real Agent source is supplied by the integration lane")
    def test_the_pinned_core_scrub_strips_hermes_credentials(self):
        import json
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-I", "-c", SCRUB_PROBE, str(Path(SOURCE).resolve()), str(DIRECTSDK)],
                                capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        probe = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertFalse(probe["unavailable"], probe["warnings"])
        self.assertEqual(probe["warnings"], [])
        self.assertEqual(probe["env"], ["LANG", "PATH"])


if __name__ == "__main__":
    unittest.main()
