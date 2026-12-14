#!/bin/bash
# Worker client. Set MUSE_BUS_TOKEN or provide a readable token file.
set -eu
: "${MUSE_BUS_URL:=http://127.0.0.1:8765}"
: "${MUSE_BUS_WORKER:=xiaoer}"
if [ -n "${MUSE_BUS_TOKEN:-}" ]; then
  token=$MUSE_BUS_TOKEN
elif [ -r "${MUSE_BUS_TOKEN_FILE:-/etc/muse-bus/token}" ]; then
  token=$(cat "${MUSE_BUS_TOKEN_FILE:-/etc/muse-bus/token}")
else
  echo 'Set MUSE_BUS_TOKEN or MUSE_BUS_TOKEN_FILE' >&2
  exit 2
fi
HDR=$(mktemp)
trap 'rm -f "$HDR"' EXIT
printf 'Authorization: Bearer %s\n' "$token" >"$HDR"
unset token
usage() { echo 'usage: bus-worker.sh next|claim <id>|deliver <id> <json>|status' >&2; exit 2; }
case "${1:-}" in
  next) [ "$#" = 1 ] || usage
        worker_enc=$(printf %s "$MUSE_BUS_WORKER" | python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.stdin.read(), safe=""))')
        curl -fsS -H @"$HDR" "$MUSE_BUS_URL/tasks/next?worker=$worker_enc" ;;
  claim) [ "$#" = 2 ] || usage
         case $2 in ''|*[!0-9]*) usage ;; esac
         curl -fsS -X POST -H @"$HDR" -H 'Content-Type: application/json' -d '{}' "$MUSE_BUS_URL/tasks/$2/claim" ;;
  deliver) [ "$#" = 3 ] || usage
           case $2 in ''|*[!0-9]*) usage ;; esac
           printf '%s' "$3" | python3 -m json.tool >/dev/null || { echo 'deliver payload is not valid JSON' >&2; exit 2; }
           curl -fsS -X POST -H @"$HDR" -H 'Content-Type: application/json' -d "$3" "$MUSE_BUS_URL/tasks/$2/deliver" ;;
  status) [ "$#" = 1 ] || usage; curl -fsS -H @"$HDR" "$MUSE_BUS_URL/status" ;;
  *) usage ;;
esac
