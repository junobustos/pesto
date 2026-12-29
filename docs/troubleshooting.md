---
title: "Troubleshooting"
description: "Fix common Pesto setup and usage problems."
---

# Troubleshooting

Start with these two checks:

```sh
pesto-host status
pesto-host doctor
```

On a source checkout, use `docker compose ps` and `docker compose exec server python scripts/doctor.py`.

## Install

**Docker is not installed or not running.** Start Docker Desktop, Colima, or OrbStack on macOS, or Docker Desktop on Windows. On Linux, run `sudo systemctl enable --now docker`.

**Permission denied from Docker on Linux.** Run `sudo usermod -aG docker $USER`, then log out and back in.

**The v0.1.0 installer stops on Linux.** Use the Linux command in [Install](install.md#linux).

**The host did not become ready.** Run `docker compose -p pesto-host logs`. The first start can take several minutes.

**macOS will not open the app.** Control-click the app and choose Open, or use Open Anyway in System Settings, Privacy & Security.

**`pesto` is not found on macOS.** Add `export PATH="$HOME/.local/bin:$PATH"` to `~/.zshrc` and open a new terminal.

## Memories

**Search returns nothing right after saving.** Writes are processed in the background. Wait and try again. `GET /status` shows `inbox_pending`.

**Writes never appear.** Check that the model is downloaded:

```sh
docker compose exec ollama ollama list
```

If it is missing, run `docker compose exec ollama ollama pull qwen2.5:7b`.

**A memory is missing from a Space.** Check that you saved it with that Space's `namespace_id`. Notes saved without one are in Only you.

**An outdated fact still shows up.** Run a [dream pass](dreaming.md), or delete the old note.

## Access

**401.** The key is missing, wrong, or revoked. Send it as `X-API-Key`.

**403.** The agent lacks access to the Space, the key is bound to another agent, or the action needs an admin key. See [Spaces and Only you](spaces.md).

**422 Invalid namespace_id.** Use the Space's UUID from `pesto namespace list`, not its name.

**429.** Too many requests. Wait 60 seconds.

## CLI and MCP

**OS keychain is unavailable.** On Linux, start a Secret Service such as GNOME Keyring and run `pesto login` again.

**Cannot reach the host.** Check the address and port: `18080` for the installer, `8080` for a source checkout.

**MCP client cannot connect.** Use the `/mcp/` path with the trailing slash and the `X-API-Key` header. In Claude Code JSON config, include `"type": "http"`.

## Get help

Ask in [GitHub Discussions](https://github.com/junobustos/pesto/discussions) or on [Discord](https://discord.gg/JNWecpmZm). Leave out keys and private memory text. Report a bug with a [GitHub issue](https://github.com/junobustos/pesto/issues/new/choose).
