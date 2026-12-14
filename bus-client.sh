#!/bin/sh
# muse-bus client: token via header file, never in argv (M-3); worker URL-encoded, IDs numeric (L-10)
set -eu
: "${MUSE_BUS_URL:=http://127.0.0.1:8765}"
: "${MUSE_BUS_TOKEN:?Set MUSE_BUS_TOKEN}"
HDR=$(mktemp)
trap 'rm -f "$HDR"' EXIT
printf 'Authorization: Bearer %s\n' "$MUSE_BUS_TOKEN" >"$HDR"
usage() { echo 'Usage: bus-client.sh next WORKER | claim ID | deliver ID RESULT [FILE ...] | status | create TITLE BODY WORKER [PRIORITY]' >&2; exit 2; }
check_id() { case $1 in ''|*[!0-9]*) usage ;; esac; }
case "${1:-}" in
  next) [ "$#" = 2 ] || usage
        worker_enc=$(printf %s "$2" | python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.stdin.read(), safe=""))')
        curl -fsS -H @"$HDR" "$MUSE_BUS_URL/tasks/next?worker=$worker_enc" ;;
  claim) [ "$#" = 2 ] || usage; check_id "$2"
        curl -fsS -X POST -H @"$HDR" -H 'Content-Type: application/json' -d '{}' "$MUSE_BUS_URL/tasks/$2/claim" ;;
  deliver)
    [ "$#" -ge 3 ] || usage
    shift; id=$1; check_id "$id"; result=$2; shift 2
    payload=$(python3 -c 'import json,sys; print(json.dumps({"result":sys.argv[1],"files":sys.argv[2:]}))' "$result" "$@")
    curl -fsS -X POST -H @"$HDR" -H 'Content-Type: application/json' -d "$payload" "$MUSE_BUS_URL/tasks/$id/deliver" ;;
  status) [ "$#" = 1 ] || usage; curl -fsS -H @"$HDR" "$MUSE_BUS_URL/status" ;;
  create)
    [ "$#" -ge 4 ] && [ "$#" -le 5 ] || usage
    python3 -c 'import json,sys; print(json.dumps({"title":sys.argv[1],"body":sys.argv[2],"worker":sys.argv[3],"priority":int(sys.argv[4])}))' "$2" "$3" "$4" "${5:-0}" |
      curl -fsS -X POST -H @"$HDR" -H 'Content-Type: application/json' --data-binary @- "$MUSE_BUS_URL/tasks" ;;
  *) usage ;;
esac
