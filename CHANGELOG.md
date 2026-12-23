# Changelog

All notable changes to Pesto are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

Ready for v0.1.1.

### Added

- Phase 1 receipts and undo: every memory keeps a receipt of who wrote it
  and why it changed, and an archived, deleted, or superseded memory can
  be restored.
- Memory evaluation suite, with the local Ollama context locked at 16384
  tokens so extraction is not truncated.
- Prebuilt host image `ghcr.io/junobustos/pesto-host`, published to GHCR
  on a GitHub release and on manual workflow dispatch.
- Five-minute builder onboarding in the README and `QUICKSTART.md`.
- Houston meetup demo kit in `examples/meetup-demo/`.

### Changed

- New glass logo.
- Host installers and Compose can pull the prebuilt GHCR image and fall
  back to a local build when the image is not available.
- Dependency updates, including GitHub Actions, Ollama, FastEmbed, and
  related evaluation packages.
- Meetup demo seed soft-deletes the replaced 6:30 note after recording
  the supersede link, so undo restores a visible search result.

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

[Unreleased]: https://github.com/junobustos/pesto/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/junobustos/pesto/releases/tag/v0.1.0
