---
title: "Desktop app"
description: "Use the Pesto desktop app on macOS."
---

# Desktop app

The desktop app is a client for your Pesto host. It runs on macOS 11 or later.

## Install the app

1. Download `Pesto_0.1.0_aarch64.dmg` for Apple Silicon or `Pesto_0.1.0_x64.dmg` for Intel from the [v0.1.0 release](https://github.com/junobustos/pesto/releases/tag/v0.1.0).
2. Drag Pesto to Applications.
3. The app is not signed or notarized. The first time, Control-click Pesto, choose **Open**, then **Open** again. You can also use **Open Anyway** in System Settings, Privacy & Security.

The Intel build is untested.

## Connect to a host

On **Connect to your host**:

- **This computer.** Choose **Install host** to set up a host here, or **Connect** if one is already running. Docker must be running.
- **Another computer.** Enter the host address and an API key. See [remote access](self-hosting.md#remote-access).

The app stores the key in the macOS keychain. Setup then walks you through a first Space, a first memory, and a search.

**Start fresh** deletes the memories on this computer's host. It cannot be undone.

## Find your way around

| Section | What you do there |
|---|---|
| Home | Search, save a note to Only you, and see recent memories. |
| Spaces | Open a Space, view it as a list or a map, and import a folder of notes. |
| Dreaming | Start a dream pass and review new summaries and connections. Needs an admin key. |
| Agents | Create an agent and its key, and choose which Spaces it can use. |
| Settings | Check host health, copy the MCP address, and switch hosts. |

Removing a Space moves its memories back to Only you. Deleting a host from the app removes only the saved connection.
