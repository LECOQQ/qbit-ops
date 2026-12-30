---
title: "Exit codes and error messages, for scripts"
description: "What each qbit-ops exit code means, what goes to stderr, and the structured output to read from a script or a scheduled job."
---

# Errors and exit codes

Fatal command errors are written to **stderr**. Successful or operational reports are written to **stdout**, including JSON/JSONL/CSV output.

| Code | Meaning |
|---:|---|
| 0 | ✅ success or intentional cancellation |
| 1 | ⚠️ warning or handled command failure |
| 2 | ⛔ critical/no-match result, depending on the command |
| 3 | 📡 remote data unavailable for health-style commands |
| 4 | 🚫 invalid qbit-ops usage or configuration |
| 70 | 💥 unexpected internal qbit-ops error |

The health-style commands give these codes their own meanings. Read the structured output too when scripting.

- `status`: `0` healthy, `1` warning, `2` critical, `3` unreachable instance, refused login or unreadable answer, `4` configuration error or rejected option. `--watch` does not report health: it exits `0` on `Ctrl+C`.
- `doctor`: `0` no warning or failed check, `1` a warning, `2` a failed check, a configuration or connection failure included.
- `trackers status`: `0` healthy, `1` warning (a partial read included) or failed command, `2` critical, `3` torrents matched but none of their tracker lists could be read, `4` rejected filter or option, or configuration error.
- `explain`: `0` info, `1` warning, unknown or failed command, `2` critical, `3` nothing to explain (no such torrent, or no observation for the tracker), `4` configuration error.

A command line that does not parse (unknown option or subcommand, missing argument or value, a value the parser rejects such as `--limit abc` or a `--format` name that does not exist) exits `4` on every command, so it never reads as a `2`. A duration, size or rate too large to represent exits `4` too. So does a `--tracker`, `--exclude-tracker`, `--source` or `--target` value that names no readable host (blank, `/x`, `host:abc`, an unclosed IPv6 bracket), before any request and without repeating it; `trackers replace-passkey` still exits `1` on a `{passkey}` template it cannot read. `qbit-ops-mcp`, the MCP server, takes `--allow-changes` alone and exits `4` on any other argument.

