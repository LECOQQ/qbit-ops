---
title: "Add a magnet link to qBittorrent from the terminal"
description: "Add a magnet link to qBittorrent from the command line: see its name, its category and where the data will go, then apply."
translation: fr/recettes/ajouter-un-magnet/
---

# Add a magnet link from the terminal

You copied a magnet link. `torrents add` says what it would add, and where,
before it adds it.

## 👀 Preview

Keep the quotes: a magnet link holds `&`, which the shell would read.

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' --category linux
```

Nothing is added. The name comes from the link itself, when it carries one,
and the preview says when the torrent is already there.

## ✅ Apply

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' --category linux --no-dry-run
```

The command waits for your `y`; in a script, add `--yes`. The torrent starts
at once: add `--stopped` to start it later.

An `http` link and a `.torrent` file work the same way. Every option is in
[Adding and importing](../reference/adding-and-importing.md).
