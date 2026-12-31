---
title: "qBittorrent from the command line: every command"
description: "List, search, tag, throttle, import and delete qBittorrent torrents from a terminal: every qbit-ops command, how changes are previewed, and the output formats."
translation: fr/commandes/
---

# Commands

```bash
qbit-ops torrents list --state stalled                  # look
qbit-ops torrents pause --state stalled                 # preview a change
qbit-ops torrents pause --state stalled --no-dry-run    # apply it
```

`qbit-ops --help`, or `--help` after any command, gives every option.

## 🗂️ Overview

```text
qbit-ops
├── init
├── status [--watch]
├── doctor
├── version
├── report
├── history
│   ├── record
│   ├── schedule
│   └── unschedule
├── tui
├── undo
├── connection
│   ├── check
│   ├── list
│   ├── rename
│   ├── remove
│   └── default
├── backup
│   ├── export
│   ├── diff
│   └── restore
├── torrents
│   ├── list
│   ├── stats
│   ├── categories
│   ├── inspect
│   ├── search
│   ├── pause
│   ├── resume
│   ├── start
│   ├── reannounce
│   ├── delete
│   ├── throttle
│   ├── import
│   ├── add
│   ├── category
│   │   ├── set
│   │   └── clear
│   └── tag
│       ├── add
│       └── remove
├── trackers
│   ├── list
│   ├── status
│   ├── inspect
│   ├── export
│   ├── add-if-present
│   ├── remove
│   ├── replace
│   └── replace-passkey
├── peers
└── explain
    ├── torrent
    └── tracker
```

| Commands | They | Guide |
| --- | --- | --- |
| `init`, `connection` | set up and check the connection | [Connect](reference/connect.md) |
| `status`, `doctor`, `version` | say whether all is well | [Status](reference/status-and-reports.md) |
| `torrents stats`, `report`, `peers` | count what you hold, sent and exchange | [Status and reports](reference/status-and-reports.md#-library-statistics) |
| `history record`, `schedule`, `unschedule` | fill what `report` shows, once or with cron | [Status and reports](reference/status-and-reports.md#with-the-tui-closed) |
| `torrents list`, `inspect`, `search`, `categories` | find torrents | [Lists and search](reference/lists-and-search.md) |
| `torrents pause`, `resume`, `start`, `reannounce` | change what they do | [Filters](FILTERS.md) |
| `torrents delete` | remove torrents and free space | [Deleting](reference/deleting-and-space.md) |
| `torrents category`, `tag`, `throttle` | sort and limit them | [Categories, tags and limits](reference/categories-tags-limits.md) |
| `torrents add`, `import` | add torrents | [Adding and importing](reference/adding-and-importing.md) |
| `trackers` | list and change trackers, rotate passkeys | [Trackers and passkeys](reference/trackers-and-passkeys.md) |
| `explain torrent`, `explain tracker` | say why, with evidence; read only | `--help` |
| `backup` | export, compare and restore | [Backup and restore](reference/backup-and-restore.md) |
| `undo` | put a change back | [Undo](reference/undo.md) |
| `tui` | the terminal interface | [Connect](reference/connect.md#the-tui) |

## 🔌 Getting connected

```bash
qbit-ops init      # asks, tests and writes ~/.config/qbit-ops/.env
qbit-ops doctor    # checks what is set
```

[Connect](reference/connect.md) has the settings and which source wins.

### Several instances

`--instance NAME` picks one qBittorrent, `all` or `a,b` several: see
[Several instances](reference/several-instances.md).

## 🎯 Selecting torrents

| Selector | Picks |
| --- | --- |
| [Filters](FILTERS.md) | the torrents that match |
| `--hash HASH` | one torrent; repeat it for several |
| `--hashes-from FILE` | a list of hashes |
| `--all` | every torrent |

A `torrents` change needs one, except `add` and `import`. **A `trackers` change
without one covers every torrent with the tracker or key you name**, and
`backup restore` every torrent of the export that is here.

### A list of hashes: `--hashes-from`

```bash
qbit-ops torrents list --state stalled --format lines > picked.txt
qbit-ops torrents pause --hashes-from picked.txt
```

Its rules and exit codes are in
[Lists and search](reference/lists-and-search.md#-a-list-of-hashes---hashes-from).

## ⚠️ Preview, then apply

Every change is a preview until `--no-dry-run`. What you confirm is what
runs: the command does not search again. One exception:
[`delete --with-data --not-hardlinked`](reference/deleting-and-space.md#-with---not-hardlinked)
reads the files again, and sends nothing if the answer changed.

| Risk | Changes | With `--no-dry-run` |
| --- | --- | --- |
| low | pause, resume, start, reannounce, category, tag, throttle | applies at once |
| medium | add, import, restore, add a tracker, undo | asks you to confirm |
| high | delete, remove or replace a tracker, rotate a passkey | asks you to confirm |

`--yes` answers the question, which a script needs, and never applies anything
by itself. `init` is different: it writes qbit-ops' own settings file.
`history schedule` and `unschedule` preview, then ask, before they touch
your crontab.

## 📤 Output

Read commands print a `table`, `json`, `jsonl` or `csv`. Machine formats put
only data on stdout, without colors.

In `csv`, a cell that looks like a spreadsheet formula starts with `'`, so a
hostile torrent name stays text. On a terminal, control characters are escaped;
a pipe or a file gets them as they are.

```bash
qbit-ops torrents list --format json
qbit-ops torrents list --format csv > torrents.csv
```

### Format Support Matrix

| Formats | Commands |
| --- | --- |
| table, json, jsonl, csv | `status`, `connection check`, `connection list`, `doctor`, `report`, `peers`, `torrents list`, `torrents stats`, `torrents categories`, `torrents search`, `trackers list`, `trackers status`, `trackers inspect` |
| table, json, jsonl | `version`, `torrents inspect`, `trackers export`, `backup export`, `backup diff`, `explain torrent`, `explain tracker` |
| table, json | `torrents import`, `torrents add`, `torrents pause`, `torrents resume`, `torrents start`, `torrents reannounce`, `torrents delete`, `torrents category set`, `torrents category clear`, `torrents tag add`, `torrents tag remove`, `torrents throttle`, `backup restore`, `undo` |

`status` also has `bar`, `waybar` and `xbar`
([status bar](reference/status-and-reports.md#-a-line-for-your-status-bar)).
`torrents list` also has `lines`, for `--hashes-from`.

<a id="rss-auto-download-rules"></a>

## 📦 Restoring from a `backup export`

```bash
qbit-ops backup export --output export.json
qbit-ops backup restore export.json
```

**The file holds your passkeys: keep it like a password.** A restore also adds
your RSS rules, and an enabled rule
[may start downloading](reference/backup-and-restore.md#rss-may-download).
