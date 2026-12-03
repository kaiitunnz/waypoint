#!/usr/bin/env bash
# Return once a worker session has been stopped with no new events for N minutes.
# Run it as a background job of your harness.
#
# usage: backstop.sh <session-id> [label] [minutes]
#
# Exit 0: the session went quiet. Exit 1: it cannot be read, at the start or
# for N minutes.
set -uo pipefail

sid="${1:-}"
label="${2:-${sid}}"
minutes="${3:-20}"

if [[ -z "${sid}" || ! "${minutes}" =~ ^[1-9][0-9]*$ ]]; then
  echo "usage: backstop.sh <session-id> [label] [minutes]" >&2
  exit 2
fi

probe() {
  waypoint sessions show "${sid}" 2>/dev/null |
    python3 -c 'import json, sys; s = json.load(sys.stdin)["session"]; print(s["status"], s.get("last_event_at"))' 2>/dev/null
}

unreadable() {
  echo "${label} ${sid} unreadable:"
  waypoint sessions show "${sid}" 2>&1 | tail -c 500
  exit 1
}

quiet=0
unread=0
last_event=""
while true; do
  if line="$(probe)"; then
    unread=0
    read -r status event <<<"${line}"
    if [[ "${status}" == running || "${status}" == starting || "${event}" != "${last_event}" ]]; then
      quiet=0
    else
      quiet=$((quiet + 1))
    fi
    last_event="${event}"
    ((quiet >= minutes)) && break
  else
    unread=$((unread + 1))
    # Nothing read yet means a wrong id or a missing CLI: fail at once.
    if [[ -z "${last_event}" ]] || ((unread >= minutes)); then
      unreadable
    fi
  fi
  sleep 60
done

echo "${label} ${sid} quiet for ${minutes}m, status=${status} last_event_at=${event}"
waypoint sessions output "${sid}" --messages 1 --text 2>&1 | tail -c 1500
exit 0
