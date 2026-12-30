---
title: "qBittorrent CLI and TUI for bulk tracker and passkey changes"
description: "A terminal tool for your seedbox or home server: change passkeys, trackers and categories on every qBittorrent torrent, and see what will change first."
template: home.html
translation: fr/
hide:
  - toc
---

# Change hundreds of torrents without breaking one

One tool for qBittorrent, two ways in: a **TUI** to watch your library live,
and a **command line** to script it. Both show exactly what a change to your
torrents will touch before it touches anything.

<div class="qo-start" markdown>

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew
uv tool install "qbit-ops[tui]"            # anywhere with Python 3.12+
```

[Install and connect](INSTALL.md){ .md-button }

</div>

<figure class="qo-hero">
  <video class="qo-video" autoplay muted loop playsinline controls preload="metadata" width="1920" height="1290" poster="assets/tui-globe-poster.webp" aria-label="The Overview page of the TUI: a globe turns, the countries of your peers lit, with the upload and download rates and what needs attention.">
    <source src="assets/tui-globe.mp4" type="video/mp4">
    <a href="assets/tui-overview.webp">The Overview page of the TUI.</a>
  </video>
</figure>

<div class="qo-ways">
  <a href="#watch-it-live"><strong>Watch it live</strong><span>Your traffic on a globe, your disks as a mosaic, a year of seeding, and every action from one menu.</span><code>qbit-ops tui</code></a>
  <a href="#script-it"><strong>Script it</strong><span>Every change to your torrents as a command, JSON output, stable exit codes: ready for cron, fzf and your status bar.</span><code>qbit-ops --help</code></a>
</div>

## Watch it live

The Overview above says where your upload goes, on a globe lit by your
traffic, and what needs you today. The other pages are one key away.
[Take the tour](tui/index.md).

/// tab | Torrents

<a href="assets/tui-torrents.webp" aria-label="Open the Torrents capture in full size"><img src="assets/tui-torrents.webp" width="1920" height="1290" loading="lazy" alt="The Torrents page: a list with size, state, flow, and the torrent under the cursor."></a>

Search that suggests a name when you mistype, filters that add up, and every action from one menu.

///

/// tab | Trackers

<a href="assets/tui-trackers.webp" aria-label="Open the Trackers capture in full size"><img src="assets/tui-trackers.webp" width="1920" height="1290" loading="lazy" alt="The Trackers page: each tracker, its state, and how many torrents hang on it."></a>

Which one is letting you down, and how much hangs on it.

///

/// tab | Space

<a href="assets/tui-space.webp" aria-label="Open the Space capture in full size"><img src="assets/tui-space.webp" width="1920" height="1290" loading="lazy" alt="The Space page: every torrent a tile sized by its weight, grouped by folder, coloured by its state."></a>

Your disks as a mosaic: what sends, what fails, what sleeps.

///

/// tab | Not hardlinked

<a href="assets/tui-space-light-up.webp" aria-label="Open the Not hardlinked capture in full size"><img src="assets/tui-space-light-up.webp" width="1920" height="1290" loading="lazy" alt="The Space page with one filter on: only the torrents that are not hardlinked are lit, with the space they take."></a>

Light up what nothing else uses, select it, and see what deleting it gives back.

///

/// tab | History

<a href="assets/tui-history.webp" aria-label="Open the History capture in full size"><img src="assets/tui-history.webp" width="1920" height="1290" loading="lazy" alt="The History page: a calendar of what was sent each day, and the latest changes and problems below."></a>

A year of seeding, day by day, and what happened on each.

///

/// tab | All together

<a href="assets/tui-all-together.webp" aria-label="Open the All together capture in full size"><img src="assets/tui-all-together.webp" width="1920" height="1290" loading="lazy" alt="The Overview of every instance at once, with a globe of their peers."></a>

Several qBittorrents, one screen. Switch with the letter o.

///

## Seven themes, one key

Press `t` to try them on the page you are on. [Choose one](THEMES.md).

/// tab | All seven

<a href="assets/tui-themes.webp" aria-label="Open the All seven capture in full size"><img src="assets/tui-themes.webp" width="1920" height="1290" loading="lazy" alt="The Overview page split between the seven themes."></a>

///

/// tab | Midnight

<a href="assets/tui-theme-midnight.webp" aria-label="Open the Midnight capture in full size"><img src="assets/tui-theme-midnight.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Midnight theme."></a>

///

/// tab | Dusk

<a href="assets/tui-theme-dusk.webp" aria-label="Open the Dusk capture in full size"><img src="assets/tui-theme-dusk.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Dusk theme."></a>

///

/// tab | Aurora

<a href="assets/tui-theme-aurora.webp" aria-label="Open the Aurora capture in full size"><img src="assets/tui-theme-aurora.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Aurora theme."></a>

///

/// tab | Catppuccin

<a href="assets/tui-theme-catppuccin.webp" aria-label="Open the Catppuccin capture in full size"><img src="assets/tui-theme-catppuccin.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Catppuccin theme."></a>

///

/// tab | Ember

<a href="assets/tui-theme-ember.webp" aria-label="Open the Ember capture in full size"><img src="assets/tui-theme-ember.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Ember theme."></a>

///

/// tab | Graphite

<a href="assets/tui-theme-graphite.webp" aria-label="Open the Graphite capture in full size"><img src="assets/tui-theme-graphite.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Graphite theme."></a>

///

/// tab | Paper

<a href="assets/tui-theme-paper.webp" aria-label="Open the Paper capture in full size"><img src="assets/tui-theme-paper.webp" width="1920" height="1290" loading="lazy" alt="The Overview page in the Paper theme."></a>

///

## Script it

Every change the TUI makes to your torrents, a command makes too, with JSON for
your scripts and [exit codes](ERRORS_AND_EXIT_CODES.md) they can trust. Here, a
leaked passkey is replaced on ten torrents: a preview, then the change.

<video class="qo-video" controls muted playsinline preload="metadata" width="1920" height="1290" poster="assets/cli-passkey.webp" aria-label="Terminal recording: both passkeys typed at hidden prompts, a preview of 10 torrents to change, then the same command applied and confirmed.">
  <source src="assets/cli-passkey.mp4" type="video/mp4">
  <a href="assets/cli-passkey.mp4">Recording: a passkey replaced on 10 torrents, previewed then applied.</a>
</video>

- **Every night, from cron.** Pause what no working tracker carries any more.

    ```bash
    qbit-ops torrents pause \
      --tracker-health critical --no-dry-run
    ```

- **Pick by hand with fzf.** Then preview the change on what you picked.

    ```sh
    qbit-ops torrents list --format lines \
      | fzf --multi \
      | qbit-ops torrents pause \
          --hashes-from -
    ```

- **Find what nothing uses any more.** Not hardlinked, and quiet for 90 days.

    ```bash
    qbit-ops torrents list \
      --not-hardlinked --inactive-for 90d
    ```

- **In your status bar.** One line for tmux, waybar or SwiftBar.

    ```bash
    qbit-ops status --format bar
    ```

    ```text
    ↓ 0 B/s ↑ 2.0 MiB/s, active 3, errors 0
    ```

## Filters that add up

Say exactly which torrents you mean, look at the list, then hand the same words
to the change. There are more than forty; in the TUI, press `f`.

```bash
qbit-ops torrents list \
  --category films --category series \
  --ratio-min 2 --exclude-tag keep