With [several instances](COMMANDS.md#several-instances), an `--instance` value that names no instance exits `4` before any request, and so does `all` or a list given to a command that reads one instance, or a change that `connection rename`, `default` or `remove` refuses. `init --instance` exits `1` for an instance that is already set up, unless `--force` is given. The codes of a command that runs [on several instances](#-several-instances) are below.

A value that the command checks itself exits `1`: for example `--state zzz`, `--sort zzz`, `--tracker-health zzz`, `--older-than zzz`, `--size-min zzz`, or an existing format that the command does not offer. `status` and `trackers status` exit `4` for such a value instead.

`--hashes-from` stops before any change. It exits `4` when the list cannot be read (missing or unreadable file, over 16 MiB, not UTF-8, a terminal on standard input or a non-blocking one with nothing ready before the end of the list), `2` when a line matches no torrent, and `1` when the list holds no hash, a line is not a hash or matches several torrents, another selector comes with it, or standard input is asked to also carry a passkey or to apply without `--yes`.

A text filter given an empty or blank text (`--category ''`, `--name-regex ' '`) exits `4` before any request.

`undo` exits `2` when there is no change to undo, no change with the ID, or no recorded value to restore, and `1` when the change cannot be undone or read, was applied to another instance, when the change or its torrents differ after the confirmation from what the preview showed, or `--list` comes with an ID or `--no-dry-run`. A change already undone, or with nothing left to restore, exits `0`.

An answer from qBittorrent that cannot be read is a failed read, never an empty library or a zero rate: a proxy's page in place of a list, a text in place of a version, or a status answer without the fields every version sends. A command that needs the answer exits `1`; `status` exits `3`, and its bar formats print `offline` (below), when it is one they read; `doctor` fails the matching check and exits `2`.

A version that cannot be read stops none of the commands that only show it: `status` shows it as unknown, `backup export` writes `unknown`, `version` reports it as unavailable and exits `0`, and the TUI leaves it out. In the TUI, a page in place of a version is still a failed refresh. With an API key, the connection itself reads the Web API version: when that one cannot be read, the connection fails.

RSS auto-download rules that cannot be read do not stop `backup export`: it exits `0`, records them as unknown and warns on stderr. `backup restore` of a file that records rules needs the instance's own: when they cannot be read, it exits `1` before any change.

`explain torrent` exits `1` when every enabled tracker of the torrent answers that it is not registered and the torrent is seeding (`uploading`, `forcedUP`), downloading (`downloading`, `forcedDL`), stalled (`stalledUP`, `stalledDL`) or fetching its metadata (`metaDL`, `forcedMetaDL`). A torrent that is stopped, queued, being checked or moved, or in error keeps the exit code of that state. `--no-tracker` with `--unregistered` exits `1` before any request.

A command whose reader closes the pipe before the end (`| head`) exits `1` without a message.

## 🧮 Several instances

A configuration fault of any instance named, or a value no instance could take, exits `4` or `1` as it does at one instance, before any change anywhere. A change that names one instance under two names exits `4` before any request (see [Several instances](reference/several-instances.md#-several-at-once)).

- **A read** shows the instances that answered and names each one that did not, then exits `1`. When none answers it exits `1` and shows nothing. Otherwise the codes of one instance apply to the merged result, such as `2` for a filter that matches nothing anywhere.
- **`status`** reports an instance it cannot reach and exits with the highest code among the instances, so one unreachable instance gives `3`.
- **`trackers status`** exits with the highest health code among the instances read, and at least `1` when one was not read.
- **A change** exits `1` when an instance did not answer the preview, a declined confirmation included, or was not applied entirely. That instance receives nothing when it failed at the preview, as when it alone refuses a value; the others still receive their own plan. It exits `2` when nothing matched anywhere, `1` when it cannot ask for a confirmation and `--yes` is missing, and `0` otherwise, a declined confirmation included.

## 📤 Structured output

On a successful machine-readable invocation:

- ✅ stdout contains only valid serialized output;
- ✅ stderr stays empty;
- ✅ no Rich or ANSI decoration is emitted.

On a fatal error:

- ⛔ stdout stays empty;
- ⛔ stderr contains a concise, redacted message;
- ⛔ the process exits non-zero.

A command that fails part-way can still write its result to stdout in `--format json`, then exit non-zero: `torrents delete --with-data` does so when it fails after some torrents are removed, with `status` `incomplete` (see [COMMANDS.md](COMMANDS.md)).

`doctor` is intentionally different: configuration and connection failures are part of its diagnostic report, so they are returned as structured checks on stdout.

`version` follows the same derogation: an unreachable instance is expected there, so the remote versions are reported as `unavailable`/`null` on stdout, stderr stays empty, and the command still exits `0`.

A configuration error exits `4` and reads `Configuration error: …` on every command but `doctor`, `version` and the bar formats of `status` (below), naming the file when one is at fault: a variable that is not set, a file that is not UTF-8 text or cannot be read (a loop of symbolic links and a folder that cannot be searched included), a value or a name that cannot be used. A [password command](INSTALL.md#-a-password-from-a-command) that is refused or gives no password is one too: the message names the variable and the program, never its arguments or what it printed. `status --watch` exits the same way when the configuration breaks while it runs. `tui` does not start on such a fault, except that it opens its connection form when variables are missing or the credentials of a file are left out. A fault found while the TUI runs shows the same message in its banner, and the MCP server answers with the same opening but without the local paths.

- 🔁 Migration: a script that expected `1` from a command other than `status` on a configuration error now receives `4`.

Without `--watch`, `status` writes an unreachable instance or an invalid configuration to stderr. It exits `3` for the first and `4` for the second. Its table does not repeat the message; JSON, JSONL and CSV also carry it as an alert of the report.

`status --format bar`, `waybar` and `xbar` differ: an unreachable instance, a refused login, an unreadable answer or a missing configuration print a fixed `offline` line on stdout, nothing on stderr, and exit `0`, as every health does with these formats. A bar hides or flags the output of a failing command. A rejected option combination and an internal error keep their codes.

`backup diff` exits `0` when it finds no difference and `2` when the two exports differ, category, tags and RSS rules included. A category, tags or rules that an export does not record are not a difference: the report calls them unknown. `backup diff` and `backup restore` exit `1` on a file that is not a valid export, for example not UTF-8, truncated or nested too deeply. `backup export --output` exits `1` without any request when the destination is a folder, or its folder is missing or not writable.

Announce URLs are redacted from ordinary errors and reports; the tracker host is shown as is.

## 🔐 A refused login

Three failures stay distinct. A one-shot command sends one login, and a refused login is not retried: the MCP server sends one for the life of its process (restart it once the access is corrected), `status --watch` one for the whole watch, and the TUI one until the connection is set up again. The same holds for a login refused on an open session, except that `status --watch` then sends one more before it stops. A server that is unreachable, or a session that expired, is still retried once. A web page answering the login, as a proxy's does, is not a refused login: it reads as an unreadable answer, and the next call signs in again. In the CLI and the TUI, a timeout reads differently from a refused connection. While connecting, an unanswered request, or an HTTP error that does not refuse the access, names the `host:port` it tried, without credentials, path or query. On a connection already open, an unanswered request says `the address in QBIT_HOST` instead, which the CLI replaces with the variable of the [instance](#-several-instances) read (`torrents import` and `torrents add` give the type of the error, which does not tell a timeout from a refusal), and an HTTP error is given as its status code, without an address (`status` and the TUI report a `401` or `403` as a refused request). `doctor` carries these sentences in the detail of its JSON, JSONL and CSV output; its table keeps its own message.

With an API key (`QBIT_API_KEY`) there is no login: the command sends one request that proves the key, so "one request" holds for a refusal at start. A key revoked later, on a connection already open, costs the request that finds it refused and one more check, never a login. After a refusal, `status --watch` keeps showing the instance as unavailable and does not try again: relaunch it by hand once the access is corrected. For a password, a session that expired is replaced by a login the library sends itself. The key is refused when qBittorrent answers it `401` or `403` (an authentication error, never a ban, since no login was counted against the address), or when the server is older than qBittorrent 5.2 (Web API 2.14.1) and does not take a key; the message then points to `QBIT_USER` and `QBIT_PASSWORD`. qbit-ops neither displays nor logs the key itself, and masks it in what the server sends back.

- **Wrong credentials** (qBittorrent answers `Fails.` or `401`): authentication error; correct `QBIT_USER` and `QBIT_PASSWORD`.
- **Banned address** (qBittorrent answers `403` to the login): also an authentication error, with the same exit code, and `doctor` fails its authentication check with the same cause. qBittorrent bans an IP address after repeated refused logins and lifts the ban after the duration set in its Web UI options (one hour by default) or when it restarts. Correct the credentials first, then wait or restart; another attempt does not end the ban. A `403` from a reverse proxy in front of qBittorrent reads the same.
- **Unreachable host** (nothing answers): connection error; check `QBIT_HOST`.
