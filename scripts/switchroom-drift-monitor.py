#!/usr/bin/env python3
"""Report agents that have drifted from what the host says they should run.

Run ``check`` every few minutes (a systemd timer or cron) as root on the Docker
host. For each agent in the config it looks at the agent's running container
and raises two conditions:

* **image drift**: the container runs a different image than its Compose
  service now declares (a pin moved but the container was never recreated, or
  a rollout stopped half way). The Compose file and service come from the
  container's own Compose labels; the declared image is resolved to a local
  image ID with ``docker image inspect`` and nothing is pulled.
* **config stamp**: the agent's config file is bind-mounted read-only and its
  top-level ``_config_version`` is lower than the config schema of the image
  it runs. Boot cannot migrate a read-only file, so it stays behind until the
  operator re-renders or stamps it. The image's schema is read in a throwaway
  container with no network, a read-only root and ``--pull never``; the live
  container is never entered.

A condition alerts once when it has held for ``sustain_seconds`` (default 30
minutes); a different value starts a new episode. When it clears after an
alert, one short "recovered" note follows. A condition that cannot be read
this run keeps its last state, and the run exits ``1``.

It is report-only: it never restarts, recreates, pulls or edits anything.

Exit codes: 0 ok, 1 a check or a delivery failed, 2 config error, 3 disabled.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

DEFAULTS: dict[str, Any] = {
    "sustain_seconds": 1800,
    "config_path": "/opt/data/config.yaml",
    "image_python": "/opt/hermes/.venv/bin/python",
    "image_pythonpath": "/opt/hermes",
    "docker_timeout_seconds": 60,
    "state_dir": "/var/lib/switchroom-monitors/drift",
}
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
STAMP_RE = re.compile(rb"^_config_version:[ \t]*([0-9]+)[ \t]*(?:#.*)?$", re.M)
SCHEMA_PROBE = ("from hermes_cli.config_defaults import DEFAULT_CONFIG; "
                "print(int(DEFAULT_CONFIG['_config_version']))")
COMPOSE_FILES = "com.docker.compose.project.config_files"
COMPOSE_DIR = "com.docker.compose.project.working_dir"
COMPOSE_SERVICE = "com.docker.compose.service"
Run = Callable[[list[str], float], str]


def _load_alerts():
    if "switchroom_alerts" in sys.modules:
        return sys.modules["switchroom_alerts"]
    path = Path(__file__).resolve().with_name("switchroom_alerts.py")
    spec = importlib.util.spec_from_file_location("switchroom_alerts", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["switchroom_alerts"] = module
    spec.loader.exec_module(module)
    return module


alerts = _load_alerts()
ConfigError = alerts.ConfigError


class Unknown(RuntimeError):
    """A condition could not be read this run; its last state stands."""


def settings(config: dict[str, Any]) -> dict[str, Any]:
    raw = alerts.section(config, "drift")
    unknown = set(raw) - set(DEFAULTS) - {"enabled"}
    if unknown:
        raise ConfigError(f"unknown drift setting: {', '.join(sorted(unknown))}")
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k != "enabled"}}
    out["enabled"] = raw.get("enabled") is True
    alerts.positive_int(out["sustain_seconds"], "drift.sustain_seconds")
    out["docker_timeout_seconds"] = alerts.number(out["docker_timeout_seconds"], "drift.docker_timeout_seconds",
                                                  low=1, high=600)
    for key in ("config_path", "image_python", "image_pythonpath", "state_dir"):
        value = out[key]
        if not isinstance(value, str) or not value.startswith("/") or ".." in value.split("/"):
            raise ConfigError(f"drift.{key} must be an absolute path")
    out["state_dir"] = Path(out["state_dir"])
    return out


def containers(config: dict[str, Any]) -> dict[str, str]:
    """{agent: container name}; ``agents.<name>.container`` defaults to the agent name."""
    out: dict[str, str] = {}
    for name, detail in alerts.agents(config).items():
        container = detail.get("container", name)
        if not isinstance(container, str) or CONTAINER_RE.fullmatch(container) is None:
            raise ConfigError(f"agents.{name}.container must be a container name")
        out[name] = container
    return out


def _docker(argv: list[str], timeout: float) -> str:
    try:
        done = subprocess.run(["docker", *argv], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unknown(f"docker {argv[0]}: {type(exc).__name__}") from None
    if done.returncode != 0:
        raise Unknown(f"docker {argv[0]} exited {done.returncode}: {(done.stderr or '').strip()[:160]}")
    return done.stdout


# ------------------------------------------------------------------ reading

def inspect(run: Run, container: str, timeout: float) -> dict[str, Any] | None:
    """The container's ``docker inspect`` record, or None when there is no such container."""
    try:
        raw = run(["container", "inspect", container], timeout)
    except Unknown as exc:
        if "No such" in str(exc):
            return None
        raise
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise Unknown(f"{container}: unexpected docker inspect output")
    return rows[0]


