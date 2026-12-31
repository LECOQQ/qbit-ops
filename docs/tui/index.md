---
title: "The qbit-ops TUI: your qBittorrent library in a terminal"
description: "qbit-ops tui shows your peers on a globe, your torrents, trackers, disks and history, and shows a change to your torrents before it applies."
translation: fr/tui/
---

# The TUI

Install the `tui` extra ([Install](../INSTALL.md)), then run `qbit-ops tui`.
Here is a tour of a few minutes. You need a terminal of at least 80 by 24.

## 🔌 Connect

![The first connection screen, asking for the address of qBittorrent.](../assets/tui-first-connection.webp)

The first time, it asks for the address of qBittorrent, then for a user and a
password, or an API key. "Connect" tries them before anything is saved. See
[Connect](../reference/connect.md#the-tui).

## 🌍 Is all well?

![Overview page: a globe of connected peers, transfer rates and what needs attention.](../assets/tui-overview.webp)

The Overview opens first: your rates, your peers on a globe, and what needs
you. Move to a warning and press `enter` to see what is behind it. See
[Overview](overview.md).

## 📋 Which torrent does what?

![Torrents page: the list with progress, state, transfer curves and ratio.](../assets/tui-torrents.webp)

Press `2`. Search with `/`, filter with `f`, select with `space`, then act with
`a`. A window shows what will change before it changes. See
[Torrents](torrents.md).

## 📡 Which tracker needs you?

![Trackers page: the health of each tracker and the torrents behind it.](../assets/tui-trackers.webp)

Press `3`. A tracker in trouble says why: it does not answer, or it no longer
knows some torrents. `enter` shows its torrents. See [Trackers](trackers.md).

## 💾 What fills the disk?

![Space page: a map of the disk where each tile is a torrent, sized by what it takes.](../assets/tui-space.webp)

Press `4`. The larger the tile, the larger the torrent. Move to one to read
what deleting it would free. See [Space](space.md).

## 🗓️ What happened?

![History page: a year of daily uploads and the list of what happened.](../assets/tui-history.webp)

Press `5`. One mark per day for what you sent, over a year. Below: what
arrived, what left, which tracker failed and what you changed. See
[History](history.md).

## 🌐 More than one qBittorrent

![Overview of all instances together.](../assets/tui-all-together.webp)

Press `o` to switch between your qBittorrents, or to see them all together.
See [Several instances](instances.md).

## ⌨️ Keys

| Key | What it does |
|---|---|
| `1` to `5` | Open a tab |
| `o` | Choose an instance |
| `+` | Add torrents |
| `u` | Undo the latest change |
| `i` | Statistics |
| `,` | Settings |
| `t` | Theme: pick one of [seven](../THEMES.md) |
| `?` | [Every key](keyboard.md) |
| `q` | Quit |

## 🪟 In the background

While its terminal does not have the focus, the TUI draws one image per second
and goes on reading. In tmux, add `set -g focus-events on` to `~/.tmux.conf`
so that it knows.
