---
title: "Exit codes and error messages, for scripts"
description: "What each qbit-ops exit code means, what goes to stderr, and the structured output to read from a script or a scheduled job."
translation: fr/erreurs-et-codes-de-sortie/
---

# Errors and exit codes

```bash
qbit-ops status --quiet
echo $?    # 0 healthy, 1 warning, 2 critical, 3 unreachable, 4 bad setup
```

## 🔢 The codes

| Code | Meaning |
|---:|---|
| 0 | ✅ success, or you declined a confirmation |
| 1 | ⚠️ warning, or a failed command |
| 2 | ⛔ critical, or nothing matched, depending on the command |
| 3 | 📡 data unavailable, for health commands |
| 4 | 🚫 invalid usage or configuration |
| 70 | 💥 internal error of qbit-ops |
| 130 | 🛑 stopped with Ctrl-C (`status --watch`, which reports no health, exits `0`) |

## 🩺 Health commands

| Command | `0` | `1` | `2` | `3` | `4` |
|---|---|---|---|---|---|
| `status` | healthy | warning | critical | unreachable, refused login or unreadable answer | configuration or option |
| `doctor` | all passed | a warning | a failed check, configuration and connection included | | |
| `trackers status` | healthy | warning, partial read or failed command | critical | no tracker list could be read | rejected filter or option, or configuration |
| `explain` | info | warning, unknown or failed command | critical | nothing to explain | configuration |

`status --format bar`, `waybar` and `xbar` always exit `0` on a problem of
connection, login or configuration: they print `offline` on stdout and nothing
on stderr.

A finished torrent nobody asks for is no problem: `status` counts it among
the stalled ones and exits `0`, and so does `explain torrent`. A stalled
download is a warning for both, and so is a forced one that receives nothing.

`explain torrent` also reads the trackers, which `status` does not. It exits
`1` when every enabled one:

- says the torrent is not registered, while it is seeding, downloading, stalled
  or fetching metadata;
- fails while the torrent is seeding: no tracker sends it peers any more.

A stopped, queued, checking, moving or errored torrent keeps the code of its
state.

## 🚫 Refused before any change

| What you typed or set | Code |
|---|---:|
| A command line that does not parse: unknown option, missing value, `--limit abc`, unknown `--format` | `4` |
| A duration, size or rate too large | `4` |
| A `--tracker`, `--source` or `--target` value that names no host | `4` |
| An empty or blank text filter, such as `--category ''` | `4` |
| An `--instance` that names no instance, or several for a command that reads one | `4` |
| `connection rename`, `default` or `remove` refused | `4` |
| `tui` without a terminal: a pipe, a cron job, `docker run` without `-it` | `4` |
| A configuration error | `4` |
| `qbit-ops-mcp` with any argument but `--allow-changes` | `4` |
| A value the command checks itself: `--state zzz`, `--sort zzz`, a format it does not offer | `1` |
| The same, for `status` and `trackers status` | `4` |
| `--no-tracker` with `--unregistered` | `1` |
| `trackers replace-passkey` with a `{passkey}` template it cannot read | `1` |
| `init --instance` for an instance already set up, without `--force` | `1` |

`--hashes-from` and a repeated `--hash` also stop before any change: see
[their codes](reference/lists-and-search.md#-a-list-of-hashes---hashes-from).

## 📌 Other commands

| Command | Code |
|---|---|
| `undo` | `2`: nothing to undo, no change with this ID, or no recorded value |
| `undo` | `1`: the change cannot be undone or read, belongs to another instance, changed since the preview, or `--list` came with an ID or `--no-dry-run` |
| `undo` | `0`: already undone, or nothing left to restore |
| `backup diff` | `0` same, `2` different (categories, tags and RSS rules included), `4` no read permission |
| `backup diff`, `backup restore` | `1`: the file is missing or not a valid export |
| `report` | `0` with nothing recorded; `1`: the history is damaged, unreadable or from a later version |
| `history record` | `1`: qBittorrent did not answer (the outage is recorded), **Keep History** is off, or the history cannot be used |
| `history schedule` | `1`: there is no cron here, the line failed when run as cron runs it, or your crontab could not be read or written |
| `history unschedule` | `0` with no line to take out |
| `backup export --output` | `1`, before any request: the destination cannot be written |

A command whose reader stops early (`| head`) exits `1` without a message.

## 🧮 Several instances

A configuration fault or a bad value of any instance named exits `4` or `1`,
as for one instance, before any change anywhere. So does naming one instance
under [two names](reference/several-instances.md#-several-at-once).

| Command | Code |
|---|---|
| A read | `1` when an instance did not answer; it shows the others |
| `status` | the highest code among the instances: one unreachable gives `3` |
| `trackers status` | the highest health code, and at least `1` when one was not read |
| A change | `0` applied or declined, `1` when an instance did not answer the preview or was not fully applied, `2` when nothing matched anywhere |

A change also exits `1` when it cannot ask you to confirm and `--yes` is
missing. An instance that fails at the preview receives nothing; the others
still receive their plan.

## 📤 Structured output

| Run | stdout | stderr | Code |
|---|---|---|---|
| Success, with `json`, `jsonl` or `csv` | the data only, no colors | empty | `0` |
| Fatal error | empty | a short message, without secrets | not `0` |

- Announce URLs are redacted; the tracker host is shown.
- `torrents delete --with-data` can fail after some torrents are removed. Its
  JSON is still printed, with `status` `incomplete`.
- `doctor` puts configuration and connection failures in its report, on stdout.

## ⚙️ Configuration errors

`Configuration error:` names the file at fault, never what a
[password command](reference/connect.md#-a-password-from-a-command) printed.

- `status --watch` exits `4` when the configuration breaks while it runs.
- `tui` does not start, except that it opens its connection form when settings
  are missing or the credentials of a file were left out.

## 🕳️ An answer that cannot be read

A proxy page in place of a list, or a text in place of a version, is a failed
read, never an empty library. The command exits `1`; `status` exits `3`;
`doctor` fails the check and exits `2`.

- RSS rules that cannot be read: `backup export` exits `0`, records them as
  unknown and warns on stderr. `backup restore` of a file with rules then exits
  `1` before any change.

## 🔐 A refused login

A refused login is not retried, so that your address is not banned. A command
sends one login, the MCP server one per process (restart it after the fix),
`status --watch` one per watch, and the TUI one until you set up the connection
again. When a session has expired, qbit-ops logs in again and repeats the
request, a change included. A read that gets no answer is retried once. **A
change that gets none is not**: it may have been made all the same, and the
error says so. Check before you run the command again.

| Cause | What to do |
|---|---|
| Wrong credentials | fix `QBIT_USER` and `QBIT_PASSWORD` |
| Banned address (`403`) | fix them, then wait (one hour by default) or restart qBittorrent. A new attempt does not end the ban. A proxy's `403` reads the same |

With an API key there is no login, so no ban. A refused key (`401` or `403`,
or a qBittorrent older than 5.2) is an authentication error. After a refusal,
start `status --watch` again by hand. qbit-ops never prints the key.

## 🔒 What stays the same until 2.0

Commands, options, JSON fields and exit codes keep their meaning until
qbit-ops 2.0. A minor release may add some: ignore a field you do not know.

Two things may change in any release: what is written for people (the tables,
the messages, the TUI), and [the MCP server](MCP.md), still experimental.
