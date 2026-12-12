"""kanban-worker-priority: the on_kanban_worker_spawned renice, driven against a stand-in config."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kanban-worker-priority"
CONTRACT = ROOT / "contracts" / "plugins.json"


def load_plugin(config: dict, valid_hooks=("on_kanban_worker_spawned",)):
    config_mod = types.ModuleType("hermes_cli.config")
    config_mod.load_config_readonly = lambda: config
    plugins_mod = types.ModuleType("hermes_cli.plugins")
    plugins_mod.VALID_HOOKS = set(valid_hooks)
    pkg = types.ModuleType("hermes_cli")
    spec = importlib.util.spec_from_file_location("kwp_under_test", PLUGIN / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    patcher = mock.patch.dict(sys.modules, {"hermes_cli": pkg, "hermes_cli.config": config_mod,
                                            "hermes_cli.plugins": plugins_mod})
    patcher.start()
    try:
        spec.loader.exec_module(module)
    finally:
        patcher.stop()
    module._patcher = mock.patch.dict(sys.modules, {"hermes_cli": pkg, "hermes_cli.config": config_mod,
                                                    "hermes_cli.plugins": plugins_mod})
    return module


def cfg(value):
    return {"plugins": {"config": {"kanban-worker-priority": {"worker_nice": value}}}}


class Ctx:
    def __init__(self):
        self.hooks = []

    def register_hook(self, name, fn):
        self.hooks.append((name, fn))


class WorkerPriorityTests(unittest.TestCase):
    def spawned(self, config, pid=4242):
        plugin = load_plugin(config)
        calls = []
        with plugin._patcher, mock.patch.object(os, "setpriority", lambda *a: calls.append(a)):
            plugin._on_kanban_worker_spawned(worker_pid=pid, task_id="t", workspace_path="/w")
        return calls

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_configured_value_renices_the_process_group(self):
        self.assertEqual(self.spawned(cfg(10)), [(os.PRIO_PGRP, 4242, 10)])

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_unset_zero_and_invalid_leave_the_worker_alone(self):
        for value in (None, 0, 25, -5, "abc", True):
            with self.subTest(value=value):
                self.assertEqual(self.spawned(cfg(value)), [])
        self.assertEqual(self.spawned({}), [])
        self.assertEqual(self.spawned({"plugins": None}), [])

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_missing_pid_is_ignored(self):
        self.assertEqual(self.spawned(cfg(10), pid=None), [])

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_refused_setpriority_is_ignored(self):
        plugin = load_plugin(cfg(10))

        def refuse(*_):
            raise PermissionError

        with plugin._patcher, mock.patch.object(os, "setpriority", refuse):
            self.assertEqual(plugin.apply_worker_nice(1), 0)
            plugin._on_kanban_worker_spawned(worker_pid=1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux nice inheritance")
    def test_real_child_inherits_niceness(self):
        plugin = load_plugin(cfg(10))
        proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            with plugin._patcher:
                plugin._on_kanban_worker_spawned(worker_pid=proc.pid)
            self.assertEqual(os.getpriority(os.PRIO_PROCESS, proc.pid), 10)
        finally:
            proc.kill()
            proc.wait()

    def test_registers_only_when_core_can_fire_the_hook(self):
        plugin = load_plugin(cfg(10))
        ctx = Ctx()
        with plugin._patcher:
            plugin.register(ctx)
        self.assertEqual([n for n, _ in ctx.hooks], ["on_kanban_worker_spawned"])
        plugin = load_plugin(cfg(10), valid_hooks=())
        ctx = Ctx()
        with plugin._patcher:
            plugin.register(ctx)
        self.assertEqual(ctx.hooks, [])

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_kanban_managed_worker_renices_itself_on_load(self):
        main = types.SimpleNamespace(__spec__=types.SimpleNamespace(name="agent.managed_worker"))
        for env, spec_name, expect in (
            ({"HERMES_KANBAN_TASK": "t_1"}, "agent.managed_worker", [(os.PRIO_PGRP, os.getpid(), 10)]),
            ({}, "agent.managed_worker", []),  # a chat-bound managed worker keeps its priority
            ({"HERMES_KANBAN_TASK": "t_1"}, "hermes_cli.main", []),
        ):
            with self.subTest(env=env, spec=spec_name):
                plugin = load_plugin(cfg(10))
                main.__spec__.name = spec_name
                calls = []
                clean = {k: v for k, v in os.environ.items() if k != "HERMES_KANBAN_TASK"}
                with plugin._patcher, mock.patch.dict(os.environ, {**clean, **env}, clear=True), \
                        mock.patch.dict(sys.modules, {"__main__": main}), \
                        mock.patch.object(os, "setpriority", lambda *a: calls.append(a)):
                    plugin.register(Ctx())
                self.assertEqual(calls, expect)

    def test_manifest_and_contract(self):
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: kanban-worker-priority", manifest)
        self.assertIn("- on_kanban_worker_spawned", manifest)
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        self.assertEqual(len([c for c in contract["components"] if c["id"] == "kanban-worker-priority"]), 1)


if __name__ == "__main__":
    unittest.main()
