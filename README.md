<p align="center">
  <img src="assets/logo.png" alt="Pesto" width="120">
</p>

<h1 align="center">Pesto</h1>

<p align="center">Self-hosted memory for AI agents and people.</p>

<p align="center">by <a href="https://litica.org">Litica</a></p>

<p align="center">
  <a href="https://github.com/junobustos/pesto/releases"><img src="https://img.shields.io/github/v/release/junobustos/pesto?label=release" alt="Release"></a>
  <a href="https://github.com/junobustos/pesto/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/junobustos/pesto/test.yml?branch=main&label=CI" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT"></a>
  <a href="#installation"><img src="https://img.shields.io/badge/host-macOS%20%7C%20Linux%20%7C%20Windows%20(Docker)-555" alt="Host: macOS, Linux, Windows (Docker)"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.13%2B-3776AB" alt="Python 3.13+"></a>
</p>

<p align="center">
  <a href="https://litica.org">Litica</a>
  ·
  <a href="https://discord.gg/JNWecpmZm">Discord</a>
  ·
  <a href="https://www.meetup.com/litica/">Events</a>
  ·
  <a href="#five-minute-quickstart">5-minute quickstart</a>
  ·
  <a href="#installation">Install</a>
  ·
  <a href="ROADMAP.md">Roadmap</a>
  ·
  <a href="CHANGELOG.md">Changelog</a>
  ·
  <a href="https://github.com/junobustos/pesto/releases">Releases</a>
  ·
  <a href="https://github.com/junobustos/pesto/issues">Issues</a>
</p>

