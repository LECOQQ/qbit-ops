---
title: "Rename a category or tag by tracker in qBittorrent"
description: "qBittorrent cannot rename a category or a tag. Move every torrent to the new name in one command, or tag a whole library by tracker or by name."
translation: fr/recettes/categories-et-tags/
---

# Sort torrents by category and tag

Every command here is a preview. Read its numbers, then run it again with
`--no-dry-run`.

## 🧭 Before you change a category

- **Files can move.** A torrent in *Automatic Torrent Management* follows
  its category: qBittorrent moves its files to the folder of the new one.
  The preview says how many torrents move, and where to. That mode is off
  unless you turned it on, in the options or on the torrent itself.
- **Sonarr and Radarr** find their downloads by category. Change it in
  their download client settings too, or they lose track of them.

## 📁 Rename a category

qBittorrent has no such button. Give the new category to every torrent of
the old one:

```bash
qbit-ops torrents category set movies --category films --create
```

`--create` makes the category when it does not exist yet. The old one stays
in qBittorrent, empty: remove it there.

## 🔖 Rename a tag

Add the new one, then remove the old one:

```bash
qbit-ops torrents tag add keep --tag to-keep
qbit-ops torrents tag remove to-keep --tag to-keep
```

Apply the first command before the second: afterwards, nothing tells those
torrents apart any more.

## 📡 Tag by tracker

```bash
qbit-ops trackers list
qbit-ops torrents tag add my-tracker --tracker tracker.example
```

Name the tracker as the first command prints it, with its port if it has
one. Every command then takes that tag: `--tag my-tracker` to select, or
`--exclude-tag my-tracker` to spare.

## 🔤 Tag by name

```bash
qbit-ops torrents tag add remux --name-contains remux
qbit-ops torrents tag add 4k --name-regex '(?i)2160p|\b4k\b'
```

These tags cover the torrents you have now. Run the command again for the
ones you add later: a torrent that already has the tag is skipped.
