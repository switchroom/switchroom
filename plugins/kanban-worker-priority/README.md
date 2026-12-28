# kanban-worker-priority

Lowers the CPU priority of Kanban workers so chat replies win under contention.

An owner-admitted managed worker (`agent.managed_worker`) is spawned by the gateway, not the dispatcher, so the hook never names it; the plugin renices its own group when it loads inside a Kanban-bound managed worker.

Hermes fires `on_kanban_worker_spawned` with `worker_pid` after it spawns a worker with
`start_new_session=True`. This plugin renices that worker's process group; the tests and builds
the worker starts inherit the value.

```yaml
plugins:
  enabled:
    - kanban-worker-priority
  config:
    kanban-worker-priority:
      worker_nice: 10   # 0 or unset = unchanged, 1-19 = niceness
```

`plugins.entries.kanban-worker-priority.settings.worker_nice`, the plugin SDK's own settings location,
works too and wins when both are set. Either form can also live in the managed `/etc/hermes/config.yaml`.

Out-of-range or non-integer values, non-POSIX hosts and a refused `setpriority` leave the worker
untouched. The plugin is built on `hermes_sdk` and needs Hermes 1.1.0 or later. Its one other Hermes
import is `hermes_cli.config.load_config_readonly`, because the SDK cannot read `plugins.config`.
