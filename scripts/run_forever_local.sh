#!/usr/bin/env bash
# Run the airdrop daemon forever on a VPS / local terminal.
#
#   RUN_INTERVAL_SECONDS=14400 ./scripts/run_forever_local.sh
#
# Defaults: every 4 hours, exponential backoff up to 12 hours on failures.
# Safe to restart: the daemon holds an exclusive lock and dedupes daily check-ins.

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

PYTHON="${PYTHON:-python3}"
INTERVAL="${RUN_INTERVAL_SECONDS:-14400}"
MAX_BACKOFF="${MAX_BACKOFF_SECONDS:-43200}"
DAEMON_ARGS="${DAEMON_ARGS:-}"
MIN_INTERVAL=300

if [ "$INTERVAL" -lt "$MIN_INTERVAL" ]; then
  echo "RUN_INTERVAL_SECONDS=$INTERVAL is too small; using $MIN_INTERVAL" >&2
  INTERVAL=$MIN_INTERVAL
fi

mkdir -p .state logs

# One local loop per workspace.
if command -v flock >/dev/null 2>&1; then
  exec 9>.state/run_forever.lock
  if ! flock -n 9; then
    echo "Another run_forever_local.sh is already running. Exiting."
    exit 0
  fi
fi

stopping=0
trap 'stopping=1; echo; echo "Stopping after the current cycle...";' INT TERM

failures=0
echo "Starting autonomous airdrop hunter loop (interval=${INTERVAL}s, max_backoff=${MAX_BACKOFF}s)"
echo "Logs: logs/daemon.log | Tracker: AIRDROP_TRACKER.md"

while [ "$stopping" -eq 0 ]; do
  echo "--- $(date -u +'%Y-%m-%dT%H:%M:%SZ') starting cycle ---"
  if $PYTHON scripts/autonomous_airdrop_daemon.py --once $DAEMON_ARGS; then
    failures=0
    delay=$INTERVAL
  else
    failures=$((failures + 1))
    shift_count=$failures
    if [ "$shift_count" -gt 5 ]; then shift_count=5; fi
    delay=$((INTERVAL * (1 << shift_count)))
    if [ "$delay" -gt "$MAX_BACKOFF" ]; then delay=$MAX_BACKOFF; fi
    echo "Cycle failed (${failures} in a row). Backing off ${delay}s." >&2
  fi

  echo "Next cycle in ${delay}s."
  remaining=$delay
  while [ "$remaining" -gt 0 ] && [ "$stopping" -eq 0 ]; do
    step=30
    [ "$remaining" -lt "$step" ] && step=$remaining
    sleep "$step"
    remaining=$((remaining - step))
  done
done

echo "Loop stopped."
