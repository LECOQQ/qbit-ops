---
title: "qBittorrent from the command line: every command and filter"
description: "List, search, tag, throttle, import and delete qBittorrent torrents from a terminal: every qbit-ops command, with its filters and output formats."
---

# Commands

Use the built-in help as the authoritative command reference:

```bash
qbit-ops --help
qbit-ops <group> --help
qbit-ops <group> <command> --help
```

## 🗂️ Overview

```text
qbit-ops
├── init
├── status [--watch]
├── doctor
├── version
├── report
├── tui
├── undo
├── connection
│   ├── check
│   ├── list
│   ├── rename
│   ├── remove
│   └── default
├── backup
│   ├── export
│   ├── diff
│   └── restore
├── torrents
│   ├── list
│   ├── stats
│   ├── categories
│   ├── inspect
│   ├── search
│   ├── pause
│   ├── resume
│   ├── start
│   ├── reannounce
│   ├── delete
│   ├── throttle
│   ├── import
│   ├── add
│   ├── category
│   │   ├── set
│   │   └── clear
│   └── tag
│       ├── add
│       └── remove
├── trackers
│   ├── list
│   ├── status
│   ├── inspect
│   ├── export
│   ├── add-if-present
│   ├── remove
│   ├── replace
│   └── replace-passkey
├── peers
└── explain
    ├── torrent
    └── tracker
```

## 🔌 Getting connected

```bash
qbit-ops init            # asks, tests, writes ~/.config/qbit-ops/.env
qbit-ops init --force    # replaces an existing file
```

