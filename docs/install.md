---
title: "Install Pesto"
description: "Install the Pesto host on macOS, Linux, or Windows."
---

# Install Pesto

The Pesto host runs in Docker on macOS, Linux, and Windows. One host stores your memory. Other computers connect to it as clients.

| | macOS | Linux | Windows |
|---|---|---|---|
| Host | Installer or desktop app | Installer or source checkout | Installer or source checkout |
| Desktop app | Yes, macOS 11 or later | Not available | Not available |
| `pesto` CLI | Included | Build from source | Build from source in WSL |

## Before you start

- Install Docker with Docker Compose and start it.
- Allow time and disk space for the first start. Pesto sets up the server image and downloads a language model.
- Docker memory decides the model. With 10 GiB or more, the installer uses [Qwen2.5 7B](https://ollama.com/library/qwen2.5). With less, it uses Qwen2.5 3B.

## macOS

Use Docker Desktop, Colima, or OrbStack. The installer does not install Docker.

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-host.sh | sh
```

This installs the host, the `pesto` CLI, and the `pesto-host` helper. If you prefer a graphical setup, use the [desktop app](desktop-app.md).

To install only the app and the CLI on a second Mac:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-client.sh | sh
```

## Linux

```sh
curl -fsSL https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install-host.sh | sh
```

This runs the installer from `main` and still installs the v0.1.0 host and the `pesto-host` helper. The `install-host.sh` file attached to the v0.1.0 release stops on Linux, so use the command above. The v0.1.0 host does not include receipts or undo.

If Docker is missing, the installer offers to install it with `apt`. It needs `python3` to check that the host is ready.

To add the CLI, install a current stable Rust toolchain and build it from a source checkout:

```sh
cargo build --release --locked --manifest-path cli/Cargo.toml
sudo install -m 0755 cli/target/release/pesto /usr/local/bin/pesto
```

The CLI stores your key in the OS keychain. On Linux, run a Secret Service such as GNOME Keyring.

## Windows

Install Docker Desktop with the WSL2 engine and start it. Then run this in PowerShell:

```powershell
irm https://raw.githubusercontent.com/junobustos/pesto/main/scripts/install.ps1 | iex
```

This installs the v0.1.0 host and the `pesto-host` helper. Open a new terminal and run `pesto-host status`.

There is no native Windows `pesto` CLI. Use the [HTTP API](http-api.md), build the CLI inside WSL, or connect from another computer.

## What the installer does

1. Downloads the release source and checks its SHA-256 sum.
2. Starts the Docker Compose project `pesto-host` on `http://127.0.0.1:18080`.
3. Creates an API key and prints it once.
4. Downloads the language model.

The key is saved at `~/.config/pesto/host-api-key`. On Windows that is `%USERPROFILE%\.config\pesto\host-api-key`. Running the installer again keeps a working key and your data.

The installers currently install the v0.1.0 release. That host does not include receipts or undo. Those features are on `main`. To use them now, [run from source](#run-from-source).

## Run from source

Use a source checkout to run the latest `main` branch.

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
docker compose up --build -d
docker compose exec ollama ollama pull qwen2.5:7b
docker compose exec server python scripts/create_api_key.py local host
```

A source checkout listens on `http://127.0.0.1:8080`. Replace `18080` with `8080` in the examples in these docs. Compose does not download the model for you, so keep the `ollama pull` step.

## Check the install

```sh
curl -sS http://127.0.0.1:18080/health
```

You should see `{"status":"ok"}`.

## Next

[Save your first memory](quickstart.md). If something fails, see [Troubleshooting](troubleshooting.md).
