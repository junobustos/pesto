<p align="center">
  <img src="assets/logo.png" alt="Pesto" width="96">
</p>

<h1 align="center">Pesto</h1>

<p align="center">Local memory for your AI agents, by <a href="https://litica.org">Litica</a>.</p>

<p align="center">
  <a href="https://github.com/junobustos/pesto/releases"><img src="https://img.shields.io/github/v/release/junobustos/pesto?include_prereleases&label=release" alt="Release"></a>
  <a href="https://github.com/junobustos/pesto/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/junobustos/pesto/test.yml?branch=main&label=CI" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT"></a>
</p>

Pesto runs a local memory server on your machine. Store notes, search them, and connect agents over MCP. Shared context lives in Spaces. Private memory stays in Only you.

Install steps, the HTTP API, MCP tools, and host operation are in [docs/](docs/README.md). The published documentation is at [litica.org/pesto/docs](https://litica.org/pesto/docs).

## Install

Requires Docker.

macOS:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-host.sh | sh
```

Linux (the v0.1.0 release installer stops on Linux):

```sh
curl -fsSL https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install-host.sh | sh
```

Windows:

```powershell
irm https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install.ps1 | iex
```

From a source checkout:

```sh
git clone https://github.com/junobustos/pesto.git && cd pesto
docker compose up --build -d
docker compose exec ollama ollama pull qwen2.5:7b
```

The installer prints an API key and serves `http://127.0.0.1:18080`. A source checkout uses port `8080`. See [docs/install.md](docs/install.md) and [docs/quickstart.md](docs/quickstart.md).

## Docs

- [Documentation](docs/README.md)
- [Install](docs/install.md)
- [Quickstart](docs/quickstart.md)
- [CLI and MCP](docs/cli-and-mcp.md)
- [Architecture](docs/architecture.md)
- [Self-hosting](docs/self-hosting.md)
- [Contributing](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Community

Questions: [GitHub Discussions](https://github.com/junobustos/pesto/discussions)

[litica.org](https://litica.org) · [Discord](https://discord.gg/JNWecpmZm)

Pesto is released under the [MIT License](LICENSE).
