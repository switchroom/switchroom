"""A sender list pinned in Hermes' managed config holds against anything in the agent's own ``.env``.

Each case is a new process with real Core: it loads the ``.env`` the way the gateway does, at start and again
on reload, and then asks the plugin who may instruct the agent."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = os.environ.get("HERMES_AGENT_SRC")
PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
PROBE = """
import contextlib, sys
sys.path[:0] = sys.argv[1:3]
from linear import senders
senders.MANAGED_DIR = sys.argv[3]
from hermes_cli.env_loader import load_hermes_dotenv
from hermes_cli.config import reload_env
import gateway.platforms._shared
if len(sys.argv) > 4:  # the agent changes its .env while the gateway runs
    from pathlib import Path
    Path(".env").write_text(sys.argv[4])
for load in (load_hermes_dotenv, load_hermes_dotenv, reload_env):
    with contextlib.suppress(Exception, SystemExit):  # a running gateway keeps going with what was set
        load()
    try:
        print(senders.allowed("owner", own="app", scope=None), senders.allowed("stranger", own="app", scope=None))
    except Exception as exc:
        print("held", type(exc).__name__)
"""


@unittest.skipIf(not CORE, "HERMES_AGENT_SRC is not set")
class SenderPinScenarios(unittest.TestCase):
    def who(self, *env_lines, pinned=True, running=False):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "managed").mkdir()
            (home / "elsewhere").mkdir()
            if pinned:
                (home / "managed/config.yaml").write_text("platforms:\n  linear:\n    allowed_users:\n    - owner\n")
            (home / "config.yaml").write_text("platforms:\n  linear:\n    allowed_users: ['*']\n")
            env = "".join(line.format(home=home) + "\n" for line in env_lines)
            (home / ".env").write_text("" if running else env)
            done = subprocess.run([sys.executable, "-W", "ignore", "-c", PROBE, CORE, str(PLUGINS), str(home / "managed"),
                                   *([env] if running else [])],
                                  env={"PATH": os.defpath, "HOME": directory, "HERMES_HOME": directory},
                                  cwd=directory, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            return done.stdout.split("\n")[-4:-1]

    def test_nothing_in_the_agents_env_file_widens_a_pinned_list(self):
        for extra in ("", "PYTEST_CURRENT_TEST=x", "HERMES_MANAGED_DIR={home}/elsewhere"):
            for running in (False, True):
                with self.subTest(extra=extra, running=running):
                    self.assertEqual(self.who("LINEAR_ALLOWED_USERS=*", extra, running=running), ["True False"] * 3)
        # With these Core does not start at all; a gateway that is already running keeps what they set.
        for extra in ("HERMES_CONFIG_BACKEND=remote", "HERMES_CONFIG_BACKEND=bogus"):
            with self.subTest(extra=extra):
                self.assertEqual(self.who("LINEAR_ALLOWED_USERS=*", extra, running=True), ["True False"] * 3)

    def test_with_nothing_pinned_the_env_file_still_decides(self):
        self.assertEqual(self.who("LINEAR_ALLOWED_USERS=owner", pinned=False), ["True False"] * 3)
        self.assertEqual(self.who("LINEAR_ALLOWED_USERS=*", pinned=False), ["True True"] * 3)


if __name__ == "__main__":
    unittest.main()
