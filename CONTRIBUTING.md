# Contributing to Pesto

Use Python 3.13 and PDM 2.26.6 or later. Work on a feature branch and keep changes
focused. Open a pull request describing the user-visible change and validation.
Use Node.js 22 for the playground tests and install gitleaks for secret scanning.
The end-user Docker install in the [install guide](https://litica.org/pesto/docs/install) does not require these development tools.

```sh
pdm sync -G server -G cli -G documents -G gemini
pdm lock --check
pdm run ruff check .
pdm run ruff format --check .
pdm run pytest tests/ pesto_server/tests/
node --test tests/playground/*.test.cjs
python scripts/check_docs.py
```

Unit tests must not require paid APIs. Database integration tests skip when
`DATABASE_URL` is unset. Use only a disposable database for integration tests:
tests create and remove records. Never run them against your personal or production
memory database. CI provisions its own PostgreSQL/pgvector service.

The development command includes Gemini so its mocked tests can run without
calling a hosted API. The default application image excludes Gemini. Embeddings
are local and the playground uses its bundled graph renderer.

For local development, provide a Postgres+pgvector `DATABASE_URL` and local model
configuration, then run `pdm run playground`. Use `pdm run create-key local dev`
to create a key after startup finishes. The service applies existing migrations
at startup. Export the database URL into the process environment; the server's
startup configuration does not automatically source a `.env` file. Configure
the local model in that same shell:

```sh
export PESTO_LLM_PROVIDER=local
export PESTO_LLM_BASE_URL=http://localhost:11434/v1
export PESTO_LLM_MODEL=qwen2.5:7b
ollama pull qwen2.5:7b
pdm run playground
```

Use a disposable development database, not your personal Pesto database.
The default Compose database is intentionally not
published to the host; host-side development needs a separately configured
database connection. Keep real credentials out of commands you share.

For database integration checks, set `DATABASE_URL` to a disposable pgvector
database and run `pdm run test-integration`. A passing unit run with skipped
database tests is not a passing integration run. Embedding regression tests
download the public MiniLM model on first use; an existing cache or
`PESTO_EMBED_MODEL_PATH` allows offline testing.

Read the implementation and its tests before changing behavior.
All database access must retain tenant and namespace isolation. HTTP and stdio
MCP wrappers call the same tool implementations. Changes to retrieval, memory
durability, or consolidation need tests that exercise the real production path.

Never commit credentials, model binaries, database dumps, personal memory text,
private logs, eval reports, or eval baselines. Use synthetic fixtures. Run
`python scripts/check_release.py` and `python scripts/check_public_artifacts.py`
before submitting. Commit hooks also scan staged changes when gitleaks is installed.
Enable them with `pdm run pre-commit install`. The source scan is not a history
or container-layer scan; both are required before a public release.

We use conventional commit subjects such as `fix(server): handle invalid keys`.

## CLI and desktop

```sh
cargo test --locked --manifest-path cli/Cargo.toml
cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml
node --test desktop/tests/*.test.cjs
```

On macOS, run `sh scripts/prepare_dmg_background.sh` before building the disk image so the installer window uses the Retina background.

## Documentation

User documentation is published at
[litica.org/pesto/docs](https://litica.org/pesto/docs). If a change affects
user-facing behavior, update those pages in the Litica website repository and
link that pull request. This repository keeps contributor and compliance docs:
[docs/architecture.md](docs/architecture.md),
[docs/distribution-compliance.md](docs/distribution-compliance.md), and
[evals/BENCHMARK.md](evals/BENCHMARK.md). Record user-visible changes under
**Unreleased** in [CHANGELOG.md](CHANGELOG.md). The website fetches
`CHANGELOG.md` from `main` at build time. Run `python scripts/check_docs.py`
before submitting.

Questions about contributing belong in
[GitHub Discussions](https://github.com/junobustos/pesto/discussions).

## Schema changes

`migrations/versions/001_initial_schema.py` defines Pesto's complete initial
database schema with revision ID `pesto_001`. Later revisions in
`migrations/versions/` build on it. The latest revision is `pesto_005`
(`005_memory_receipts.py`). Startup applies every revision automatically.

Keep Alembic and add a new revision for future schema changes; do not rewrite the
baseline after release or import mutable application metadata into a migration.
Update the runtime schema and migration tests together. Verify upgrades and
downgrades only on disposable databases. PostgreSQL DDL can also be reviewed
without a server:

```sh
DATABASE_URL=postgresql://localhost/pesto_ddl_review pdm run alembic upgrade head --sql
```

Offline compilation is not a replacement for executing migrations against a
disposable PostgreSQL/pgvector instance.

Contributions are made under the same terms as the repository: the MIT License.
Confirm that you have the right to contribute the code and preserve notices
from third-party sources.

Everyone participating in this project is expected to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
