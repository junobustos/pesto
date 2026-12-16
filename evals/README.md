# Memory evaluation

One command scores Pesto against Mem0, an LLM wiki, and a plain column table.
The question, the gates, and the reasons are in [STANDARD.md](STANDARD.md).
The complaints the cases come from are in [SOURCES.md](SOURCES.md).

```sh
export DATABASE_URL=postgresql://pesto_eval:ephemeral-eval-only@127.0.0.1:5432/pesto_eval
export PESTO_LLM_PROVIDER=local
export PESTO_LLM_BASE_URL=http://127.0.0.1:11434/v1
export PESTO_LLM_MODEL=qwen2.5:3b
uv pip install --python .venv/bin/python -r evals/requirements.txt
# requirements.txt includes spaCy en_core_web_sm and fastembed so Mem0's
# default BM25 channel is on. The runner refuses to score Mem0 without them.
python -m evals.run --systems pesto,mem0,wiki,columns --repeats 3
```

The runner starts `ollama serve` and pulls `qwen2.5:3b` when the binary is
installed and the server is down. It does not install Postgres. The database
must already be a disposable pgvector instance. Do not point it at a database
you care about.

Ollama's context is locked at 16384 tokens for `qwen2.5:3b` and
`qwen2.5:7b`. Pesto, Mem0, and the wiki send `num_ctx`, and a server this
runner starts also gets `OLLAMA_CONTEXT_LENGTH=16384`. Mem0's extraction
prompt is about 8000 tokens and does not fit in the 4096 default. If a
Mem0 `add()` fails or stores nothing because that prompt was too long, the
run is invalid and Mem0 is not scored.

Results land in `evals/reports/<date>.md` and `.json`. `--write-baseline`
overwrites `evals/baseline.json` with that measurement. `--fail-on-regression`
exits 1 when a gated metric gets worse than the baseline by the slack in the
standard. Missing the standard's own gates does not, by itself, change the
exit code: the report is the verdict.

Mem0 is optional at import time. If it cannot be constructed, the report says
why and leaves its scores blank. Those blanks are not estimates.

## Weekly run

`.github/workflows/memory-eval.yml` runs on Monday and on `workflow_dispatch`.
It is not a required status check. It uses `qwen2.5:3b`, caches pip, the
MiniLM weights, and the Ollama weights, uploads the report, and fails when
the numbers regress. New failures become cases through
[cases/regressions/README.md](cases/regressions/README.md).

```sh
python -m evals.promote_failure evals/reports/<date>.json \
  --system pesto --case <case-id>
```
