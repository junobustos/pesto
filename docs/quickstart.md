# Quickstart and install

Start a local Pesto host, store one memory, and search it.

## Install

macOS and Linux:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/latest/download/install-host.sh | sh
```

The installer serves `http://127.0.0.1:18080` and prints the API key once.

Windows:

```powershell
irm https://github.com/junobustos/pesto/releases/latest/download/install-host.ps1 | iex
```

Docker Compose:

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
docker compose up --build -d
docker compose exec server python scripts/create_api_key.py local host
```

A source checkout listens on `127.0.0.1:8080`.

## Store and recall

```sh
export PESTO_API_KEY=YOUR_PESTO_API_KEY
curl -sS http://127.0.0.1:18080/memories \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"content":"The workshop keeps spare goggles on the blue shelf."}'
curl -sS -G http://127.0.0.1:18080/memories/search \
  -H "X-API-Key: $PESTO_API_KEY" \
  --data-urlencode "query=Where are the spare goggles?"
```

Use port `8080` after a source checkout. Searching without a Space defaults to Only you.

On macOS, the installer also installs the `pesto` CLI:

```sh
pesto login http://127.0.0.1:18080
pesto send "The workshop keeps spare goggles on the blue shelf."
pesto search "Where are the spare goggles?"
```

## MCP

```json
{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:18080/mcp/",
      "headers": {
        "X-API-Key": "YOUR_PESTO_API_KEY"
      }
    }
  }
}
```

## Next

- [Product demo](../examples/quickstart-demo/)
- [CLI and MCP](cli-and-mcp.md)
- [Self-hosting](self-hosting.md)
- [litica.org](https://litica.org) · [Discord](https://discord.gg/JNWecpmZm) · [Community events](https://www.meetup.com/litica/)
