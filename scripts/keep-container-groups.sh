#!/command/with-contenv /bin/sh
# shellcheck shell=sh
# Installed as /etc/cont-init.d/014-keep-container-groups. Runs after the Agent image's stage2 hook
# (01-hermes-setup) and before 02-reconcile-profiles and every s6 service.
#
# The image starts as root, like the Agent image, and each service drops to hermes with
# s6-setuidgid. That drop rebuilds the supplementary groups from /etc/group, so a group the
# container was given with Compose `group_add` (or `docker run --group-add`) is lost unless
# /etc/group names hermes as a member. The stage2 hook does this for the Docker socket's group only.
# Here every group the container was started with, beyond root's own, gets an /etc/group entry
# that lists hermes, so a mounted directory or socket shared through `group_add` stays reachable.
#
# A start pinned to the hermes user (Compose `user: "1000:1000"`) keeps its groups without help:
# nothing drops, so this exits at once. It always exits 0 and never fails the boot.
set -u

PATH=/command:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

AGENT_USER=hermes
GROUP_FILE="${KEEP_GROUPS_GROUP_FILE:-/etc/group}"

log() { echo "[container-groups] $*"; }

if [ "$(/usr/bin/id -u)" != 0 ]; then
    exit 0
fi
if ! /usr/bin/id -u "$AGENT_USER" >/dev/null 2>&1; then
    log "no $AGENT_USER user; nothing to do"
    exit 0
fi

# GIDs of the lines in the group file that list $1 as a member.
member_gids() {
    awk -F: -v user="$1" '{ n = split($4, m, ","); for (i = 1; i <= n; i++) if (m[i] == user) print $3 }' \
        "$GROUP_FILE" 2>/dev/null
}

root_gids=" 0 $(/usr/bin/id -g root 2>/dev/null) $(member_gids root | tr '\n' ' ') "
agent_gids=" $(/usr/bin/id -g "$AGENT_USER") $(member_gids "$AGENT_USER" | tr '\n' ' ') "

# `id -G` with no user is what this process really has: root's groups plus the ones given at start.
for gid in $(/usr/bin/id -G); do
    case "$gid" in '' | *[!0-9]*) continue ;; esac
    case "$root_gids" in *" $gid "*) continue ;; esac
    case "$agent_gids" in *" $gid "*) continue ;; esac
    name=$(awk -F: -v gid="$gid" '$3 == gid { print $1; exit }' "$GROUP_FILE" 2>/dev/null)
    if [ -z "$name" ]; then
        name="container-$gid"
        if ! groupadd -g "$gid" "$name" 2>/dev/null; then
            log "Warning: could not add a group for GID $gid; $AGENT_USER will not have it"
            continue
        fi
    fi
    if usermod -aG "$name" "$AGENT_USER" 2>/dev/null; then
        log "$AGENT_USER keeps group $name (GID $gid) given to the container"
    else
        log "Warning: could not add $AGENT_USER to group $name (GID $gid)"
    fi
done

exit 0
