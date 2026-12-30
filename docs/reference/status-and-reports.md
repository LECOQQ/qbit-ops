---
title: "Status, statistics, history and peers"
description: "Check the health of qBittorrent, sum up what your library weighs, see what was sent over time and where your peers are."
---

# Status and reports

```bash
qbit-ops status --watch --interval 10
qbit-ops torrents stats --category sonarr
qbit-ops report --since 2026-01-01 --by tracker
qbit-ops peers --by client
```

All of them only read.

## 🩺 Status

| Option | Effect |
| --- | --- |
| `--watch` | Refreshes until you stop it |
| `--interval SECONDS` | Period of `--watch` (default `5`) |
| `--quiet` | Prints nothing: the exit code is the health |

The exit code is `0` healthy, `1` warning, `2` critical, `3` unavailable.

- A figure that was not measured is `unavailable` (`null` in JSON), never
  `0`.
- It shows the free space of each save path in use: two paths of one disk
  are two lines. Before Web API `2.15.2`, only the default path; from it, 32
  paths at most.
- From 60 seconds, `--watch` reads less, and drops the wasted total and load
  figures.

## 📟 A line for your status bar

```bash
qbit-ops status --format bar      # tmux, polybar, sketchybar
qbit-ops status --format waybar   # JSON for a waybar custom module
qbit-ops status --format xbar     # xbar and SwiftBar plugin
```

It prints `↓ 2.0 MiB/s ↑ 340.0 KiB/s, active 3, errors 0` (`active` means
transferring now). Set `"return-type": "json"` on the waybar module.

- These formats always exit `0` and refuse `--watch`, `--quiet` and
  `--interval`.
- A problem prints a plain `offline` line, with no cause: run
  `qbit-ops status` to read why.
- **Check `qbit-ops status` first.** A wrong password shows only `offline`
  while qBittorrent ends up banning your address.

## 📊 Library statistics

`torrents stats` takes the [filters](../FILTERS.md), `--hash` and `--all`.

| Block | Measures |
| --- | --- |
| `library` | The torrents you selected, present now |
| `instance` | qBittorrent's all-time counters, deleted torrents included |

`instance` shows only when you pass no filter, `--hash` or `--all`. The
selection ratio is total uploaded divided by total downloaded. A missing
value is left out, not counted as `0`: a partial Wasted total reads
`≥ 1.2 GiB (3 without a value)`.

A long total reads in `1y` (365 days) and `1mo` (30 days). Filters do not
take these two units.

## 📅 What was sent and received

`report` reads a local history and contacts nothing. `--by` groups by
`category`, `tag`, `tracker` or `torrent`; `--since` and `--calendar` pick
the days; the tracker, category and tag filters narrow it.

- `qbit-ops tui --canvas`, the preview of the next interface, records the
  history while it is open; `qbit-ops tui` does not yet.
- A day with no reading is `unknown`, never zero. Daily detail per torrent is
  kept 31 days, then by month.
- A torrent on two trackers or with two tags counts in each, so rows can add
  up to more than the total.
- The file is in `$XDG_STATE_HOME/qbit-ops/history/` (`~/.local/state` by
  default), with a `.journal` file: copy or remove them together.
- `keep_history` (`off`, `3months`, `1year`, `3years`) and
  `history_max_megabytes` (20) are in `tui.json`.

## 👥 Peers

`peers` counts the peers your torrents exchange data with right now, by
`country` (default), `client` or `source`, with `--by`. It takes the same
filters as `stats` and reads the 500 fastest active torrents at most.

- A peer on three torrents counts three times.
- No peer address or port is kept. A client name that does not look like one
  counts as `Unknown`, so a host name or an IP address is never shown.

## 🖥️ In the TUI

```bash
qbit-ops tui --interval 10
```

`--interval` sets how often it refreshes. `--small-caps-titles` (or
`QBIT_OPS_SMALL_CAPS_TITLES`) draws titles in small capitals, which needs a
font that has them: `qbit-ops doctor` tells you. The live `/` search matches
a hash from 1 character, since it never picks what to change.

## 🏷️ Versions

`qbit-ops --version` prints qbit-ops alone, without a connection.
`qbit-ops version` adds Python, qBittorrent and Web API; an unreachable
server shows them as `unavailable` and still exits `0`. To find out why, run
`qbit-ops doctor`.
