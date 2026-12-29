---
title: "Receipts and undo"
description: "See who wrote a memory and why it changed, and reverse a change."
---

# Receipts and undo

> **Not in v0.1.0.** This is available on the `main` branch and is planned for the next release. To use it now, run Pesto from a [source checkout](install.md#run-from-source).

Every memory has a receipt. It records who wrote the memory, what it replaced, what replaced it, and a reason for each change.

## Find a memory id

Memory ids are numbers. Search over HTTP to get them:

```sh
curl -sS -G "$PESTO_URL/memories/search" \
  -H "X-API-Key: $PESTO_API_KEY" \
  --data-urlencode "query=When does the Thursday workshop start?"
```

To find archived memories, call `GET /memories?include_archived=true`.

## Read a receipt

```sh
pesto receipt 42
```

Or `GET /memories/42/receipt`. The receipt includes the text, the agent, the key label, the session and source, `replaces`, `replaced_by`, and a trail of `events`.

## Undo a change

Each undo needs a reason, which is added to the receipt.

| To reverse | CLI | HTTP |
|---|---|---|
| An archive | `pesto undo archive 42 --reason "Still current."` | `POST /memories/42/restore` |
| A delete | `pesto undo delete 42 --reason "Removed by mistake."` | `POST /memories/42/undelete` |
| A supersede | `pesto undo supersede 57 42 --reason "Both times apply."` | `POST /memories/supersede/undo` |

```sh
curl -sS "$PESTO_URL/memories/42/undelete" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"reason":"Removed by mistake."}'
```

- Restoring an archived memory does not undelete it.
- Undeleting a memory does not unarchive it.
- Undoing a supersede makes the older memory active again. The newer memory stays.

## Delete a memory

```sh
curl -sS -X DELETE "$PESTO_URL/memories/42?reason=Duplicate%20note" \
  -H "X-API-Key: $PESTO_API_KEY"
```

A deleted memory leaves search and can be restored. An agent key can delete only memories its own agent wrote. Pinned memories are kept.

## Purge a memory

Purge permanently removes a memory. It needs an admin key.

```sh
pesto purge 42 --reason "Remove this note for good."
```

The receipt keeps the reason and drops the memory text. Pinned memories are kept.

## Over MCP

Use `get_memory_receipt`, `restore_memory`, `undelete_memory`, `undo_supersede`, and `purge_memory`. See [MCP tools](cli-and-mcp.md#mcp-tools).