`init` asks for the host, then an API key (qBittorrent 5.2 or newer; leave
it empty for a user and password), tests them
against the instance, and writes them to
`$XDG_CONFIG_HOME/qbit-ops/.env` (`~/.config/qbit-ops/.env` by default, and
when `XDG_CONFIG_HOME` is not an absolute path, once a leading `~` is
expanded) with `0600` permissions (not [on Windows](INSTALL.md#-on-windows)).
When the shell sets `QBIT_OPS_ENV_FILE`, the commands read that file, and
`init` writes it instead.

With `--force`, the file is read before the first question. One that is not a
regular file, cannot be read or is not UTF-8 text stops the command and stays
as it is. So does a file named by `QBIT_OPS_ENV_FILE` with a line that cannot
be read: it may not be a settings file at all. A file with CRLF line endings
keeps them. A password holding `${` is written as `${:-$}{`, which the
commands read back as `${`; the `.env` of the current directory is not
expanded, so do not copy such a line there.

A file belongs to the host it names. When the shell exports a `QBIT_HOST` for
another instance, nothing of that file is used, be it the user file,
`QBIT_OPS_ENV_FILE` or the `.env` of the current directory: not the user,
password or API key, and not its other variables, such as a proxy, a
certificate bundle, the certificate check opt-out or a display setting. The
file's `NO_PROXY` and certificate authority go with the rest, so a proxy
exported by the shell applies to that connection.
qbit-ops names on stderr the settings it knows and counts the others, never a
value. If credentials are then missing, the error names the variables to
export with the host. The scheme and the port are part of the instance, as
written: `127.0.0.1:8080` and `http://127.0.0.1:8080` are not the same one.

A file that names no host is not affected by this rule. A `QBIT_HOST` line
that is empty or cannot be read is not that case: with a host exported,
nothing of that file is used either. Such a line names `QBIT_HOST`, in any
case and before any `#`, in one of two ways: before the first `=` of the line,
or anywhere in the line, followed by `=` or `:` (quotes and spaces may stand
between). So `set QBIT_HOST x`, `$env:QBIT_HOST = x` and `A=1; QBIT_HOST=x`
are such lines, while `MY_QBIT_HOST=x` and `QBIT_HOST` in a trailing comment
are not. On the second and later lines of a quoted value, only the second way
counts, so a note that merely mentions the name does not leave the file aside.
The rule compares each file with the shell only, not two files with each
other.

- 🔁 Migration: if you export `QBIT_HOST` and counted on a proxy, a
  certificate bundle or any other variable of a file that names another host,
  export that variable in the shell too, or write a file for that instance,
  point `QBIT_OPS_ENV_FILE` at it and unset `QBIT_HOST`. When both mean the
  same instance, write the host the same way in the two places. If a file is
  left aside over an empty or unreadable `QBIT_HOST` line, fix or remove that
  line.
- 🔁 Migration: a configuration error now exits `4`, where some commands
  exited `1`. `doctor` keeps `2`; `version` and `status --format bar`,
  `waybar` or `xbar` keep `0`.

- 🔑 `QBIT_PASSWORD_COMMAND` takes the password from a command instead: see
  [A password from a command](INSTALL.md#-a-password-from-a-command).
- 🔎 **The test informs, it does not forbid.** A failed connection is
  reported and the write is offered anyway: an instance that is not
  started yet is as ordinary as a typo.
- 🛡️ **Nothing is overwritten by surprise.** An existing file stops the
  command, naming `--force`.
- 🖥️ **A terminal is required.** Without one, `init` refuses instead of
  waiting for input nobody will type, and names
  `QBIT_HOST`/`QBIT_USER`/`QBIT_PASSWORD` -- the scriptable path, which
  never needed a file. There is deliberately no `--password`: it would
  put the secret in shell history and in every command collector.
- ⚠️ **It says what will actually win.** A `.env` in the current
  directory and an exported variable both take precedence over the file
  `init` writes, so `init` names whichever one masks it instead of
  reporting a success that lies. A variable is named once, as exported
  (even empty) or as set in the `.env`, never as both.

`qbit-ops tui` shows the same form when qbit-ops is not configured yet,
writes through the same path, then opens on the library. `ctrl+o`
reopens that form at any point to point the running TUI at a different
instance, with no restart needed. Saving, there or with `init --force`,
rewrites the connection lines of the file. Its other lines (a proxy, a
`NO_PROXY`, a certificate authority, comments) stay when it already names
the instance being saved, or none, and are removed when it names another.
They are all removed too when its `QBIT_HOST` is empty or cannot be read;
either way, the save says how many lines went. A file that is not UTF-8 text is
not rewritten. Any other line qbit-ops cannot read is removed on its own, save
in a file named by `QBIT_OPS_ENV_FILE`, which `init --force` leaves as it is.
The connection test before saving follows the same rule: a proxy or a
certificate authority of the file applies to it only when the save would keep
that line.
`init` and the TUI form refuse a connection that the shell's host
contradicts: when an exported `QBIT_HOST` names another instance than the
host typed, nothing is tested or written, and they say to unset it.

When qBittorrent refuses the login (wrong credentials, or a banned
address), the TUI stops logging in, names the cause in its banner and
opens the same form once, with the host and user filled in and the
cursor on the password. Closing it with `esc` leaves the banner, and
`ctrl+o` opens the form again. An unreachable host is still retried.
When the saved address holds credentials, a query or a fragment, the
form shows it without them and says in one line that part of the address
is not kept: put it back in the address if needed. An address that cannot
be shown leaves the host field empty, and the form asks for it again.
When the proposed host comes from the `.env` in the current folder, the
form says that too.
`enter` in any field tests and saves, like the button.
An internal error stops the TUI from refreshing: the banner says so,
Apply and `ctrl+o` are withdrawn, and restarting is the way out.

`doctor` names `qbit-ops init` when the configuration is missing, and its
`CFG004` check says whether a key or a user and password authenticates (and
which variables are set but ignored). The setup form has a masked key field
too; it never shows or prefills a saved key.

### Several instances

The user file, or the one `QBIT_OPS_ENV_FILE` names, can describe more than
one qBittorrent. `QBIT_INSTANCES` lists their names, and each name has its own
settings, under the name uppercased with `-` as `_`:

```text
QBIT_INSTANCES=default,seedbox
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD=...
QBIT_SEEDBOX_HOST=https://seedbox.example:8080
QBIT_SEEDBOX_API_KEY=...
```

Every command that reads an instance takes `--instance NAME`, written after it:
`qbit-ops torrents list --instance seedbox`. Without it, a command reads the
default instance: the one `QBIT_DEFAULT_INSTANCE` names, else the first one
listed. `qbit-ops tui` takes it too, and keeps that instance until it closes.
The MCP server and shell completion read the default one.
An unknown name is a usage error (exit `4`) that lists the names, and nothing
is sent. Some commands also take `all`, or several names: see
[Several at once](#several-at-once).

- `HOST`, `USER`, `PASSWORD`, `API_KEY` and `PASSWORD_COMMAND` belong to one
  instance. An instance never takes them from another, so a missing one is
  reported under its own variable name.
- The instance listed as `default` reads `QBIT_HOST` and its neighbours,
  unless a `QBIT_DEFAULT_HOST`, or another setting under that prefix, is set.
- Without `--instance`, a shell that exports one of those five settings without
  a prefix, when the default instance does not read it, is refused (exit `4`;
  `doctor` exits `2`, `status --format bar`, `waybar` or `xbar` `0`) and
  nothing is sent: unset it, or pass `--instance`.
- A line that starts as `QBIT_INSTANCES` or `QBIT_DEFAULT_INSTANCE` and cannot
  be read, an open quote for one, is a configuration error too: the file is
  never read as if it listed nothing.
- Every other setting, such as a proxy, a certificate authority or the
  certificate check opt-out, applies to all of them.
- The [host rule](#-getting-connected) holds for each instance: an exported
  `QBIT_SEEDBOX_HOST` that names another host than the file's leaves that
  whole file aside.
- A `.env` in the current directory neither lists instances nor sets a
  prefixed variable.

The file can be written by hand, or by these commands:

```bash
qbit-ops init --instance seedbox                        # add one; --force replaces it
qbit-ops connection list                                # names, default, hosts
qbit-ops connection rename seedbox nas                  # preview
qbit-ops connection rename seedbox nas --no-dry-run
qbit-ops connection default seedbox --no-dry-run
qbit-ops connection remove seedbox --no-dry-run
```

- `connection list` and `doctor` (check `CFG005`, which passes) name the
  settings that a file qbit-ops reads writes and the instance read does not
  take, with the file and the reason, never the value: a folder's `.env` under
  a default instance that does not read `QBIT_HOST`, the prefix of an instance
  nobody lists, a line the shell or another file wins over, a login beside an
  API key, a line that cannot be read. Only names qbit-ops knows are given, so
  a misspelled one is not, and nor are the lines another listed instance reads.
  With `QBIT_OPS_ENV_FILE` set, the user file and the `.env` of the current
  directory are not read, and their lines are not named. `--format json` and
  `jsonl` give them as `ignored_lines`; CSV does not carry them.
- Adding an instance to a file that holds one connection keeps it, as the
  instance `default`.
- `rename`, `default` and `remove` preview the change unless `--no-dry-run` is
  given. Lines, comments and settings they do not name stay as they are.
- The default instance is removed last: choose another default first.
- A change is refused, and nothing is written, when a line of the file cannot
  be read, when the shell exports `QBIT_INSTANCES` or
  `QBIT_DEFAULT_INSTANCE`, or when another line takes its value from a setting
  that would move or go. `init` refuses likewise to replace a setting that a
  line of another instance reads, directly or through a password command.
- The file is replaced at once and is readable by its owner only.

#### Several at once

`--instance all` runs one command over every listed instance, and
`--instance home,seedbox` over the named ones, one instance after the other.
A torrent is then an instance and a hash: the same hash on two instances is
two torrents.

```bash
qbit-ops torrents list --instance all
qbit-ops torrents pause --category linux --instance home,seedbox   # preview
```

- **Read:** `torrents list`, `search`, `categories` and `stats`, `status`,
  `trackers list` and `status`, `report`, `peers`.
- **Change:** `torrents pause`, `resume`, `start`, `reannounce`, `delete`,
  `category set`, `category clear`, `tag add`, `tag remove`, `throttle`, and
  `trackers add-if-present`, `remove`, `replace`, `replace-passkey`.
- Every other command refuses `all` and a list (exit `4`) before any request,
  as do `status --watch`, the status bar formats, `--format lines` and
  `--hashes-from`.

A read names the instance of each result:

- `torrents list` and `search` give one list, sorted and limited as a whole.
  Rows gain an instance column, JSON and CSV an `instance` field, and JSON
  says under `instances` which ones were read.
- The other reads give one report per instance. In JSON they are
  `{"instances": [{"instance", "read", "report"}]}`, in JSONL one such line
  each, and CSV gains an `instance` column.
- An instance that does not answer is named and the others are still read.
  The exit code is then not `0`: see
  [exit codes](ERRORS_AND_EXIT_CODES.md#-several-instances).
- `report` reads one history per address: names that share one are shown
  under the first, the others saying `same_history_as`.

A change is planned on each instance, previewed together, then confirmed once,
on stderr, naming every instance, its count and what cannot be undone:

- `--no-dry-run` applies exactly the previewed plan, one instance after the
  other. Each instance receives only its own torrents and values.
- An instance that does not answer at the preview is named and receives
  nothing, even if it answers before the apply.
- When applying fails on one instance, the next ones still receive their plan
  and the command ends by naming where it was applied and where not. An
  interruption stops there. Nothing is retried.
- A configuration error in any instance, a password command that gives no
  password included, stops everything before any change.
- What one instance alone refuses, such as a hash prefix ambiguous there or a
  category it does not have, holds back that instance only.
- A change that names two instances with the same address and the same login
  or API key, or a login for one and an API key for the other, is refused
  (exit `4`) before any request: give only one of them. A default port written
  or not and a URL-encoded user are the same address. Two ways of naming one
  machine, `localhost` and `127.0.0.1` for one, are not recognised as such.
- JSON is `{"instances": [...]}`, one document per instance as for a single one.
  A declined confirmation writes nothing to stdout.

A change keeps the name of its instance in the [undo journal](#-undoing-a-change).

### Where the files are

To tell which torrents hold data that nothing else links to, qbit-ops reads
their files on this machine: names, sizes and link counts. It opens no file and
writes nothing there. The path qBittorrent reports is tried first, so there is
nothing to set when both see the files at the same place. In a container, mount
the download folder at qBittorrent's path, read-only.

Otherwise `QBIT_PATH_MAP` says where a folder of qBittorrent is here:

```text
QBIT_PATH_MAP=/downloads=/path/on/host
```

Commas separate several pairs, and the longest folder of qBittorrent that holds
a path wins. A named instance reads its own, `QBIT_SEEDBOX_PATH_MAP` for one.
The setting cannot hold a path with a comma or an equals sign. Set it in the
shell or in the user file: a `.env` in the current directory cannot.

## 🩺 Status and the TUI

```bash
qbit-ops status --quiet                  # no output, the exit code is the answer
qbit-ops status --watch --interval 10    # refresh every 10 seconds
qbit-ops tui --interval 10
qbit-ops tui --small-caps-titles
```

- 🔕 `status --quiet` prints nothing; the exit code carries the health
  (`0` healthy, `1` warning, `2` critical, `3` unavailable). It is
  refused with `--watch`, and with a `--format` other than the default.
- 🔌 Without a connection, the transfer counts and rates of `status` are
  `null` in JSON and JSONL, empty in CSV and `unavailable` in the table:
  nothing was measured, so none of them reads `0`.
- ⏱️ `--interval SECONDS` sets the refresh period of `status --watch`
  and of the TUI (default `5`). It must be a finite, positive number;
  `status --interval` without `--watch` is refused. From `60` seconds,
  `status --watch` reads the torrent list alone, which is lighter and
  shows the same, except the session's wasted total and the load figures
  of Web API `2.16.0`: unavailable there, as is the free space of every
  disk before Web API `2.15.2`.
- 🗑️ `status` shows the data discarded since qBittorrent started, as
  `Wasted this session` (`session.total_wasted_session` in JSON).
- 💽 `status` shows the free space of the default save path, then of each
  other save path in use, one line each (`disks` in JSON and CSV), read
  again at every `--watch` cycle. qBittorrent reports no mount point and no
  total size: two paths of one disk are two lines. From Web API `2.15.2`,
  one call per path, for the first 32 paths only: the table counts the
  others on one line, and JSON marks them `"over_limit": true`. Before it,
  only the default path's free space is known.
- 💽 A free space that was not read is `unavailable` (`null` in JSON, empty
  in CSV) and changes neither the health nor the exit code. After a request
  with no answer (connection lost, timeout, or a gateway's `502`, `503` or
  `504`), or after a new login that fails, no other is sent in that run or
  cycle. Any other error or unreadable answer costs that figure alone, and
  the paths in use are listed even without the default one. A refused
  credential makes the whole report unavailable.
- 🚚 From Web API `2.16.0`, `status` shows the HTTP tracker announces
  waiting for a connection slot and the average time to read from disk a
  block a peer asked for (`load.queued_tracker_announces` and
  `load.request_latency_microseconds` in JSON). `doctor` shows both as
  check `RUNTIME004`, without judging their value. Unreported, they are
  absent from the table, `null` in JSON and empty in CSV.
- 🔠 `tui --small-caps-titles` draws window titles in Unicode small
  capitals instead of letter-spaced capitals. It needs a font that
  covers the three Unicode blocks they use (`doctor` reports whether
  yours does), and can also be set with `QBIT_OPS_SMALL_CAPS_TITLES`.

### Status line for bars and prompts

```bash
qbit-ops status --format bar      # tmux, polybar, sketchybar
qbit-ops status --format waybar   # JSON for a waybar custom module
qbit-ops status --format xbar     # xbar and SwiftBar plugin
```

- 📏 One line: download rate, upload rate, active torrents and errored
  torrents, as in `↓ 2.0 MiB/s ↑ 340.0 KiB/s, active 3, errors 0`.
- 🏃 Here `active` means transferring right now. The `--active` filter is
  wider: it keeps every torrent that is not stopped.
- 🟰 `waybar` prints one JSON object with `text`, `tooltip` and `class`:
  `healthy`, `warning`, `critical` or `offline`. Set
  `"return-type": "json"` on the custom module.
- 🍎 `xbar` adds a menu under `---`, turns the line red on errored
  torrents or offline, and offers to open the TUI. That entry needs
  `qbit-ops` on the `PATH` the menu bar application sees.
- 🔌 A silent server, a refused login, an unreadable answer or a missing
  configuration prints a fixed `offline` line, with no address and no
  cause. Nothing goes to stderr, not even the warning about ignored
  configuration. Run `qbit-ops status` to read why.
- 🔑 Every refresh connects again, and signs in again with a password.
  With a wrong password the bar only shows `offline`, and qBittorrent
  ends up banning your address. Try `qbit-ops status` before you set up
  the bar.
- ⏱️ One read after the login, 2 seconds per request and 4 seconds in
  all, no question asked and no cache or configuration file written.
- 🚦 These formats exit `0` whatever the health, since a bar hides or
  flags the output of a failing command. `--watch`, `--quiet` and
  `--interval` are refused with them.

## 📜 Common recipes

```bash
qbit-ops status
qbit-ops doctor
qbit-ops version
qbit-ops torrents list --state stalled
qbit-ops torrents list --category sonarr --format json
qbit-ops torrents stats
qbit-ops torrents stats --category sonarr --format json
qbit-ops explain torrent --hash abc123
qbit-ops trackers status
qbit-ops trackers add-if-present --source old.example --target "https://new.example/announce" --category sonarr
qbit-ops torrents pause --category sonarr
qbit-ops torrents pause --category sonarr --no-dry-run
qbit-ops torrents import ubuntu.torrent
qbit-ops torrents import ./torrents/ --recursive
qbit-ops torrents import archive.zip --category movies --save-path /downloads
qbit-ops torrents import archive.zip --no-dry-run --yes --start
qbit-ops backup export --output export.json
qbit-ops backup restore export.json --no-dry-run --yes
qbit-ops torrents delete --category radarr-old --no-dry-run --yes
qbit-ops torrents delete --hash abc123 --with-data --no-dry-run --yes
```

## 📤 Output

Read commands support `table`, `json`, `jsonl`, and sometimes `csv`. Unsupported formats fail before contacting qBittorrent. In `csv`, a cell that starts like a spreadsheet formula (`=`, `+`, `-`, `@`, tab, carriage return) and is not a plain number is prefixed with `'`, so a hostile torrent name is shown as text. When stdout is a terminal, the control characters of a `csv` cell are written as `\xNN` or `\uNNNN`; a pipe or a file receives them unchanged. A pager or `head` then shows them raw. A lone surrogate, which no output can encode, is always written as `\uNNNN`.

`init` and `tui` are absent from the matrix below: neither takes a `--format`, because neither produces a report to serialize.

Machine-readable output contains only serialized data on stdout and no ANSI decoration.

### Format Support Matrix

| Command | table | json | jsonl | csv |
|---|---|---|---|---|
| `status` | ✅ | ✅ | ✅ | ✅ |
| `connection check` | ✅ | ✅ | ✅ | ✅ |
| `connection list` | ✅ | ✅ | ✅ | ✅ |
| `doctor` | ✅ | ✅ | ✅ | ✅ |
| `version` | ✅ | ✅ | ✅ | -- |
| `report` | ✅ | ✅ | ✅ | ✅ |
| `torrents list` | ✅ | ✅ | ✅ | ✅ |
| `torrents stats` | ✅ | ✅ | ✅ | ✅ |
| `torrents categories` | ✅ | ✅ | ✅ | ✅ |
| `torrents inspect` | ✅ | ✅ | ✅ | -- |
| `torrents search` | ✅ | ✅ | ✅ | ✅ |
| `torrents import` | ✅ | ✅ | -- | -- |
| `torrents add` | ✅ | ✅ | -- | -- |
| `torrents pause` | ✅ | ✅ | -- | -- |
| `torrents resume` | ✅ | ✅ | -- | -- |
| `torrents start` | ✅ | ✅ | -- | -- |
| `torrents reannounce` | ✅ | ✅ | -- | -- |
| `torrents delete` | ✅ | ✅ | -- | -- |
| `torrents category set` | ✅ | ✅ | -- | -- |
| `torrents category clear` | ✅ | ✅ | -- | -- |
| `torrents tag add` | ✅ | ✅ | -- | -- |
| `torrents tag remove` | ✅ | ✅ | -- | -- |
| `torrents throttle` | ✅ | ✅ | -- | -- |
| `trackers list` | ✅ | ✅ | ✅ | ✅ |
| `trackers status` | ✅ | ✅ | ✅ | ✅ |
| `trackers inspect` | ✅ | ✅ | ✅ | ✅ |
| `trackers export` | ✅ | ✅ | ✅ | -- |
| `backup export` | ✅ | ✅ | ✅ | -- |
| `backup diff` | ✅ | ✅ | ✅ | -- |
| `backup restore` | ✅ | ✅ | -- | -- |
| `undo` | ✅ | ✅ | -- | -- |
| `explain torrent` | ✅ | ✅ | ✅ | -- |
| `explain tracker` | ✅ | ✅ | ✅ | -- |
| `peers` | ✅ | ✅ | ✅ | ✅ |

`status` alone also takes `bar`, `waybar` and `xbar` (see
[Status line for bars and prompts](#status-line-for-bars-and-prompts)).

`torrents list` alone also takes `lines` (see
[A list of hashes](#a-list-of-hashes---hashes-from)).

## 🏷️ Versions

Two deliberately separate uses.

```bash
qbit-ops --version              # qbit-ops <version>
qbit-ops version                # the four useful versions
qbit-ops version --format json
```

- 🔌 `--version` is purely local: no configuration is loaded, no
  connection is made, and it never depends on qBittorrent.
- 🧾 `version` adds the instance's versions -- Python, qBittorrent and
  Web API -- at the cost of one call per remote version. Versions are
  reported exactly as the instance returns them.
- 📡 An unreachable instance (invalid configuration, connection or
  authentication failure) is not an error here: local versions stay
  reported, remote ones become `unavailable` (table) or `null`
  (json/jsonl), stderr stays empty, and the exit code stays `0`. Use
  `doctor` to diagnose the instance itself.
- 💥 An unexpected error stays visible: it exits `70`, never disguised
  as `unavailable`.

## 🎯 Selecting torrents

Every command that acts on torrents answers the same question the same
way: **which torrents, and what do we know about them?**

```text
SELECT ──► INSPECT ──► PLAN ──► APPLY
```

- **SELECT** picks torrents from one listing call, using the filters
  below. Cheap.
- **INSPECT** reads each selected torrent's trackers. qBittorrent sends
  them with the listing when it can; an older server is asked once per
  torrent, so this only ever runs on what SELECT already narrowed down.
- **PLAN** works out what would change. Read-only.
- **APPLY** executes exactly that plan -- it never re-scans, so the
  preview you confirmed is what runs.

### Filters

**Organisation**

| Filter | Meaning |
| --- | --- |
| `--category NAME` | Repeatable. Use `uncategorized` for torrents with no category. |
| `--tag NAME` | Repeatable. Has **any** of these tags. Ignores case. |
| `--tag-all NAME` | Repeatable. Has **every** one of these tags. |
| `--save-path PATH` | Repeatable. Saved at this path or below it. Case-sensitive. |
| `--name-contains TEXT` | Repeatable. Name contains this text. Ignores case. |
| `--name-regex PATTERN` | Name matches this regular expression (searched, not anchored; case-sensitive -- use `(?i)`). |

**State**

| Filter | Meaning |
| --- | --- |
| `--state GROUP` | Repeatable. `downloading`, `seeding`, `checking`, `stalled`, `errored`, `stopped`, `unknown`. `seeding` and `downloading` leave stopped torrents out: use `stopped`. `--exclude-state seeding` (or `downloading`) still excludes them. `--state stopped --exclude-state downloading` keeps the stopped torrents whose download had finished. |
| `--completed` / `--incomplete` | Download finished or not. |
| `--active` / `--inactive` | **Not stopped** / stopped. Note: `--active` is about run state, not traffic -- a stalled seed at 0 B/s is active. |
| `--stalled`, `--errored` | Shorthands for the matching state group. |
| `--private` / `--public` | Private or public torrent. Needs qBittorrent 5.0+; on older versions nothing matches. |

**Measures** -- each pair is an inclusive range.

| Filter | Value |
| --- | --- |
| `--size-min` / `--size-max` | `1024`, `500MB`, `1.5TiB` |
| `--ratio-min` / `--ratio-max` | `1`, `2.5` |
| `--seeds-min` / `--seeds-max` | `3` -- seeders in the swarm, a whole number |
| `--progress-min` / `--progress-max` | `95%` or a `0`–`1` fraction like `0.95` |
| `--uploaded-min` / `--uploaded-max` | same size syntax |
| `--wasted-min` | same size syntax -- downloaded data discarded, listed from qBittorrent 5.2 |
| `--seeded-for` | `30d` -- seeded for **at least** this long |
| `--older-than` / `--newer-than` | `90d`, `12h` -- based on when the torrent was added |
| `--inactive-for` / `--active-within` | `90d`, `24h` -- based on the last byte transferred |
| `--completed-before` / `--completed-within` | `90d`, `7d` -- based on when the download finished |

The seeder count is what the trackers last reported, not a live count of
the swarm. A torrent with no tracker is **unknown**. Without a tracker
report, qBittorrent gives the seeders it has seen among peers instead,
often `0`, and that is the number shown. `--seeds-min` and `--seeds-max`
ask for a report: they read the trackers of the torrents in range, and
keep those where a tracker has reported a count (DHT, PeX and Local Peer
Discovery are not trackers). A torrent with no report matches neither, so
it is never selected as rare, and a tracker read that fails is never taken
for a report.
`torrents list` shows the count in the `Seeds` column from 120 columns
wide, and at any width once the list is sorted or filtered on seeds. `json`
and `csv` always carry it, as `swarm_seeds`. Unknown prints as `unknown`,
`null` or an empty cell.

```bash
# the torrents few others still seed
qbit-ops torrents list --seeds-max 3 --sort seeds

# old, well-seeded elsewhere: previewed, removed only with --no-dry-run
qbit-ops torrents delete --seeds-min 20 --seeded-for 90d --with-data
```

**Wasted data** is what qBittorrent downloaded then discarded, as failed
or duplicate pieces. The torrent list gives it from qBittorrent 5.2.
Before that, or without a readable value, it is **unavailable**, never
`0`: no `--wasted-min` bound matches it, and a bound on a server that
lists none says so.
`torrents list` shows the `Wasted` column from 140 columns wide, and at
any width once the list is sorted or filtered on it. `json` and `csv`
always carry it, as `wasted`, `null` or an empty cell when unavailable.
`explain torrent` adds an informational finding once it reaches 64 MiB
and 1% of the size: a possible sign of the disk, the memory, a mounted
share or peers sending bad pieces, never a verdict.

```bash
qbit-ops torrents list --wasted-min 1GiB --sort wasted --desc
```

**Trackers**

| Filter | Meaning |
| --- | --- |
| `--tracker HOST` | Repeatable. Announces to one of these trackers, matched on `host[:port]`. |
| `--tracker-health VERDICT` | Repeatable. This torrent's **own** endpoints aggregate to that verdict: `healthy`, `warning`, `critical`, `disabled` or `unknown`. |
| `--no-tracker` | Has **no configured tracker** -- read from the bulk listing's tracker count, so DHT/PeX/LSD never count as one. |
| `--unregistered` | Every enabled tracker refuses the torrent with a **known message** saying it is not registered. |

`--tracker-health` asks about *this torrent's* trackers, not about a
tracker in general. A torrent on three trackers of which one is dead is
`warning`, not `critical` -- it still seeds. `unavailable` is refused:
it describes a whole `trackers status` report whose collection failed,
never a single torrent.

A torrent qbit-ops knows nothing about -- no endpoint reported, or a
tracker lookup that failed -- matches **no** health value at all. Not
even `unknown`, which means "qBittorrent reported a status we do not
recognize", a different fact. A non-answer must never be enough to
pause something.

The verdict comes from the same computation `explain torrent` reports,
over the same endpoints, so the two can never disagree:

```bash
qbit-ops torrents list --tracker-health critical
qbit-ops explain torrent --hash <one of them>   # same verdict, with evidence
```

`--no-tracker` and `--tracker-health` together are refused before any
API call: a torrent with no tracker has no tracker health.

`--unregistered` is the tracker's own verdict, narrower than a tracker
that fails. The messages are a closed list, each as public tracker
software writes it (`qbit_core.features.unregistered`), compared whole,
case, spacing and a closing period aside. Two of them also accept a detail
after them: `Unregistered torrent: ...` and
`Torrent not registered, info_hash = ...`. A refused passkey, a tracker
that is down, a torrent awaiting approval or a wording qbit-ops does not
know stays a failure. One tracker that works, or has not been contacted yet, keeps the
torrent out; disabled trackers and DHT/PeX/LSD count for nothing.

With `--tracker`, only the named tracker is judged: the torrent may still
work on another one, and `delete` removes it all the same. Leave
`--tracker` out to select only what no tracker registers.

```bash
qbit-ops torrents list --unregistered
qbit-ops torrents delete --unregistered --dry-run
```

`explain torrent` reports such a torrent as unregistered, whether it is
seeding, downloading, stalled or fetching metadata, and suggests a
previewed `torrents delete`. `explain tracker` counts the torrents it no
longer registers, next to its health finding, and suggests
`torrents list --tracker HOST --unregistered`: a removal there could take
a torrent that still works on another tracker. Both quote the message.
`--no-tracker` and `--unregistered` together are refused.

**Exclusions** -- every family has one: `--exclude-category`,
`--exclude-tag`, `--exclude-state`, `--exclude-save-path`,
`--exclude-name`, `--exclude-tracker`. All repeatable.

### Combining

- Repeating one filter means **OR**.
- Different filters mean **AND**.
- Exclusions are applied last.

So `--category a --category b --stalled --exclude-tag keep` reads as
*(a or b) and stalled, except anything tagged keep*.

```bash
# every torrent over 20 GiB added more than 6 months ago
qbit-ops torrents list --size-min 20GiB --older-than 180d

# well-seeded and idle, except what you marked to keep
qbit-ops torrents list --ratio-min 2 --seeded-for 90d --exclude-tag keep

# almost done
qbit-ops torrents list --incomplete --progress-min 99%
```

### Units, without ambiguity

- **Sizes**: the suffix decides. `KiB/MiB/GiB/TiB` are 1024-based,
  `KB/MB/GB/TB` are 1000-based. `500M` is refused -- it belongs to
  neither.
- **Durations**: `s`, `m`, `h`, `d`, `w`. One unit per value, or several as
  `qbit-ops` prints them (`"47d 7h"`, `"1m 30s"`): `d`, `h`, `m`, `s` in that
  order, one space apart, no zero or overflowing part (`1d12h`, `25h 1m` and
  `1w 2d` are refused). No months or years: they have no fixed length, so write
  `365d`.
- **Percentages**: `95%`, or a bare fraction between `0` and `1`. A bare
  `95` is refused, since it could mean either.

### Three different clocks

- `--older-than` -- how long ago the torrent was **added**.
- `--inactive-for` -- how long since it last **moved data**.
- `--completed-before` -- how long ago the **download finished**.

They disagree often, which is why all three exist: a torrent added two
years ago and still seeding is old but neither inactive nor recently
completed.

Two edge cases worth knowing: a torrent that never transferred anything
counts as inactive from the day it was added, and a torrent that never
finished downloading is never selected by a completion bound.

### Two selectors that stand apart

Neither combines with a filter, or with each other:

- `--hash` targets one torrent by full infohash or an unambiguous
  prefix. An ambiguous prefix is refused and lists the candidates.
- `--all` acts on the whole instance, and has to be typed out.

### A list of hashes: `--hashes-from`

```bash
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -                      # preview
qbit-ops torrents pause --hashes-from picked.txt --no-dry-run    # apply a file
```

`--format lines` prints one line per torrent: the full hash, then the
state, the progress, the size and the name. A line break or a control
character in a name is shown, never written as such. `--limit` applies,
`--sort` is refused.

`--hashes-from FILE` (`-` for standard input) is taken by `torrents pause`,
`resume`, `start`, `reannounce`, `delete`, `category set`, `category clear`,
`tag add`, `tag remove` and `throttle`, and by `trackers add-if-present`,
`replace`, `replace-passkey` and `remove`.

- One torrent per line: a full hash or an unambiguous prefix, as with
  `--hash`. Only the first word of a line counts, blank lines are skipped
  and a repeated line counts once.
- The list is the whole selection: `--hash`, `--all` and every filter are
  refused beside it. A list that holds no hash is an error, never "every
  torrent".
- One bad line stops the run before any change: a hash that matches no
  torrent (exit `2`), one that matches several, or a first word that is not
  a hash (exit `1`). The message gives the line number, not its text.
- A file that is missing, unreadable, not UTF-8 or over 16 MiB, or a
  terminal on standard input, exits `4`.
- Read from standard input, the list leaves nothing to confirm with:
  `--no-dry-run` needs `--yes`. `--passkey-stdin` cannot share it, and
  `trackers replace-passkey` takes the list from a file only.

### Cost

One listing call, then the cheap filters, and only then, if you asked
for `--tracker`, `--exclude-tracker`, `--tracker-health`,
`--unregistered`, `--seeds-min` or `--seeds-max`, the trackers of the
surviving torrents. qBittorrent sends them with a listing when it
can; an older server takes one tracker lookup per surviving torrent, and
filtering first is what keeps that count proportional to your selection
instead of your whole instance. `--no-tracker` needs no lookup at all.

Combining them costs nothing extra: `--tracker`, `--tracker-health`,
`--unregistered` and the seeder bounds are answered from that single pass,
never from two.

### Sorting `torrents list`

```bash
qbit-ops torrents list --sort size --desc --limit 20   # the 20 largest
qbit-ops torrents list --sort added_on                 # oldest first
```

`--sort` is a rendering choice, applied before `--limit` -- the twenty
rows above are the twenty largest of the whole selection, not twenty
rows truncated first and reordered after. It never changes what is
selected: `summary.matched` still counts every match. `--desc` reverses
the direction and requires `--sort`.

Thirteen fields: `name`, `state`, `progress`, `down`, `up`, `ratio`, `seeds`,
`wasted`, `category`, `size`, `added_on`, `seeding_time`, `freed`.

`freed` is the space `torrents delete --with-data` would free for each
torrent alone, shown in a `Frees` column: `0 B` when another torrent uses
its files, `≥` before a value that may be higher (files deselected in the
torrent), `unknown` when that cannot be told, sorted at the end. A line
under the table says why a value is unknown: a torrent without a reliable
path (being moved, or without a path or a state), a file list that could not
be read or relied on, no reliable size on disk (files missing, or a check
running), or a missing or repeated hash. It reads the library once
more, plus at most 50 file lists (see "Shared files are kept" below).
Hardlinks are not detected. In a narrow terminal the hash folds before the
name gets unreadable.

```bash
qbit-ops torrents list --sort freed --desc --limit 20
```

Shell completion is wired for `--sort` (Tab lists every field), and an
unrecognized one is refused with the full list, so neither needs
memorizing. `--sort` is refused together with `json`/`jsonl`/`csv`/`lines`:
those formats always render the selection's own order, so combining
them with `--sort` would make the same flags mean two different things
depending on `--format`. Sort at the caller instead (`jq`, `column`,
...).

Without `--sort`, rows are ordered by name. Ties (two torrents sorting
equal on the chosen field) break by name then hash, so two runs over an
unmoving library render the same order. A torrent missing the sorted
measure (`added_on`/`seeding_time` on an older instance, the wasted data
before qBittorrent 5.2, the seeder count of a torrent with no tracker) is
never treated as zero -- it is grouped
after every torrent with a real value, at the end regardless of `--desc`.

### Where the filters work

Everywhere a command acts on a set of torrents: `torrents list`,
`torrents stats`, `torrents inspect`, `torrents search`,
`trackers list`, `trackers status`, `peers`, the torrent-level mutations
(`pause`, `resume`, `start`, `reannounce`, `delete`, `throttle`,
`category set`, `category clear`, `tag add`, `tag remove`), and the
tracker operations (`add-if-present`, `remove`, `replace`,
`replace-passkey`).

`--tracker-health` is the one exception to "everywhere": it is offered
on `torrents list`, `torrents stats`, `trackers list`, `peers` and every
torrent-level mutation above. The tracker operations do not take it --
selecting torrents by the health of their trackers in order to act on
those same trackers would be circular. `torrents inspect` does not
offer it either: the filter is honoured if something sets it, but no
flag exposes it there yet. `torrents search` is a third, different
case: `--tracker`, `--exclude-tracker` and `--tracker-health` are all
three declared options there, but every one of them is **refused**
before any qBittorrent call rather than applied -- see "Finding a
torrent by name" below.

`--unregistered` is offered on `torrents list`, `torrents stats`,
`torrents inspect`, `trackers list`, `trackers status`, `peers` and every
torrent-level mutation above. The tracker operations do not take it, and
`torrents search` refuses it like the other tracker filters. It also
refuses `--seeds-min` and `--seeds-max`, which read the trackers too.

The same filters always select the same torrents, whichever command
consumes them -- listing, inspecting or mutating.

`torrents stats` and `peers` say on stderr how many torrents a bound left
out for having no value to compare, a ratio qBittorrent does not give for
instance.

The tracker operations accept every filter **except** the tracker
family (`--tracker`, `--exclude-tracker`, `--no-tracker`,
`--unregistered`). On those
commands `--tracker`, `--source` or the old passkey already names what is
acted on, so a second tracker notion on the same line would be
ambiguous.

```bash
# drop a tracker, but only within one category
qbit-ops trackers remove --tracker old.example --category sonarr
```

Their summaries read left to right: `scanned` is the whole instance,
`matched` what the filters kept, and `matched tracker` /
`matched source` what actually uses the tracker.

`trackers list` and `trackers status` are one more exception: they
inspect every selected torrent to aggregate their trackers, so
`--tracker` restricts the *report* rather than the selection, takes a
single value, and `--exclude-tracker` is not offered at all. A filter
that cannot be honoured is refused, never silently dropped. The two
commands give their filters the same meanings, and take the same ones
except `--tracker-health`, which only `trackers list` offers.

### Naming the tracker a mutation acts on

`--source` (`add-if-present`, `replace`) and `--tracker` (`remove`)
never need a passkey to *identify* the tracker: they are matched by
`host[:port]` (a bare `old.example`, `old.example:8080`, or a full URL
-- only its host survives), the same vocabulary the `--tracker` filter
already uses. A literal `{passkey}` placeholder is also accepted, for
the rarer case of one host serving more than one announce path
(`https://old.example/announce/{passkey}`); it matches by shape and
still never consults the actual value there. `--match` governs neither
form -- see below.

An IPv6 address, here and in `--tracker` or `--exclude-tracker`, is
compared as the announced address writes it (`2001:db8:0::5` does not
match `2001:db8::5`): copy it from `trackers list`.

When a host or template match sweeps more than one distinct tracker URL
into the same selection -- a stale passkey left beside the current one
is the usual cause -- `add-if-present` and `replace` refuse rather than
guessing which one is "the" source; the refusal lists the candidates
(never their secret) and names `--source-index` to pick one, or narrows
with a filter until only one remains. `remove` never refuses this way:
every matching URL is meant to go regardless.

`--target` (`add-if-present`, `replace`) is the opposite: it is always
the full announce URL written verbatim, because a tracker qbit-ops has
never talked to cannot have its passkey position guessed. A `{passkey}`
placeholder there is filled from `--passkey-stdin` or a hidden prompt,
exactly like `replace-passkey`'s own `--tracker` -- see "Mutation
rules" below for the same `--yes`-before-stdin-reads-twice rule.
`--match` on these two commands governs only whether `--target` is
already present on a torrent, never how `--source` is identified.
`replace` says how many torrents would lose the key of their old address
when the address left in place has none. It can miss a short or unusual
key, so no warning proves nothing.

### What counts as a tracker

qBittorrent lists DHT, PeX and LSD next to real trackers, as `** [DHT]
**` markers. They are peer-discovery mechanisms, not announce
endpoints -- so qbit-ops never counts them as trackers and never matches
them with `--tracker`. A torrent whose only entries are DHT/PeX/LSD has
zero trackers, and `--no-tracker` finds it.

They are still reported, separately: `torrents inspect` and
`backup export` carry a `peer_discovery` field listing each mechanism
and whether it is enabled, and the TUI details pane shows them on their
own line.

## 🔎 Finding a torrent by name

**A filter is an option; `torrents search` is a command.** `--name-contains`
and `--name-regex` are deterministic substring/regex predicates -- exact,
composable, safe to feed a mutation. `torrents search` is the opposite:
tolerant of case, accents, punctuation, word order and (in the default
mode) typos, and **never** a selector. It returns a ranked list and stops
there -- there is no `--search` option anywhere, and no way to turn a
search result into a target. Copy the hash you want and pass it to the
command that acts on it:

```bash
qbit-ops torrents search "linux lts wtih the pre"   # discover -> a hash
qbit-ops torrents pause --hash 3f2a1b               # target -> mutate
```

That hand-off is a deliberate human checkpoint, not friction to remove.

```bash
qbit-ops torrents search ubuntu
qbit-ops torrents search "linux lts wtih the pre"          # typo-tolerant
qbit-ops torrents search debian --mode contains --limit 5
qbit-ops torrents search sonarr --category tv --format json
qbit-ops torrents search dead --verbose                    # show similarity
```

### Modes

One ordinal dial, each step a superset of the last -- raising the mode
only ever **adds** results, it never removes or reorders one:

| `--mode` | Adds | Use it for |
| --- | --- | --- |
| `exact` | the literal name (punctuation-insensitive) | you know the exact title |
| `contains` | + substring | the tolerant equivalent of `--name-contains` |
| `tokens` | + words in any order, partial words | most searches |
| `fuzzy` (default) | + typo tolerance | "I know roughly how it's spelled" |

Every match reports which tier found it (`hash`, `exact`, `prefix`,
`substring`, `all_tokens`, `token_prefix`, `fuzzy`) in `json`/`jsonl`/`csv`
as `match` -- a stable name, never a numeric score. The one numeric
signal, `similarity` (`fuzzy` matches only), is table-only and only
under `--verbose`: a `0.83` invites a hard-coded threshold downstream,
a tier name doesn't.

### Filters narrow the corpus; they never widen it

`torrents search` accepts the same composable filters as `torrents list`
(see "Selecting torrents" above), applied *before* ranking -- searching
a smaller corpus, never re-ranking a smaller one. `--tracker`,
`--exclude-tracker`, `--tracker-health`, `--unregistered`, `--seeds-min`
and `--seeds-max` are the exception: they need the trackers, which an
older server only gives one torrent at a time, and `search` is bounded to
exactly one `torrents_info()` call regardless of library size, so they are
refused with a message pointing at `torrents list`.

### What "tolerant" does not mean

Some structure is deliberately **not** understood, so an unexpected match
never surprises you silently:

- `S01E02` is one token, not a season/episode pair -- `1x02` does not match it.
- Years, resolutions (`1080p`) and release-group tags are ordinary tokens
  with no special weight.
- Roman numerals never match arabic digits: `Part II` != `Part 2`.
- No stemming, lemmatization, synonyms, or stop words: `Movies` != `Movie`.
- No transliteration beyond Unicode NFKD decomposition: `Война` != `Voyna`,
  though accents and diacritics (`café` == `cafe`) are folded.
- No language or release-group table: `VF` != `FRENCH`.

### A hash prefix needs 8 characters here

A query that looks like a hex hash prefix only triggers a hash match at 8
characters or more in the CLI (an anti-noise floor -- `1080` must never
match torrents by hash). The TUI's live `/` search uses a 1-character
floor instead, since it never turns a match into a mutation target.

### Machine output

```json
{
  "query": "linux lts wtih the pre",
  "normalized_query": "linux lts wtih the pre",
  "mode": "fuzzy",
  "summary": {"scanned": 1100, "matched": 1, "returned": 1,
              "limit": 20, "truncated": false},
  "matches": [
    {"hash": "3f2a1b...", "name": "...", "match": "fuzzy",
     "state": "stalledUP", "category": "sonarr", "size": 2254857830,
     "progress": 1.0, "ratio": 3.42}
  ]
}
```

`matched` counts every match **before** `--limit` truncates the list;
`returned` is how many are actually in `matches`; `truncated` is
`matched > returned`. `csv` carries only the `matches` rows, like every
other `csv` in the repo -- `summary` exists in `json`/`jsonl` and in the
table's footer.

## 🛰️ What each tracker weighs

`trackers list` answers *which trackers am I on, and what do they carry?*
It is read-only, and accepts the filters `trackers status` does, with the
same meanings, plus `--tracker-health`.

```bash
qbit-ops trackers list
qbit-ops trackers list --category sonarr
qbit-ops trackers list --state seeding --format json
qbit-ops trackers list --tracker-health critical
qbit-ops trackers list --verbose
```

The table is a fixed, six-column set by default -- it never adapts to
the detected terminal width, so the same command renders the same
columns whether the terminal is narrow or wide:

| Column | Meaning |
| --- | --- |
| `Tracker` | Normalized identity, `host[:port]` -- never an announce URL |
| `Torrents` | Retained torrents announcing to this tracker |
| `Size` | Sum of their sizes |
| `Uploaded` | Sum of the uploaded bytes |
| `Buffer` | Total uploaded minus total downloaded, signed |
| `Ratio` | Total uploaded ÷ total downloaded |

`--verbose` renders all ten columns instead, adding:

| Column | Meaning |
| --- | --- |
| `Excl` | Among the tracker's torrents, those carrying **no other** tracker identity |
| `Endpoints` | Endpoints observed for this identity |
| `Downloaded` | Sum of the downloaded bytes |
| `Seed Time` | Sum of the known seeding times |

`json`, `jsonl` and `csv` always carry all ten fields, regardless of
`--verbose` -- they are the way to read the full detail from a script.
The buffer is `buffer_bytes`, an integer number of bytes, negative when
more was downloaded than uploaded; it is the last CSV column.

### Sorting

Without `--sort`, the busiest tracker (most torrents) renders first.
`trackers status` never sorts.

```bash
qbit-ops trackers list --sort ratio --desc   # highest ratio first
qbit-ops trackers list --sort uploaded       # least uploaded first
```

Six fields: `tracker`, `torrents`, `size`, `uploaded`, `ratio`,
`buffer` -- Tab completes them, and an unrecognized one is refused with
the full list.
`--sort` is refused together with `json`/`jsonl`/`csv`, the same rule
`torrents list --sort` follows. Ties break by tracker identity, and a
tracker with nothing downloaded yet -- `null` ratio, see "Reading the
numbers" below -- sorts after every tracker with a real ratio,
regardless of `--desc`. A tracker whose uploaded total or buffer is
unknown sorts last the same way.

### The columns do not add up, on purpose

> A torrent announcing to three trackers counts **entirely** in each of
> the three aggregates.

So **summing a column over every tracker exceeds your library total**,
sometimes by a lot. That is documented rather than corrected: splitting
bytes between trackers would need an invented sharing key, and qbit-ops
does not invent values.

`Excl` is the honest answer to the question behind the numbers -- *what
would I lose by leaving this tracker?* A torrent counts there when this
identity is the **only** one it carries.

An identity carried by a **disabled** endpoint still counts as another
identity: you disabled it, you did not remove it, and you can turn it
back on. A torrent on an active X and a disabled Y is therefore
exclusive to neither.

### Reading the numbers

The measures are summed exactly the way `torrents stats` sums them,
from the same code -- two commands adding up the same bytes must not
answer differently:

- 🧮 The ratio is total uploaded ÷ total downloaded, never the average
  of the per-torrent ratios. `null` when nothing was downloaded.
- ❔ A measure qBittorrent never reported is left **out** of its
  aggregate, never counted as `0`. Here, an uploaded or downloaded total
  one torrent of the row lacks is unknown instead: `unknown` in the
  table, `null` in JSON, empty in CSV.
- ⚖️ The buffer and the ratio are unknown when either total is. The
  buffer is the view of this client: a tracker may count other clients on the same
  account and torrents removed since, so its own figure can differ.
- ⏱️ `Seed Time` is a cumulative total nobody retypes, so it reads in
  the conventional units `torrents stats` uses for its own total (`1y`
  is 365 days, `1mo` is 30 days) rather than the filter vocabulary.
  Machine output stays in seconds.
- 🚦 Tracker health **never** drives this command's exit code. It is an
  inventory, not a diagnostic: a script asking "what trackers exist"
  must not break because one tracker is degraded. Ordinary errors -- an
  invalid filter, an unreachable instance -- still exit non-zero. Use
  `trackers status` when you want health to decide the exit code.
- 🈳 An empty selection is an answer, not a failure: no rows, exit `0`.
- 🛑 The summary carries `collection_errors`, so zero rows because the
  instance has no tracker never looks like zero rows because nothing
  could be read. It does not change the exit code.
- 💸 Cost: one listing call, plus one tracker lookup per surviving
  torrent on a server that does not send trackers with it, 500 at most.

## 🩺 What `trackers status` reports

`trackers status` answers *which trackers are in trouble?* In `json`, each
tracker carries, besides its health and endpoint counts:

| Field | Meaning |
| --- | --- |
| `torrent_count` | Retained torrents announcing to it |
| `unregistered_count`, `unregistered_size_bytes` | Those this tracker says it no longer has, and their size |
| `state_counts` | Its torrents by state |
| `download_rate_bytes`, `upload_rate_bytes` | Their current rates, summed |
| `answering` | `true` when an announce got a reply, even a refusal; `false` when announces failed and none got one; `null` when no announce says. An announce still in flight says nothing |
| `not_answering_since` | Always `null`: qBittorrent gives no date |

The table shows `unregistered_count` as `Unreg`. The `csv` columns are
unchanged.

Before qBittorrent 5.2, a refusal with a message `qbit-ops` does not
recognize does not count as a reply.

A server that sends trackers with the listing (Web API 2.11.4 or later)
answers in one call. An older one needs one request per torrent, and a
report makes 500 at most. Past that, it says what it left out: a warning on
stderr, `unread_torrents` and `lookup_limit` in `json`, and an overall health
that is never `healthy` (exit `1`, or `2` when a tracker read is critical).
`matched_torrents` and every figure of a tracker then cover the torrents read,
not the whole selection.

`trackers list`, `explain tracker` and the TUI's Trackers page read under the
same bound. `trackers list` carries the two fields in its `summary` and keeps
its exit code. `explain tracker` adds a `TRACKER_UNREAD_TORRENTS` warning, so
its severity is never `info`.

The lookups of these four also stop at the first one that gets no answer, a
`502`, `503` or `504`, a refused login or API key, or a login that fails when
it is asked for again: the torrents left are counted with that one as
unreadable, and no request is sent for them.

`trackers status`, `trackers list` and `explain tracker` warn on stderr, in
every format, of the torrents whose trackers could not be read, and say when
the lookups stopped. For a tracker it did not see in such a partial read,
`explain tracker` does not call it absent: it says how many torrents were not
read, adds `unread_torrents` and `collection_errors` to the `json`, and keeps
exit `3`.

## 📊 Library statistics

`torrents stats` answers, in one command, *what does my library weigh,
what has it transferred, and for how long?* -- over exactly the torrents
you describe. It is read-only and never changes anything.

```bash
qbit-ops torrents stats
qbit-ops torrents stats --category sonarr
qbit-ops torrents stats --state stalled --ratio-max 1.0
qbit-ops torrents stats --tracker tracker.example --format json
```

It accepts every filter listed above, with the same semantics, plus
`--hash` and `--all`. A selection that matches nothing is an answer, not
a failure: counters read `0`, undefined aggregates read `null`, and the
command still exits `0`.

### Two blocks that must not be confused

| Block | What it measures |
| --- | --- |
| `library` | The torrents **currently present** and kept by your selection: count, total/average/largest size, downloaded, uploaded and wasted bytes, selection ratio, seeding time total and median, oldest and newest added date. |
| `instance` | qBittorrent's own **all-time** counters, the ones in the WebUI *Statistics* dialog: total downloaded, total uploaded, global share ratio. They include torrents you have since deleted, and qBittorrent exposes them for the whole instance only. |

> The `instance` block appears **if and only if** the invocation carries
> no selector -- no filter, no `--hash`, no `--all`.

`--all` counts as a selector: it does name the whole library, but it
asks about torrents that are *present*, not about counters that include
deleted ones. With any selector the block becomes `null` in JSON, its
lines disappear from the table, and its rows are absent from the CSV.

Showing a global total next to a filtered one would invite a comparison
between two things that do not measure the same population -- so the
rule removes the possibility instead of documenting the trap.

### Reading the numbers

- 🧮 The **selection ratio** is total uploaded ÷ total downloaded, not
  the average of the per-torrent ratios: a 50 MB torrent must not weigh
  as much as an 80 GB one. It is `null` when nothing was downloaded.
- 🏷️ The two ratios are always labelled apart -- `Selection ratio` and
  `Instance ratio` -- because they answer different questions.
- ❔ A measure qBittorrent never reported is left **out** of its
  aggregate, never counted as `0` or as a 1970 date. Its "unset" marker
  is negative, so counting it would take bytes *away* from a total.
- 🗑️ A **Wasted** total missing some torrents' value reads
  `≥ 1.2 GiB (3 without a value)`, and `unavailable` when none has one.
  Machine output carries `wasted_bytes` (`null` when unavailable) and
  `wasted_unknown_torrents`.
- 📀 Size is the same size `--size-min`/`--size-max` filter on, so
  `torrents stats` and `torrents list` always agree.
- ⏱️ The two halves of **Seeding time** use different units on purpose.
  The **median** stays in `d`/`h`/`m`/`s`, the vocabulary
  `--seeded-for` accepts, so you can retype it straight into a filter.
  The **total** is retyped by nobody -- `156764d` names no torrent --
  so it reads in conventional units instead: `1y` is **365 days** and
  `1mo` is **30 days**, fixed lengths chosen for display only. Those
  units are deliberately *not* accepted by the filters, because a real
  month has no fixed length. Machine output is unaffected:
  `seeding_time_total_seconds` and `seeding_time_median_seconds` stay
  in seconds.
- 💸 Cost: with no selector, one `sync/maindata` call carries both the
  all-time counters and the torrents. With one, one listing call, plus
  the tracker lookups a tracker or seeder filter already implies.

`csv` uses the long `section,key,value` shape `status` already uses, so
an absent `instance` block is simply absent instead of leaving empty
columns; `jsonl` emits exactly one compact document.

## 📅 What was sent and received

```bash
qbit-ops report                                        # everything kept, per torrent
qbit-ops report --since 2026-01-01 --by tracker        # or category, tag, torrent
qbit-ops report --calendar --format csv                # one line per day
qbit-ops report --category films --exclude-tag test    # only what was sent under it
```

`report` reads the history file of the configured instance and contacts
nothing. The history is a local file, one per instance, under
`$XDG_STATE_HOME/qbit-ops/history/` (`~/.local/state` by default), with a
`.journal` file beside it that holds the latest writes: copy or remove the
two together.

- ⏺️ `qbit-ops tui --canvas`, the preview of the next interface, records it
  while it is open; `qbit-ops tui` does not yet. It writes once a minute,
  sooner when a tracker or the instance changes, and on quit. A write on
  quit that takes over half a second is given up: the file keeps what the
  previous one wrote.
- ❔ An amount is what a counter gained between two readings. A day with no
  reading is **unknown** (`unknown`, `null` in JSON, an empty CSV cell),
  never zero.
- 🕳️ What was sent while nothing was read belongs to no day. It counts in
  the totals and is shown apart as "while not recording". With `--since`,
  it is left out when part of it may be older than that day. A day touched
  by such a gap is shown `at least` (`partial` in JSON and CSV). A CSV
  table has no line for what its days or rows leave out: `report` says it
  on stderr.
- 🌙 Two readings at most 5 minutes apart that straddle midnight count on
  the later day.
- 🪄 Daily detail per torrent is kept for 31 days, then by month. A month
  that `--since` cuts in two cannot be split by torrent: its amount is
  listed as "not broken down". Tracker, category and tag amounts stay daily.
- ➕ A torrent on two trackers, or with two tags, counts under each, so the
  rows can add up to more than the total.
- 🏷️ An amount counts under the trackers, category and tags the torrent has
  at the reading that measured it. Its trackers are all those qBittorrent
  lists for it, answering or not.
- 🎯 `--category`, `--exclude-category`, `--tag`, `--tag-all`,
  `--exclude-tag`, `--tracker` and `--exclude-tracker` keep what was sent and
  received under a matching label, at the reading that measured it. Rows per
  torrent follow the label each torrent last sent or received under, so a
  torrent moved since can leave them short of the total, or past it. A torrent
  whose label an older file did not keep is in no row. A day whose amounts by
  label were let go for size is unknown. The events listed stay those of the
  whole library.
- 📋 Torrents added or removed between two readings are listed by name.
- ⚙️ `keep_history` (`off`, `3months`, `1year` by default, `3years`) and
  `history_max_megabytes` (20 by default) live in `tui.json`, next to the
  other preferences. `off` records nothing more; what was recorded stays.
  At the size limit the oldest detail goes first, daily totals last. A
  value that is not understood is named by `report`, and never drops
  anything: recording goes on, without that limit.
- 🧯 With nothing recorded yet, `report` says what to do on stderr and
  exits `0`. A damaged file, or one written by a later version, exits `1`
  and is not changed by `report`. The next recording sets a damaged file
  aside with its journal and starts a new one; the two oldest set aside and
  the latest are kept.

## 👥 Peers

`peers` counts who your torrents are connected to right now, grouped by
country, client software or source. It is read-only.

```bash
qbit-ops peers
qbit-ops peers --by client
qbit-ops peers --by source --category films --format json
```

It takes the same selectors as `torrents stats`, and no selector means the
whole library. Only the torrents with a download or upload rate above zero
are read, one request each, the 500 fastest at most.

| `--by` | A peer is counted under |
| --- | --- |
| `country` (default) | the two-letter country code qBittorrent reports |
| `client` | the name of its software without the version, as the peer says it, in the form below |
| `source` | how it was found: `DHT`, `Peer Exchange`, `Local Discovery` or `Incoming` |

- A peer found in several ways is counted once, under the first of that
  list. qBittorrent does not report which peers a tracker gave, so they are
  `Unknown` when none of the four applies.
- A peer whose country, software or source is not known is counted on the
  `Unknown` line, never with another group.
- When qBittorrent does not resolve peer countries, `--by country` says so.
- A torrent removed since the listing, or whose peers cannot be read, is
  counted and reported on stderr, and the others are still read. The
  command fails when none could be read, and at once when qBittorrent gives
  no answer (connection lost, timeout, or a gateway's `502`, `503` or
  `504`), refuses the login or the API key, or fails the login it asks for
  again.
- A peer connected on three torrents counts as three peers.
- No peer address or port is kept, and no host name field is read.
- A client name is written by the peer. Without its version, it is shown
  only when it starts with a letter, holds at most 40 characters and at most
  two digits, and is made of the letters `A-Z`, `a-z` and `µ`, digits,
  spaces, parentheses, `-` and `_`. Any other name counts as `Unknown`, so
  a dotted host name or an IP address as usually written is never shown.

In `json`, `groups` holds the known groups with their `peers`, `torrents`
and rates in bytes per second, and `unknown` the rest. In `csv`, the unknown
line comes last, with an empty name.

## 🔑 Rotating a passkey

`trackers replace-passkey` replaces your old passkey with the new one in
every tracker URL that holds it: in the path, in a query parameter, in a
subdomain or after a prefix (`u-<key>`), whatever the host, scheme or
port. It asks for both keys at hidden prompts, or reads them from stdin
with `--passkey-stdin`: the old one on the first line, the new one on the
second. Any further line that is not empty is refused before anything is
read from qBittorrent: send only the first line of a secret manager entry
with `head -n 1`. Typed on a terminal, `--passkey-stdin` waits for the end
of the input (Ctrl-D). A new key that holds a blank, a control character,
`%`, `/`, `?`, `#` or `&`, or that is `.` or `..`, is refused.

The preview lists each URL form found, with the number of torrents using
it. In a form, the old and new keys are shown as `<key>`, a number as `<n>`
and any other word of the path, the query or the fragment as `<secret>`,
except `announce`, `announce.php`, `tracker` and a piece of up to three
characters next to a key. A parameter name is shown when it is made of up
to 16 lowercase letters or `_`. User information is never shown. A scheme,
a host and a port are shown when they are well formed, so the host is
always visible: a second secret held in a subdomain appears in the preview,
only your two keys being hidden there.

- The old key is replaced only where it stands alone between separators of
  the URL, with its exact case. Every other character of the URL stays as
  it was. Letters, digits, `_` and `~` belong to a word: a key glued to one
  of them is left as it is, while `-` separates (`u-<key>`).
- A URL that keeps the old key written otherwise (another case, glued to
  other text, or percent-encoded) is left as it is, and the summary counts
  the torrents concerned as `old key written otherwise`.
- When no URL holds the old key and some already hold the new one, the
  summary says so: the change was already made, or the two keys were given
  in the wrong order.
- A passkey is one word of letters, digits, `-`, `_` or `~`, at least 10
  characters long. The new one must differ from the old one and must not
  hold it as a part, so that running the command again changes nothing.
- A torrent cannot hold the same URL twice: where the new URL is already
  there, or two old URLs lead to it, the old URL is removed instead of
  edited, and counted as `removed URLs`.
- A failure part way, or Ctrl-C (exit `130`), says how many torrents were
  updated. Run the same command again with the same keys to finish.

`--tracker` changes one URL shape only, given with a `{passkey}`
placeholder (`https://tracker.example/announce/{passkey}`): it replaces
whatever key sits there and reads the new passkey alone. A URL with no key
at that place is left as it is. The `not covered` count says how many
torrents have a URL on the same host that the template does not change;
run without `--tracker` to replace the old key in all of them.

## ⚠️ Mutation rules

- 🧪 Mutations default to dry-run.
- ▶️ `--no-dry-run` requests real execution.
- ❓ Low-risk mutations apply without a prompt; medium/high-risk mutations (tracker changes, `torrents delete`) prompt in an interactive terminal.
- ⏭️ `--yes` skips that prompt but never enables real execution by itself.
- 📋 `--hashes-from -` carries the selection on standard input, so applying needs `--yes`, low-risk mutations included.
- 🔑 `trackers replace-passkey` never takes a passkey as an argument: pipe the old key then the new one with `--passkey-stdin` (only the new one with `--tracker`), or leave it out for hidden interactive prompts. Combined with `--no-dry-run`, piping also needs `--yes`: the confirmation prompt cannot read stdin a second time.
- 🔁 Migration: the `trackers replace-passkey` option `--new-passkey-stdin` is now `--passkey-stdin`. The old name is refused (exit `4`), so update scripts that pass it.
- 🔁 Migration: `trackers replace-passkey --passkey-stdin` refuses a stdin holding more lines than it reads (one with `--tracker`, two without). Where a script pipes a whole entry, add `| head -n 1` for each key.
- 🔑 `trackers add-if-present`/`replace` follow the same rule for a `--target` carrying a `{passkey}` placeholder: pipe the value with `--passkey-stdin`, or a hidden prompt asks for it. Same `--yes`-before-`--no-dry-run` requirement when piping. `--source` never needs a passkey at all -- see "Naming the tracker a mutation acts on" above.
- 🚫 Empty selections never mean “all”.
- 🔌 `init` is not one of them: it writes qbit-ops' own configuration
  file, never the instance. No selector, nothing to preview, and
  `--force` already guards the single file it touches.

## ↩️ Undoing a change

```bash
qbit-ops undo --list              # the recorded changes, latest first
qbit-ops undo                     # preview: what the latest change would get back
qbit-ops undo --no-dry-run        # put it back, after a confirmation
qbit-ops undo 3f9c1a2b            # preview the change with this ID
```

Every change that the CLI, the TUI or the MCP server applies is recorded. A change made through another client is not, and neither is a reannounce, which alters no value.

- ↩️ **What comes back:** paused, started or forced, category, tags, per-torrent speed limits, and trackers added, removed or replaced, including what `backup restore` added.
- ⛔ **What does not:** a deletion, added or imported torrents, a passkey rotation and an undo. Categories and download rules that a restore creates stay, and so does the category that `torrents category set --create` creates.
- 🔑 A tracker URL is recorded only as a bare announce address (`https://host/announce`, `udp://host:port`). Any other may hold a passkey: it is not written, the preview of the change says so, and `undo` does not restore it. A replacement with such a URL, the old one or the new one, is not recorded for those torrents: `undo` leaves their trackers as they are.
- 🧷 A value changed since the change is left as it is and named, as is a torrent that is no longer there. Tracker tiers come back; the order within one tier may not, as qBittorrent does not keep it.
- 🔎 A preview names each value and tracker it would restore with `--verbose` or `--format json`. In a table it ends with the command that applies it, which the JSON does not carry. After the confirmation, `undo` reads the change and the torrents again: when they differ from the preview, it restores nothing and exits `1`.
- 🎯 Without an ID, `undo` takes the latest change of this instance that was not undone yet. When that one cannot be undone, it says why and stops: it never takes an older one in its place. When it has nothing left to restore, `undo` says so and points to `--list`, to name an earlier one by ID. With `--no-dry-run`, a change which finished is then marked as undone instead, and the next `undo` takes the one before it; the TUI marks it as soon as it has read it.
- 🧭 An instance is known by its address and the user written in it. Once either is different, `undo` refuses the changes made before, as they may belong to another server. A new password or a new instance name changes nothing.
- 🔁 A change is undone once. When an undo fails part way, run it again to restore the rest.
- ⚠️ Restoring a category may move files under Automatic Torrent Management.
- 🗂️ The record is one owner-only file per change in `$XDG_STATE_HOME/qbit-ops/changes/` (`~/.local/state` by default), the latest 200 changes and 16 MiB at most, and 8 MiB for one change. A directory open to group or others loses those permissions when it is read. It holds torrent names, category, tag and limit values and keyless tracker addresses; no password and not the address of the instance. In a name, category or tag, what reads as an address or a `passkey:` key is left out; a key on its own is not recognized. A record that cannot be written is said, and the change is applied anyway.
- 📦 A change that would not fit drops the torrent names, which `undo` reads from the library. One still too large keeps no torrent and cannot be undone. Before the confirmation a warning says it may be, from an estimate that counts values already in place; applying the change says when it is, and `--list` notes it. A torrent that is no longer there and whose name was dropped shows its hash alone.
- 📡 A change with a request left without an answer (a timeout, a cut connection, a gateway error) stays in the list as one that did not finish, with every value: qBittorrent may still carry it out.
- ❔ A change that did not finish and is kept with every value (killed or interrupted, left without an answer, or refused with nothing shown altered) may not have been made. A value set since to the same thing cannot be told apart from the change, so `undo` would put it back too: it warns on standard error before the preview and the confirmation, also with `--yes`, and the JSON carries `"unfinished": true`. A change that keeps only what it did alter carries no such warning.
- 🚦 Exit code `0` for a preview, an undo, nothing left to restore or a change already undone; `1` for a change that cannot be undone or read, one of another instance, or a failure; `2` when there is no change to undo, no change with this ID, or no recorded value to restore.

## 🗑️ Deleting torrents

`torrents delete` is HIGH risk and irreversible: unlike
`pause`/`resume`/`start`/`reannounce`, every matched torrent is always
a change -- there is no "already satisfied" state to skip.

```bash
qbit-ops torrents delete --category radarr-old            # dry-run
qbit-ops torrents delete --category radarr-old --no-dry-run --yes
qbit-ops torrents delete --hash abc123 --with-data --no-dry-run --yes
```

- 🧪 Dry-run by default. Real execution needs `--no-dry-run` and
  (non-interactively) `--yes`.
- 💾 **Downloaded data is kept by default.** `--with-data` also deletes
  the files from disk -- without it, only the torrent entry is removed
  from qBittorrent.
- 🔗 **Shared files are kept.** With `--with-data`, a selected torrent
  whose files a torrent that stays also uses (a cross-seed) is removed and
  its files stay; the preview names the torrents using them.
  `--delete-shared-files` deletes them anyway, never implied by `--yes`,
  and the preview and the question say so. When every torrent sharing them
  is selected, the files go.
  - A selected torrent that keeps its files protects them from the rest of
    the selection too, except from a selected torrent being moved, without a
    state or without a path.
  - Paths are compared as qBittorrent reports them, ignoring case,
    separator, Unicode form and the trailing dots and spaces Windows
    ignores; one path inside another counts.
  - What cannot be told is kept: a torrent being moved or without a state,
    a path not reported, a file list that was read and is unreadable or
    cannot be relied on (an absolute name or a `..` in it, among others), or a
    listing with a missing or repeated hash. One torrent outside the
    selection with no reliable path keeps every selected torrent's files,
    and the preview names it: wait until qBittorrent gives a reliable one,
    or remove it first if it has no files yet.
  - A torrent without a root folder reports its whole download folder:
    its file list is read, at most 50 lists per preview or apply. Past
    that, a torrent counts as using its whole folder, and the preview says
    so.
  - The library is read again before deleting, and can only keep more.
  - The torrents that keep their files are removed first. If the delete
    then fails, the error names what was removed and what is unconfirmed
    (`--format json`: `status` `incomplete`, `removed_hashes` and
    `unconfirmed_hashes`; `modified` counts the removed ones and
    `freed_bytes` is `null`). List the library again before retrying.
  - Hardlinks, symlinks and two mount points of one folder are not
    detected. Once the torrent is removed, qbit-ops cannot delete the
    files it kept.
  - `--format json` adds `delete_shared_files` and `shared_files`
    (`hash`, `name`, `reason`, `kept`, `used_by`, `used_by_count`);
    `used_by` names at most 20 torrents and `used_by_count` counts them all.
- 🔁 Migration: `--with-data` used to delete the files of every selected
  torrent. A script that relies on it adds `--delete-shared-files`.
- 📏 **The preview ends with the space freed**, next to the size selected:
  "Frees 412.0 GiB of 1.1 TiB selected.". Files kept on disk free
  nothing, files several selected torrents share count once, and an
  unfinished torrent frees only what is on disk. "at least" says more may
  be freed (files deselected in a torrent, files partly shared between
  selected torrents, a size not reported), and "an unknown amount" that
  nothing can be counted, as for a torrent whose files are missing or
  still being checked. Hardlinks are not detected, and qBittorrent set to
  move deleted files to the trash frees nothing until it is emptied. `--format json` adds `selected_bytes`,
  `freed_bytes` (`null` when unknown) and `freed_bytes_is_minimum`.
- 🧮 **The gap is explained** on the line before, "Not freed: …": the size
  of the torrents that keep their files, what the deleted ones have not
  downloaded, and what they share and is counted once. With "at least" or
  "an unknown amount", only the kept part is given. `--format json` adds
  `kept_bytes`, `not_downloaded_bytes` and `counted_once_bytes`, `null`
  when unknown.
- ❓ Interactive confirmation states plainly whether data will be kept
  or deleted, so the two outcomes are never confused at the prompt.
- 📋 The torrents are named before the question and again once they
  are deleted: the first ten, then "and N more" (`--verbose` gives the
  whole table, with hashes). The summary shown after the deletion says
  `APPLIED`, not `PREVIEW`.
- Selection follows the same `--hash`/filters/`--all` rules as every
  other bulk torrent command -- no selector ever silently means "all".

## 🏷️ Bulk category and tag management

Four commands, two verbs per field -- a torrent has **one** category and
**N** tags, and the surface mirrors that:

```bash
qbit-ops torrents category set movies --category radarr-old   # dry-run
qbit-ops torrents category set movies --category radarr-old --no-dry-run
qbit-ops torrents category clear --tag stale --no-dry-run
qbit-ops torrents tag add cross-seed --category sonarr --no-dry-run
qbit-ops torrents tag remove stale --tag-all cross-seed --no-dry-run
```

- 🧪 LOW risk, like `pause`/`resume`/`start`/`reannounce`: dry-run by
  default, `--no-dry-run` applies without a confirmation prompt.
- 🔍 **`category set` verifies the name first.** It must already be a
  registered category, checked via one read call before any plan is
  built -- refused in dry-run exactly as in real execution, so the
  preview never claims a change that would actually fail. `--create`
  creates it as part of the same run, but only once there is at least
  one real torrent to attach it to.
- 🌱 **`tag add` creates tags implicitly**, like qBittorrent's own UI:
  no `--create`, no existence check. A typo becomes a new tag rather
  than an error.
- ⏭️ No `tag set`: replacing a torrent's whole tag set would drop tags
  the operator never named. No `category add`: a torrent has one
  category, never several.
- ⚖️ A torrent already carrying the target category, or missing every
  tag being removed, is skipped as a no-op -- `NO_CHANGES`, not
  `NO_MATCH`: the selector matched it, there was just nothing to apply.
- Selection follows the same `--hash`/filters/`--all` rules as every
  other bulk torrent command.

### When a category change moves files

A torrent in automatic management follows its category's folder, so
`category set` and `category clear` can move its files. The CLI preview and
result, and the TUI preview, say how many torrents move and where to. A
torrent in manual management never moves, and a finished one already in
the destination is not counted.

- 📁 The destination is the category's own save path when it has one,
  else its name under the default save path, or under its parent's folder
  for `tv/hd`. With no category, it is the default save path.
- ❔ "May move" covers what cannot be proved: an unfinished torrent (its
  files may be in the temporary folder), files that are moving or are not
  under their save path, a save path or a management mode that is not
  reported, or a destination that cannot be worked out. qBittorrent 4.6
  ignores a parent category's folder, so a second destination is shown when
  the two rules differ.
- ❔ When the settings cannot be read, the preview names a folder only if the
  category has its own absolute save path. It is then the only destination
  known, listed in `move_destinations`, and a torrent counts as already
  there only for that folder.
- 🔒 If qBittorrent is set to switch torrents to manual management when a
  category changes, the preview says they switch. From qBittorrent 5.1 their
  files stay. Older versions move them as they switch, so those not
  already in the destination are also listed as "may move".
- `--format json` adds `move_destinations`, `moving_hashes`, `may_move`
  (`hash` and `reason`) and `switched_to_manual_hashes`.
- Cost: one more read of the preferences, none when every changed torrent
  is in manual management. The CLI reuses the categories it already reads;
  the TUI reads them once for `category set`.

## 🚦 Bulk rate limiting

`torrents throttle` sets per-torrent download and upload limits on any
selection -- one torrent, a category, or the whole library. Built for
bandwidth preservation, and for an external program that throttles on a
signal and releases when it lifts.

```bash
qbit-ops torrents throttle --all --down 500KB --no-dry-run
qbit-ops torrents throttle --category cross-seed --up 1MB/s --no-dry-run
qbit-ops torrents throttle --all --down unlimited --up unlimited --no-dry-run
qbit-ops torrents throttle --hash abc123 --down unlimited --no-dry-run
```

- 📏 **A unit is mandatory.** `--down 500` is refused: it would be 500
  bytes per second where you meant 500 KB/s. Write `500KB`, `1MiB`, or
  add `/s` if you prefer -- `500KB/s` is the same value.
- 🔓 **Releasing a limit is `unlimited`**, not `0`. There is no
  `unthrottle` verb: the unit carries the meaning. `0` is refused
  because qBittorrent reads it as "no limit" while a human reads it as
  "no bytes".
- ↔️ **Each direction is independent.** Naming only `--down` leaves the
  upload limit exactly as it was. Releasing both takes both words.
- 🚫 Naming neither option is refused before any API call -- `throttle`
  with no limit names no change at all.
- 🤖 **`--format json` reports the limits it applied**, alongside the
  hashes, in qBittorrent's own encoding (`0` is unlimited, `null` is a
  direction you did not name). A caller compares them straight against
  `torrents list` instead of trusting that the call worked.
- 👀 **`torrents list --format json` reports the current limits**
  (`download_limit`/`upload_limit`), so a caller reads the state back
  rather than tracking it. They stay out of the table: a library is
  overwhelmingly unlimited, and two columns of zeros would crowd out
  the ones you read.
- 🧠 **Nothing is remembered.** `--down unlimited` removes a limit, it
  does not restore an earlier one -- a torrent carrying its own limit
  loses it when a library-wide throttle covers it.
- 🧪 LOW risk: dry-run by default, `--no-dry-run` applies without a
  prompt, so a headless caller is never blocked on a question.
- ⚖️ A torrent already at the requested limit is skipped as a no-op --
  `NO_CHANGES`, not `NO_MATCH`.

## 📥 Importing `.torrent` files

`torrents import SOURCE` adds `.torrent` files via the WebUI API only --
it never reads or writes qBittorrent's own filesystem. `SOURCE` is a
`.torrent` file, a directory of `.torrent` files, or a `.zip` archive of
`.torrent` files.

```bash
qbit-ops torrents import ubuntu.torrent
qbit-ops torrents import ./torrents/                # top-level files only
qbit-ops torrents import ./torrents/ --recursive     # descend into subdirectories
qbit-ops torrents import archive.zip
qbit-ops torrents import archive.zip --category movies --save-path /downloads --tag imported
qbit-ops torrents import archive.zip --no-dry-run --yes   # actually import
```

- 🧪 Dry-run by default: computes infohashes, classifies every entry, and
  prints a plan without contacting the add endpoint. Real import needs
  both `--no-dry-run` and (non-interactively) `--yes`, matching every
  other medium-risk mutation.
- ⏸️ Added **paused** by default; `--start` starts them immediately.
- 🔁 A torrent already present in qBittorrent, or a repeat infohash
  within the same source, is never re-sent -- `--skip-existing` only
  silences the "already present" notice, it does not change what gets
  imported.
- 🛡️ `.zip` sources are read directly from the archive, never extracted
  to disk. An archive is rejected outright (zero torrents imported) if
  it is encrypted, contains a path-traversal or symlink/special entry,
  or exceeds the entry-count, decompressed-size, compression-ratio, or
  path-depth limits (`qbit_core.features.torrent_import`). A malformed
  individual `.torrent` inside an otherwise-safe archive only
  invalidates that one entry. Only `.zip` is supported -- `tar`,
  `tar.gz`, RAR, and 7z are not.
- 🔑 A `.torrent` file's announce URL can carry a tracker passkey. Its
  torrent name may be shown; the announce URL itself is never printed
  by this command, in any format.
- 🔎 The answer of the add call is read, never assumed. A batch
  qBittorrent refuses (answer `Fails.`, HTTP 409, or an error) is reported
  as not imported, with the reason. With Web API 2.14 or later the answer
  names the torrents it added: the others are reported as not imported,
  and a count that cannot be matched to the files (a v2 or hybrid torrent
  is identified differently) is said so and never counted as imported.
  A torrent qBittorrent accepts but still holds pending is shown as
  `pending`. The result is not read back from the instance, since the add
  is asynchronous. Limit: before 2.14, qBittorrent answers `Ok.` as soon
  as one torrent of a batch (20 files) is added, so a partly refused
  batch cannot be seen there and its torrents are reported as imported.
  When not every torrent is imported, the summary reads `INCOMPLETE`
  instead of `APPLIED`. An HTTP refusal is given as its status code,
  without the text of the answer; a connection that was cut or timed out
  is shown by its error type only. A torrent reported as not imported may
  still have reached qBittorrent (an add is sent again after a cut
  connection or a 5xx answer): check `torrents list`.
- Exit code is non-zero if nothing is importable, an API call fails,
  qBittorrent refuses or leaves pending any torrent of the import, or
  any invalid file was found -- even in dry-run, so a broken input is
  visible before `--yes` is ever used.

## ➕ Adding magnets, URLs and files

`torrents add SOURCE...` takes magnet links, `http` or `https` URLs and
`.torrent` files, in any mix. A magnet link or a URL is handed to
qBittorrent as given: qbit-ops never downloads it. The content of a file
is read and checked first, then sent. Write the `magnet:?`, `urn:btih:`
and `urn:btmh:` prefixes in lower case: qBittorrent reads no other.

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...'                  # preview
qbit-ops torrents add ubuntu.torrent --no-dry-run --yes
qbit-ops torrents add https://example.com/a.torrent --category linux --stopped
```

- 🧪 Dry-run by default. A real add needs `--no-dry-run` and, outside a
  terminal, `--yes`. Torrents are added **started**; `--stopped` adds them
  stopped.
- 🛑 Every source is checked before anything is sent: a magnet without a
  valid infohash, another URL scheme, a missing, oversized or invalid
  file, or a source given twice stops the whole command and nothing is
  added. So does an option that cannot be taken as given: a relative
  `--save-path` (qBittorrent would put it under its default folder), a
  `--category` with a backslash, a leading or trailing slash or `//`, or a
  link or a credential given to `--save-path`, `--category` or `--tag`.
- 🔎 The preview shows each source, its size (`unknown` for a magnet or a
  URL), whether it is already there, and where the data will go: the
  explicit `--save-path`, the folder of the category, or qBittorrent's
  default folder. `--save-path` turns automatic torrent management off for
  these torrents, so the path given is the one used.
- 🔁 A torrent already in qBittorrent is reported and not sent again. A
  URL cannot be compared before qBittorrent has downloaded it.
- 🔑 The preview and the result show a magnet link by its name and hash, a
  URL by its host only: the tracker addresses, passkeys and query strings
  of a source are not printed back. A name that could carry a link or
  credentials is not shown. A long host label that mixes in digits is
  masked: this is a heuristic, so a key written as a short or all-letter
  subdomain is shown. The arguments you type stay in your shell history.
- 📨 Each source gets its own add call. `added` means qBittorrent accepted
  it, `sent` that a URL was handed over and not yet downloaded (check
  `torrents list`), `pending` that it is held, `failed` that it was
  refused, with the HTTP status or error type and never the text of the
  answer. A `failed` torrent may still have reached qBittorrent (an add is
  sent again after a cut connection or a 5xx answer): check `torrents list`.
- Exit code is `1` if a source is invalid, a call fails or a torrent is
  refused or left pending, and `2` if every source is already there.

## 📦 Restoring from a `backup export`

`backup restore EXPORT_FILE` additively replays category/tags/trackers
from a previous `backup export` onto torrents **already present** in
the target instance, matched by hash. It never adds a torrent absent
locally -- use `torrents import` for that. It also adds back the
[RSS auto-download rules](#rss-auto-download-rules).

```bash
qbit-ops backup export --output export.json
qbit-ops backup restore export.json                        # dry-run
qbit-ops backup restore export.json --no-dry-run --yes
```

- 🔑 The export holds the raw tracker announce URLs and RSS feed
  addresses, including your personal tracker keys (passkeys): keep it
  like a password.
- 📝 `--output FILE` writes JSON (or JSONL with `--format jsonl`) to
  `FILE`, created `0600` (not [on Windows](INSTALL.md#-on-windows)) and
  replaced atomically; an existing file or symlink at that path is
  replaced, and a failure leaves no partial file. Only the counts and
  the path go to stdout. A table cannot be written to a file, so
  `--format table` with `--output` is refused. A destination that is a
  folder, or whose folder is missing or not writable, is refused before
  any request.
- 🖥️ `backup export --format json` still prints the full export to
  stdout; redirecting it creates the file with your default
  permissions, so prefer `--output` (on Windows, either way the file
  takes its folder's permissions).

- 🧪 Dry-run by default; real execution needs `--no-dry-run` and
  (non-interactively) `--yes`, like every other medium-risk mutation.
- ➕ **Additive only**: an existing category is never overwritten (only
  filled in when currently blank), and an existing tag or tracker is
  never removed -- only missing ones are added.
- 🕳️ A field absent from an older export (e.g. `tags`) means "not
  captured", never "clear this field" -- it produces zero changes, not a
  deletion.
- 🚫 Never creates a torrent: an export entry with no matching hash
  locally is reported as `unmatched`, informational only.
- 🔑 Restored trackers can carry a passkey; only a count is ever shown
  in `--verbose` output or any format, never the raw URL.
- Exit code is non-zero if no export entry matches a local torrent and
  the file holds no RSS rule, or any restore action (category creation,
  category/tag/tracker assignment, RSS rule) fails via the API. The
  summary then reads `INCOMPLETE`, and each failed action is listed below
  it.

### RSS auto-download rules

- 📦 `backup export` keeps every rule as qBittorrent holds it, feed
  addresses included; its summary shows the count only. Rules that cannot
  be read do not stop the export: the file records `"rss_rules": null`,
  the summary shows `unknown`, and a warning on stderr says why.
- ➕ `backup restore` adds a rule whose name is free, spaces around it
  aside, since qBittorrent may drop them as it writes. A rule already
  there is never written: with the same settings it is counted as
  unchanged; with other settings, or under a name that differs only by
  those spaces, it is named in a warning and left out. Settings are
  compared where both rules record them, `torrentParams` as a whole;
  `lastMatch` and `previouslyMatchedEpisodes` are history, not compared,
  and written back with an added rule.
- ⏱️ A rule that appears between the preview and the write is not
  overwritten: identical, it is counted as unchanged; otherwise it is
  reported as a failure.
- ⚠️ The feeds, categories and folders a rule cites are not checked, and
  the feeds themselves are not restored: add them in qBittorrent. With RSS
  auto-downloading on, an enabled rule may start downloading as soon as it
  is written.
- 🔑 A feed address often carries a key. It is in the export (the file, or
  stdout with `--format json`) and nowhere else: the preview,
  `--verbose`, JSON and errors show rule names only, with an address
  inside a name hidden.
- 🕳️ A file without rules restores as before and reads none. One holding
  `null` reports its rules as unknown and restores none. When a file
  records rules and the instance's own cannot be read, nothing is changed
  and the command exits `1`.
- 🕰️ qbit-ops 0.8.0 accepts a file that holds rules and ignores them
  without a word: its `restore` and `diff` cover the rest only.

## 🔀 Comparing two exports

`backup diff BASELINE TARGET` compares two `backup export` files, offline.
It contacts no instance.

```bash
qbit-ops backup diff before.json after.json
qbit-ops backup diff before.json after.json --format json
```

- 🎯 It compares which torrents (by hash) each file holds; for each
  torrent present in both, its active trackers, category and tags (the
  order of tags does not count); and the per-tracker torrent counts.
  Names are not compared, nor are categories that no torrent uses.
- ❓ A category or tags that a file does not record, as in a tracker
  export or an older file, are **unknown** for that torrent: neither
  identical nor changed. When nothing else differs, the report says it
  could not compare everything, and JSON has `summary.identical: null`.
- 🧾 JSON and JSONL carry `category_changes` (`baseline`, `target`; `""`
  is no category) and `tag_changes` (`added`, `removed`), with their
  counts and `category_unknown` / `tags_unknown` under `summary`.
  `changed_torrents` still lists tracker changes only.
- 📡 RSS auto-download rules are compared by name, on the settings both
  files record, history left out. JSON and JSONL carry `rss_rules`
  (`added`, `removed`, and `changed` with the names of the settings that
  differ, never a value) and their counts under `summary`. When one file
  does not record the rules, `rss_rules` is `null`,
  `summary.rss_rules_unknown` is true, and `identical` is `null` if
  nothing else differs. Two files made without rules compare as before.
- 📄 It accepts the JSON file of `backup export` or of a tracker export:
  a UTF-8 (no BOM) object with a `torrents` list; per torrent, when
  present, a `category` string and a `tags` list of strings; a
  `tracker_usage` object when present; and `rss_rules`, when present, an
  object of rules by name or `null`.
- 🚦 Exit code `0` when no difference is found, `2` when the exports
  differ, `1` when a file is missing or not a valid export. A file
  without read permission is refused with `4`.
- 🔑 Tracker identities are shown as `host[:port]` in every format.
  Inside a torrent, category, tag or rule name, an address with a scheme
  (`https://`, `udp://`) or a key written as `passkey:…` is hidden; an
  address without a scheme is hidden only when it carries a key. A key on
  its own is not recognized. `--reveal-sensitive` shows everything raw,
  passkeys included: keep that output like a password.
