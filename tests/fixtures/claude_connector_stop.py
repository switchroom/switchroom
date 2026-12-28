"""Press Stop on a real connector tool call. Runs in its own process with a disposable Hermes home.

usage: claude_connector_stop.py CORE HOME ISOLATION PEER_MODE direct|worker
"""
import contextvars
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
NAME = 'mcp__claude_ai_Example__read'
core, home, isolation, mode, route = sys.argv[1], Path(sys.argv[2]), *sys.argv[3:]
stalled = home / 'stalled'

plugins = home / 'plugins'
shutil.copytree(ROOT / 'plugins/claude-account-connectors', plugins / 'claude-account-connectors')
acp = plugins / 'model-providers/claude-acp'
acp.mkdir(parents=True)
# The real ACP client, pointed at the scripted peer: the plugin finds it beside itself in either process.
(acp / 'client.py').write_text(f'''
import importlib.util, sys
spec = importlib.util.spec_from_file_location("_real_acp", {str(ROOT / "plugins/model-providers/claude-acp/client.py")!r})
real = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)
connector_tool_policy = real.connector_tool_policy
real.assert_reviewed_claude_code_version = lambda *args, **kwargs: None
class ClaudeACPClient(real.ClaudeACPClient):
    def __init__(self, **kwargs):
        super().__init__(command={sys.executable!r}, acp_cwd={str(home)!r},
                         args=[{str(ROOT / "tests/fixtures/claude_connector_peer.py")!r}, {mode!r}, {str(stalled)!r}])
''')
(home / 'settings.json').write_text(json.dumps({'permissions': {'allow': [NAME]}}))
os.environ['CLAUDE_CONFIG_DIR'] = str(home)
(home / 'config.yaml').write_text(json.dumps({'plugins': {
    'isolation': isolation, 'enabled': ['claude-account-connectors'],
    'entries': {'claude-account-connectors': {'settings': {'enabled': True, 'timeout': 60}}}}}))

sys.path.insert(0, core)
from hermes_cli.plugins import discover_plugins  # noqa: E402
from model_tools import handle_function_call  # noqa: E402
from tools.context import acting_for_tid, set_interrupt  # noqa: E402

discover_plugins()
report = {}


def call():
    if route == 'worker':  # Hermes moved the call onto a deadline worker; Stop still names the first thread
        acting_for_tid.set(owner.ident)
    report['result'] = json.loads(handle_function_call(
        'claude_connector_call', {'tool': NAME, 'arguments': {'count': 1}}, task_id='stop-test'))


release = threading.Event()
owner = threading.Thread(target=release.wait, daemon=True)
owner.start()
caller = threading.Thread(target=contextvars.copy_context().run, args=(call,), daemon=True)
caller.start()
if mode.startswith('stall'):
    limit = time.monotonic() + 40
    while not stalled.exists() and caller.is_alive() and time.monotonic() < limit:
        time.sleep(0.02)
    report['stalled'] = stalled.exists()
    set_interrupt(True, threading.get_ident())  # another call's Stop
    caller.join(1)
    report['survived_another_stop'] = caller.is_alive()
    started = time.monotonic()
    set_interrupt(True, caller.ident if route == 'direct' else owner.ident)
    caller.join(20)
    report['seconds_to_stop'] = time.monotonic() - started
else:
    caller.join(40)
print(json.dumps(report), flush=True)
os._exit(0)