qbit-ops torrents delete \
  --category films --category series \
  --ratio-min 2 --exclude-tag keep
```

The same filter twice means **or**, two different ones mean **and**, and
`--exclude-…` always has the last word.

| Choose by | With |
| --- | --- |
| Name and place | `--name-contains` `--category` `--tag` `--save-path` |
| State | `--state` `--stalled` `--errored` `--incomplete` |
| Time | `--older-than` `--seeded-for` `--inactive-for` `--completed-within` |
| Numbers | `--size-min` `--ratio-min` `--seeds-max` `--uploaded-min` |
| Tracker | `--tracker` `--tracker-health` `--unregistered` `--private` |
| Disk | `--not-hardlinked` |

[All of them, with examples](FILTERS.md).

## What do you need to do?

- **Trackers**
    - [Change your passkey everywhere](recipes/change-passkey.md) `trackers replace-passkey`
    - [Follow a tracker that moved](recipes/tracker-moved.md) `trackers replace`
    - [Know why torrents are stalled](recipes/stalled-torrents.md) `explain torrent`
- **Space**
    - [Free space, sparing what must still seed](recipes/free-space.md) `torrents delete`
    - [Keep the rare torrents, drop the crowded ones](recipes/free-space.md#-or-choose-by-the-swarm) `--seeds-min`
    - [Remove the torrents a tracker dropped](recipes/stalled-torrents.md#tracker-removed) `--unregistered`
- **Torrents**
    - [Add a magnet link from the terminal](recipes/add-magnet.md) `torrents add`
    - [Rename a category, tag by tracker](recipes/categories-and-tags.md) `torrents category`
    - [Slow down a category or a tracker](recipes/limit-speed.md) `torrents throttle`
    - [Move to another machine, or to Docker](recipes/new-machine.md) `torrents import`
    - [Put categories, tags and trackers back](reference/backup-and-restore.md) `backup restore`
- **Automate**
    - [Pause or start torrents from a launcher](recipes/launchers.md)
    - [See the status in the macOS menu bar](recipes/launchers.md#-the-macos-menu-bar-with-xbar-or-swiftbar)
    - [Ask an AI client about your torrents](recipes/connect-an-agent.md)
    - [Let an agent change only what you approve](MCP.md)

## See it before it happens

Your tracker has moved, and three hundred torrents have not heard the news.

```bash
qbit-ops trackers replace \
  --source old.example --target \
  "https://new.example/announce/{passkey}"
```

```text
scanned            2418
matched            2418
matched source     312
already had target 4
would modify       312
would replace URLs 308
would remove URLs  4
status             PREVIEW (dry-run)
```

Nothing has changed yet. The same command with `--no-dry-run` applies it.

## Going further

[Every command](COMMANDS.md) · [Exit codes, for scripts](ERRORS_AND_EXIT_CODES.md)
· [Tested qBittorrent versions](COMPATIBILITY.md) · [MCP server](MCP.md)
· [Source code and issues](https://github.com/LECOQQ/qbit-ops)
