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

Pesto is a Litica project.

Pesto runs a local memory server on your machine. Store notes, search them, and connect agents over MCP. Shared context lives in Spaces. Private memory stays in Only you.

Full documentation: [litica.org/pesto/docs](https://litica.org/pesto/docs). Questions: [GitHub Discussions](https://github.com/junobustos/pesto/discussions).

## Install

Most people open the Pesto desktop app and choose Set up Pesto. The app prepares this computer, starts Pesto, and does not ask you to install anything else first.

Developers can use the host installers. These commands follow the latest GitHub release. If a container runtime is missing, the installer installs and starts one. Pass `--no-install-runtime` or `-NoInstallRuntime` to keep the older check-only behavior.

macOS and Linux:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/latest/download/install-host.sh | sh
```

Windows:

```powershell
irm https://github.com/junobustos/pesto/releases/latest/download/install-host.ps1 | iex
```

Source checkout steps are in the [install guide](https://litica.org/pesto/docs/install).

## Quickstart

The installer prints an API key and serves `http://127.0.0.1:18080`.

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

More detail is in the [quickstart](https://litica.org/pesto/docs/quickstart). After `pesto login http://127.0.0.1:18080`, run `pesto connect` to plug Claude Code, Codex, and Cursor into the same memory. `pesto connect --list` shows status. `pesto disconnect <tool>` removes only Pesto. See the [connect guide](https://litica.org/pesto/docs/connect-agents).

## Docs

- [User documentation](https://litica.org/pesto/docs)
- [Architecture](docs/architecture.md)
- [Distribution compliance](docs/distribution-compliance.md)
- [Memory benchmark](evals/BENCHMARK.md)
- [Contributing](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Community

Questions: [GitHub Discussions](https://github.com/junobustos/pesto/discussions)

[litica.org](https://litica.org) · [Discord](https://discord.gg/JNWecpmZm)

Pesto is released under the [MIT License](LICENSE).
