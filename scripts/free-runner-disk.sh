#!/usr/bin/env bash
# Free hosted-runner disk in the background while a job sets up its tools.
#
#   free-runner-disk.sh start STATE_DIR PATH...
#   free-runner-disk.sh wait STATE_DIR [TIMEOUT_SECONDS]
#
# `start` prints `df -h /`, then deletes every PATH in a detached process and returns at once, so
# the tool installs and image pulls that follow overlap the deletion (it took 84 to 183 s as a
# blocking first step of the Fleet image bake). `wait` blocks until that deletion has finished,
# prints its log and `df -h /` again, and fails unless the deletion exited 0. Whatever needs the
# space must run after `wait`.
#
# Fail closed: a second start, a wait without a start, and a failed or timed out deletion all
# exit non-zero. PATH must be an absolute path below the root with no `.` or `..` component.
# FREE_RUNNER_DISK_SUDO (default "sudo") is the privilege prefix; empty runs `rm` directly.
set -euo pipefail

usage() {
  echo "usage: $0 start STATE_DIR PATH... | $0 wait STATE_DIR [TIMEOUT_SECONDS]" >&2
  exit 2
}

[ "$#" -ge 2 ] || usage
mode=$1 state=$2
shift 2
[[ "$state" == /* ]] || { echo "STATE_DIR must be absolute: $state" >&2; exit 2; }

case "$mode" in
  start)
    [ "$#" -ge 1 ] || usage
    for path in "$@"; do
      if [[ "$path" != /* || "$path" =~ ^/+$ || "/$path/" == */./* || "/$path/" == */../* ]]; then
        echo "refusing to delete $path: not an absolute path below the root" >&2
        exit 2
      fi
    done
    if [ -e "$state" ]; then
      echo "state directory $state already exists; refusing to start a second deletion" >&2
      exit 1
    fi
    mkdir -p "$state"
    df -h /
    prefix=()
    if [ -n "${FREE_RUNNER_DISK_SUDO-sudo}" ]; then
      read -r -a prefix <<< "${FREE_RUNNER_DISK_SUDO-sudo}"
    fi
    # A new session with no inherited stdio: the workflow step returns at once and the deletion
    # survives it. The exit status is written atomically, only when the deletion has ended.
    setsid bash -c '
      state=$1; shift
      code=0
      "$@" || code=$?
      printf "%s\n" "$code" > "$state/status.partial" && mv -f "$state/status.partial" "$state/status"
    ' free-runner-disk "$state" "${prefix[@]}" rm -rf -- "$@" < /dev/null > "$state/log" 2>&1 &
    printf '%s\n' "$!" > "$state/pid"
    echo "freeing runner disk detached as pid $! ($# path(s)); state in $state"
    ;;
  wait)
    [ "$#" -le 1 ] || usage
    timeout=${1:-900}
    [[ "$timeout" =~ ^[0-9]+$ ]] || { echo "TIMEOUT_SECONDS must be a whole number: $timeout" >&2; exit 2; }
    if [ ! -d "$state" ]; then
      echo "state directory $state does not exist; was start run?" >&2
      exit 1
    fi
    deadline=$((SECONDS + timeout))
    while [ ! -f "$state/status" ]; do
      if [ "$SECONDS" -ge "$deadline" ]; then
        cat "$state/log" 2>/dev/null || true
        echo "::error::runner disk was not freed within ${timeout}s" >&2
        exit 1
      fi
      sleep 1
    done
    cat "$state/log"
    code=$(cat "$state/status")
    if [ "$code" != 0 ]; then
      echo "::error::freeing runner disk exited $code" >&2
      exit 1
    fi
    echo "runner disk freed after ${SECONDS}s of waiting"
    df -h /
    ;;
  *)
    usage
    ;;
esac
