# Your first memory over HTTP

Start Pesto and its local model using the [install guide](https://litica.org/pesto/docs/install), then create an API key.
From a development checkout with dependencies installed, run:

```sh
pdm run example
```

Enter your key at the hidden prompt. Use a tenant-admin key (the default from
`scripts/create_api_key.py`, created without `--agent-id`). The example chooses
a fresh agent id, so a key bound to a different agent is rejected with 403.
The example uses the HTTP API directly;
it does not connect to Postgres or import the memory engine. It stores one
sample fact, waits for processing, searches for the fact, and deletes the
memory IDs returned in its own randomly named agent scope. Existing agents and
other tenants are not targeted. It never follows redirects or uses HTTP proxies.

Expected final messages:

```text
Success: search retrieved the notebook's location in the tool shed.
Deleted this example's memory. Audit records may remain.
```

Use `pdm run example --url http://localhost:8081` for another local port, or
`--timeout 600` for a slower model. If processing times out or the server becomes
unreachable, a queued write can finish later. The script prints its unique agent
scope so you can inspect and remove only that example memory in the playground.
No database-wide reset command is provided.

The HTTP contract is covered by mocked tests. Real local-model validation is a
release check: run this example against a local model before publishing.

For a five-minute product demo, use
[quickstart-demo/](quickstart-demo/).
