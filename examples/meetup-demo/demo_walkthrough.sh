#!/usr/bin/env bash
# Live meetup walkthrough against a local Pesto host.
# Run seed_demo.py first. The script never prints the API key.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
STATE="${PESTO_DEMO_STATE:-$ROOT/.meetup-demo-state.json}"
URL="${PESTO_URL:-http://127.0.0.1:8080}"
KEY="${PESTO_API_KEY:-}"

if [ -z "$KEY" ] && [ -f "$HOME/.config/pesto/host-api-key" ]; then
  KEY="$(tr -d '\r\n' < "$HOME/.config/pesto/host-api-key")"
fi
if [ -z "$KEY" ]; then
  echo "Set PESTO_API_KEY or install a host key at ~/.config/pesto/host-api-key." >&2
  exit 1
fi
if [ ! -f "$STATE" ]; then
  echo "Missing $STATE. Run: python3 examples/meetup-demo/seed_demo.py --url $URL" >&2
  exit 1
fi

json_field() {
  python3 -c 'import json,sys; data=json.load(open(sys.argv[1]));
path=sys.argv[2].split(".")
cur=data
for part in path:
    cur=cur[part]
print(cur)' "$STATE" "$1"
}

auth_get() {
  curl -fsS -H "X-API-Key: ${KEY}" -H "Accept: application/json" "$1"
}

auth_post() {
  curl -fsS -H "X-API-Key: ${KEY}" -H "Accept: application/json" \
    -H "Content-Type: application/json" -d "$2" "$1"
}

echo "== Health =="
curl -fsS "$URL/health"
echo

echo
echo "== Recall in Only you =="
ONLY_YOU_QUERY="$(json_field queries.only_you)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "meetup-demo", "top_k": "5"}))' "$ONLY_YOU_QUERY")"
echo

echo
echo "== Space filtering: Harbor workshop =="
HARBOR_ID="$(json_field "spaces.Harbor workshop")"
HARBOR_QUERY="$(json_field queries.harbor)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "meetup-demo", "namespace_id": sys.argv[2], "top_k": "5"}))' "$HARBOR_QUERY" "$HARBOR_ID")"
echo

echo
echo "== Space filtering: Garden plot =="
GARDEN_ID="$(json_field "spaces.Garden plot")"
GARDEN_QUERY="$(json_field queries.garden)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "meetup-demo", "namespace_id": sys.argv[2], "top_k": "5"}))' "$GARDEN_QUERY" "$GARDEN_ID")"
echo

OLDER_ID="$(json_field older_meetup_id)"
NEWER_ID="$(json_field newer_meetup_id)"

echo
echo "== Receipt for the superseded meetup time =="
auth_get "$URL/memories/${OLDER_ID}/receipt"
echo

echo
echo "== Undo the supersede =="
auth_post "$URL/memories/supersede/undo" \
  "{\"newer_id\": ${NEWER_ID}, \"older_id\": ${OLDER_ID}, \"reason\": \"Meetup demo: restore the earlier posted start time.\"}"
echo

echo
echo "== Recall the meetup time after undo =="
MEETUP_QUERY="$(json_field queries.meetup)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "meetup-demo", "namespace_id": sys.argv[2], "top_k": "5"}))' "$MEETUP_QUERY" "$HARBOR_ID")"
echo

cat <<'EOF'

== MCP client config (Claude Desktop / Cursor) ==
Paste this into the MCP settings. Replace YOUR_PESTO_API_KEY with the host
key. Use port 18080 after the macOS installer.

{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:8080/mcp/",
      "headers": {
        "X-API-Key": "YOUR_PESTO_API_KEY"
      }
    }
  }
}

Equivalent pesto CLI commands, after pesto login:
  pesto search "Where is the spare demo laptop key?"
  pesto search "Where are the spare goggles?" --namespace <harbor-space-id>
  pesto receipt <older-meetup-id>
  pesto undo supersede <newer-meetup-id> <older-meetup-id> --reason "Meetup demo"
EOF
