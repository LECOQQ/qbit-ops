---
title: "A year of qBittorrent traffic in the qbit-ops TUI"
description: "The History page of qbit-ops tui draws what you sent each day, lists arrivals, removals and tracker problems, and takes a change back."
translation: fr/tui/historique/
---

# History

![The History page: a calendar of the data sent each day, then the events of the last days.](../assets/tui-history.webp)

Press `5` in `qbit-ops tui`.

## 👀 What you see

- A year, one mark per day: the fuller the mark, the more you sent. A day
  nobody measured reads as unknown, and one measured in part says so.
- The totals: sent, received, best day.
- The events, latest first: torrents that arrived or left, trackers that
  stopped answering, changes you made.
- Below, the day or event under the cursor.

**Keep History** in the settings (`,`) sets how long it stays.

## 🌙 With the TUI closed

The history grows while the TUI is open. On Linux and macOS, cron can fill the
other days, with a reading every 15 minutes:

```bash
qbit-ops history schedule                 # shows the line for your crontab
qbit-ops history schedule --no-dry-run    # adds it
```

Run it on the machine where you open the TUI: the history stays where the
readings are taken. `qbit-ops history unschedule --no-dry-run` takes the line
out, and [the reference](../reference/status-and-reports.md#with-the-tui-closed)
covers Docker and other schedulers.

## 🎯 What you can do

See when something broke, and which torrents it touched. Open a torrent or a
tracker from its event. Take back a change you made, where it can be undone.

## ⌨️ Keys

| Key | What it does |
|---|---|
| `↑` `↓` | Move in the events |
| `←` `→` | Day before or after |
| `tab` / `shift+tab` | Next or previous view |
| `enter` | Show the torrent, or the tracker |
| `u` | Undo this change |
| `esc` | Today |
| `?` | Every key |
