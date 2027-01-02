#!/usr/bin/env python3
"""Bake-time headed smoke for the image's Camoufox stack (HF-773).

Runs inside the candidate image as the runtime UID, under the fleet seccomp profile and
no-new-privileges (the workflow passes those flags). It proves, without the network:

* the pinned, attested Camoufox build is installed where the lock says;
* the supervised service runner (docker/camofox-browser/service-run) starts camofox-browser on
  loopback with an access key, and refuses unauthenticated requests;
* Camoufox opens HEADED on an X display (a private Xvnc, as the Bot Desktop uses) and renders one
  local page, which is snapshotted and screenshotted; its window is on the X display;
* SIGTERM checkpoints the session's cookies to the persistent profile directory;
* a login save that writes half a file and never finishes is abandoned: the next request gets a
  fresh session with the last good saved logins, and that file is left as it was.

Writes evidence (screenshot, service log, summary) to --out.
"""
from __future__ import annotations

import argparse
import http.server
import ipaddress
import json
import os
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

IDENTITY_CHECK = Path(__file__).with_name("camofox-identity-check.mjs")
IDENTITY_FIXTURE = Path("/opt/hermes-fleet/release/camofox-identity")
LOCK = Path("/opt/hermes-fleet/release/camoufox.lock.json")
SERVICE = "/usr/local/lib/camofox-browser/service-run"
MARKER = "hermes-fleet-camoufox-smoke"
# The browser identity the service must derive: the image sets LANG=en_AU.UTF-8, the smoke sets TZ.
SMOKE_LANG = "en-AU"
SMOKE_TZ = "Australia/Sydney"
DISPLAY_NUM = 87
# Preloaded into the server: while the switch file exists, a login save (Playwright's storageState)
# writes half a file and never settles.
HANG_PRELOAD = """\
const fs = require('node:fs');
const path = require('node:path');
if (process.argv[1] && process.argv[1].endsWith('server.js')) {
  const { firefox } = require(path.join(process.env.CAMOFOX_SERVER_DIR, 'node_modules/playwright-core'));
  const launch = firefox.launch;
  firefox.launch = async function (...args) {
    const browser = await launch.apply(this, args);
    const newContext = browser.newContext.bind(browser);
    browser.newContext = async (...options) => {
      const context = await newContext(...options);
      const save = context.storageState.bind(context);
      context.storageState = (opts = {}) => {
        if (!fs.existsSync(process.env.SMOKE_HANG_SWITCH)) return save(opts);
        if (opts.path) fs.writeFileSync(opts.path, '{"cookies": [');
        return new Promise(() => {});
      };
      return context;
    };
    return browser;
  };
}
"""


def fail(message: str) -> None:
    print(f"verify-camoufox-runtime: FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def request(url: str, method: str = "GET", body: dict | None = None, key: str | None = None,
            timeout: float = 30.0):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        return resp.status, raw


def check_install(lock_path: Path, server: Path) -> dict:
    lock = json.loads(lock_path.read_text())["camoufox"]
    install = Path(os.environ.get("CAMOUFOX_EXECUTABLE") or lock["executable"]).parent
    version = json.loads((install / "version.json").read_text())
    if (version["version"], version["build"]) != (lock["version"], lock["build"]):
        fail(f"installed Camoufox {version} does not match the lock {lock['version']}-{lock['build']}")
    provenance = json.loads((install / ".hermes-fleet-provenance.json").read_text())
    if provenance.get("sha256") != lock["sha256"]:
        fail(f"provenance marker sha256 {provenance.get('sha256')} != lock")
    if lock["attestation"]["required"] and provenance.get("attestation") != "verified":
        fail(f"Camoufox build attestation was not verified at bake time: {provenance}")
    executable = os.environ.get("CAMOUFOX_EXECUTABLE") or lock["executable"]
    if not os.access(executable, os.X_OK):
        fail(f"{executable} is not executable")
    for old in ("camoufox-js", "camoufox"):
        if (server / "node_modules" / old).exists():
            fail(f"{old} is installed; the patched server must use the official camoucat package")
    pkg = json.loads((server / "node_modules" / "camoucat" / "package.json").read_text())
    return {"camoufox": f"{version['version']}-{version['build']}", "camoucat_npm": pkg["version"],
            "attestation": provenance["attestation"]}


TCP_TABLES = (("/proc/net/tcp", 8), ("/proc/net/tcp6", 32))


