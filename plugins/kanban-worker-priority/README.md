# kanban-worker-priority

Lowers the CPU priority of Kanban workers so chat replies win under contention.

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

Out-of-range or non-integer values, non-POSIX hosts and a refused `setpriority` leave the worker
untouched. The plugin registers only when the running Core lists `on_kanban_worker_spawned` in
`VALID_HOOKS`.
