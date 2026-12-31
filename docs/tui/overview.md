---
title: "See your qBittorrent peers on a globe in the TUI"
description: "The Overview of qbit-ops tui shows what you send and receive, where your peers are, and what needs you."
translation: fr/tui/vue-d-ensemble/
---

# Overview

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="../assets/tui-globe-poster.webp" aria-label="The Overview page: a turning globe of the peers, the upload and download rates on the left, what needs you on the right.">
  <source src="../assets/tui-globe.mp4" type="video/mp4">
  <a href="../assets/tui-globe.mp4">Recording: the Overview page and its turning globe.</a>
</video>

Press `1` in `qbit-ops tui`.

## 👀 What you see

- Left: your upload and download rates, then the countries of your peers.
- Middle: the globe. Lit countries are the ones you trade with.
- **Needs you**, worst first: failed torrents, failing trackers, seeds whose
  trackers all fail, stalled downloads, unregistered torrents and the space
  they would free, torrents in a state not known here. Also a qBittorrent that
  is offline, or that nobody can reach.
- **Arriving**: the next downloads to finish. **Sending**, beside it: the
  torrents which send the most, each with its share of your upload. It shows by
  itself when nothing arrives.
- **Library**: what you seed, sent and received, and your ratio.
- **Disks**: the free space of each disk, named by the folder its torrents
  share.

## 🎯 What you can do

Check at a glance that all is well. Move to a warning and open it: you land on
the torrents or the tracker behind it.
A warning about the connection opens Statistics. Choose a country to see what
moves there, the clients of its peers and, when there is room, the trackers of
the torrents you exchange with it. Slow everything down with the alternative
speed limits of qBittorrent: `space` switches them at once. `i` opens
Statistics, with your most used tags.

![The Statistics window: library, traffic, categories, tags and the settings of the instance.](../assets/tui-statistics.webp)

## ⌨️ Keys

| Key | What it does |
|---|---|
| `↑` `↓` | Choose a country, or a line on the right |
| `←` `→` | Turn the globe, or switch between Arriving and Sending once you are there |
| `tab` / `shift+tab` | Next or previous section |
| `enter` | Open the line, or list the country's peers |
| `esc` | Back to the traffic |
| `space` | Alternative speed limits on or off |
| `?` | Every key |
