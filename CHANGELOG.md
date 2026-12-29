# Changelog

All notable changes to Pesto are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.1] - 2026-12-29

First full release.

### Added

- Receipts and undo. Every memory keeps a receipt of who wrote it and why
  it changed. An archived, deleted, or superseded memory can be restored.
- Prebuilt host image `ghcr.io/junobustos/pesto-host`.
- Linux `pesto` CLI on x86_64, installed with the host.
- Five-minute setup in the README.
- Product demo in [examples/quickstart-demo/](examples/quickstart-demo/).

### Changed

- New glass logo.
- Host installers follow the latest GitHub release and pull the prebuilt
  GHCR image, then fall back to a local build when the image is not
  available.
- Linux host install via `install-host.sh`. Windows host install via the
  release `install-host.ps1` asset.
- CORS allows PATCH and PUT for browser clients that edit topics.
- Public docs now keep licensing information and the memory benchmark method.
  Eval reports and local baselines stay out of the repository.

## [0.1.0] - 2026-12-08

First public preview.

### Added

- Self-hosted memory server with HTTP and MCP, Postgres with pgvector,
  and a local model in Docker Compose.
- Namespaces called Spaces, with `grant` or `open` read and write
  policies. Private memory is Only you.
- Dream consolidation started by hand. Soft-archived memories leave
  search and are not deleted.
- Wiki import, API keys, a macOS desktop app, and the `pesto` CLI.
- Host installers for a Docker Compose project named `pesto-host`.

[Unreleased]: https://github.com/junobustos/pesto/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/junobustos/pesto/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/junobustos/pesto/releases/tag/v0.1.0
