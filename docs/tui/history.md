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
  nobody measured reads as unknown.
- The totals: sent, received, best day.
- The events, latest first: torrents that arrived or left, trackers that
  stopped answering, changes you made.
- Below, the day or event under the cursor.

The history grows while the TUI is open. **Keep History** in the settings
(`,`) sets how long it stays.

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
