#!/command/with-contenv /bin/sh
# shellcheck shell=sh
# Installed as /etc/cont-init.d/016-nonroot-boot-setup. Runs after the Agent image's stage2 hook
# (01-hermes-setup) and before 02-reconcile-profiles and every s6 service.
#
# The image starts as root, like the Agent image, and the stage2 hook then runs every boot step
# itself: on such a start this script exits at once. It exists only for a deployment that pins the
# container to the hermes user (Compose `user: "1000:1000"`), which is how this image started by
# default until it returned to the root start. There the stage2 hook runs its config-backend
# probe, config migration, dependency refresh and default-plugin preflight through
# `drop_to_hermes` (s6-setuidgid), which needs root: each fails with
# "s6-applyuidgid: fatal: unable to set supplementary group list" and the hook logs a warning and
# moves on. Here they run as the user we already are, which is the hermes user the hook would have
# dropped to. Remove this script when no deployment pins the user any more.
#
#   config migration      on by default. A no-op when config.yaml is at the current schema; it
#                         backs up config.yaml and .env first and restores them if a step fails.
#   dependency refresh    off unless HERMES_FLEET_BOOT_DEPENDENCY_REFRESH=1. On a volume whose
#                         recorded selection lacks the image's extras it rebuilds the whole
#                         dependency generation (network, minutes) before any service starts, and
#                         it collects unused generations with no grace period.
#   default plugins       off unless HERMES_FLEET_BOOT_DEFAULT_PLUGINS=1. It installs and enables
#                         the Hermes catalog defaults, which are outside the reviewed default set
#                         (contracts/plugins.json), and may hold the boot for minutes.
#
# An Agent hook that handles non-root starts itself (it reads HERMES_BOOT_DEPENDENCY_REFRESH, from
# switchroom/hermes-agent #415) runs every step there, so this script exits at once and nothing runs
# twice. Against an older hook, a step runs here only while the hook still calls it through
# drop_to_hermes; when the hook changes that line, the step is left to the hook and this script says
# so once. Every step is time-bounded, and this script
# always exits 0: it can delay the boot by at most its timeouts and never fail it.
set -u

HERMES_HOME="${HERMES_HOME:-/opt/data}"
INSTALL_DIR=/opt/hermes
CORE_HOOK="$INSTALL_DIR/docker/stage2-hook.sh"
PYTHON="$INSTALL_DIR/.venv/bin/python"

log() { echo "[nonroot-boot-setup] $*"; }

if [ "$(/usr/bin/id -u)" = 0 ]; then
    exit 0  # the image's default: a root start runs these steps in the stage2 hook itself
fi
if [ ! -r "$CORE_HOOK" ] || [ ! -x "$PYTHON" ]; then
    log "Agent stage2 hook or venv not found; nothing to do"
    exit 0
fi
if grep -q HERMES_BOOT_DEPENDENCY_REFRESH "$CORE_HOOK"; then
    log "the Agent stage2 hook handles non-root starts itself; nothing to do"
    exit 0
fi

# True while the stage2 hook still has this exact drop_to_hermes line (so the step failed non-root).
# $1 names the step for the log; $2 is the hook's whole line, matched exactly.
hook_skipped() {
    if grep -qxF -e "$2" "$CORE_HOOK"; then
        return 0
    fi
    log "WARNING: the stage2 hook changed how it runs the $1; leaving that step to it (check this script is still needed)"
    return 1
}
# shellcheck disable=SC2016  # the hook's own text, not expanded here
DROP='drop_to_hermes "$INSTALL_DIR/.venv/bin/python"'


bounded() {  # bounded <seconds> <command...>
    _limit="$1"
    shift
    /usr/bin/timeout -k 10 "$_limit" "$@"
}

cd "$HERMES_HOME" 2>/dev/null || cd /

# --- Config backend: the agent's own selection, as the stage2 hook decides it ---
backend=""
if hook_skipped "config backend probe" "_config_backend=\$($DROP -c '"; then
    backend=$(bounded 60 "$PYTHON" -c '
import sys
from pathlib import Path
from hermes_cli.env_loader import selected_config_backend_name
print(selected_config_backend_name(Path(sys.argv[1])))
' "$HERMES_HOME" 2>/dev/null) || backend=""
fi

# --- Config schema migration ---
# shellcheck disable=SC2016
if hook_skipped "config migration" "    $DROP \"\$INSTALL_DIR/scripts/docker_config_migrate.py\" \\"; then
    if [ "$backend" = remote ]; then
        log "HERMES_CONFIG_BACKEND=remote: skipping config migration"
    elif [ -z "$backend" ]; then
        log "Warning: could not determine the config backend; skipping config migration"
    elif [ -f "$HERMES_HOME/config.yaml" ]; then
        bounded 180 "$PYTHON" "$INSTALL_DIR/scripts/docker_config_migrate.py" \
            || log "Warning: config migration failed or timed out; continuing"
    fi
fi

# --- Dependency generation refresh (opt-in) ---
if [ "${HERMES_FLEET_BOOT_DEPENDENCY_REFRESH:-}" = 1 ]; then
    if hook_skipped "dependency refresh" "$DROP -c '"; then
        bounded 900 "$PYTHON" -c '
from pathlib import Path
from hermes_cli.runtime_state import collect_generations
from pm.environments import install_state_dir
from pm.recovery import refresh_dependencies
from pm.runtime import collect_runtime_generations
root = Path("/opt/hermes")
print("[nonroot-boot-setup] dependency environment:", refresh_dependencies(root))
removed = collect_generations(root, min_age_seconds=0) + collect_runtime_generations(install_state_dir(root) / "pm-runtime")
print("[nonroot-boot-setup] collected", len(removed), "unused dependency generations")
' || log "Warning: dependency refresh failed or timed out; continuing"
    fi
fi

# --- Default catalog plugins (opt-in) ---
if [ "${HERMES_FLEET_BOOT_DEFAULT_PLUGINS:-}" = 1 ]; then
    if hook_skipped "default plugins preflight" "    $DROP -m hermes_cli.default_plugins ensure \\"; then
        if [ "$backend" = remote ]; then
            log "HERMES_CONFIG_BACKEND=remote: skipping default plugins preflight"
        else
            bounded 330 "$PYTHON" -m hermes_cli.default_plugins ensure --json --timeout 300 \
                || log "Warning: default plugins not settled; continuing"
        fi
    fi
fi

exit 0