def listening_addresses(port: int, tables: tuple[tuple[str, int], ...] = TCP_TABLES) -> set[str]:
    """Local addresses with a TCP listener on `port`, read from /proc (no iproute2 needed)."""
    found: set[str] = set()
    for table, width in tables:
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            local, state = fields[1], fields[3]
            address, port_hex = local.split(":")
            if state != "0A" or int(port_hex, 16) != port:  # 0A = LISTEN
                continue
            raw = bytes.fromhex(address)
            if width == 8:
                found.add(".".join(str(b) for b in raw[::-1]))
            else:
                words = [raw[i:i + 4][::-1] for i in range(0, 16, 4)]
                found.add(str(ipaddress.IPv6Address(b"".join(words))))
    return found


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = (f"<!doctype html><title>{MARKER}</title><h1>{MARKER}</h1>"
                "<p id=lang></p><script>document.getElementById('lang').textContent="
                "navigator.language</script>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Set-Cookie", f"{MARKER}=1; Max-Age=3600; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        pass


def check_hung_save(base: str, key: str, page: str, home: Path, switch: Path) -> dict:
    """One identity's login save hangs; the identity must still be usable."""
    user = {"userId": "smoke-hung", "sessionKey": "smoke", "url": page}
    close = f"{base}/sessions/{user['userId']}"
    profiles = home / "camofox-browser" / "profiles"
    before = set(profiles.glob("*/storage-state.json"))
    request(base + "/tabs", "POST", user, key=key, timeout=120)
    request(close, "DELETE", key=key, timeout=60)
    saved = set(profiles.glob("*/storage-state.json")) - before
    if len(saved) != 1:
        fail(f"closing a session did not save its logins: {saved}")
    state = saved.pop()
    good = state.read_bytes()

    request(base + "/tabs", "POST", user, key=key, timeout=120)
    switch.touch()

    def close_session() -> None:
        try:
            request(close, "DELETE", key=key, timeout=90)
        except OSError:
            pass  # the tab request below is the assertion

    closer = threading.Thread(target=close_session, daemon=True)
    closer.start()
    time.sleep(1)
    started = time.monotonic()
    try:
        _, raw = request(base + "/tabs", "POST", user, key=key, timeout=60)
    except OSError as exc:
        fail(f"no new tab while a login save hangs: {exc}")
    seconds = round(time.monotonic() - started, 1)
    tab_id = json.loads(raw)["tabId"]
    _, raw = request(f"{base}/tabs/{tab_id}/evaluate", "POST",
                     {"userId": user["userId"], "expression": "document.cookie"}, key=key, timeout=60)
    if MARKER not in json.loads(raw)["result"]:
        fail("the fresh session did not get the last good saved logins")
    closer.join(timeout=60)
    if state.read_bytes() != good:
        fail("a hung login save changed the last good saved logins file")
    leftovers = [p.name for p in state.parent.iterdir() if ".tmp-" in p.name]
    if leftovers:
        fail(f"a hung login save left partial files behind: {leftovers}")
    switch.unlink()
    request(close, "DELETE", key=key, timeout=60)
    json.loads(state.read_bytes())
    return {"new_tab_seconds": seconds}


def check_identity(server: Path, env: dict) -> dict:
    """A saved browser identity from the old stack still looks the same to a page (HF-1023)."""
    if not IDENTITY_FIXTURE.is_dir():
        fail(f"identity fixture missing: {IDENTITY_FIXTURE}")
    done = subprocess.run(["node", str(IDENTITY_CHECK), str(IDENTITY_FIXTURE)],
                          env={**env, "CAMOFOX_SERVER_DIR": str(server)}, capture_output=True, text=True, timeout=180)
    if done.returncode != 0:
        fail(f"the saved browser identity changed:\n{done.stderr[-3000:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--lock", default=str(LOCK), help=argparse.SUPPRESS)
    parser.add_argument("--service", default=SERVICE, help=argparse.SUPPRESS)
    parser.add_argument("--server-dir", default="/opt/camofox-browser", help=argparse.SUPPRESS)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict = {"uid": os.getuid()}
    if os.getuid() == 0:
        fail("must run as the runtime UID, not root")
    summary.update(check_install(Path(args.lock), Path(args.server_dir)))

    home = Path(tempfile.mkdtemp(prefix="camoufox-smoke-home-"))
    (home / "bot-desktop").mkdir()
    xauth = home / "bot-desktop" / "Xauthority"
    cookie = subprocess.check_output(["od", "-An", "-N16", "-tx1", "/dev/urandom"], text=True).replace(" ", "").strip()
    subprocess.check_call(["xauth", "-f", str(xauth), "add", f":{DISPLAY_NUM}", ".", cookie])
    xvnc = subprocess.Popen(
        ["Xvnc", f":{DISPLAY_NUM}", "-geometry", "1440x900", "-depth", "24", "-rfbport", "-1",
         "-rfbunixpath", str(home / "bot-desktop" / "rfb.sock"), "-SecurityTypes", "None",
         "-nolisten", "tcp", "-auth", str(xauth)],
        stdout=subprocess.DEVNULL, stderr=open(out / "xvnc.log", "w"))
    sock = Path(f"/tmp/.X11-unix/X{DISPLAY_NUM}")
    for _ in range(100):
        if sock.exists():
            break
        time.sleep(0.1)
    else:
        fail("Xvnc did not start")
    (home / "bot-desktop" / "env").write_text(f"DISPLAY=:{DISPLAY_NUM}\nXAUTHORITY={xauth}\n")
    summary["identity"] = check_identity(Path(args.server_dir), {
        **os.environ, "DISPLAY": f":{DISPLAY_NUM}", "XAUTHORITY": str(xauth), "TZ": SMOKE_TZ})

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page = f"http://127.0.0.1:{httpd.server_address[1]}/"

    env = {k: v for k, v in os.environ.items() if not k.startswith("CAMOFOX_")}
    # The service derives the browser's locale and time zone from the container: LANG is the image's
    # en_AU.UTF-8, and TZ is set as a deployment's compose would.
    switch = home / "hang-login-save"
    preload = home / "hang-login-save.cjs"
    preload.write_text(HANG_PRELOAD)
    env.update(HERMES_HOME=str(home), CAMOFOX_PORT="19377", CAMOFOX_SERVER_DIR=args.server_dir,
               TZ=SMOKE_TZ, NODE_OPTIONS=f"--require={preload}", SMOKE_HANG_SWITCH=str(switch))
    log = open(out / "camofox-browser.log", "w")
    service = subprocess.Popen([args.service], env=env, stdout=log, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:19377"
    try:
        for _ in range(60):
            try:
                status, raw = request(base + "/health", timeout=2)
                if status == 200 and json.loads(raw).get("ok"):
                    break
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(1)
        else:
            fail("camofox-browser did not answer /health")
        key = (home / "camofox-browser" / "access-key").read_text().strip()
        if (home / "camofox-browser" / "access-key").stat().st_mode & 0o077:
            fail("access key file is readable by group or others")
        try:
            request(base + "/tabs?userId=smoke", timeout=5)
            fail("an unauthenticated request was accepted")
        except urllib.error.HTTPError as exc:
            summary["unauthenticated_status"] = exc.code
        listeners = listening_addresses(19377)
        if listeners != {"127.0.0.1"}:
            fail(f"camofox-browser must listen on 127.0.0.1 only, found: {sorted(listeners)}")
        summary["listen"] = sorted(listeners)

        started = time.monotonic()
        _, raw = request(base + "/tabs", "POST", {"userId": "smoke", "sessionKey": "smoke", "url": page},
                         key=key, timeout=180)
        tab = json.loads(raw)
        summary["first_tab_seconds"] = round(time.monotonic() - started, 1)
        tab_id = tab["tabId"]
        _, raw = request(f"{base}/tabs/{tab_id}/snapshot?userId=smoke", key=key, timeout=60)
        snapshot = json.loads(raw).get("snapshot", "")
        if MARKER not in snapshot:
            fail(f"snapshot does not show the test page: {snapshot[:300]}")
        _, png = request(f"{base}/tabs/{tab_id}/screenshot?userId=smoke", key=key, timeout=60)
        if not png.startswith(b"\x89PNG"):
            fail("screenshot is not a PNG")
        (out / "camoufox-page.png").write_bytes(png)
        _, raw = request(f"{base}/tabs/{tab_id}/evaluate", "POST", {
            "userId": "smoke",
            "expression": "JSON.stringify({ua: navigator.userAgent, webdriver: navigator.webdriver, "
                          "lang: navigator.language, tz: Intl.DateTimeFormat().resolvedOptions().timeZone, "
                          "w: outerWidth, h: outerHeight})",
        }, key=key, timeout=60)
        page_facts = json.loads(json.loads(raw)["result"])
        summary["page"] = page_facts
        if "Firefox/" + summary["camoufox"].split(".")[0] not in page_facts["ua"]:
            fail(f"unexpected user agent {page_facts['ua']}")
        if page_facts["webdriver"]:
            fail("navigator.webdriver is true")
        if (page_facts["lang"], page_facts["tz"]) != (SMOKE_LANG, SMOKE_TZ):
            fail(f"browser identity is {page_facts['lang']} / {page_facts['tz']}, "
                 f"expected {SMOKE_LANG} / {SMOKE_TZ} from the container's LANG and TZ")
        tree = subprocess.run(["xwininfo", "-root", "-tree"], env={**os.environ, "DISPLAY": f":{DISPLAY_NUM}",
                              "XAUTHORITY": str(xauth)}, capture_output=True, text=True, timeout=20).stdout
        (out / "xwininfo.txt").write_text(tree)
        if MARKER not in tree:
            fail("no Camoufox window with the test page title on the X display (not headed?)")
        summary["headed_window"] = True
        summary["hung_login_save"] = check_hung_save(base, key, page, home, switch)
        _, raw = request(base + "/health", timeout=5)
        summary["health"] = {k: v for k, v in json.loads(raw).items() if k in ("browserConnected", "activeTabs")}
    finally:
        service.send_signal(signal.SIGTERM)
        try:
            summary["service_exit"] = service.wait(timeout=60)
        except subprocess.TimeoutExpired:
            service.kill()
            fail("camofox-browser did not stop within 60 s of SIGTERM")
        httpd.shutdown()
        xvnc.terminate()
    states = list((home / "camofox-browser" / "profiles").glob("*/storage-state.json"))
    if len(states) < 2 or any(MARKER not in state.read_text() for state in states):
        fail("SIGTERM did not checkpoint the session cookies to the profile directory")
    summary["checkpoint"] = True
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
