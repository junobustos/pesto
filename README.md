<p align="center">
  <img src="assets/logo.png" alt="Pesto" width="96">
</p>

<h1 align="center">Pesto</h1>

<p align="center">Local memory for your AI agents, by <a href="https://litica.org">Litica</a>.</p>

<p align="center">
  <a href="https://github.com/junobustos/pesto/releases/latest"><img src="https://img.shields.io/github/v/release/junobustos/pesto?label=release" alt="Release"></a>
  <a href="https://github.com/junobustos/pesto/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/junobustos/pesto/test.yml?branch=main&label=CI" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT"></a>
</p>

Pesto runs a local memory server on your machine. Store notes, search them, and connect Claude Code, Codex, Cursor, or Claude Desktop over MCP. Organize shared context into Spaces, and keep private memory in Only you.

## Install

Requires Docker. These commands follow the latest GitHub release.

macOS and Linux:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/latest/download/install-host.sh | sh
```

Windows:

```powershell
irm https://github.com/junobustos/pesto/releases/latest/download/install-host.ps1 | iex
```

Docker Compose, from a source checkout:

```sh
git clone https://github.com/junobustos/pesto.git && cd pesto
docker compose up --build -d
```

## Quickstart

The installer prints an API key and serves `http://127.0.0.1:18080`. A source checkout uses port `8080`.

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

MCP clients use `http://127.0.0.1:18080/mcp/` with header `X-API-Key`.

## Docs

- [Pesto on Litica](https://litica.org/pesto)
- [Architecture](docs/architecture.md)
- [Contributing](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Community

Built by [Litica](https://litica.org), a community for sustainability, creativity, and AI.

[litica.org](https://litica.org) · [Discord](https://discord.gg/JNWecpmZm) · [Community events](https://www.meetup.com/litica/)

Pesto is released under the [MIT License](LICENSE).
