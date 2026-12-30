---
title: "See what fills your qBittorrent disk in the TUI"
description: "The Space page of qbit-ops tui draws each torrent as large as its size, finds hardlinks, and says how much deleting it would free."
translation: fr/tui/espace/
---

# Space

![The Space page: one tab per folder, one tile per torrent sized like it, and below, the free space now and after a delete.](../assets/tui-space.webp)

Press `4` in `qbit-ops tui`.

## 👀 What you see

- One tab per folder, with its size. **Whole Disk** comes first.
- A tile per torrent, as large as its size. The smallest ones share a tile.
- The filled part of a tile is what is already on disk.
- The colour gives the state: failing, lost or stalled, sending, receiving,
  quiet or stopped. The line under the map adds up each one.
- Bottom left: the torrent under the cursor, what it is doing, its size,
  ratio, seeds and age. Once the files are read, whether it is hardlinked.
- Bottom right: the free space now, what a delete would free, and what you
  would have after it.

## 🎯 What you can do

Find the large torrents you no longer need. Move to a tile and read what
deleting it would free. Select several tiles to see their total, then open
the actions to delete them. You see what will go before anything goes.

### Light Up

Press `f` to keep some torrents lit and dim the rest:

- **Not Hardlinked**: no file of theirs is linked outside your torrents.
  Files under a tenth of the largest one, such as subtitles, do not count.
- **Quiet for 90 Days**: no activity for 90 days, and not downloading.

With both on, a torrent must match both. `ctrl+a` selects every lit torrent.

![Space page with Light Up: the torrents whose files have no hardlink stay lit on the map.](../assets/tui-space-light-up.webp)

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="../assets/tui-space-film-poster.webp" aria-label="Choosing what to delete on the Space page: light up the files with no hardlink, then preview a deletion and the space it would free, without deleting anything.">
  <source src="../assets/tui-space-film.mp4" type="video/mp4">
  <a href="../assets/tui-space-film.mp4">Recording: choosing what to delete on the Space page.</a>
</video>

### Hardlinks

A hardlink gives one file a second name, often in your media library. Deleting
the torrent's copy then frees nothing. To find them, qbit-ops reads your files
on this computer: names, sizes and link counts. It writes nothing there.

When it finds none of them, Light Up says "files not found here". `enter` then
asks where the folder of qBittorrent is on this computer: **Find the Files**.
See [where the files are](../reference/deleting-and-space.md#-where-the-files-are).

## ⌨️ Keys

| Key | What it does |
|---|---|
| `↑` `↓` `←` `→` | Move to another tile |
| `tab` / `shift+tab` | Next or previous folder |
| `enter` | Open the folder. Inside a folder, open the torrent in Torrents |
| `f` | Light Up |
| `space` | Select the tile |
| `ctrl+a` | Select the lit torrents |
| `a` | Actions on the selection, or on the tile |
| `esc` | Clear the selection, then Light Up, then go back to Whole Disk |
| `?` | Every key |
