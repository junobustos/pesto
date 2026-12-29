---
title: "Dreaming"
description: "Consolidate memories and retire outdated notes."
---

# Dreaming

Dreaming is a maintenance pass you start. It does not run on a timer.

A dream pass:

- Writes a short summary, called a gist, for a cluster of related older memories.
- Archives the source memories only after a check confirms the gist still answers their past questions.
- Finds updates to the same subject and archives the older note.
- Adds new links between memories.

Archived memories leave search and stay stored. [Pinned memories](topics.md#pins) are left alone.

## Start a dream

```sh
curl -sS "$PESTO_URL/dream" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"namespace_id":"SPACE_ID"}'
```

Leave out `namespace_id` to dream an agent's Only you memory. The response has a `run_id`. Check it with `GET /dream/runs/RUN_ID`, or list recent runs with `GET /dream/runs`.

`POST /dream` needs an admin key. If a dream is already running, Pesto returns 409 with that run's id.

You can also use the MCP `dream` tool or **Dream now** in the [desktop app](desktop-app.md). The MCP tool does not require an admin key. An agent key can dream Only you, or a Space it can write. The desktop app requires an admin key.

## Dream across a whole host

From a source checkout, after taking a backup:

```sh
docker compose exec server python scripts/dream_sweep.py
```

This cleans up unfinished dream runs and runs one pass for each idle scope. Schedule it yourself if you want it to repeat.
