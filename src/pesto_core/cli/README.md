# Pesto CLI

The interactive CLI connects directly to the database. To use the Compose stack's
private database and local-model configuration:

```sh
docker compose exec -e PESTO_TENANT_ID=local server python -m pesto_core.cli
```

For source development, install CLI dependencies (`pdm install -G cli`), configure
`DATABASE_URL`, `PESTO_LLM_BASE_URL`, and `PESTO_LLM_MODEL`, then run `pdm run pesto`.
Use an explicit `PESTO_LLM_PROVIDER=gemini` and `GEMINI_API_KEY` only if you want a
hosted provider. The default provider is local.

Configuration precedence is environment, then the CLI credentials file, then
`.env`. `/config set KEY VALUE` stores settings in `~/.config/pesto/credentials`
with mode 0600. Do not paste credential output into issues.

| Command | Purpose |
|---|---|
| `/add TEXT` | Add a memory |
| Search text | Retrieve matching memories |
| `/memories` or `/memories rf` | Inspect stored memories |
| `/tenant NAME` / `/agent NAME` | Switch scope |

The interactive CLI talks to Postgres as `PESTO_AGENT_ID` (default `default`).
It does not use an API key. Create keys with `scripts/create_api_key.py`:
omit `--agent-id` for a tenant-admin key, or pass `--agent-id` to bind one.
| `/config` | View masked configuration |
| `/clear` | Confirm deletion of memories in the selected scope |
| `/help` / `/quit` | Help / exit |
