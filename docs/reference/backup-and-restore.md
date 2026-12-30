---
title: "Back up, compare and restore qBittorrent settings"
description: "Export categories, tags, trackers and RSS download rules, compare two exports and restore them onto torrents already in qBittorrent."
---

# Backup and restore

```bash
qbit-ops backup export --output export.json
qbit-ops backup diff export.json later.json
qbit-ops backup restore export.json                    # preview
qbit-ops backup restore export.json --no-dry-run
```

**An export holds your tracker URLs and RSS feed addresses, passkeys
included: keep it like a password.** It holds no torrent file and no data.

## 💾 Export

`--output FILE` writes JSON (`--format jsonl` also works) to a file only you
can read (not [on Windows](../INSTALL.md#-on-windows)). It replaces an
existing file in one step, and prints only counts and the path. Redirecting
`backup export --format json` works too, but the file then gets your default
permissions.

## 📦 Restore

Restore only adds, onto torrents already there, matched by hash. To add
torrents, [import them](adding-and-importing.md) first.

| What | Restore does |
| --- | --- |
| Category | Fills it in only where the torrent has none |
| Tags and trackers | Adds the missing ones, removes none |
| RSS download rules | Adds a rule whose name is free, never rewrites one |
| A torrent absent here | Reports it as `unmatched` |

- A value that the export does not record changes nothing.
- A preview until `--no-dry-run`; a script adds `--yes`. A failed action
  makes the summary `INCOMPLETE`, with each failure listed.
- When the file has RSS rules and qBittorrent's own cannot be read, nothing
  is changed.

## ⚠️ RSS rules may start downloading

With RSS auto-downloading on, an enabled rule may start downloading as soon
as it is written. The feeds, categories and folders a rule cites are not
checked, and feeds are not restored: add them in qBittorrent.

A rule with the same name but other settings is named in a warning and left
out. Rules that cannot be read do not stop an export: the file then records
`null` and a warning says why.

## 🔀 Compare two exports

`backup diff BASELINE TARGET` works offline, on two export files.

| Compared | Not compared |
| --- | --- |
| Which torrents each file holds (by hash) | Torrent names |
| Trackers, category and tags of torrents in both | Unused categories |
| Torrents per tracker, RSS rules by name | |

- A value a file does not record is **unknown**, so the result cannot say the
  files are identical (`summary.identical` is `null`).
- Exit code `0` for no difference, `2` for differences, `1` for a file that
  cannot be read as an export, `4` without read permission.
- Trackers show as `host[:port]`. An address with a scheme inside a name is
  hidden; a key on its own is not recognized. `--reveal-sensitive` shows
  everything, passkeys included.
