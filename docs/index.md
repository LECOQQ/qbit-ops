---
title: "qBittorrent CLI and TUI for bulk tracker and passkey changes"
description: "A terminal tool for your seedbox or home server: change passkeys, trackers and categories on every qBittorrent torrent, and see what will change first."
template: home.html
translation: fr/
---

# Change hundreds of torrents without breaking one

qbit-ops is a CLI and a TUI for qBittorrent libraries too big to manage by
hand. Every bulk change is a preview first: you see what it would touch,
then you apply that exact selection.

```bash
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}"
```

```text
scanned            2418
matched            2418
matched source     312
already had target 4
would modify       312
would replace URLs 308
would remove URLs  4
status             PREVIEW (dry-run)
```

Nothing has changed yet. The same command with `--no-dry-run` applies it.

## What do you need to do?

| You want to | Start with |
|---|---|
| change your passkey on every torrent | [`trackers replace-passkey`](recipes/change-passkey.md) |
| follow a tracker that moved | [`trackers replace`](recipes/tracker-moved.md) |
| know why torrents are stalled | [`trackers status`, `explain torrent`](recipes/stalled-torrents.md) |
| free space, sparing what must still seed and cross-seeded files | [`torrents delete`](recipes/free-space.md) with `--seeded-for` |
| keep the rare torrents, drop the widely seeded ones | [`torrents delete --seeds-min`](recipes/free-space.md#-or-choose-by-the-swarm) |
| move to another machine, or to Docker | [`torrents import`](recipes/new-machine.md) |
| rename a category, tag by tracker | [`torrents category set`](recipes/categories-and-tags.md) |
| slow down a category or a tracker | [`torrents throttle`](recipes/limit-speed.md) |
| put categories, tags and trackers back | [`backup restore`](COMMANDS.md#-restoring-from-a-backup-export) |
| remove the torrents a tracker dropped | [`torrents delete --unregistered`](recipes/stalled-torrents.md#-torrents-the-tracker-removed) |
| add a magnet link from the terminal | [`torrents add`](recipes/add-magnet.md) |
| pause or start torrents from a launcher | [Raycast, Alfred, rofi, PowerToys Run](recipes/launchers.md) |
| see the status in the macOS menu bar | [xbar or SwiftBar](recipes/launchers.md#-the-macos-menu-bar-with-xbar-or-swiftbar) |
| let an agent look, and change only what you approve | [the MCP server](MCP.md) |
| ask an AI client about your torrents | [Connect an agent over MCP](recipes/connect-an-agent.md) |

## Install

You need a qBittorrent instance with the Web UI enabled.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew, TUI included
uv tool install "qbit-ops[tui]"            # anywhere with Python 3.12+
```

Then connect it, and look around without changing anything:

```bash
qbit-ops init
qbit-ops tui
```

Docker, pipx, Windows and the install script are in
[Install](INSTALL.md).

![The TUI: transfer graph, trackers and session at a glance](assets/overview.webp)

## Going further

- [Commands](COMMANDS.md): every command, filter and output format.
- [Errors and exit codes](ERRORS_AND_EXIT_CODES.md), for scripts.
- [qBittorrent compatibility](COMPATIBILITY.md): the versions tested.
- [MCP server](MCP.md): for an agent, read-only by default.
- [Source code and issues](https://github.com/LECOQQ/qbit-ops) on GitHub.