def declared_image(run: Run, info: dict[str, Any], timeout: float, cache: dict[tuple, dict]) -> str | None:
    """The image ref the container's Compose service declares, or None for a non-Compose container."""
    labels = (info.get("Config") or {}).get("Labels") or {}
    files, workdir, service = labels.get(COMPOSE_FILES), labels.get(COMPOSE_DIR), labels.get(COMPOSE_SERVICE)
    if not files or not service:
        return None
    paths = [p for p in str(files).split(",") if p]
    if not paths or any(not p.startswith("/") for p in paths):
        raise Unknown("compose label holds a relative file path")
    key = (tuple(paths), workdir or "")
    if key not in cache:
        argv = ["compose"]
        for path in paths:
            argv += ["-f", path]
        if workdir:
            argv += ["--project-directory", str(workdir)]
        cache[key] = json.loads(run(argv + ["config", "--format", "json"], timeout))
    svc = ((cache[key].get("services") or {}).get(service)) or {}
    image = svc.get("image")
    if not isinstance(image, str) or not image:
        raise Unknown(f"compose service {service} declares no image")
    return image


def image_id(run: Run, ref: str, timeout: float) -> str | None:
    """The local image ID for ``ref``, or None when it is not on this host. Never pulls."""
    try:
        out = run(["image", "inspect", "--format", "{{.Id}}", ref], timeout).strip()
    except Unknown as exc:
        if "No such" in str(exc):
            return None
        raise
    if IMAGE_ID_RE.fullmatch(out) is None:
        raise Unknown("docker image inspect returned no image id")
    return out


def config_stamp(info: dict[str, Any], config_path: str) -> int | None:
    """``_config_version`` of a read-only bind-mounted config, or None when the config is writable or absent."""
    mount = next((m for m in info.get("Mounts") or [] if m.get("Destination") == config_path), None)
    if mount is None or mount.get("RW") is not False or mount.get("Type") not in (None, "bind"):
        return None
    source = Path(str(mount.get("Source") or ""))
    if not source.is_absolute():
        raise Unknown("read-only config mount has no host source")
    try:
        stamps = STAMP_RE.findall(source.read_bytes())
    except OSError as exc:
        raise Unknown(f"cannot read the mounted config: {exc.strerror or exc}") from None
    if len(stamps) != 1:
        raise Unknown("read-only config has no single top-level _config_version")
    return int(stamps[0])


def image_schema(run: Run, image: str, opts: dict[str, Any]) -> int:
    out = run(["run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--tmpfs", "/tmp",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--env",
               f"PYTHONPATH={opts['image_pythonpath']}", "--entrypoint", opts["image_python"], image,
               "-c", SCHEMA_PROBE], opts["docker_timeout_seconds"])
    lines = out.strip().splitlines()
    if not lines or not lines[-1].strip().isdigit():
        raise Unknown("image config schema probe printed no version")
    return int(lines[-1].strip())


def observe(run: Run, agents: dict[str, str], opts: dict[str, Any]) -> dict[str, Any]:
    """Read every condition. ``{key: {"active", "subject", "text"} | {"unknown": reason}}`` plus skips."""
    timeout = opts["docker_timeout_seconds"]
    conditions: dict[str, Any] = {}
    skipped: dict[str, str] = {}
    compose_cache: dict[tuple, dict] = {}
    schema_cache: dict[str, int] = {}
    for agent, container in sorted(agents.items()):
        try:
            info = inspect(run, container, timeout)
        except (Unknown, ValueError) as exc:
            conditions[f"image:{agent}"] = conditions[f"stamp:{agent}"] = {"unknown": str(exc)[:200]}
            continue
        if info is None or not (info.get("State") or {}).get("Running"):
            skipped[agent] = "not running"  # whether it should run is the health check's job
            continue
        running = str(info.get("Image") or "")
        try:
            if IMAGE_ID_RE.fullmatch(running) is None:
                raise Unknown("container has no image id")
            ref = declared_image(run, info, timeout, compose_cache)
            if ref is None:
                skipped[agent] = "no compose labels"
            else:
                want = image_id(run, ref, timeout)
                active = want != running
                why = "is not on this host" if want is None else f"is {want[7:19]}"
                conditions[f"image:{agent}"] = {
                    "active": active, "subject": f"{running}>{want or ref}",
                    "text": f"{agent} runs image {running[7:19]} but its Compose service declares {ref} "
                            f"(which {why}). The container was not recreated on the new pin."}
        except (Unknown, ValueError) as exc:
            conditions[f"image:{agent}"] = {"unknown": str(exc)[:200]}
        try:
            stamp = config_stamp(info, opts["config_path"])
            if stamp is not None:
                if IMAGE_ID_RE.fullmatch(running) is None:
                    raise Unknown("container has no image id")
                if running not in schema_cache:
                    schema_cache[running] = image_schema(run, running, opts)
                latest = schema_cache[running]
                conditions[f"stamp:{agent}"] = {
                    "active": stamp < latest, "subject": f"{stamp}<{latest}",
                    "text": f"{agent}'s read-only config is at _config_version {stamp}, behind its image's "
                            f"schema {latest}. Boot cannot migrate a read-only file; re-render or stamp it."}
        except (Unknown, ValueError) as exc:
            conditions[f"stamp:{agent}"] = {"unknown": str(exc)[:200]}
    return {"conditions": conditions, "skipped": skipped}


