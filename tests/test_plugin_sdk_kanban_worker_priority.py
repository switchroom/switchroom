"""kanban-worker-priority on the SDK's offline test kit: the renice, its settings and its failure cases."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kanban-worker-priority" / "__init__.py"
SOURCE = os.environ.get("HERMES_AGENT_SRC")
if SOURCE and SOURCE not in sys.path:
    sys.path.insert(0, SOURCE)
HAVE_SDK = importlib.util.find_spec("hermes_sdk") is not None
HOOK = "on_kanban_worker_spawned"
UNSET = object()


def load_plugin():
    spec = importlib.util.spec_from_file_location("kwp_under_test", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(HAVE_SDK, "hermes_sdk is supplied by the real-Agent lane")
@unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
class WorkerPrioritySdkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.managed = Path(tmp.name, "home"), Path(tmp.name, "managed")
        self.home.mkdir()
        self.managed.mkdir()
        # The plugin reads plugins.config through Hermes' own loader, so point that at the scratch files.
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home), "HERMES_MANAGED_DIR": str(self.managed)})
        env.start()
        self.addCleanup(env.stop)
        self.module = load_plugin()

    def configure(self, value, folder=None):
        """Write the setting where deployments keep it: plugins.config.<id>.worker_nice."""
        self.write({"plugins": {"config": {"kanban-worker-priority": {"worker_nice": value}}}}, folder)

    def write(self, config, folder=None):
        ((folder or self.home) / "config.yaml").write_text(json.dumps(config), encoding="utf-8")  # JSON is YAML

    def host(self, **settings):
        from hermes_sdk.testing import FakeServices, TestHost

        return TestHost(self.module.plugin, plugin_id="kanban-worker-priority",
                        services=FakeServices(settings=settings, profile_home=self.home))

    def fire(self, host, pid=4242):
        """The payload Core sends, by hook name, so a renamed or re-typed event fails here."""
        results = host.fire_hook(HOOK, {
            "task_id": "t_1", "profile_name": "default", "board": "b", "assignee": "default", "run_id": 1,
            "worker_pid": pid, "workspace_path": "/w"})
        self.assertEqual(results, [None])  # one subscriber, an observer

    def reniced(self, pid=4242, **settings):
        calls = []
        with mock.patch.object(os, "setpriority", lambda *a: calls.append(a)), self.host(**settings) as host:
            self.fire(host, pid)
        return calls

    def test_the_existing_setting_renices_the_process_group(self):
        for value in (10, "10"):
            with self.subTest(value=value):
                self.configure(value)
                self.assertEqual(self.reniced(), [(os.PRIO_PGRP, 4242, 10)])

    def test_the_sdk_settings_location_works_and_wins(self):
        self.assertEqual(self.reniced(worker_nice=7), [(os.PRIO_PGRP, 4242, 7)])
        self.configure(10)
        self.assertEqual(self.reniced(worker_nice=7), [(os.PRIO_PGRP, 4242, 7)])
        self.assertEqual(self.reniced(worker_nice=0), [])

    def test_a_value_only_in_the_managed_file_counts(self):
        self.configure(10, self.managed)
        self.assertEqual(self.reniced(), [(os.PRIO_PGRP, 4242, 10)])
        self.write({"plugins": {"enabled": ["kanban-worker-priority"]}})
        self.assertEqual(self.reniced(), [(os.PRIO_PGRP, 4242, 10)])

    def test_unset_zero_and_invalid_leave_the_worker_alone(self):
        for value in (None, 0, 20, 25, -5, "abc", True, [1]):
            with self.subTest(value=value):
                self.configure(value)
                self.assertEqual(self.reniced(), [])
        for config in ({}, {"plugins": None}, {"plugins": {"config": None}}, []):
            with self.subTest(config=config):
                self.write(config)
                self.assertEqual(self.reniced(), [])

    def test_a_missing_or_broken_config_file_leaves_the_worker_alone(self):
        self.assertEqual(self.reniced(), [])
        (self.home / "config.yaml").write_text("plugins: [unclosed", encoding="utf-8")
        self.assertEqual(self.reniced(), [])

    def test_missing_pid_is_ignored(self):
        self.configure(10)
        self.assertEqual(self.reniced(pid=None), [])

    def test_a_refused_renice_never_reaches_the_dispatcher(self):
        self.configure(10)
        for error in (PermissionError, ProcessLookupError, RuntimeError):
            with self.subTest(error=error), mock.patch.object(os, "setpriority", side_effect=error) as refused, \
                    self.host() as host:
                self.fire(host)
                refused.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux nice inheritance")
    def test_a_real_worker_and_its_child_get_the_niceness(self):
        nice = max(10, os.getpriority(os.PRIO_PROCESS, 0))  # an unprivileged runner cannot go below its own
        self.configure(nice)
        worker = subprocess.Popen(["sh", "-c", "read _; nice; sleep 30"], start_new_session=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            with self.host() as host:
                self.fire(host, worker.pid)
            self.assertEqual(os.getpriority(os.PRIO_PROCESS, worker.pid), nice)
            worker.stdin.write("\n")
            worker.stdin.flush()
            self.assertEqual(worker.stdout.readline().strip(), str(nice))
        finally:
            worker.kill()
            worker.communicate()

    def test_kanban_managed_worker_renices_itself_on_load(self):
        self.configure(10)
        for env, spec_name, expect in (
            ({"HERMES_KANBAN_TASK": "t_1"}, "agent.managed_worker", [(os.PRIO_PGRP, os.getpid(), 10)]),
            ({}, "agent.managed_worker", []),  # a chat-bound managed worker keeps its priority
            ({"HERMES_KANBAN_TASK": "t_1"}, "hermes_cli.main", []),
        ):
            with self.subTest(env=env, spec=spec_name):
                main = types.SimpleNamespace(__spec__=types.SimpleNamespace(name=spec_name))
                clean = {k: v for k, v in os.environ.items() if k != "HERMES_KANBAN_TASK"}
                calls = []
                with mock.patch.dict(os.environ, {**clean, **env}, clear=True), \
                        mock.patch.dict(sys.modules, {"__main__": main}), \
                        mock.patch.object(os, "setpriority", lambda *a: calls.append(a)), self.host():
                    pass  # setup runs on entry
                self.assertEqual(calls, expect)

    def test_a_failed_self_renice_does_not_stop_the_plugin_loading(self):
        self.configure(10)
        with mock.patch.object(self.module, "_is_kanban_managed_worker", return_value=True), \
                mock.patch.object(os, "setpriority", side_effect=RuntimeError), self.host() as host:
            self.fire(host)


if __name__ == "__main__":
    unittest.main()
