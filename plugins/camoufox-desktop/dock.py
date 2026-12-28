"""Add a Camoufox icon to the Bot Desktop dock, once, in the profile's persistent Xfce config.

Use Hermes' seed-only launcher for a new desktop. Keep its layout and browser profile.

* screen stopped: edit ``xfce4-panel.xml`` directly (xfconfd is not running, nothing caches it);
* screen running: go through ``xfconf-query`` on the screen's own D-Bus session, so xfconfd stores
  the change for the next session without interrupting this one.

Idempotent: a panel that already lists our launcher is left alone, and a human who removed or moved
the icon keeps their layout as long as ``launcher-<id>/camoufox.desktop`` is still referenced.
"""
from __future__ import annotations

import fcntl
import logging
import os
import re
import secrets
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from . import camoufox_local

logger = logging.getLogger(__name__)

PLUGIN_ID = 23
DESKTOP_FILE = "camoufox.desktop"
DOCK_PANEL = "panel-2"
BIN = Path(__file__).resolve().parent / "bin" / "camoufox-open"


def _xdg_config(home: Path) -> Path:
    return home / "bot-desktop" / "xdg"


def panel_xml(home: Path) -> Path:
    return _xdg_config(home) / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xfce4-panel.xml"


def launcher_dir(home: Path) -> Path:
    return _xdg_config(home) / "xfce4" / "panel" / f"launcher-{PLUGIN_ID}"


def desktop_entry(user_id: str, python: str = "python3") -> str:
    exec_line = " ".join(shlex.quote(part) for part in (python, str(BIN), "--user", user_id))
    return (
        "[Desktop Entry]\nVersion=1.0\nType=Application\nName=Camoufox\n"
        "Comment=Open this agent's Camoufox browser session\n"
        f"Icon=camoufox\nExec={exec_line}\nTerminal=false\nStartupNotify=false\n"
    )


def write_launcher(home: Path, user_id: str) -> Path:
    path = launcher_dir(home) / DESKTOP_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = desktop_entry(user_id)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    return path


def panel_has_launcher(xml: str) -> bool:
    return f'name="plugin-{PLUGIN_ID}"' in xml


_PLUGIN_IDS = re.compile(
    r'(<property name="' + DOCK_PANEL + r'" type="empty">.*?<property name="plugin-ids" type="array">)(.*?)(</property>)',
    re.S)
_PLUGINS_END = re.compile(r'(<property name="plugins" type="empty">.*?)(\n\s*</property>\s*\n</channel>)', re.S)


def add_to_panel_xml(xml: str) -> Optional[str]:
    """``xml`` with our launcher appended to the dock, or None when the layout is not one we recognise."""
    if panel_has_launcher(xml):
        return xml
    ids = _PLUGIN_IDS.search(xml)
    plugins = _PLUGINS_END.search(xml)
    if not ids or not plugins:
        return None
    entry = (f'<property name="plugin-{PLUGIN_ID}" type="string" value="launcher"><property name="items" '
             f'type="array"><value type="string" value="{DESKTOP_FILE}"/></property></property>')
    xml = xml[:ids.end(2)] + f'<value type="int" value="{PLUGIN_ID}"/>' + xml[ids.end(2):]
    plugins = _PLUGINS_END.search(xml)
    if plugins is None:
        return None
    return xml[:plugins.end(1)] + "\n    " + entry + xml[plugins.end(1):]


def _xfconf(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["xfconf-query", "-c", "xfce4-panel", *args], env=env, capture_output=True,
                          text=True, timeout=10, check=False)


