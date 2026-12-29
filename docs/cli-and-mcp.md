---
title: "CLI and MCP reference"
description: "Every pesto command and MCP tool."
---

# CLI and MCP reference

## CLI

The `pesto` CLI talks to a host over HTTP. It saves the host address in `~/.config/pesto/client.json` and the API key in the OS keychain.

| Command | What it does |
|---|---|
| `pesto login <url>` | Check the host, ask for an API key, and save both. Replaces any saved host. |
| `pesto send [--agent ID] [--namespace ID] [text]` | Queue a memory. Reads standard input when `text` is omitted. |
| `pesto search <query> [--namespace ID] [--limit N]` | Search Only you, or a Space with `--namespace`. |
| `pesto namespace create <name> [--read open\|grant] [--write open\|grant]` | Create a Space. Needs an admin key. |
| `pesto namespace list` | List Spaces and their ids. |
| `pesto import <dir> --namespace ID [--agent ID] [--dry-run] [--lenient]` | Import a wiki folder into a Space. |
| `pesto status` | Check host health and read service status. |
| `pesto receipt <id>` | Show a memory's receipt. |
| `pesto undo archive <id> --reason TEXT` | Make an archived memory active again. |
| `pesto undo delete <id> --reason TEXT` | Undo a delete. |
| `pesto undo supersede <newer> <older> --reason TEXT` | Reverse a supersede. The newer memory stays. |
| `pesto purge <id> --reason TEXT` | Permanently delete a memory. Needs an admin key. |
| `pesto version` | Print the client version. |
| `pesto help` | Print the command list. |

`receipt`, `undo`, and `purge` are not in v0.1.0. See [Receipts and undo](receipts-and-undo.md).

Plain HTTP works for `localhost`, `127.0.0.1`, names ending in `.ts.net`, and addresses in `100.64.0.0/10`. Use HTTPS for any other host.

## MCP tools

The MCP endpoint is `/mcp/` over Streamable HTTP with the `X-API-Key` header. See [Connect an agent](connect-agents.md).

Most tools take `agent_id`. An admin key defaults to `default` and can name any agent. An agent key uses its own agent when you leave it out.

### Memories

| Tool | Arguments | What it does |
|---|---|---|
| `add_memory` | `content`, optional `namespace_id`, `session_id`, `provenance`, `topic_slug` | Queue a memory. |
| `add_memories_batch` | `contents`, same options | Queue up to 100 memories. |
| `add_documents` | `documents`, optional `namespace_id`, `session_id`, `provenance` | Split up to 20 document texts into memories. |
| `search_memory` | `query`, optional `top_k` (default 5), `namespace_id`, `session_id`, `include_attribution`, `include_provenance` | Return matching memory texts. |
| `pin_memory`, `unpin_memory` | `action_id` | Protect a memory from decay and dream, or clear that. |
| `add_relation` | `from_action_id`, `to_action_id`, `relation_type` | Record `supersedes` or `contradicts`. |

`session_id` is recorded for tracing and does not change results. `provenance` accepts `source_type` (`observed`, `told`, `sensor`, `inferred`, `derived`, or `imported`), `source_id`, `confidence` from 0 to 1, `evidence_count`, and `verified`.

### Spaces and topics

| Tool | Arguments | What it does |
|---|---|---|
| `create_namespace` | `name`, optional `read_policy`, `write_policy` | Create a Space. Needs an admin key. |
| `list_namespaces` | none | List Spaces. |
| `create_topic` | `namespace_id`, `slug`, optional `title`, `pinned`, `allow_dream_overwrite` | Create a topic. |
| `get_topic` | `namespace_id`, `slug` | Read a topic's gist and evidence. |
| `list_topics` | `namespace_id` | List topic slugs. |
| `rename_topic` | `namespace_id`, `slug`, `new_slug` | Rename a topic. |
| `set_topic_gist` | `namespace_id`, `slug`, `gist`, `expected_revision` | Write a gist if the revision matches. |
| `rebuild_topic_gist` | `namespace_id`, `slug` | Rebuild a gist from attached memories. |
| `set_topic_dream_policy` | `namespace_id`, `slug`, `allow_dream_overwrite` | Choose whether dream may replace a pinned or manual gist. |
| `pin_topic`, `unpin_topic` | `namespace_id`, `slug` | Protect a topic's gist, or clear that. |

### Dreaming and undo

| Tool | Arguments | What it does |
|---|---|---|
| `dream` | optional `agent_id`, `namespace_id`, `session_id` | Run a dream pass and return its report. An agent key can dream Only you or a Space it can write. |
| `get_memory_receipt` | `memory_id` | Read a receipt. |
| `restore_memory` | `memory_id`, `reason` | Make an archived memory active again. |
| `undelete_memory` | `memory_id`, `reason` | Undo a delete. |
| `undo_supersede` | `newer_id`, `older_id`, `reason` | Reverse a supersede. |
| `purge_memory` | `memory_id`, `reason` | Permanently delete a memory. Needs an admin key. |

The receipt and undo tools are not in v0.1.0.
