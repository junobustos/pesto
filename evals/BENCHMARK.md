# Memory benchmark

This page describes the Pesto memory evaluation. It is the public method.
Full run reports stay local and are not committed.

## What it measures

The suite asks whether a memory system stores, updates, isolates, and
retrieves notes the way an agent will later read them. The 34 cases cover
updates and supersession, corrections, abstention on unknown questions,
private and shared Space isolation, cross-tenant isolation, attribution,
hearsay, sarcasm and chitchat, linking (including pairs that must not link),
pins, temporal questions, retrieval noise, and concurrent writes.

Cases use fictional notes. The complaints that motivated the cases are in
[SOURCES.md](SOURCES.md). The gates are in [STANDARD.md](STANDARD.md).

## How it runs

- Chat model: `qwen2.5:3b` through Ollama, with a 16,384-token context
- Embedder: `sentence-transformers/all-MiniLM-L6-v2`
- Repeats: 3. The report uses the mean.
- Retrieval: top-k 5
- Comparison systems: Mem0, an LLM wiki, and a plain column table

Postgres must already be a disposable pgvector database. The command is in
[README.md](README.md).

## Gates

| Metric | Gate |
|---|---|
| Recall@5 | `>= 0.70` |
| Precision@5 | `>= 0.10` |
| Hit@1 | `>= 0.50` |
| Contamination@5 | `<= 0.15` |
| Link precision | `>= 0.80` |
| Link recall | `>= 0.50` |
| Supersession | `>= 0.75` |
| Archive | `>= 0.70` |
| Live retention | `>= 1.0` |
| Leakage events | `== 0` |
| Attribution | `>= 0.90` |
| Abstention | `>= 0.67` |
| Race | `>= 1.0` |
| Search p95 | `<= 30` seconds |

Link scores apply to systems that expose edges. Archive and live retention
apply to Pesto. See [STANDARD.md](STANDARD.md) for the definitions.

## Results

No public score table is published here. A score table belongs on this page
only after a reviewed three-repeat run on the standard `qwen2.5:3b` model
from current `main`. Until that run exists, this page publishes the method
and the gates.
