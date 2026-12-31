# Changelog

All notable changes to Pesto are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.3] - 2026-12-31

### Added

- Uninstall Pesto from the desktop app, `pesto uninstall`, and the
  `uninstall.sh` and `uninstall.ps1` scripts. Memories can be kept or deleted.
- The desktop app has a Connect your AI tools screen, including as the last
  first-run step, so Claude Code, Claude Desktop, Cursor, and Codex can be
  connected without the terminal.
- The macOS disk image opens a drag-to-Applications window with the Pesto
  icon, the Applications folder, and a first-open note for Privacy & Security.
- Release downloads also use stable names:
  `Pesto-macos-apple-silicon.dmg`, `Pesto-macos-intel.dmg`,
  `Pesto-linux-x86_64.AppImage`, and `Pesto-linux-x86_64.deb`.

## [0.1.2] - 2026-12-29

The app now sets up everything it needs on first launch. Regular users do
not need a separate Docker install.

## [0.1.1] - 2026-12-29

First full release.

### Added

- `pesto connect` plugs Pesto into Claude Code, Codex, Cursor, and other MCP
  clients. Each tool gets its own API key. `pesto connect --list` shows
  status, and `pesto disconnect` removes only Pesto's entry.
- Receipts and undo. Every memory keeps a receipt of who wrote it and why
  it changed. An archived, deleted, or superseded memory can be restored.
- Prebuilt host image `ghcr.io/junobustos/pesto-host`.
- Linux `pesto` CLI on x86_64, installed with the host.
- Five-minute setup in the [quickstart](https://litica.org/pesto/docs/quickstart).
- Product demo in [examples/quickstart-demo/](examples/quickstart-demo/).
- Memory benchmark suite in [evals/](evals/README.md). The public method is
  [evals/BENCHMARK.md](evals/BENCHMARK.md).
- User documentation is published at
  [litica.org/pesto/docs](https://litica.org/pesto/docs).

### Changed

- New glass logo.
- Host installers follow the latest GitHub release and pull the prebuilt
  GHCR image, then fall back to a local build when the image is not
  available. Compose uses `PESTO_IMAGE` when it is set, and otherwise
  builds `pesto:local`.
- Linux host install via `install-host.sh`. Windows host install via the
  release `install-host.ps1` asset.
- CORS allows PATCH and PUT for browser clients that edit topics.
- Deleting a memory is now a soft delete that can be undone.
- Public docs now keep licensing information and the memory benchmark method.
  Eval reports and local baselines stay out of the repository.

### Fixed

- Search returns no results when no memory answers the question.
- Chitchat, sarcasm, and hearsay are no longer treated as facts.
- Improved matching of updates to the notes they replace.
- Time-only tags no longer link unrelated memories.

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

[Unreleased]: https://github.com/junobustos/pesto/compare/v0.1.3...HEAD
[0.1.3]: https://github.com/junobustos/pesto/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/junobustos/pesto/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/junobustos/pesto/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/junobustos/pesto/releases/tag/v0.1.0
