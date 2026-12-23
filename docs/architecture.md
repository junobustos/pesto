# Architecture

One computer is the host. It runs the Pesto server, Postgres with pgvector, and Ollama in Docker. Clients send memories, import a wiki, and check health. A client does not run Docker, Postgres, or the model.

```mermaid
flowchart LR
  subgraph clients [Lite clients]
    Desktop[Desktop app]
    CLI[pesto CLI]
  end
  subgraph host [Host in Docker]
    Server[Pesto server]
    DB[(Postgres + pgvector)]
    Model[Ollama]
  end
  Desktop -->|HTTP or HTTPS| Server
  CLI -->|HTTP or HTTPS| Server
  Server --> DB
  Server --> Model
```

A source checkout listens on `127.0.0.1:8080`. The host installer listens on `127.0.0.1:18080` so the two can run on the same machine.

## Memory operations

Capture stores a memory with a local embedding (`sentence-transformers/all-MiniLM-L6-v2` unless `PESTO_EMBED_MODEL_PATH` points at another directory). Consolidation is the dream pass: an NREM-style stage turns aging clusters into a gist and soft-archives the sources only after a replay check, and a REM-style stage adds associative links. Recall is search. Scoring uses relevance first, then small adjustments for salience, how often a memory has been retrieved, and how long it has been since it was used.

Soft-archived memories drop out of search. They are not deleted. An explicit delete is a separate HTTP call.

Namespaces are called Spaces. Each Space has a read policy and a write policy of `grant` or `open`. Private memory is Only you.

Dream does not run on a timer inside Compose. Start it with `POST /dream`, the MCP `dream` tool, the desktop Status panel, or `scripts/dream_sweep.py`.

A write is accepted and processed in the background. Search ranks stored memories by relevance, with salience, rehearsal, and age as smaller signals.

## Features

- HTTP API for memories, search, documents, Spaces, topics, keys, and a graph view
- MCP tools on `/mcp`, including add, search, documents, topics, pins, relations, and dream
- Open Knowledge Format wiki import, with a dry run and a lenient parser
- Local embeddings and a local model by default, with an optional Gemini extra
- API keys in the tenant, including keys bound to one agent
- A desktop client and a small `pesto` CLI that store the key in the OS keychain
- A host helper, `pesto-host`, for status, logs, doctor, backup, and key rotation

See [cli-and-mcp.md](cli-and-mcp.md) for the command and tool list, and [self-hosting.md](self-hosting.md) for install and remote access.