**Builders:** join [Litica](https://litica.org), talk on [Litica's Discord](https://discord.gg/JNWecpmZm), and come to the [monthly events](https://www.meetup.com/litica/). Start a local host in about five minutes with the [quickstart](#five-minute-quickstart) and the prebuilt image `ghcr.io/junobustos/pesto-host`. The live meetup script is in [examples/meetup-demo/](examples/meetup-demo/). See [ROADMAP.md](ROADMAP.md) and [CHANGELOG.md](CHANGELOG.md).

Pesto is Litica's self-hosted memory server for AI agents and people. One host runs the server, Postgres with pgvector, and a local model. Agents and people reach it over HTTP and over MCP at `/mcp`. A write is accepted and processed in the background. Search ranks stored memories by relevance, with salience, rehearsal, and age as smaller signals. This is early software. Keep another copy of anything you cannot lose.

## Five-minute quickstart

Docker must already be running. From a source checkout:

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
export PESTO_IMAGE=ghcr.io/junobustos/pesto-host:latest
if docker compose pull; then
  docker compose up -d
else
  echo "The published image is not available. Building from source."
  docker compose up --build -d
fi
docker compose exec server python scripts/create_api_key.py local host
```

Then store and recall one fictional memory. A source checkout listens on `127.0.0.1:8080`. The longer install notes are below, and [QUICKSTART.md](QUICKSTART.md) is the same path with the first `pesto` commands.

## How it works

One computer is the host. It runs the stack in plain Docker: the Pesto server, Postgres (pgvector), and Ollama. Any number of lightweight clients send memories, import a wiki, and check health. A client does not run Docker, Postgres, or the model. The usual remote path is Tailscale, with the server bound to `127.0.0.1` and published only on the tailnet.

```mermaid
flowchart LR
  subgraph clients [Lite clients]
    Desktop[Desktop app]
    CLI[pesto CLI]
  end
  subgraph host [Host in Docker]
    Server[Pesto server]
    DB[(Postgres + pgvector)]
    Model[Ollama]
  end
  Desktop -->|HTTP or HTTPS| Server
  CLI -->|HTTP or HTTPS| Server
  Server --> DB
  Server --> Model
```

A source checkout listens on port 8080. The host installer listens on `127.0.0.1:18080` so the two can run on the same machine.

## Biological inspiration

Pesto borrows a few operations from human memory, and only those that the server actually runs.

Capture stores a memory with a local embedding (`sentence-transformers/all-MiniLM-L6-v2` unless `PESTO_EMBED_MODEL_PATH` points at another directory). Consolidation is the dream pass: an NREM-style stage turns aging clusters into a gist and soft-archives the sources only after a replay check, and a REM-style stage adds associative links. Recall is search. Scoring uses relevance first, then small adjustments for salience, how often a memory has been retrieved, and how long it has been since it was used. Soft-archived memories drop out of search. They are not deleted. An explicit delete is a separate HTTP call. Namespaces are separate memory spaces, each with a read policy and a write policy of `grant` or `open`.

Dream does not run on a timer inside Compose. Start it with `POST /dream`, the MCP `dream` tool, the desktop Status panel, or `scripts/dream_sweep.py`.

## Features

- HTTP API for memories, search, documents, namespaces, topics, keys, and a graph view
- MCP tools on `/mcp`, including add, search, documents, topics, pins, relations, and dream
- Open Knowledge Format wiki import, with a dry run and a lenient parser
- Local embeddings and a local model by default, with an optional Gemini extra
- API keys in the tenant, including keys bound to one agent
- A desktop client and a small `pesto` CLI that store the key in the OS keychain
- A host helper, `pesto-host`, for status, logs, doctor, backup, and key rotation

## Installation

Pesto v0.1.0 is a preview. The host runs in Docker on macOS, Linux, and Windows, so you need Docker installed and running. On a Mac, Docker Desktop, Colima, and OrbStack work once `docker` is on your PATH. The installer does not install Docker. The desktop app is macOS only (macOS 11 and later). Apple Silicon and Intel builds are published. The Intel build is untested.

| | macOS | Linux | Windows |
|---|---|---|---|
| Host (Docker) | `install-host.sh` | Source checkout, `docker compose up --build` | Source checkout, or `scripts/install-host.ps1` |
| Desktop app | `.dmg` from the release | Not available | Not available |
| `pesto` CLI | `pesto-cli-macos-universal` from the release | Build from source | Use WSL, the HTTP API, or a client on another computer (see below) |

The v0.1.0 release has no prebuilt Linux or Windows files. `install-host.sh` and `install-client.sh` stop on Linux before downloading anything. On Linux and Windows, use the host from a source checkout, as described under [Linux and Windows](#linux-and-windows).

Release files are at [github.com/junobustos/pesto/releases](https://github.com/junobustos/pesto/releases). A step-by-step guide is in `QUICKSTART.md` on the release page.

### Desktop app

Download `Pesto_0.1.0_aarch64.dmg` (Apple Silicon) or `Pesto_0.1.0_x64.dmg` (Intel) from the release and drag Pesto to Applications. The app is not signed or notarized. The first time, right-click `Pesto.app`, choose Open, then Open again. In the app, choose "Install host" on the first screen. That builds the server from the source bundled in the app and starts it as Compose project `pesto-host`.

### Host from the command line (macOS)

On macOS, with Docker running:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-host.sh | sh
```

The installer downloads the release source and checks its SHA-256 sum. It starts Compose project `pesto-host` from `~/.local/share/pesto/host/src/docker-compose.yml`, binds the server to `127.0.0.1:18080`, and pulls `qwen2.5:7b`, or `qwen2.5:3b` when Docker reports under 10 GiB of memory. The installer pulls `ghcr.io/junobustos/pesto-host` for the release tag when that image is published, and builds from source if the pull fails. The first start still downloads the model, which takes several minutes. It prints an API key once and saves it at `~/.config/pesto/host-api-key` (mode 600). A rerun keeps a working key and does not print it again. It installs `pesto` and `pesto-host` in `/usr/local/bin` when that directory is writable, otherwise in `~/.local/bin`.

`pesto-host` talks to that Compose project:

| Command | What it does |
|---|---|
| `pesto-host status` | `docker compose ps` |
| `pesto-host logs` | Last 100 log lines |
| `pesto-host doctor` | `python scripts/doctor.py` in the server container |
| `pesto-host backup` | `pg_dump` into `~/backups` (mode 600). If the dump fails, the server is started again. |
| `pesto-host start` / `pesto-host stop` | Start or stop the stack. Data stays. |
| `pesto-host rotate-key` | New key for label `host`, via `--replace-label`, printed once |
| `pesto-host upgrade` | Reminder to rerun the host installer |

The same actions without the helper:

```sh
FILE=$HOME/.local/share/pesto/host/src/docker-compose.yml
docker compose -p pesto-host -f "$FILE" ps
```

### Linux and Windows

The host is the same Docker Compose stack on every system. From a source checkout, with Docker running:

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
export PESTO_IMAGE=ghcr.io/junobustos/pesto-host:latest
if docker compose pull; then
  docker compose up -d
else
  docker compose up --build -d
fi
docker compose exec server python scripts/create_api_key.py local host
```

`docker compose up --build -d` still builds `pesto:local` from this checkout when `PESTO_IMAGE` is unset.

A source checkout listens on `127.0.0.1:8080`. The key is printed once.

On Windows, `scripts/install-host.ps1` in the repository installs the host the same way the macOS installer does: it downloads `pesto-source.tar.gz` from the release, checks its SHA-256 sum, starts Compose project `pesto-host` on `127.0.0.1:18080`, and installs the `pesto-host` helper. It is not a release asset, and it does not pin the v0.1.0 tag the way the shell installers do. GitHub's "latest" skips pre-releases, so set the tag first:

```powershell
$env:PESTO_RELEASE_TAG = "v0.1.0"
Invoke-WebRequest https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install-host.ps1 -OutFile install-host.ps1
powershell -ExecutionPolicy Bypass -File .\install-host.ps1
```

The `pesto` CLI builds from source on Linux with a current stable Rust toolchain: `cargo build --release --locked --manifest-path cli/Cargo.toml`. It stores the key in a Secret Service keyring, such as GNOME Keyring. On Windows the CLI compiles, but it has no Windows credential store, so the saved key does not carry over to the next command. Use it in WSL, use the HTTP API, or use a client on another computer.

### Command-line client

To install only the `pesto` command and the desktop app on another Mac, without a host:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-client.sh | sh
```

It copies `Pesto.app` to `~/Applications` and `pesto` to `/usr/local/bin` when that directory is writable, otherwise to `~/.local/bin`. It never uses `sudo`. If `~/.local/bin` is used, it prints a line to add to `~/.zshrc`.

## Known issues

- Memory organization and linking are early. Topics, links, and dream results can be wrong or sparse.
- The desktop app has rough edges.
- The desktop app is macOS only. The Intel build is untested. The host runs on Linux and Windows with Docker.
- The v0.1.0 release has no prebuilt Linux or Windows files. `install-host.sh` stops on Linux, and `scripts/install-host.ps1` needs `PESTO_RELEASE_TAG=v0.1.0`.
- The app and installers are unsigned. The first launch needs right-click, Open.

## Quick start

On the host, after the installer finishes:

```sh
pesto login http://127.0.0.1:18080
pesto send "I keep my green notebook in the tool shed."
```

`pesto send` reads stdin when you pass no text. From another computer, log in with the tailnet URL:

```sh
pesto login https://<your-host>.<tailnet>.ts.net
printf '%s\n' "I keep my green notebook in the tool shed." | pesto send
```

Wiki import needs a Space. `pesto namespace create` makes one. Policies are `grant` or `open`. Both default to `grant`. `pesto namespace list` prints the id that `--namespace` expects.

```sh
pesto namespace create notes --read open --write open
pesto namespace list
pesto import ./wiki --namespace <space-id>
pesto import ./wiki --namespace <space-id> --lenient --dry-run
```

Search from the CLI with `pesto search`. Omit `--namespace` to search Only you.

```sh
pesto search "Where do I keep my notebook?"
pesto search "Where do I keep my notebook?" --namespace <space-id>
```

`pesto status` reads `/health`, then `/status`. Plain HTTP is accepted for `localhost`, `127.0.0.1`, a name ending in `.ts.net`, and an address in `100.64.0.0/10`. Use HTTPS for every other host.

## Remote access

Keep the server on `127.0.0.1`. Publish it to a tailnet. Do not use Tailscale Funnel, and do not expose Pesto to the public internet.

On the host:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

In the [admin console](https://login.tailscale.com/admin/dns), enable MagicDNS and HTTPS certificates. Then:

```sh
sudo tailscale serve --bg localhost:18080
```

`serve` needs sudo unless you run `sudo tailscale set --operator=$USER` once. Clients use `https://<your-host>.<tailnet>.ts.net` and the API key.

An installed host serves the API on port 18080. Point `tailscale serve` at the port the process actually uses. A source checkout uses 8080.

## CLI

There is no `logout` command. `pesto login` replaces the saved host and key. The key stays in the OS keychain.

| Command | What it does |
|---|---|
| `pesto login <url>` | Check `/health`, then save the URL and read the API key |
| `pesto send [--agent ID] [--namespace ID] [text]` | Queue one memory. Reads stdin when `text` is omitted |
| `pesto search <query> [--namespace ID] [--limit N]` | Search a Space, or Only you when `--namespace` is omitted |
| `pesto namespace create <name> [--read open\|grant] [--write open\|grant]` | Create a Space |
| `pesto namespace list` | List Spaces and their ids |
| `pesto import <dir> --namespace ID [--agent ID] [--dry-run] [--lenient]` | Pack a wiki directory and upload it into a Space. `--namespace` is required |
| `pesto status` | Read `/health`, then `/status` |
| `pesto receipt <id>` | Show who wrote a memory and why it changed |
| `pesto undo archive <id> --reason TEXT` | Make an archived memory active again |
| `pesto undo delete <id> --reason TEXT` | Undo a soft delete |
| `pesto undo supersede <newer> <older> --reason TEXT` | Reverse a supersede. The older memory becomes active again. The newer memory stays. |
| `pesto purge <id> --reason TEXT` | Hard-delete a memory |
| `pesto help` | Print the commands above |

## Configuration

The default Compose stack needs no `.env` file. A process you start yourself reads the environment. It does not load `.env` for you. Names and defaults below match the server and `.env.example`.

| Variable | Role |
|---|---|
| `PESTO_PORT` | Host port published by Compose. Default `8080`. The host installer sets `18080`. |
| `DATABASE_URL` or `PESTO_DATABASE_URL` | Postgres URL. Required outside Compose. |
| `PESTO_LLM_PROVIDER` | `local` (default) or `gemini` |
| `PESTO_LLM_MODEL` | Default `qwen2.5:7b` |
| `PESTO_LLM_BASE_URL` | OpenAI-compatible base URL, resolved inside the server container |
| `PESTO_LLM_TIMEOUT` | Model timeout in seconds. Default `300`. |
| `PESTO_LLM_API_KEY` | Key for a model server that requires one |
| `PESTO_RF_CONCURRENCY` | How many reference-frame calls run at once. Default `1`. |
| `PESTO_EMBED_MODEL_PATH` | Directory of a local embedding model. Default is all-MiniLM-L6-v2. |
| `HF_HUB_OFFLINE` | Set to `1` after the embedding model is cached |
| `GEMINI_API_KEY` | Used when the provider is `gemini`. Install the `gemini` extra first. |
| `PESTO_API_KEY` | Key for stdio MCP and `scripts/import_wiki.py` |
| `PESTO_STDIO_AUTH` | `local` for unauthenticated stdio. Do not set it together with `PESTO_API_KEY`. |
| `PESTO_TENANT_ID` | Tenant for local stdio. Default `default`. Must match the key when both are set. |
| `PESTO_IMPORT_AUTH` | `local` for an unauthenticated wiki import. Do not combine it with `PESTO_API_KEY`. |
| `PESTO_MAX_AGENTS_PER_NAMESPACE` | Default `32`. Integer from 1 to 500. |
| `PESTO_MAX_ACTIVE_KEYS_PER_TENANT` | Default `64`. Integer from 1 to 500. |
| `PESTO_LRU_MAX_SIZE` | In-memory instance cache. Default `1000`. |
| `PESTO_MAX_WIKI_ARCHIVE_BYTES` | Upload cap. Default 25 MiB. |
| `PESTO_PLAYGROUND` | Set to serve the browser UI at `/playground/` |
| `PESTO_API_DOCS` | Set to serve OpenAPI at `/docs` |
| `PESTO_CORS_ORIGINS` | Comma-separated origins. Off when unset. |

Compose sets `PESTO_PLAYGROUND` and `PESTO_API_DOCS`. An installed host therefore serves `http://127.0.0.1:18080/playground/` and `http://127.0.0.1:18080/docs`.

## API and MCP

Authenticate with `X-API-Key`. `GET /health` returns `{"status":"ok"}` and does not need a key.

| Method | Path | Role |
|---|---|---|
| `POST` | `/memories` | Queue one memory (202) |
| `POST` | `/memories/batch` | Queue several memories |
| `GET` | `/memories/search` | Search. Query parameter `query`. |
| `GET` | `/memories` | Recent memories |
| `GET` | `/memories/{id}/receipt` | Who wrote a memory, what it replaced, and why it changed |
| `DELETE` | `/memories/{id}` | Soft-delete one memory. Optional query `reason`. It can be restored. |
| `POST` | `/memories/{id}/restore` | Make an archived memory active again. Body `{"reason": "..."}`. |
| `POST` | `/memories/{id}/undelete` | Undo a soft delete. Body `{"reason": "..."}`. |
| `POST` | `/memories/supersede/undo` | Reverse a supersede. The older memory becomes active again. The newer memory stays. Body `{"newer_id", "older_id", "reason"}`. |
| `POST` | `/memories/{id}/purge` | Hard-delete a memory. Tenant-admin key. The receipt keeps the reason and drops the text. |
| `POST` | `/documents` | Queue a document |
| `GET` / `POST` | `/namespaces` | List or create a namespace |
| `POST` | `/dream` | Start a consolidation pass (202). Admin key. |
| `GET` | `/dream/runs/{run_id}` | Read that pass |
| `POST` | `/wiki/validate` and `/wiki/import` | Check or load an OKF archive |
| `GET` | `/status` | Database status. For a local model, whether its base URL answers. Admin key. |
| `POST` / `GET` / `DELETE` | `/keys` | Mint, list, and revoke keys |

MCP is mounted at `/mcp`. The tools are `add_memory`, `search_memory`, `add_documents`, `add_memories_batch`, `dream`, topic create/rename/gist tools, pin and unpin for memories and topics, `add_relation` (`supersedes` or `contradicts`), `get_memory_receipt`, `restore_memory`, `undelete_memory`, `undo_supersede`, and `purge_memory`.

A receipt names the agent and API key that wrote the memory, the session and source, the original text, what it replaced, and a reason for each supersede, archive, merge, delete, and undo. Dream passes write that reason themselves. Undo of a supersede puts the older memory back into search and leaves the newer memory in place, because the newer note may still be true and may have replaced more than one older note. Deleting the newer note is a separate step. An agent without write access to a Space cannot undo a memory there. A tenant-admin key can. Soft-deleted memories stay out of search until undelete. Purge, deleting one agent's private memories, and clearing an agent's memories remove the row and the stored text. The receipt for a purged memory keeps ids, the action, timestamps, and the reason, and no longer includes the text. Only a tenant-admin key can purge.

Stdio MCP is `python -m pesto_server.stdio`. It refuses to start until `PESTO_API_KEY` or `PESTO_STDIO_AUTH=local` is set. The default Compose stack does not publish Postgres, so HTTP MCP is the path for a containerized host.

See [docs/wiki-import.md](docs/wiki-import.md) for the import format, [examples/README.md](examples/README.md) for a small HTTP example, and [examples/meetup-demo/](examples/meetup-demo/) for the five-minute meetup demo.

## Desktop app

The desktop app is a client. Its first screen is a profile: a host URL and an API key stored in the OS keychain for that profile.

The panels are Send, Import, Browse, Status, Agents, API keys, and MCP setup. Browse can search, list topics, and add a `supersedes` or `contradicts` relation. The memory inspector shows the receipt: who wrote the note, the session, and the reason it was archived, replaced, or deleted. Restore, undo delete, and undo replacement are on that panel. Status can start a dream. A local-model panel is shown only for a loopback profile. It manages a llama.cpp process on that computer and does not change the host configuration. The client install does not download a model.

The macOS builds are unsigned.

## Development

Use Python 3.13 and PDM 2.26.6 or later. The steps, test commands, and migration rules are in [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities through [SECURITY.md](SECURITY.md). Third-party terms are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

```sh
pdm sync -G server -G cli -G documents -G gemini
pdm run ruff check .
pdm run pytest tests/ pesto_server/tests/
```

The desktop crate is `desktop/src-tauri`. The lite CLI crate is `cli/`. CI is [`.github/workflows/test.yml`](.github/workflows/test.yml).

## Related projects

[Litica](https://litica.org) builds human-inspired memory for AI agents. Its line is "Next-gen approach to biological, sustainable, and easy AI." Pesto is the self-hosted server. Builders meet on [Litica's Discord](https://discord.gg/JNWecpmZm) and at the [monthly events](https://www.meetup.com/litica/).

## License

Pesto is released under the MIT License. Copyright (c) 2026 Litica, Inc. The full text is in [LICENSE](LICENSE).

## Star history

[![Star history](https://api.star-history.com/svg?repos=junobustos/pesto&type=Date)](https://www.star-history.com/#junobustos/pesto&Date)
