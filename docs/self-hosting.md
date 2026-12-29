---
title: "Self-hosting"
description: "Operate, back up, upgrade, and reach your Pesto host."
---

# Self-hosting

## Manage an installed host

| Command | What it does |
|---|---|
| `pesto-host status` | Show the containers. |
| `pesto-host logs` | Show the last 100 log lines. |
| `pesto-host doctor` | Check the database and the local model. |
| `pesto-host start` | Start the host. |
| `pesto-host stop` | Stop the host and keep its data. |
| `pesto-host backup` | Write a database backup to `~/backups`. |
| `pesto-host rotate-key` | Replace the host key and print the new one once. |
| `pesto-host upgrade` | Explain how to upgrade. |

The host files live in `~/.local/share/pesto/host`. On Windows the same commands are provided by `pesto-host.cmd`.

## Back up

```sh
pesto-host backup
```

This briefly stops the server, writes a `pg_dump` custom-format file named `pesto-<date>-<time>.dump`, and starts the server again. Keep backups private.

The file is a standard PostgreSQL custom-format dump that `pg_restore` can read.

## Upgrade

Run the installer for the new release. It rebuilds the `pesto-host` project, keeps a working key, and applies database migrations at startup. Take a backup first.

## Remote access

Keep the server on `127.0.0.1` and share it over your Tailscale network. Do not use Tailscale Funnel or expose Pesto to the internet.

On Linux:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale serve --bg localhost:18080
```

On macOS or Windows, install [Tailscale](https://tailscale.com/download) and run `tailscale serve --bg localhost:18080`.

Enable MagicDNS and HTTPS certificates in the [Tailscale admin console](https://login.tailscale.com/admin/dns). Clients then use `https://<your-host>.<tailnet>.ts.net`. Use port `8080` for a source checkout.

## Manage a source checkout

```sh
docker compose ps
docker compose logs --tail 100 server
docker compose exec server python scripts/doctor.py
docker compose stop
docker compose start
```

## Keys from the command line

```sh
docker compose exec server python scripts/create_api_key.py local coder --agent-id coder
docker compose exec server python scripts/revoke_api_key.py --id 3
```

Leave out `--agent-id` for an admin key. Add `--replace-label` to revoke active keys with the same label first. For an installed host, use `docker compose -p pesto-host -f ~/.local/share/pesto/host/src/docker-compose.yml exec server ...`.

## Security

- API keys are stored as hashes in the database.
- The playground keeps a key in the browser tab's session storage.
- Data is not encrypted at rest by Pesto. Anyone who controls the Docker daemon can read it.
- Report vulnerabilities privately as described in [SECURITY.md](../SECURITY.md).

## Remove Pesto

```sh
docker compose -p pesto-host -f ~/.local/share/pesto/host/src/docker-compose.yml down
```

This removes the containers and keeps the data volumes. Adding `-v` deletes the volumes and all memories.
