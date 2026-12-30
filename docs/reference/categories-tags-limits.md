---
title: "Set categories, tags and speed limits in bulk"
description: "Change the category, tags or speed limits of many torrents at once, and see which files a category change would move."
---

# Categories, tags and limits

```bash
qbit-ops torrents category set movies --category radarr-old    # preview
qbit-ops torrents category set movies --category radarr-old --no-dry-run
qbit-ops torrents tag add cross-seed --category sonarr
qbit-ops torrents throttle --all --down 500KB                  # limit downloads
```

These changes are low risk: a preview until `--no-dry-run`, then applied
without a question. All take [Filters](../FILTERS.md), `--hash` or `--all`,
and skip a torrent that already has the value.

## 🏷️ Categories and tags

| Command | Effect |
| --- | --- |
| `torrents category set NAME` | Gives the category, which must exist; `--create` creates it |
| `torrents category clear` | Removes the category |
| `torrents tag add NAME...` | Adds tags, creating a new one if needed: a typo makes a new tag |
| `torrents tag remove NAME...` | Removes tags |

A torrent has one category and any number of tags.

## 📁 A category change can move files

With Automatic Torrent Management, a torrent follows its category's folder.
The preview says how many torrents move, and where. Torrents in manual mode
never move.

- The destination is the category's save path, or else its name under the
  default save path.
- `may move` covers what cannot be proved, such as an unfinished torrent or a
  folder that cannot be worked out.
- When qBittorrent is set to switch torrents to manual mode on a category
  change, the preview says so. Before qBittorrent 5.1, files can still move.
- `--format json` adds `move_destinations`, `moving_hashes`, `may_move` and
  `switched_to_manual_hashes`.

## 🚦 Speed limits

```bash
qbit-ops torrents throttle --category cross-seed --up 1MB/s --no-dry-run
qbit-ops torrents throttle --all --down unlimited --up unlimited --no-dry-run
```

| Option | Value |
| --- | --- |
| `--down`, `--up` | A rate with a unit, such as `500KB` or `1MiB/s`, or `unlimited` |

- A unit is required, and `0` is refused.
- Each direction is separate: `--down` leaves the upload limit as it was.
- `unlimited` removes a limit. It does not bring back an earlier one, so a
  torrent with its own limit loses it under a limit on the whole library.
  [Undo](undo.md) can put it back.
- `torrents list --format json` shows the current `download_limit` and
  `upload_limit`.