def _add_live(published: dict[str, str]) -> bool:
    env = {**os.environ, **published}
    current = _xfconf(env, "-p", f"/panels/{DOCK_PANEL}/plugin-ids")
    if current.returncode != 0:
        return False
    ids = [line.strip() for line in current.stdout.splitlines() if line.strip().isdigit()]
    if str(PLUGIN_ID) in ids:
        return True
    steps = [
        ("-p", f"/plugins/plugin-{PLUGIN_ID}", "-n", "-t", "string", "-s", "launcher"),
        ("-p", f"/plugins/plugin-{PLUGIN_ID}/items", "-n", "-a", "-t", "string", "-s", DESKTOP_FILE),
        ("-p", f"/panels/{DOCK_PANEL}/plugin-ids", "-n", "-a",
         *[part for i in [*ids, str(PLUGIN_ID)] for part in ("-t", "int", "-s", i)]),
    ]
    for step in steps:
        if _xfconf(env, *step).returncode != 0:
            return False
    # Hermes supervises the desktop via xfce4-panel. Restarting it tears down Xvnc
    # and disconnects Camoufox just as the agent opens its first tab.
    return True


def _seed_first_dock(home: Path, user_id: str) -> bool:
    """Prepare the initial panel before Xfce reads it. Never start a display or replace a layout."""
    try:
        launcher = Path(camoufox_local.bot_desktop("runtime").__file__).with_name("launcher.sh")
        # Hermes' own command line for the dock's Browser icon. The SDK does not offer it, and a copy here
        # would drift from the browser the agent drives (its profile folder and sandbox flags).
        from browser.desktop_profile import dock_exec_line, dock_launch
    except ImportError:
        return False
    guard = '[[ -n "${HERMES_BD_SEED_ONLY:-}" ]] && exit 0'
    if not launcher.is_file() or guard not in launcher.read_text(encoding="utf-8").splitlines():
        return False
    target = _xdg_config(home)
    state = target.parent
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Share runtime.start's lock. A desktop already starting wins and uses the live fallback.
    with (state / "start.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if target.is_symlink() or (target.exists() and any(target.iterdir())):
            return False
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            staged = Path(tmp)
            # Even in seed mode the launcher checks for stale X11 locks. Use an unused
            # number outside the desktop allocator's range and keep Xauthority private.
            number = str(100_000_000 + secrets.randbelow(900_000_000))
            if os.path.lexists(f"/tmp/.X{number}-lock"):
                return False
            env = {
                "PATH": os.defpath, "HOME": tmp, "HERMES_BD_SEED_ONLY": "1",
                "HERMES_BD_PROFILE": "seed", "HERMES_BD_DISPLAY_NUM": number,
                "HERMES_BD_SOCKET": str(staged / "rfb.sock"),
                "HERMES_BD_XAUTH": str(staged / "Xauthority"),
                "HERMES_BD_ENV_FILE": str(staged / "env"),
                "HERMES_BD_CONFIG_HOME": str(_xdg_config(staged)),
            }
            browser = dock_launch()
            if browser:
                env["HERMES_BD_BROWSER_EXEC"] = browser[0]
                env["HERMES_BD_BROWSER_EXEC_LINE"] = dock_exec_line(*browser)
            subprocess.run(["bash", str(launcher)], env=env, check=True, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=5)
            panel = panel_xml(staged)
            xml = panel.read_text(encoding="utf-8")
            updated = add_to_panel_xml(xml)
            if not updated or updated == xml:
                return False
            write_launcher(staged, user_id)
            panel.write_text(updated, encoding="utf-8")
            _xdg_config(staged).rename(target)
            return True


def ensure_dock_icon(home: Path, user_id: str, published: Optional[dict[str, str]] = None) -> str:
    """Make sure the dock shows the Camoufox icon. Returns what happened, for logs and tests."""
    xml_path = panel_xml(home)
    if not xml_path.exists():
        if not published and _seed_first_dock(home, user_id):
            return "added"
        return "not_seeded"
    write_launcher(home, user_id)
    xml = xml_path.read_text(encoding="utf-8")
    if panel_has_launcher(xml):
        return "present"
    if published and published.get("DISPLAY"):
        return "added_live" if _add_live(published) else "live_failed"
    updated = add_to_panel_xml(xml)
    if updated is None:
        return "unrecognised_layout"
    tmp = xml_path.with_suffix(".tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, xml_path)
    return "added"
