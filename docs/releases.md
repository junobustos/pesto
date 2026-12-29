---
title: "Releases"
description: "How Pesto versions are released and where to find changes."
---

# Releases

## Current release

The latest release is [v0.1.0](https://github.com/junobustos/pesto/releases/tag/v0.1.0), a preview published on December 8, 2026. Installers still default to that tag. The next planned release is v0.1.1.

Until v0.1.1 ships, the documentation website follows `main`. After v0.1.1, it follows the latest release tag.

## Cadence

| Release | When | What it contains |
|---|---|---|
| Minor, `0.x.0` | About once a month | New features and any breaking changes, marked in the changelog. |
| Patch, `0.x.y` | As needed | Fixes and small improvements. |
| Security fix | As soon as it is ready | A fix for a reported vulnerability. |

While Pesto is in `0.x`, a minor release may change behavior. Breaking changes are listed under **Changed** or **Removed** in the changelog.

## Where changes are recorded

- The [changelog](../CHANGELOG.md) lists user-visible changes for each version. Work merged but not yet released appears under **Unreleased**.
- [GitHub releases](https://github.com/junobustos/pesto/releases) carry the downloads and checksums.

## Supported versions

Security fixes target the latest release. See [SECURITY.md](../SECURITY.md).

## Upgrade

Take a [backup](self-hosting.md#back-up), then run the installer for the new release. See [Upgrade](self-hosting.md#upgrade).
