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
from collections.abc import Mapping

from hermes_sdk import HookContext, Plugin, Services, SetupContext, kanban
from hermes_sdk.hooks import WorkerSpawned

logger = logging.getLogger(__name__)

PLUGIN_ID = "kanban-worker-priority"
MAX_NICE = 19

plugin = Plugin()


def _original_setting(services: Services) -> object:
    """``plugins.config.kanban-worker-priority.worker_nice`` from the profile's own config.yaml.

    SDK gap: ``services.settings`` reads ``plugins.entries.<id>.settings`` and has no route to
    ``plugins.config.<id>``, where this setting has always lived.
    """
    from ruamel.yaml import YAML  # a core Hermes dependency

    node: object = YAML(typ="safe").load((services.profile_home / "config.yaml").read_text(encoding="utf-8"))
    for key in ("plugins", "config", PLUGIN_ID, "worker_nice"):
        node = node.get(key) if isinstance(node, Mapping) else None
    return node


def _configured_nice(services: Services) -> int:
    """The validated niceness from the plugin config; 0 means leave the worker alone."""
    try:
        raw = services.settings.get("worker_nice")
        if raw is None:
            raw = _original_setting(services)
        nice = 0 if isinstance(raw, bool) else int(raw or 0)  # type: ignore[call-overload]
    except Exception:  # unreadable config or not a number
        return 0
    return nice if 0 < nice <= MAX_NICE else 0


def apply_worker_nice(pid: int, nice: int) -> int:
    """Renice the worker's process group to ``nice``; return the value applied (0 = untouched).

    The group is the worker and everything it started; the group form also covers every thread,
    which Linux nices per-thread.
    """
    if not hasattr(os, "setpriority") or not 0 < nice <= MAX_NICE:
        return 0
    try:
        os.setpriority(os.PRIO_PGRP, pid, nice)
    except OSError:
        return 0
    return nice


def _is_kanban_managed_worker() -> bool:
    """True inside the owner-admitted ``agent.managed_worker`` interpreter bound to a Kanban card.

    The owner spawns that interpreter itself (own session, not the dispatcher's worker), so the
    spawned hook never names it. Core binds ``HERMES_KANBAN_TASK`` before tool discovery loads
    plugins, which is when this runs.
    """
    main = sys.modules.get("__main__")
    name = getattr(getattr(main, "__spec__", None), "name", "")
    return name == "agent.managed_worker" and bool(os.environ.get("HERMES_KANBAN_TASK"))


@plugin.setup
def renice_managed_worker(ctx: SetupContext) -> None:
    """Renice a Kanban managed worker's own group when the plugin loads inside it."""
    try:
        if _is_kanban_managed_worker():
            apply_worker_nice(os.getpid(), _configured_nice(ctx.services))
    except Exception as exc:  # never break plugin loading
        logger.debug("%s: managed worker renice failed: %s", PLUGIN_ID, type(exc).__name__)


@plugin.on(kanban.worker.spawned)
def renice_spawned_worker(ctx: HookContext, event: WorkerSpawned) -> None:
    if not event.worker_pid:
        return
    try:
        apply_worker_nice(event.worker_pid, _configured_nice(ctx.services))
    except Exception as exc:  # an observer must never break the dispatcher
        logger.debug("%s failed: %s", PLUGIN_ID, type(exc).__name__)
