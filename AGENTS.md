# Working on Pesto

Pesto is a local memory application released under the MIT License. The
engine, HTTP/MCP server,
CLI, playground, tests, and migrations live in this repository. No SDK wrapper
repository or hosted infrastructure is required.

Read the affected implementation and tests before changing behavior.
Keep async public methods, tenant/namespace isolation,
precomputed embeddings, and shared HTTP/stdio tool implementations intact.
Consolidation must use the production retrieval path and validated soft archival.

Use feature branches and conventional commits. Never stage secrets, private
datasets, model binaries, or database dumps. Run Ruff, relevant tests, and
`python scripts/check_release.py`. Integration and live smoke tests must use
disposable databases and synthetic data. Never claim a skipped check passed.

The source and image build must not depend on local untracked files. Before public
release, complete container-layer scanning, fresh-machine setup, real local
inference, and backup/restore. Keep the source focused on supported runtime
features; do not reintroduce hosted sign-in, mock UI mode, or deleted evaluation
machinery. Do not commit eval reports, baselines, or other internal run artifacts.
