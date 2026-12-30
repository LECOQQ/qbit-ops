---
title: "Exit codes and error messages, for scripts"
description: "What each qbit-ops exit code means, what goes to stderr, and the structured output to read from a script or a scheduled job."
---

# Errors and exit codes

```bash
qbit-ops status --quiet
echo $?    # 0 healthy, 1 warning, 2 critical, 3 unreachable, 4 bad setup
```

Reports go to stdout. Fatal errors go to stderr.

## 🔢 The codes

| Code | Meaning |
|---:|---|
| 0 | ✅ success, or you declined a confirmation |
| 1 | ⚠️ warning, or a failed command |
| 2 | ⛔ critical, or nothing matched, depending on the command |
| 3 | 📡 data unavailable, for health commands |
| 4 | 🚫 invalid usage or configuration |
| 70 | 💥 internal error of qbit-ops |

## 🩺 Health commands

| Command | `0` | `1` | `2` | `3` | `4` |
|---|---|---|---|---|---|
| `status` | healthy | warning | critical | unreachable, refused login or unreadable answer | configuration or option |
| `doctor` | all passed | a warning | a failed check, configuration and connection included | | |
| `trackers status` | healthy | warning, partial read or failed command | critical | no tracker list could be read | rejected filter or option, or configuration |
| `explain` | info | warning, unknown or failed command | critical | nothing to explain | configuration |

`status --watch` does not report health: it exits `0` on `Ctrl+C`.

`status --format bar`, `waybar` and `xbar` always exit `0` on a problem of
connection, login or configuration: they print `offline` on stdout and nothing
on stderr.

`explain torrent` exits `1` when every enabled tracker says the torrent is not
registered while it is seeding, downloading, stalled or fetching metadata. A
stopped, queued, checking, moving or errored torrent keeps the code of its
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
| A configuration error | `4` |
| `qbit-ops-mcp` with any argument but `--allow-changes` | `4` |
| A value the command checks itself: `--state zzz`, `--sort zzz`, a format it does not offer | `1` |
| The same, for `status` and `trackers status` | `4` |
| `--no-tracker` with `--unregistered` | `1` |
| `trackers replace-passkey` with a `{passkey}` template it cannot read | `1` |
| `init --instance` for an instance already set up, without `--force` | `1` |

`--hashes-from` also stops before any change: see
[its codes](reference/lists-and-search.md#-a-list-of-hashes---hashes-from).

## 📌 Other commands

| Command | Code |
|---|---|
| `undo` | `2`: nothing to undo, no change with this ID, or no recorded value |
| `undo` | `1`: the change cannot be undone or read, belongs to another instance, changed since the preview, or `--list` came with an ID or `--no-dry-run` |
| `undo` | `0`: already undone, or nothing left to restore |
| `backup diff` | `0` same, `2` different (categories, tags and RSS rules included) |
| `backup diff`, `backup restore` | `1`: the file is not a valid export |
| `backup export --output` | `1`, before any request: the destination cannot be written |

A part that an export does not record is not a difference: `backup diff` calls
it unknown. A command whose reader stops early (`| head`) exits `1` without a
message.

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
- `version` shows an unreachable instance as `unavailable` and exits `0`.

## ⚙️ Configuration errors

The message starts with `Configuration error:` and names the file at fault.
Causes: a variable that is not set, a file that cannot be read, a value that
cannot be used, or a
[password command](INSTALL.md#-a-password-from-a-command) that is refused or
gives no password. It never shows what that command printed.

- `status --watch` exits `4` when the configuration breaks while it runs.
  Without `--watch`, its JSON, JSONL and CSV also carry the message as an alert.
- `tui` does not start, except that it opens its connection form when settings
  are missing or the credentials of a file were left out.
- The MCP server answers with the same message, without local paths.

## 🕳️ An answer that cannot be read

A proxy page in place of a list, or a text in place of a version, is a failed
read, never an empty library. The command exits `1`; `status` exits `3`;
`doctor` fails the check and exits `2`.

- A version that cannot be read stops no command that only shows it. With an
  API key, the connection needs it and fails.
- RSS rules that cannot be read: `backup export` exits `0`, records them as
  unknown and warns on stderr. `backup restore` of a file with rules then exits
  `1` before any change.

## 🔐 A refused login

A refused login is not retried, so that it does not get your address banned:

| Program | Logins it sends |
|---|---|
| A command | one |
| The MCP server | one per process: restart it after the fix |
| `status --watch` | one per watch, and one more if an open session is refused |
| The TUI | one, until you set up the connection again |

An unreachable server or an expired session is retried once.

| Cause | What to do |
|---|---|
| Wrong credentials | fix `QBIT_USER` and `QBIT_PASSWORD` |
| Banned address (`403`) | fix them, then wait (one hour by default) or restart qBittorrent. A new attempt does not end the ban. A proxy's `403` reads the same |
| Unreachable host | check `QBIT_HOST` |

With an API key there is no login, so no ban. A refused key (`401` or `403`,
or a qBittorrent older than 5.2) is an authentication error. After a refusal,
start `status --watch` again by hand. qbit-ops never prints the key.
