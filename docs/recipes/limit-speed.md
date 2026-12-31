---
title: "Limit the speed of a category or a tracker in qBittorrent"
description: "Slow down one category, one tracker or one tag instead of the whole client: set a rate limit on every matching torrent, and lift it later."
translation: fr/recettes/limiter-la-vitesse/
---

# Limit the speed of a category or a tracker

qBittorrent has one limit for the whole client, and one on each torrent.
This sets the second one on every torrent of a group:

```bash
qbit-ops torrents throttle --category movies --up 500KB
```

This is a preview: `matched` is the number of torrents, and `upload limit`
the new rate in bytes per second. Apply it with `--no-dry-run`.

- **The limit is per torrent**, not for the group: ten torrents at `500KB`
  can still send 5 MB per second together.
- `--up` and `--down` are independent. The one you leave out does not
  change.
- Always write the unit: `500KB`, `2MB`, `1MiB`.

## 🎯 Other groups

```bash
qbit-ops torrents throttle --tracker tracker.example --down 2MB
qbit-ops torrents throttle --tag background --up 200KB --down 1MB
```

Write the port of the tracker too if its address has one.

## 🔓 Lift the limit

```bash
qbit-ops torrents throttle --category movies --up unlimited
```

A torrent that had its own limit before does not get it back: qbit-ops does
not remember it.

## ⏰ For the torrents to come

The limit covers the torrents you have now. To keep it on new ones, run the
command regularly, for example every night with `cron`, which needs the full
path of `qbit-ops` (`command -v qbit-ops`):

```text
0 3 * * * /path/to/qbit-ops torrents throttle --category movies --up 500KB --no-dry-run
```
