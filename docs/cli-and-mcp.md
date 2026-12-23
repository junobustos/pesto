# CLI and MCP

## CLI

`pesto login` replaces the saved host and key. The key stays in the OS keychain.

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

Wiki import needs a Space. Policies are `grant` or `open`. Both default to `grant`.

```sh
pesto namespace create notes --read open --write open
pesto namespace list
pesto import ./wiki --namespace <space-id>
pesto search "Where are the spare goggles?" --namespace <space-id>
```

Plain HTTP is accepted for `localhost`, `127.0.0.1`, a name ending in `.ts.net`, and an address in `100.64.0.0/10`. Use HTTPS for every other host.

## HTTP API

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
| `POST` | `/memories/supersede/undo` | Reverse a supersede. Body `{"newer_id", "older_id", "reason"}`. |
| `POST` | `/memories/{id}/purge` | Hard-delete a memory. Tenant-admin key. |
| `POST` | `/documents` | Queue a document |
| `GET` / `POST` | `/namespaces` | List or create a Space |
| `POST` | `/dream` | Start a consolidation pass (202). Admin key. |
| `GET` | `/dream/runs/{run_id}` | Read that pass |
| `POST` | `/wiki/validate` and `/wiki/import` | Check or load an OKF archive |
| `GET` | `/status` | Database status. Admin key. |
| `POST` / `GET` / `DELETE` | `/keys` | Mint, list, and revoke keys |

## MCP

MCP is mounted at `/mcp`. The tools are `add_memory`, `search_memory`, `add_documents`, `add_memories_batch`, `dream`, topic create/rename/gist tools, pin and unpin for memories and topics, `add_relation` (`supersedes` or `contradicts`), `get_memory_receipt`, `restore_memory`, `undelete_memory`, `undo_supersede`, and `purge_memory`.

```json
{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:8080/mcp/",
      "headers": {
        "X-API-Key": "YOUR_PESTO_API_KEY"
      }
    }
  }
}
```

A receipt names the agent and API key that wrote the memory, the session and source, the original text, what it replaced, and a reason for each supersede, archive, merge, delete, and undo. Soft-deleted memories stay out of search until undelete. Only a tenant-admin key can purge.

Stdio MCP is `python -m pesto_server.stdio`. It starts when `PESTO_API_KEY` or `PESTO_STDIO_AUTH=local` is set. The default Compose stack does not publish Postgres, so HTTP MCP is the path for a containerized host.

See [wiki-import.md](wiki-import.md) for the import format and [examples/README.md](../examples/README.md) for a small HTTP example.
