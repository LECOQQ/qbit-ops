---
title: "Connect qbit-ops to qBittorrent: settings, files and precedence"
description: "Set up the connection with qbit-ops init or environment variables, see which source wins, and what init writes to the settings file."
translation: fr/reference/connexion/
---

# Connect

```bash
qbit-ops init      # asks, tests, writes the settings file
qbit-ops status    # reads your library
```

`init` asks for the host, then an API key (qBittorrent 5.2 or newer); leave it
empty for a user and password. `qbit-ops doctor` checks the result.

## 🧭 Where the settings come from

The first source wins:

| Order | Source |
| --- | --- |
| 1 | variables your shell exports |
| 2 | `.env` in the current folder, for the connection settings only |
| 3 | `~/.config/qbit-ops/.env`, or `$XDG_CONFIG_HOME/qbit-ops/.env` |

- `QBIT_OPS_ENV_FILE`, set in the shell, replaces 2 and 3 with the file you
  name.
- Between the two files, `QBIT_HOST`, `QBIT_USER`, `QBIT_PASSWORD` and
  `QBIT_API_KEY` come from one: the first that sets any of them. A folder's
  `.env` cannot change the host alone and receive your password.
- What your shell exports wins variable by variable: an exported
  `QBIT_PASSWORD` goes with the host and user of your user file. Once the shell
  exports one of the four, the current folder's `.env` gives none.
- `XDG_CONFIG_HOME` counts when it holds an absolute path, once a leading `~`
  is expanded.

| Setting | For |
| --- | --- |
| `QBIT_HOST` | the address of the Web UI |
| `QBIT_API_KEY` | an API key, used instead of a user and password |
| `QBIT_USER`, `QBIT_PASSWORD` | the login |
| `QBIT_PASSWORD_COMMAND` | [a password from a command](#-a-password-from-a-command) |
| `QBIT_PATH_MAP` | [where the files are](deleting-and-space.md#-where-the-files-are) |
| `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` | a proxy |
| `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` | your certificate authority |
| `QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE` | turns the certificate check off |

More than one qBittorrent: [Several instances](several-instances.md).

## 🔑 A password from a command

`QBIT_PASSWORD_COMMAND` prints the password, so no file has to keep it. Set it
in the shell or in your user file:

```ini
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD_COMMAND=secret-tool lookup service qbittorrent
```

| Rule | Detail |
| --- | --- |
| Order | `QBIT_PASSWORD` of the shell, then the command, then `QBIT_PASSWORD` of a file |
| Current folder | a `.env` there that sets it is refused, and nothing runs |
| API key | the command is not run |
| Set in the shell | counts as a password: the current folder's `.env` gives no connection setting, and a file's API key is left out |
| One instance | it never serves [another host](#-a-file-belongs-to-its-host) |
| No shell | a program and its arguments: quotes group words, no pipe, `~` or `$HOME` |
| Program | an absolute path or a name on `PATH`, run from your home folder |
| Output | the password alone, in UTF-8, within 30 seconds and 64 KiB |
| Input | closed: the program cannot ask you for a master password |
| Runs | once per process and instance: a status bar runs it at each refresh |

- An exported empty `QBIT_PASSWORD_COMMAND` turns a file's command off.
- A failure names the program, never its arguments or what it printed.
- A command still running when qbit-ops ends is killed, after Ctrl-C too. It
  survives when `SIGHUP` stops qbit-ops, or `SIGTERM` except in the MCP
  server. What it started is not killed: in a script, end with `exec`.
- `qbit-ops init` and the TUI form write the password you type, and say when
  the command still wins.

On Windows, a backslash stays as written. Quote a path with spaces, and wrap the
whole value in single quotes:
`QBIT_PASSWORD_COMMAND='"C:\Program Files\Vault\vault.exe" read qbit'`. A
program without a drive is not used, and a `.cmd` or `.bat` file is not run
with `& | < > ^ % ! "` in its path or arguments. This has not been tried on a
Windows machine.

## 🔒 A file belongs to its host

When your shell exports a `QBIT_HOST` and a file names another one, nothing of
that file is used: not the login, the key, the proxy or the certificate
settings. qbit-ops names on stderr the settings it left out, never a value.

- The scheme and the port count, as written: `127.0.0.1:8080` and
  `http://127.0.0.1:8080` are not the same instance.
- A file with an empty or unreadable `QBIT_HOST` line is left out too.
- A file that names no host is used.
- To keep a proxy or a certificate of the file, export it too, or give the
  other instance its own file with `QBIT_OPS_ENV_FILE` and unset `QBIT_HOST`.

## 💾 What `init` writes

The file is readable by you only (`0600`), except
[on Windows](../INSTALL.md#-on-windows). It holds your password or API key in
plain text.

- An existing file stops the command. `init --force` replaces its connection
  lines.
- The other lines (proxy, certificate, comments) stay when the file names the
  same instance or none. They are removed when it names another, or when its
  `QBIT_HOST` is empty or unreadable. The save says how many went.
- A line that cannot be read is removed, except in a file named by
  `QBIT_OPS_ENV_FILE`, which `init --force` leaves as it is.
- A failed test is reported, and you can still save.
- It names the `.env` or the exported variable that would win over the file.
- When your shell exports a `QBIT_HOST` for another instance than the one you
  type, nothing is tested or written: unset it.
- It needs a terminal. A script exports `QBIT_HOST`, `QBIT_USER` and
  `QBIT_PASSWORD` instead; there is no `--password` option.

<a id="the-tui"></a>

## 🖥️ In the TUI

`qbit-ops tui` shows the same form when qbit-ops is not configured yet,
writes through the same path, then opens on the library. `ctrl+o`
reopens that form at any point to point the running TUI at a different
instance, with no restart needed.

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
The setup form has a masked key field; it never shows or prefills a saved key.
