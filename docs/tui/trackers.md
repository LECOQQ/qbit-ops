---
title: "Check every qBittorrent tracker in the qbit-ops TUI"
description: "The Trackers page of qbit-ops tui shows which trackers answer, what each one holds, and replaces or removes a tracker on all its torrents."
translation: fr/tui/trackers/
---

# Trackers

![The Trackers page: one line per tracker with its state, torrents, speed, sent, received and ratio, and details of the selected one.](../assets/tui-trackers.webp)

Press `3` in `qbit-ops tui`.

## 👀 What you see

- One line per tracker: its state, its torrents, what you sent and received,
  and your ratio there.
- Trackers that need you say why: no answer, or torrents they no longer know.
- Below, the tracker under the cursor: its message, how many torrents live
  only there, its size and its speed over time.

## 🎯 What you can do

Open the torrents behind a warning with one key. From the actions, reannounce,
replace the address, add a second tracker, change your passkey or remove the
tracker. Reannounce goes at once, as it changes nothing. The others show what
will change first. A passkey change cannot be undone, nor can a tracker change
whose address may hold one.

## ⌨️ Keys

| Key | What it does |
|---|---|
| `↑` `↓` | Move |
| `←` `→` | Sort by the next column |
| `tab` / `shift+tab` | Next or previous view |
| `enter` | Show its torrents |
| `r` | Do what the warning suggests |
| `a` | Actions |
| `esc` | All trackers |
| `?` | Every key |
