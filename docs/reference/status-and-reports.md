---
title: "Status, statistics, history and peers"
description: "Check the health of qBittorrent, sum up what your library weighs, see what was sent over time and where your peers are."
translation: fr/reference/etat-et-rapports/
---

# Status and reports

```bash
qbit-ops status --watch --interval 10
qbit-ops torrents stats --category sonarr
qbit-ops report --since 2026-01-01 --by tracker
qbit-ops peers --by client
```

## 🩺 Status

| Option | Effect |
| --- | --- |
| `--watch` | Refreshes until you stop it |
| `--interval SECONDS` | Period of `--watch` (default `5`) |
| `--quiet` | Prints nothing: the exit code is the health |

The exit code is `0` healthy, `1` warning, `2` critical, `3` unavailable.

- A figure that was not measured is `unavailable` (`null` in JSON), never
  `0`.
- It shows the free space of each save path in use (before Web API `2.15.2`,
  only the default path). With `--watch`, it is read every five minutes, and
  at once for a new path.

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

A long total reads in `1y` (365 days) and `1mo` (30 days).

## 📅 What was sent and received

`report` reads a local history and contacts nothing. `--by` groups by
`category`, `tag`, `tracker` or `torrent`; `--since` sets the first day;
`--calendar` gives one line per day, without `--by`. The tracker,
category and tag filters narrow it.

- `qbit-ops tui` records the history while it is open; cron can do it
  [with the TUI closed](#with-the-tui-closed).
- A day with no reading is `unknown`, never zero; a day read in part says
  `at least`. Daily detail per torrent is kept 31 days, then by month.
- A torrent on two trackers or with two tags counts in each, so rows can add
  up to more than the total.
- The file is in `$XDG_STATE_HOME/qbit-ops/history/` (`~/.local/state` by
  default), with a `.journal` file: copy or remove them together.
- `keep_history` (`off`, `3months`, `1year`, `3years`) and
  `history_max_megabytes` (20) are in `tui.json`.

### With the TUI closed

`qbit-ops history record` adds one reading and exits; an amount takes two.
To have cron run it, on Linux or macOS:

```bash
qbit-ops history schedule                 # shows the line for your crontab
qbit-ops history schedule --no-dry-run    # adds it, once you confirm
qbit-ops history unschedule --no-dry-run  # takes it out
```

- `--every` takes 5, 6, 10, 12, 15 (default), 20, 30 or 60 minutes. What a
  torrent sends between the last reading and its removal is not counted.
- There is one line, and scheduling again replaces it: name several instances at
  once, with `--instance home,seedbox` or `all`.
- The line is first run as cron runs it, and not added when it fails: cron has
  neither the variables of your shell nor an unlocked vault. Your password never
  goes in the crontab: it stays in the file `qbit-ops init` writes.
- The line prints nothing, so cron sends no mail. When days stay unknown, run
  the same `history schedule --no-dry-run` again: it says why the line fails.
- The history stays on the machine that takes the readings: schedule them where
  you read it. The TUI can be open at the same time, nothing counts twice.
- Without cron, `history schedule` prints the command to give to another
  scheduler (a systemd timer, Windows Task Scheduler).

With Docker, the line goes in the crontab of the host, and the history in a
volume. The file holds `QBIT_HOST`, `QBIT_USER` and `QBIT_PASSWORD`, one
`NAME=value` per line, without quotes:

```text
*/15 * * * * /usr/bin/docker run --rm --env-file /path/to/qbit-ops.env -e TZ=Europe/London -v qbit-ops:/data -e XDG_STATE_HOME=/data ghcr.io/lecoqq/qbit-ops:latest history record >/dev/null 2>&1
```

Cron needs the full path of `docker` (`command -v docker`), and days are those of
UTC without `TZ`. `report` and `tui` read the history with the same `-v` and `-e`.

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

`--interval` sets how often it refreshes, instead of **Refresh Every** in
Settings (`,`). The live `/` search matches a hash from 1 character.

## 🏷️ Versions

`qbit-ops version` shows qbit-ops, Python, qBittorrent and Web API. An
unreachable server shows as `unavailable`, with exit code `0`:
`qbit-ops doctor` says why.
