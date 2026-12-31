---
title: "Several qBittorrents in one TUI with qbit-ops"
description: "qbit-ops tui shows one qBittorrent or all of them together: a seedbox, a home server and a NAS on the same page."
translation: fr/tui/instances/
---

# Several instances

![The instances menu: All Together, then each instance with its upload and download rates.](../assets/tui-instances.webp)

Press `o` in `qbit-ops tui`.

## 👀 What you see

Each instance, with what it sends and receives right now. **All Together** adds
them up: one globe, one list of torrents, one history.

## 🎯 What you can do

Switch from one instance to another, or see all of them at once. In All
Together, a change goes to the instance that holds each torrent. With one of
several on screen, the window of a change names it on its edge. Speed limits
are switched one instance at a time.

Press `o` again to add an instance, edit it, back up its torrents or restore
them. With a single instance, `o` opens this window at once.

You can also start on one instance:
`qbit-ops tui --instance seedbox`. See
[Several instances](../COMMANDS.md#several-instances) for the settings.

## ⌨️ Keys

In the menu:

| Key | What it does |
|---|---|
| `↑` `↓` | Move |
| `enter` | Show this instance |
| `o` | Manage instances |
| `esc` | Close |

When you manage them:

| Key | What it does |
|---|---|
| `enter` | Show this instance |
| `+` | Add an instance |
| `e` | Edit |
| `b` | Back up its torrents |
| `r` | Restore them |
| `space` | Alternative speed limits |
| `esc` | Close |
