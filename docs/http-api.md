---
title: "HTTP API"
description: "Endpoints for building on Pesto."
---

# HTTP API

Send your key in the `X-API-Key` header. Request and response bodies are JSON unless noted. Compose and the host installer serve the OpenAPI reference at `/docs`. A process started without `PESTO_API_DOCS` does not.

`GET /health` needs no key and returns `{"status":"ok"}`.

## Memories

| Method | Path | What it does |
|---|---|---|
| `POST` | `/memories` | Queue a memory. Returns 202 and `{"queued":true}`. |
| `POST` | `/memories/batch` | Queue 1 to 100 memories from `contents`. Returns 202 and `{"queued": N}`. |
| `GET` | `/memories/search` | Search with `query` and optional `top_k` (default 5). |
| `GET` | `/memories` | Recent memories, newest first. `top_k` defaults to 10. `include_archived=true` adds archived ones. |
| `DELETE` | `/memories/{id}` | Delete a memory. Optional `reason` query after v0.1.0. |
| `DELETE` | `/memories` | Permanently clear every memory written by one agent. This cannot be undone. |
| `POST` | `/documents` | Upload a `.txt`, `.md`, `.pdf`, `.docx`, or `.pptx` file as multipart `file`. Returns 202. |
| `POST` | `/memories/rederive` | Rebuild frames and links for live memories. Admin key. |

`POST /memories` takes `content` and optional `agent_id`, `namespace_id`, `session_id`, and `topic_slug`. Search and listing accept `agent_id` and `namespace_id` as query parameters.

## Receipts and undo

Not in v0.1.0.

| Method | Path | Body |
|---|---|---|
| `GET` | `/memories/{id}/receipt` | none |
| `POST` | `/memories/{id}/restore` | `{"reason": "..."}` |
| `POST` | `/memories/{id}/undelete` | `{"reason": "..."}` |
| `POST` | `/memories/supersede/undo` | `{"newer_id": 57, "older_id": 42, "reason": "..."}` |
| `POST` | `/memories/{id}/purge` | `{"reason": "..."}`. Admin key. |

Reasons are 1 to 500 characters.

## Spaces

| Method | Path | What it does |
|---|---|---|
| `GET` | `/namespaces` | List Spaces. |
| `POST` | `/namespaces` | Create a Space from `name`, `read_policy`, `write_policy`, and `agents`. Admin key. |
| `GET` | `/namespaces/{id}/agents` | List grants. |
| `POST` | `/namespaces/{id}/agents` | Set a grant from `agent_id`, `can_read`, and `can_write`. Admin key. |
| `DELETE` | `/namespaces/{id}/agents/{agent_id}` | Remove a grant. Admin key. |
| `DELETE` | `/namespaces/{id}` | Remove a Space. Admin key. |

## Topics, pins, and relations

| Method | Path | What it does |
|---|---|---|
| `GET` | `/topics?namespace_id=` | List topics. |
| `POST` | `/topics` | Create a topic. |
| `GET` | `/topics/lookup?namespace_id=&slug=` | Read a topic. |
| `PATCH` | `/topics/lookup` | Change `new_slug`, `title`, or `allow_dream_overwrite`. |
| `PUT` | `/topics/lookup/gist` | Write `gist` with `expected_revision`. |
| `POST` | `/topics/lookup/rebuild` | Rebuild a gist. |
| `POST`, `DELETE` | `/topics/pin?namespace_id=&slug=` | Pin or unpin a topic. |
| `POST`, `DELETE` | `/memories/{id}/pin` | Pin or unpin a memory. |
| `POST` | `/relations` | Add a `supersedes` or `contradicts` relation. |

## Dreaming

| Method | Path | What it does |
|---|---|---|
| `POST` | `/dream` | Start a pass for `namespace_id` or `agent_id`. Returns 202 and `run_id`. Admin key. |
| `GET` | `/dream/runs` | List recent runs. |
| `GET` | `/dream/runs/{run_id}` | Read one run. |

## Keys and agents

| Method | Path | What it does |
|---|---|---|
| `GET` | `/tenant` | Show the tenant, bound agent, and `key_scope`. |
| `POST` | `/keys` | Mint a key from `label`, `agent_id`, or `tenant_admin`. Returns `api_key` once. |
| `GET` | `/keys` | List keys. |
| `DELETE` | `/keys/{key_id}` | Revoke a key. |
| `GET` | `/agents` | List agents. |
| `DELETE` | `/agents/{agent_id}` | Revoke an agent's keys and grants. With `memories=delete`, delete only its private memories. Admin key. |

## Wiki, status, and inspection

| Method | Path | What it does |
|---|---|---|
| `POST` | `/wiki/validate` | Check a multipart `archive`. Optional `lenient`. |
| `POST` | `/wiki/import` | Import an `archive` into `namespace_id`. Optional `agent_id`, `lenient`, `dry_run`. |
| `GET` | `/status` | Version, database, pending writes, and model status. Admin key. |
| `GET` | `/memories/{id}/trace` | Read a memory's trace. |
| `GET` | `/queries` | List recent queries. |
| `GET` | `/viz/graph`, `/viz/add-events`, `/viz/pending` | Graph and write-queue views used by the playground. |
| `POST` | `/viz/search-explain` | Explain a search. |

## Errors

| Status | Meaning |
|---|---|
| 401 | Missing or invalid key. |
| 403 | The key or agent is not allowed to do this. |
| 404 | Not found, or not visible to this key. |
| 409 | Conflict, such as a duplicate Space name or a running dream. |
| 413 | Wiki archive too large. |
| 415 | Unsupported document type. |
| 422 | Invalid input. |
| 429 | Rate limit reached. Wait for the `Retry-After` time. |

Each key is limited to 60 requests per minute by default.
