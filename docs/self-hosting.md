# Self-hosting

The host runs in Docker on macOS, Linux, and Windows. Docker Desktop, Colima, and OrbStack work on a Mac once `docker` is on your PATH. The desktop app is macOS only (macOS 11 and later).

| | macOS | Linux | Windows |
|---|---|---|---|
| Host (Docker) | `install-host.sh` | `install-host.sh` | `install-host.ps1` |
| Desktop app | `.dmg` from the release | Not available | Not available |
| `pesto` CLI | `pesto-cli-macos-universal` from the release | `pesto-cli-linux-x86_64` from the release | Use WSL, the HTTP API, or a client on another computer |

Release files are at [github.com/junobustos/pesto/releases](https://github.com/junobustos/pesto/releases).

## Host installer

macOS and Linux:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/latest/download/install-host.sh | sh
```

Windows:

```powershell
irm https://github.com/junobustos/pesto/releases/latest/download/install-host.ps1 | iex
```

The installer downloads the release source, checks its SHA-256 sum, starts Compose project `pesto-host`, and binds the server to `127.0.0.1:18080`. It pulls `ghcr.io/junobustos/pesto-host` for the release and builds from source if the pull fails. It prints an API key once and saves it at `~/.config/pesto/host-api-key` (mode 600). On macOS and Linux x86_64 it installs `pesto` and `pesto-host`.

| Command | What it does |
|---|---|
| `pesto-host status` | `docker compose ps` |
| `pesto-host logs` | Last 100 log lines |
| `pesto-host doctor` | `python scripts/doctor.py` in the server container |
| `pesto-host backup` | `pg_dump` into `~/backups` (mode 600) |
| `pesto-host start` / `pesto-host stop` | Start or stop the stack. Data stays. |
| `pesto-host rotate-key` | New key for label `host`, printed once |
| `pesto-host upgrade` | Reminder to rerun the host installer |

## Source checkout

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
docker compose up --build -d
docker compose exec server python scripts/create_api_key.py local host
```

A source checkout listens on `127.0.0.1:8080`.

On Linux x86_64 the host installer also installs the `pesto` CLI. Other Linux CPUs can build it from source: `cargo build --release --locked --manifest-path cli/Cargo.toml`.

To install only the macOS client:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/latest/download/install-client.sh | sh
```

## Desktop app

Download `Pesto_0.1.1_aarch64.dmg` (Apple Silicon) or `Pesto_0.1.1_x64.dmg` (Intel) from the latest release and drag Pesto to Applications. The app is not signed or notarized. The first time, right-click `Pesto.app`, choose Open, then Open again. In the app, choose Install host.

The desktop app is a client. Its first screen is a profile: a host URL and an API key stored in the OS keychain. Panels are Send, Import, Browse, Status, Agents, API keys, and MCP setup.

## Remote access

Keep the server on `127.0.0.1`. Publish it to a tailnet. Do not use Tailscale Funnel, and do not expose Pesto to the public internet.

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale serve --bg localhost:18080
```

Enable MagicDNS and HTTPS certificates in the [admin console](https://login.tailscale.com/admin/dns). Clients use `https://<your-host>.<tailnet>.ts.net` and the API key. Point `tailscale serve` at the port the process actually uses. A source checkout uses 8080.

## Configuration

The default Compose stack needs no `.env` file. A process you start yourself reads the environment.

| Variable | Role |
|---|---|
| `PESTO_PORT` | Host port published by Compose. Default `8080`. The host installer sets `18080`. |
| `PESTO_IMAGE` | Host image. Default builds `pesto:local`. |
| `DATABASE_URL` or `PESTO_DATABASE_URL` | Postgres URL. Required outside Compose. |
| `PESTO_LLM_PROVIDER` | `local` (default) or `gemini` |
| `PESTO_LLM_MODEL` | Default `qwen2.5:7b` |
| `PESTO_LLM_BASE_URL` | OpenAI-compatible base URL, resolved inside the server container |
| `PESTO_LLM_TIMEOUT` | Model timeout in seconds. Default `300`. |
| `PESTO_EMBED_MODEL_PATH` | Directory of a local embedding model |
| `HF_HUB_OFFLINE` | Set to `1` after the embedding model is cached |
| `GEMINI_API_KEY` | Used when the provider is `gemini` |
| `PESTO_API_KEY` | Key for stdio MCP and `scripts/import_wiki.py` |
| `PESTO_PLAYGROUND` | Set to serve the browser UI at `/playground/` |
| `PESTO_API_DOCS` | Set to serve OpenAPI at `/docs` |

Compose sets `PESTO_PLAYGROUND` and `PESTO_API_DOCS`. An installed host serves `http://127.0.0.1:18080/playground/` and `http://127.0.0.1:18080/docs`.

## Current limits

- Memory organization and linking are early. Topics, links, and dream results can be wrong or sparse.
- The desktop app is macOS only. The Intel build is untested.
- There is no prebuilt Windows `pesto` CLI or desktop app. Linux publishes the CLI for x86_64 only.
- The app and installers are unsigned. The first launch needs right-click, Open.
