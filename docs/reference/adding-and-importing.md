---
title: "Add magnets and import .torrent files"
description: "Add magnet links, URLs and .torrent files, or import a folder or a zip of .torrent files, with a preview of what will be added."
translation: fr/reference/ajout-et-import/
---

# Adding and importing

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...'              # preview
qbit-ops torrents add ubuntu.torrent --category linux --no-dry-run
qbit-ops torrents import archive.zip --category movies --no-dry-run
```

Both preview until `--no-dry-run`, then ask you to confirm; a script
adds `--yes`. A magnet or a file already in qBittorrent is not sent again; a
URL cannot be compared before qBittorrent downloads it.

| | `torrents add` | `torrents import` |
| --- | --- | --- |
| Takes | magnets, `http(s)` URLs, `.torrent` files | a `.torrent` file, a folder or a `.zip` |
| Adds them | started (`--stopped` to stop) | paused (`--start` to start) |
| Folders | | `--recursive` goes into subfolders |

Both take `--category`, `--tag` and `--save-path`, a whole path on the machine
of qBittorrent.

## ➕ Add magnets, URLs and files

A magnet or a URL is handed to qBittorrent as given: qbit-ops never downloads
it. Write `magnet:?`, `urn:btih:` and `urn:btmh:` in lower case.

- Sources are checked first: one bad source or option adds nothing.
- `--save-path` turns Automatic Torrent Management off for these torrents.
- The result says `added`, `sent` (a URL not yet downloaded), `pending` or
  `failed`.
- The preview shows a magnet by its name and hash, and a URL by its host.
  A subdomain is masked from 12 characters that mix letters and digits, or from
  24 of one kind: **a shorter key shows.** So do words and short numbers joined
  by `-`, such as `torrent-archive-2024`. What you type stays in your shell
  history.

## 📥 Import `.torrent` files

- The folder or archive is checked first: a `.zip` is read without being
  extracted, and refused whole if it is encrypted, holds a link or a path
  outside itself, or is too large. A bad `.torrent` inside only skips that
  file. Other archive formats are not read.
- Announce URLs, which may carry a passkey, are never printed.
- When not every torrent is imported, the summary says `INCOMPLETE`.
  Before Web API 2.14, a partly refused batch cannot be seen.

## ⚠️ Check after a failure

A torrent reported as `failed` or not imported may still have reached
qBittorrent, after a cut connection or a server error: check `torrents list`.
Both commands exit non-zero when a source is invalid, even in a preview, or a
torrent is refused or left pending. `add` exits `2` when every source is
already there.
