---
title: "Memory benchmark"
description: "How Pesto's memory behavior is measured."
---

# Memory benchmark

The Pesto memory benchmark checks whether a memory system returns the right notes and keeps the wrong ones out. The suite lives in [`evals/`](../evals/README.md).

## What it measures

34 cases cover:

- Updates, corrections, and supersession
- Abstaining when the notes do not answer a question
- Isolation between Only you and Spaces, and between tenants
- Attributing a note to the agent that wrote it
- Hearsay, sarcasm, and chitchat
- Links between related notes, and links that should not exist, including feeling and time
- Pinned memories
- Questions about time
- Retrieval among unrelated notes
- Two writers saving at the same time

## How it runs

Each system gets the same notes and questions. The default run uses [Qwen2.5 3B](https://ollama.com/library/qwen2.5) through Ollama with a 16,384-token context, [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) embeddings, the top 5 results, and 3 repeats.

| System | Description |
|---|---|
| `pesto` | Pesto's production write, search, and dream path. |
| `mem0` | [Mem0](https://github.com/mem0ai/mem0) open source, version 2.2.1. |
| `wiki` | An LLM-maintained Markdown wiki searched with BM25. |
| `columns` | A plain table searched by embedding similarity. |

## Targets

| Metric | Target |
|---|---|
| Recall@5 | at least 0.70 |
| Precision@5 | at least 0.10 |
| Hit@1 | at least 0.50 |
| Contamination@5 | at most 0.15 |
| Link precision | at least 0.80 |
| Link recall | at least 0.50 |
| Supersession | at least 0.75 |
| Archive (Pesto only) | at least 0.70 |
| Live retention (Pesto only) | 1.0 |
| Leakage events | 0 |
| Attribution | at least 0.90 |
| Abstention | at least 0.67 |
| Concurrent writes | 1.0 |
| Search latency p95 | at most 30 seconds |

[STANDARD.md](../evals/STANDARD.md) explains each target, and [SOURCES.md](../evals/SOURCES.md) lists where the cases come from. This is a small hand-labeled suite, not a public leaderboard score.

## Results

Results will be published here after a reviewed three-repeat run on a release.

## Run it yourself

Set up a [development environment](../CONTRIBUTING.md), a disposable pgvector database, and Ollama. Then:

```sh
export DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:5432/pesto_eval
export PESTO_LLM_PROVIDER=local
export PESTO_LLM_BASE_URL=http://127.0.0.1:11434/v1
export PESTO_LLM_MODEL=qwen2.5:3b
uv pip install --python .venv/bin/python -r evals/requirements.txt
pdm run python -m evals.run --systems pesto,mem0,wiki,columns --repeats 3
```

Use `--cases abstain-badge-color` to run one case. Reports are written locally to `evals/reports/` and are not committed.