# ------------------------------------------------------------------ state machine

def decide(prev: dict[str, Any], seen: dict[str, Any], now: float, sustain: int
           ) -> tuple[dict[str, Any], list[str], list[str]]:
    """Return (new state, keys to alert, keys recovered). Unknown and unseen-but-unknown keep their state."""
    new: dict[str, Any] = {}
    fire: list[str] = []
    recovered: list[str] = []
    for key in sorted(set(prev) | set(seen)):
        old: dict[str, Any] = prev[key] if isinstance(prev.get(key), dict) else {}
        obs: dict[str, Any] | None = seen.get(key)
        if obs is None or "unknown" in obs:
            if obs is None and not old.get("active"):
                continue  # gone and quiet: forget it
            if obs is None:
                obs = {"active": False}  # an agent left the config: its episode is over
            else:
                if old:
                    new[key] = old
                continue
        if not obs["active"]:
            if old.get("alerted_at") is not None:
                recovered.append(key)
            continue
        entry = dict(old) if old.get("active") and old.get("subject") == obs["subject"] else {
            "active": True, "subject": obs["subject"], "since": now}
        entry["text"] = obs["text"][:500]
        if now - entry["since"] >= sustain and entry.get("alerted_at") is None:
            fire.append(key)
        new[key] = entry
    return new, fire, recovered


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(state, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def check(opts: dict[str, Any], agents: dict[str, str], sink, *, run: Run = _docker,
          now: Callable[[], float] = time.time) -> dict[str, Any]:
    path = opts["state_dir"] / "state.json"
    seen = observe(run, agents, opts)
    t = now()
    new, fire, recovered = decide(load_state(path), seen["conditions"], t, opts["sustain_seconds"])
    delivery_failed = False
    if fire:
        minutes = {k: max(1, round((t - new[k]["since"]) / 60)) for k in fire}
        text = "Agent drift (report-only, nothing was changed):\n" + "\n".join(
            f"- {new[k]['text']} (for about {minutes[k]} min)" for k in fire)
        try:
            sink.send(text, kind="drift")
            for key in fire:
                new[key]["alerted_at"] = t  # only after delivery, so a failed send retries next run
        except alerts.DeliveryError:
            delivery_failed = True
    if recovered:
        try:
            sink.send("Agent drift cleared: " + ", ".join(recovered) + ".", kind="drift-recovered")
        except alerts.DeliveryError:
            pass  # the alert already went out; a lost note is not worth a retry loop
    save_state(path, new)
    unknown = {k: v["unknown"] for k, v in seen["conditions"].items() if "unknown" in v}
    return {"mode": "report-only",
            "active": sorted(k for k, v in seen["conditions"].items() if v.get("active")),
            "evaluated": sorted(k for k, v in seen["conditions"].items() if "unknown" not in v),
            "unknown": unknown, "skipped": seen["skipped"], "alerted": fire, "recovered": recovered,
            "delivery_failed": delivery_failed}


def main(argv: list[str] | None = None, *, run: Run = _docker, now: Callable[[], float] = time.time,
         sink=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("command", choices=("check", "status"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--sink", choices=alerts.SINKS, help="override alert.sink")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        config = alerts.load_json(args.config)
        opts = settings(config)
        agents = containers(config)
        if args.command == "status":
            print(json.dumps(observe(run, agents, opts), sort_keys=True))
            return 0
        if not opts["enabled"]:
            print(json.dumps({"result": "disabled", "reason": "drift.enabled is not true"}))
            return 3
        sink = sink or alerts.Sink.from_config(config, override=args.sink, source="switchroom-drift-monitor")
    except ConfigError as exc:
        print(json.dumps({"result": "error", "reason": str(exc)}))
        return 2
    try:
        result = check(opts, agents, sink, run=run, now=now)
    except Exception as exc:  # noqa: BLE001 - one short reason for the journal
        print(json.dumps({"result": "error", "reason": f"{type(exc).__name__}: {str(exc)[:160]}"}), flush=True)
        return 1
    print(json.dumps(result, sort_keys=True), flush=True)
    return 1 if result["unknown"] or result["delivery_failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
