#!/usr/bin/env bash
# Five-minute product walkthrough against a local Pesto host.
# Run seed_demo.py first. The script never prints the API key.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
STATE="${PESTO_DEMO_STATE:-$ROOT/.quickstart-demo-state.json}"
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
  echo "Missing $STATE. Run: python3 examples/quickstart-demo/seed_demo.py --url $URL" >&2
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
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "quickstart-demo", "top_k": "5"}))' "$ONLY_YOU_QUERY")"
echo

echo
echo "== Space filtering: Harbor workshop =="
HARBOR_ID="$(json_field "spaces.Harbor workshop")"
HARBOR_QUERY="$(json_field queries.harbor)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "quickstart-demo", "namespace_id": sys.argv[2], "top_k": "5"}))' "$HARBOR_QUERY" "$HARBOR_ID")"
echo

echo
echo "== Space filtering: Garden plot =="
GARDEN_ID="$(json_field "spaces.Garden plot")"
GARDEN_QUERY="$(json_field queries.garden)"
auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "quickstart-demo", "namespace_id": sys.argv[2], "top_k": "5"}))' "$GARDEN_QUERY" "$GARDEN_ID")"
echo

OLDER_ID="$(json_field older_session_id)"
SESSION_QUERY="$(json_field queries.session)"

search_session() {
  auth_get "$URL/memories/search?$(python3 -c 'import urllib.parse,sys; print(urllib.parse.urlencode({"query": sys.argv[1], "agent_id": "quickstart-demo", "namespace_id": sys.argv[2], "top_k": "10"}))' "$SESSION_QUERY" "$HARBOR_ID")"
}

search_has() {
  python3 -c 'import json,sys
rows=json.load(sys.stdin)
needle=sys.argv[1].lower()
sys.exit(0 if any(needle in str(row.get("text","")).lower() for row in rows) else 1)' "$1"
}

echo
echo "== Workshop time before undo =="
BEFORE="$(search_session)"
printf '%s\n' "$BEFORE"
if printf '%s' "$BEFORE" | search_has "6:30"; then
  echo "The 6:30 note is still in search. Re-run seed_demo.py before the walkthrough." >&2
  exit 1
fi
if ! printf '%s' "$BEFORE" | search_has "7:00"; then
  echo "The 7:00 note is missing from Harbor workshop search." >&2
  exit 1
fi
echo "Before undo: Harbor workshop search returns 7:00 and not 6:30."

echo
echo "== Receipt for the replaced workshop time =="
RECEIPT="$(auth_get "$URL/memories/${OLDER_ID}/receipt")"
printf '%s\n' "$RECEIPT"
python3 -c 'import json,sys
row=json.load(sys.stdin)
replaced=row.get("replaced_by") or []
if not replaced:
    raise SystemExit("Receipt is missing the supersede link.")
if not row.get("deleted_at"):
    raise SystemExit("Receipt is missing deleted_at.")
print("Receipt shows the 7:00 replacement and the soft delete.")
' <<<"$RECEIPT"

echo
echo "== Undo the delete =="
auth_post "$URL/memories/${OLDER_ID}/undelete" \
  "{\"reason\": \"Restore the earlier posted start time.\"}"
echo

echo
echo "== Workshop time after undo =="
AFTER="$(search_session)"
printf '%s\n' "$AFTER"
if ! printf '%s' "$AFTER" | search_has "6:30"; then
  echo "The 6:30 note did not return to search after undelete." >&2
  exit 1
fi
if ! printf '%s' "$AFTER" | search_has "7:00"; then
  echo "The 7:00 note left search after undelete." >&2
  exit 1
fi
echo "After undo: Harbor workshop search returns both 6:30 and 7:00."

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
  pesto search "Where is the spare laptop key?"
  pesto search "Where are the spare goggles?" --namespace <harbor-space-id>
  pesto search "When does the Thursday workshop start?" --namespace <harbor-space-id>
  pesto receipt <older-session-id>
  pesto undo delete <older-session-id> --reason "Restore the earlier start time"
  pesto search "When does the Thursday workshop start?" --namespace <harbor-space-id>
EOF
