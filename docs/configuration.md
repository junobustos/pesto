---
title: "Configuration"
description: "Environment variables and model options for a Pesto host."
---

# Configuration

The default Compose stack needs no configuration. To change a setting on a source checkout, copy `.env.example` to `.env`, edit it, and run `docker compose up -d` again.

The host installer sets its own port and model values each time it runs.

## Compose settings

| Variable | Default | What it does |
|---|---|---|
| `PESTO_PORT` | `8080` | Port on `127.0.0.1`. The installer uses `18080`. |
| `PESTO_IMAGE` | `pesto:local` | Server image name. |
| `PESTO_LLM_PROVIDER` | `local` | `local` or `gemini`. |
| `PESTO_LLM_MODEL` | `qwen2.5:7b` | Model name. |
| `PESTO_LLM_BASE_URL` | `http://ollama:11434/v1` | OpenAI-compatible endpoint, as seen from inside the server container. |
| `PESTO_LLM_API_KEY` | empty | Key for that endpoint, if it needs one. |
| `PESTO_LLM_TIMEOUT` | `300` | Model timeout in seconds. |
| `PESTO_RF_CONCURRENCY` | `1` | How many notes are analyzed at once. |
| `PESTO_MAX_AGENTS_PER_NAMESPACE` | `32` | Granted agents per Space, from 1 to 500. |
| `PESTO_MAX_ACTIVE_KEYS_PER_TENANT` | `64` | Active keys per tenant, from 1 to 500. |
| `GEMINI_API_KEY` | empty | Key for the `gemini` provider. |
| `HF_HUB_OFFLINE` | `0` | Set to `1` to load embeddings only from the local cache. |

Compose always turns on the playground at `/playground/` and the API reference at `/docs`.

## Use a different model

```sh
docker compose exec ollama ollama pull qwen2.5:3b
PESTO_LLM_MODEL=qwen2.5:3b docker compose up -d
```

## Use a model server on the host computer

Run Ollama directly on your computer, for example to use Apple Silicon acceleration:

```sh
ollama pull qwen2.5:7b
docker compose -f docker-compose.yml -f compose.host-model.yml up --build -d
```

This skips the Ollama container and points Pesto at `http://host.docker.internal:11434/v1`.

## Use Gemini

Gemini sends memory text and queries to Google. The default image does not include it.

```sh
docker compose build --build-arg PESTO_INSTALL_GEMINI=true server
PESTO_LLM_PROVIDER=gemini GEMINI_API_KEY=YOUR_GEMINI_KEY docker compose up -d
```

## Run offline

After the embedding model is cached, set `HF_HUB_OFFLINE=1`. The first install needs internet access for images and models.

## Outside Compose

If you run the server yourself, export these in its environment.

| Variable | What it does |
|---|---|
| `PESTO_DATABASE_URL` or `DATABASE_URL` | Postgres URL. Required. |
| `PESTO_LLM_BASE_URL`, `PESTO_LLM_MODEL` | Required for the local provider. |
| `PESTO_LLM_TIMEOUT` | Defaults to `120` seconds outside Compose. |
| `PESTO_EMBED_MODEL_PATH` | Folder with a local embedding model. |
| `PESTO_PLAYGROUND` | Any value serves `/playground/`. |
| `PESTO_API_DOCS` | Any value serves `/docs`, `/redoc`, and `/openapi.json`. |
| `PESTO_CORS_ORIGINS` | Comma-separated browser origins allowed to call the API. |
| `DEFAULT_RPM` | Requests per minute per key. Default `60`. |
| `PESTO_MAX_WIKI_ARCHIVE_BYTES` | Wiki upload limit. Default 25 MiB. |

## Stdio and import scripts

| Variable | What it does |
|---|---|
| `PESTO_API_KEY` | Key used by `python -m pesto_server.stdio` and `scripts/import_wiki.py`. |
| `PESTO_STDIO_AUTH=local` | Runs stdio MCP without a key for a trusted local process. Do not combine with `PESTO_API_KEY`. |
| `PESTO_IMPORT_AUTH=local` | Runs `scripts/import_wiki.py` without a key. Needs `--tenant` and `--agent`. |
| `PESTO_TENANT_ID` | Tenant for those local modes. |
