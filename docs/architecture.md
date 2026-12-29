# Architecture

One computer is the host. It runs the Pesto server, Postgres with pgvector, and Ollama in Docker. Clients send requests to the host and do not run Docker, Postgres, or a model.

```mermaid
flowchart LR
  subgraph clients [Clients]
    Desktop[Desktop app]
    CLI[pesto CLI]
    Agent[Agent over MCP or HTTP]
  end
  subgraph host [Host in Docker]
    Server[Pesto server]
    DB[(Postgres + pgvector)]
    Model[Ollama]
  end
  Desktop --> Server
  CLI --> Server
  Agent --> Server
  Server --> DB
  Server --> Model
```

Only the server port is published, on `127.0.0.1`. Postgres and Ollama stay inside the Docker network. The installer uses port `18080` and a source checkout uses `8080`.

## Memory pipeline

**Capture.** A write is accepted and queued. In the background, the local model extracts what the note is about, such as goals, entities, and constraints, and a local embedding model, [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2), turns it into a vector.

**Link.** Two memories in the same scope are linked when they share a goal, an entity, or a constraint. Feeling and time do not create links. There is no speaker node named you.

**Dream.** A [dream pass](https://litica.org/pesto/docs/dreaming) summarizes clusters of older memories, archives outdated notes, and adds links.

**Recall.** Search ranks by relevance first. Salience, how often a memory has been used, and how long ago it was used make smaller adjustments. Search can return nothing when no memory fits the question.

## Scopes

A tenant holds agents, Spaces, and keys. Within a tenant, each memory is either private to one agent (Only you) or belongs to a Space. Pesto checks Space access before reading or writing. One tenant cannot see another tenant's Spaces.

## Code layout

| Path | Contents |
|---|---|
| `src/pesto_core/` | Memory engine: encoding, storage, retrieval, links, and dream. |
| `pesto_server/` | FastAPI server, MCP tools, and the browser playground. |
| `migrations/` | Alembic database migrations, applied at startup. |
| `cli/` | The Rust `pesto` client. |
| `desktop/` | The Tauri desktop app. |
| `scripts/` | Installers and maintenance scripts. |
| `evals/` | The [memory benchmark](../evals/BENCHMARK.md) suite. |

HTTP and stdio MCP share the same tool implementations.

## Limits today

- Memory organization and linking are early. Topics, links, and dream results can be wrong or sparse.
- Quality depends on a small local model. English works best.
- A queued write is not stored until processing finishes.

User documentation is at [litica.org/pesto/docs](https://litica.org/pesto/docs).
