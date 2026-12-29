---
title: "Spaces and Only you"
description: "Keep private memory in Only you and share context in Spaces."
---

# Spaces and Only you

Every memory lives in one place: an agent's private memory, called **Only you**, or a shared **Space**.

| | Only you | Space |
|---|---|---|
| Who can read | The agent that wrote it | Agents with read access |
| Who can write | That agent | Agents with write access |
| How to choose it | Leave out `namespace_id` | Pass the Space's `namespace_id` |

The CLI and API call a Space a `namespace`.

## Only you

Save or search without a Space to use Only you. Only you is scoped to one agent. An admin key acts as the `default` agent unless you name another. A key bound to an agent always acts as that agent.

A search in a Space does not return Only you memories.

## Create a Space

Creating and managing Spaces needs an admin key.

```sh
pesto namespace create "Harbor workshop" --read open --write grant
pesto namespace list
```

Over HTTP:

```sh
curl -sS "$PESTO_URL/namespaces" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"Harbor workshop","read_policy":"open","write_policy":"grant","agents":["coder"]}'
```

The response includes `namespace_id`, a UUID. Agents listed in `agents` get read and write access.

## Access policies

Each Space has a read policy and a write policy. Both default to `grant`.

- `open`: any agent on the same tenant can read or write.
- `grant`: the agent needs a grant with `can_read` or `can_write`.

An agent with read access sees memories from every agent in that Space.

## Grant access

```sh
curl -sS "$PESTO_URL/namespaces/SPACE_ID/agents" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"agent_id":"reviewer","can_read":true,"can_write":false}'
```

Remove a grant with `DELETE /namespaces/SPACE_ID/agents/reviewer`. A Space holds up to 32 granted agents by default. Change this with [`PESTO_MAX_AGENTS_PER_NAMESPACE`](configuration.md).

## Use a Space

```sh
pesto send --namespace SPACE_ID "The Harbor workshop keeps spare goggles on the blue shelf."
pesto search "Where are the spare goggles?" --namespace SPACE_ID
```

Over MCP, pass `namespace_id` to `add_memory` and `search_memory`. Set `include_attribution` on `search_memory` to see which agent wrote each result.

## Remove a Space

`DELETE /namespaces/SPACE_ID` removes the Space and its grants. Its memories move back to the private memory of the agent that wrote each one.

## API keys

| Key | Can do |
|---|---|
| Admin key | Act as any agent, manage Spaces, read status, start a dream over HTTP, and purge memories. |
| Agent key | Act only as its own agent. |

The installer's host key is an admin key. Minting a key with an admin key and no `agent_id` creates another admin key. An agent key can mint only another key for itself.

- `GET /tenant` shows whether a key is an admin or agent key.
- `GET /keys` lists keys. `DELETE /keys/KEY_ID` revokes one.
- `DELETE /agents/AGENT_ID` revokes that agent's keys and removes its grants. Its memories stay.
