---
title: "Wiki import"
description: "Import a folder of Markdown notes into a Space."
---

# Wiki import

Pesto reads a folder of Markdown as an [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) bundle and stores each concept as a [topic](topics.md). It follows [OKF v0.3](https://github.com/open-knowledge-format/open-knowledge-format/blob/527e81aff55992be21507e97004286789126f88c/SPEC.md).

## Import with the CLI

Create a [Space](spaces.md) first, then:

```sh
pesto import ./wiki --namespace SPACE_ID --dry-run
pesto import ./wiki --namespace SPACE_ID
```

`--dry-run` shows what would change without writing. `--lenient` accepts vaults that are close to OKF. The desktop app can also import a folder from a Space.

## A minimal bundle

```text
wiki/
  index.md
  tools/goggles.md
```

`tools/goggles.md`:

```markdown
---
type: tool
---

Spare goggles are kept on the blue shelf.
```

## Import with the script

`scripts/import_wiki.py` writes to the database directly and needs `DATABASE_URL` or `PESTO_DATABASE_URL` for `import`.

```sh
python scripts/import_wiki.py validate ./wiki
PESTO_API_KEY=YOUR_PESTO_API_KEY python scripts/import_wiki.py import ./wiki --namespace SPACE_ID
```

`validate` needs no key or database. The script connects as the database user, so the key only decides which tenant and agent the rows are stored under. Prefer the CLI or HTTP import when Space access should be enforced.

## What is stored

A concept is a `.md` file, other than `index.md` and `log.md`, whose frontmatter has a non-empty string `type`. The concept id is the NFC path with `.md` removed (`metrics/income-statement`). The topic slug is that id case-folded into Pesto's slug alphabet. The original id is kept on the gist as `provenance.okf.id`.

The gist text is the Markdown body after a UTF-8 BOM is removed, newlines are LF, and surrounding whitespace is stripped. `set_topic_gist` stores that body verbatim and pins the gist. The topic is pinned and `allow_dream_overwrite` is false, so a later dream rebuild cannot replace the page. Frontmatter is not copied into the gist. It is stored on the gist as `provenance.okf`, including type, tags, sources, trust (`generated`, `verified`, and the derived trust tier), lifecycle (`status`, `superseded_by`, `stale_after`), attested-computation fields, and any extension keys such as `created` or `updated`. Unknown types are kept.

Markdown links and reference-style links to other concepts become directed edges in `provenance.okf.links` and an undirected `action_links` row between the current gists. Path fields that resolve to a concept (`resource`, `sources[].resource`, `computation`, `executor.resource`, `attester.resource`, `superseded_by`) are edges too. A link to a missing page is a warning, not a failure. Text inside a code span or a fenced code block is not a link. `[[wikilinks]]` are not links unless `--lenient` is set.

`index.md` and `log.md` are not topics, at any directory. Bundle-root index frontmatter (`okf_version`, `title`, `description`, `license`) is reported and stored as `provenance.okf.bundle_okf_version` on each concept. A declared version other than `0.3` is a warning. The bundle is still read.

Each log bullet under a `## YYYY-MM-DD` heading becomes an ordinary memory. It is attached to a topic only when the entry names exactly one concept. A changed entry on a later run adds a new memory that supersedes the previous one.

A non-Markdown file is an asset. Its raw bytes are hashed with SHA-256. The hash is stored on concepts that reference the file, and the whole catalog is one ordinary pinned memory with source id `okf-assets:<digest>`. Assets are not page text. Dotfiles, `.obsidian/`, `Thumbs.db`, `desktop.ini`, and symbolic links are ignored. A symlink is not followed.

Re-running a bundle that has not changed creates no topic, gist version, memory, or link. A changed page publishes one new gist with compare-and-swap on `gist_revision`. Previous gist text stays in `versions`. The importer never deletes a row.

Gists are stored without a text embedding. The vector depends on the local embedding model, which is not part of the bundle, so two machines would otherwise be able to write different vectors for the same page. Search will not rank the page until a later publish stores an embedding.

## Same bundle, any machine

Before a slug or a gist is chosen, the reader normalizes differences that are not knowledge:

- UTF-8 BOM removed; CR, LF, and CRLF become LF.
- Filenames are Unicode-normalized to NFC, then the slug is case-folded.
- Paths use `/`.
- `index.md` and `log.md` match case-insensitively.
- A path that differs only by case resolves to the one file on disk. Two files that differ only by case are an error, because a case-insensitive volume cannot hold both.

A date-only timestamp and that UTC midnight are stored as the same RFC 3339 instant. Trust tiers use only current `verified` events, as OKF §5.3 defines them. Staleness is not computed at import time, because it depends on the clock. `stale_after` is stored as written after it is parsed.

## Lenient compatibility

`--lenient` is for a vault that is close to OKF but not the same shape. It does not bypass a file that cannot be stored: invalid UTF-8, a frontmatter block that is not a YAML mapping, a slug collision, a case collision, an empty body, or a body longer than the gist limit still stop the import.

With `--lenient`:

- `[[slug]]`, `[[slug|alias]]`, `[[folder/slug]]`, and `[[slug#heading]]` are links. A bare slug matches the unique concept stem. An alias is display text. A `#heading` is ignored. Code spans are still not links.
- `sources` may be a path string or a list of path strings. Each one is read as `{resource: path}`.
- A log heading `## [YYYY-MM-DD] action | title` is one entry. The title attaches the memory when it matches exactly one concept and the entry has no other concept link.

`validate --lenient` reports the remaining errors and exits 0 when only warnings are left.

## A common personal vault compared with OKF v0.3

This is a typical vault shape (folder layout, frontmatter, `[[slug]]` links, `index.md`, and `log.md`). Strict import refuses it until the log headings change. Faithful links and source files also need `--lenient`.

| Current vault | OKF v0.3 |
| --- | --- |
| Bundle-root `index.md` has no frontmatter and no `okf_version`. | Optional. A consumer does not refuse a missing version. Because no version is declared, a relative path field that misses from the file's directory may be tried from the bundle root (§12.1). |
| Concept links and filenames use a bare stem (`rain-gauge`). | The concept id is the path without `.md` (`entities/rain-gauge`). Stems are not ids. |
| `type` is `entity`, `concept`, `comparison`, or `query`. | No fixed taxonomy. Those strings are unknown types. A consumer must accept them. |
| `title`, `created`, `updated`, `type`, `tags`, and `sources` are all required. | Only `type` is required. `created` and `updated` are extension keys. OKF asks producers to name extensions `x-...`. They are kept, and they are not `generated.at`. |
| `sources` is a list of relative path strings. | Each entry is a mapping with a required `resource`. A string has no `resource`, so a strict consumer ignores it as an edge and warns. The string stays in the stored frontmatter. `--lenient` turns it into `{resource: path}` and records the file hash. |
| No `generated`, `verified`, `status`, `stale_after`, or `superseded_by`. | All optional. The trust tier is unverified. Missing `status` means `stable`. |
| Links are `[[slug]]`. The vault does not use aliases; the importer also accepts `[[slug\|alias]]`, `[[folder/slug]]`, and `[[slug#heading]]`. | Only `[text](target)` and reference-style links are links (§6.1). Wikilinks do not create edges unless `--lenient`. |
| `` `[[wikilinks]]` `` inside backticks in `SCHEMA.md`. | `SCHEMA.md` has no `type`, so it is not a concept. A code span is not a link in either mode. The file is skipped, not imported as a topic. To make it a topic, add frontmatter with a `type`. |
| `index.md` uses `# Wiki Index`, `##` sections, and `- [[slug]]: summary`. | Entries are Markdown links: `* [Title](relative-url) - description`. The wikilink lines are warnings (`index-entry`), not concept edges. |
| `log.md` headings are `## [YYYY-MM-DD] action \| title`, then bullets. Order is not specified. | Headings must be `## YYYY-MM-DD`, newest date first. Entries are bullets. The bracketed heading does not agree with §9, so strict import refuses. `--lenient` accepts it and does not reorder the file. |
| Folders `entities/`, `concepts/`, `comparisons/`, `queries/`, and `raw/transcripts/`. | Folders are the producer's choice. Non-Markdown files under `raw/` are assets: hashed, not loaded as page text. |
| Tags come from a fixed list. | Tags are free-form. The importer does not check that list. |
| `.DS_Store` appears in the tree. | Dotfiles are not part of the bundle. `Thumbs.db`, `desktop.ini`, `._*` files, and `.obsidian/` are ignored as well. |

To make the vault strict OKF v0.3 without `--lenient`:

1. Put `okf_version: "0.3"` in the frontmatter of the bundle-root `index.md`.
2. Rewrite index entries as `[Title](relative-path.md) - summary`.
3. Rewrite each log heading as `## YYYY-MM-DD` and put the action in a bullet. Keep the newest date first.
4. Replace `[[slug]]` with a relative or root-absolute Markdown link, for example `[Rain Gauge](/entities/rain-gauge.md)`.
5. Change each source to `{resource: raw/transcripts/example.txt}`.
6. Leave `SCHEMA.md` as a non-concept, or add `type` if it should become a topic.

## HTTP import

Use an authenticated multipart `POST /wiki/validate` with `archive` (ZIP or
tar.gz) and optional `lenient` to validate without database writes. The result
is the CLI validation report plus `blocking`. `POST /wiki/import` additionally
requires `namespace_id`, accepts `agent_id`, `lenient`, and `dry_run`, and
enforces the acting agent's namespace write access. When an admin key omits
`agent_id`, the acting agent is `default`. Validation failures return
422 with the report. Archives reject links and unsafe paths and are limited by
`PESTO_MAX_WIKI_ARCHIVE_BYTES` (25 MiB by default) for compressed and extracted
data and 10,000 entries; exceeding a limit returns 413. The decompressed tar
stream also has a 1 MiB metadata allowance. Uploads are authenticated and
rate-limited before their bodies are read. One wiki operation may run per
server process (additional requests receive 429); operations time out after
120 seconds, with an in-progress parser allowed to finish cleanup.
