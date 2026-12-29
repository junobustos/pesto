---
title: "Connect an agent"
description: "Give Claude Code, Codex, Cursor, or your own agent access to Pesto."
---

# Connect an agent

Agents talk to Pesto over MCP at `http://127.0.0.1:18080/mcp/`. Every request sends the `X-API-Key` header.

## 1. Create a key for the agent

Give each agent its own key. A key bound to an agent can act only as that agent.

```sh
curl -sS "$PESTO_URL/keys" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"label":"coding assistant","agent_id":"coder"}'
```

Copy the `api_key` value from the response. Pesto shows it once. Then make it available to your client:

```sh
export PESTO_AGENT_KEY=YOUR_AGENT_KEY
```

## 2. Add Pesto to your client

### Claude Code

```sh
claude mcp add --transport http pesto http://127.0.0.1:18080/mcp/ \
  --header "X-API-Key: $PESTO_AGENT_KEY"
```

To share a project config without the key, put this in `.mcp.json`:

```json
{
  "mcpServers": {
    "pesto": {
      "type": "http",
      "url": "http://127.0.0.1:18080/mcp/",
      "headers": { "X-API-Key": "${PESTO_AGENT_KEY}" }
    }
  }
}
```

### Codex

Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.pesto]
url = "http://127.0.0.1:18080/mcp/"
env_http_headers = { "X-API-Key" = "PESTO_AGENT_KEY" }
```

### Cursor

Add this to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:18080/mcp/",
      "headers": { "X-API-Key": "${env:PESTO_AGENT_KEY}" }
    }
  }
}
```

### Claude Desktop

`claude_desktop_config.json` starts local command servers. Use the third-party [mcp-remote](https://github.com/geelen/mcp-remote) bridge, which needs Node.js:

```json
{
  "mcpServers": {
    "pesto": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:18080/mcp/", "--transport", "http-only", "--header", "X-API-Key:${PESTO_AGENT_KEY}"],
      "env": { "PESTO_AGENT_KEY": "YOUR_AGENT_KEY" }
    }
  }
}
```

### Other MCP clients

Use any client that supports Streamable HTTP and custom headers:

```json
{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:18080/mcp/",
      "headers": { "X-API-Key": "YOUR_AGENT_KEY" }
    }
  }
}
```

## 3. Try it

Ask your agent: "Remember in Pesto that the Harbor workshop keeps spare goggles on the blue shelf." Later, in a new chat, ask: "Check Pesto. Where are the spare goggles?"

The agent uses `add_memory` and `search_memory`. See all [MCP tools](cli-and-mcp.md#mcp-tools).

## Use the CLI from scripts

An agent or script that runs shell commands can use the `pesto` CLI after `pesto login`:

```sh
echo "The Garden plot stores spare gloves in the green crate." | pesto send
pesto search "Where are the spare gloves?" --limit 3
```

The CLI uses the key saved by `pesto login`. Log in with the agent's key if the script should act as that agent.

## Build your own integration

Call the [HTTP API](http-api.md) directly. This Python example uses only the standard library:

```python
import json, os, time, urllib.parse, urllib.request

URL = os.environ.get("PESTO_URL", "http://127.0.0.1:18080")
KEY = os.environ["PESTO_AGENT_KEY"]

def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method,
        headers={"X-API-Key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as res:
        return json.load(res)

call("POST", "/memories", {"content": "Room 4 has a whiteboard and a kettle."})
query = urllib.parse.urlencode({"query": "What is in Room 4?", "top_k": 3})
for _ in range(30):
    hits = call("GET", "/memories/search?" + query)
    if hits:
        print(hits[0]["text"])
        break
    time.sleep(2)
```

A fuller example is in [examples/first_memory.py](../examples/first_memory.py).

## Stdio MCP

Pesto also has a stdio server, `python -m pesto_server.stdio`. It connects to Postgres directly and needs `DATABASE_URL`, model settings, and `PESTO_API_KEY`. The default Compose stack does not publish Postgres, so use HTTP MCP with a Docker host.
