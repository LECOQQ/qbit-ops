---
title: "Find and change your torrents in the qbit-ops TUI"
description: "The Torrents page of qbit-ops tui searches, filters, sorts and acts on many torrents, and shows what will change before it changes."
translation: fr/tui/torrents/
---

# Torrents

![The Torrents page: one line per torrent with its size, state, speed, ratio and seeds, and the selected torrent below.](../assets/tui-torrents.webp)

Press `2` in `qbit-ops tui`.

## 👀 What you see

- Views on top: all, downloading, seeding, stopped, needs you. **Seeding**
  shows every finished torrent that runs, as qBittorrent's own list does; the
  search `state:seeding` leaves out the stalled ones, which send nothing.
  **Needs you** shows those `qbit-ops explain torrent` warns about.
- One line per torrent: name, size, state, speed curve, ratio, seeds and
  category.
- Below, the torrent under the cursor: what it is doing, its tracker, folder
  and tags.

`enter` opens the torrent beside the list: ratio, peers, folder, tracker and
limits. It also gives the full name, the start of what the tracker answered and
the wasted data. When a tracker fails, the [Trackers](trackers.md) page quotes
one of its answers at more length.

![One torrent opened beside the list: ratio, peers, folder, tracker and limits.](../assets/tui-torrent.webp)

## 🎯 What you can do

Search as you type, or open the filters. An impossible range, such as
over 10 GiB and under 1 GiB, is reported at once. Select the torrents you mean, then
pause, resume, reannounce, move to a category, tag, limit or delete them. A
window shows what will change before it changes. You can also type a new category or tag there. Undo takes
it off the torrents, and its name stays in qBittorrent. `u` takes back the latest
change that can be undone. A delete cannot be undone: after one, `u` offers the
change before it.

![The delete window: remove the torrents only, or the torrents and their files, with the space it frees.](../assets/tui-delete.webp)

Delete asks what goes: the torrents only, or their files too, with the space
that would free. Files another torrent uses are kept, unless you choose
"Delete Shared Files Too": that torrent then loses them. A file hardlinked elsewhere frees nothing. The window counts
this once the [Space](space.md) page has read your files. When it cannot tell,
it says "Hardlinks are not detected."

## ⌨️ Keys

| Key | What it does |
|---|---|
| `↑` `↓` | Move |
| `←` `→` | Sort by the next column |
| `tab` / `shift+tab` | Next or previous view |
| `/` | Search |
| `f` | Filters |
| `s` | Sort |
| `enter` | Details of the torrent |
| `space` | Select |
| `ctrl+a` / `ctrl+d` | Select all shown, or none |
| `a` | Actions |
| `h` | Copy the hash |
| `r` | Read the torrent again |
| `esc` | Go back |
| `?` | Every key |
