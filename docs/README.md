---
title: "Pesto documentation"
description: "Local memory for your AI agents, by Litica."
---

# Pesto documentation

Local memory for your AI agents, by [Litica](https://litica.org).

Pesto runs a memory server on a computer you control. Your agents save notes, search them, and share context through Spaces. Private memory stays in Only you.

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.0/install-host.sh | sh
```

That command installs Pesto on macOS. For Linux and Windows, see [Install](install.md).

## Start here

| I want to | Go to |
|---|---|
| Get Pesto running | [Install](install.md) |
| Save and find my first memory | [Quickstart](quickstart.md) |
| Give an agent memory | [Connect an agent](connect-agents.md) |
| Use the Mac app | [Desktop app](desktop-app.md) |
| Build on the API | [HTTP API](http-api.md) and [MCP tools](cli-and-mcp.md#mcp-tools) |

## How Pesto works

1. **Capture.** An agent sends a note. Pesto accepts it and processes it in the background with a local model.
2. **Link.** Notes that share a goal, a subject, or a constraint are connected. Feeling and time do not create links.
3. **Dream.** You start a dream pass. Pesto summarizes related notes, retires outdated ones, and adds links.
4. **Recall.** Search returns the notes that fit the question.

## What you get

- A self-hosted server that runs in Docker on macOS, Linux, and Windows.
- [Spaces](spaces.md) for shared context and Only you for private memory.
- [Receipts and undo](receipts-and-undo.md) so you can see why a memory changed and reverse it.
- [Topics and pins](topics.md) for stable, named knowledge.
- [Wiki import](wiki-import.md) for a folder of Markdown notes.
- A [CLI](cli-and-mcp.md), an [HTTP API](http-api.md), and [MCP tools](cli-and-mcp.md#mcp-tools).

Pesto is open source under the [MIT License](../LICENSE). See the [changelog](../CHANGELOG.md) for what changed and [releases](releases.md) for how new versions ship.

## Community

Questions belong in [GitHub Discussions](https://github.com/junobustos/pesto/discussions).

[litica.org](https://litica.org) · [Discord](https://discord.gg/JNWecpmZm) · [Community events](https://www.meetup.com/litica/)
