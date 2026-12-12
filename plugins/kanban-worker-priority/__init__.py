"""Lower the CPU priority of Kanban workers.

Hermes spawns each Kanban worker with ``start_new_session=True`` and then fires the
``on_kanban_worker_spawned`` observer hook with the worker's PID. This plugin renices that
worker's process group to ``plugins.config.kanban-worker-priority.worker_nice`` (1-19), so chat
replies beat background Kanban work under CPU contention. Children the worker starts inherit the
niceness. 0 or unset, out-of-range or non-integer values, non-POSIX hosts and a refused
``setpriority`` all leave the worker untouched. Disabling the plugin restores the stock behaviour.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_ID = "kanban-worker-priority"
HOOK = "on_kanban_worker_spawned"
MAX_NICE = 19


def _configured_nice() -> int:
    """The validated niceness from the plugin config; 0 means leave the worker alone."""
    try:
        from hermes_cli.config import load_config_readonly

        plugins = (load_config_readonly() or {}).get("plugins") or {}
        raw = ((plugins.get("config") or {}).get(PLUGIN_ID) or {}).get("worker_nice")
    except Exception:
        return 0
    if isinstance(raw, bool):
        return 0
    try:
        nice = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    return nice if 0 < nice <= MAX_NICE else 0


def apply_worker_nice(pid: int, nice: int | None = None) -> int:
    """Renice the worker's process group to ``nice``; return the value applied (0 = untouched).

    The group is the worker and everything it started; the group form also covers every thread,
    which Linux nices per-thread.
    """
    if not hasattr(os, "setpriority"):
        return 0
    if nice is None:
        nice = _configured_nice()
    if not 0 < nice <= MAX_NICE:
        return 0
    try:
        os.setpriority(os.PRIO_PGRP, pid, nice)
    except OSError:
        return 0
    return nice


def _on_kanban_worker_spawned(worker_pid: int | None = None, **_: Any) -> None:
    if not worker_pid:
        return
    try:
        apply_worker_nice(int(worker_pid))
    except Exception as exc:  # an observer must never break the dispatcher
        logger.debug("kanban-worker-priority failed: %s", type(exc).__name__)


def _is_kanban_managed_worker() -> bool:
    """True inside the owner-admitted ``agent.managed_worker`` interpreter bound to a Kanban card.

    The owner spawns that interpreter itself (own session, not the dispatcher's worker), so the
    spawned hook never names it. Core binds ``HERMES_KANBAN_TASK`` before tool discovery loads
    plugins, which is when this runs.
    """
    main = sys.modules.get("__main__")
    name = getattr(getattr(main, "__spec__", None), "name", "")
    return name == "agent.managed_worker" and bool(os.environ.get("HERMES_KANBAN_TASK"))


def register(ctx) -> None:
    """Renice a Kanban managed worker's own group; register the observer when Core can fire it."""
    try:
        if _is_kanban_managed_worker():
            apply_worker_nice(os.getpid())
    except Exception as exc:  # never break plugin loading
        logger.debug("%s: managed worker renice failed: %s", PLUGIN_ID, type(exc).__name__)
    try:
        from hermes_cli.plugins import VALID_HOOKS
    except Exception:
        VALID_HOOKS = ()
    if HOOK not in VALID_HOOKS:
        logger.warning("%s: core has no %s hook; worker priority is not applied", PLUGIN_ID, HOOK)
        return
    ctx.register_hook(HOOK, _on_kanban_worker_spawned)
