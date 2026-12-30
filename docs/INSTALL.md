---
title: "Install qbit-ops with uv, pipx, Homebrew or Docker"
description: "Every way to install qbit-ops, the CLI and TUI for qBittorrent: PyPI, Homebrew, Docker, Windows or the install script, then completion and upgrades."
---

# Install

Requires Python 3.12+ and a qBittorrent instance with the Web UI enabled.

The short version is in the
[README](https://github.com/LECOQQ/qbit-ops#-get-started); this page
keeps every route in full.

## 🐍 From PyPI

Recommended, with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install qbit-ops
```

Or with pipx:

```bash
pipx install qbit-ops
```

With the optional TUI:

```bash
uv tool install "qbit-ops[tui]"
pipx install "qbit-ops[tui]"
```

With the experimental MCP server, to talk to your library through an
agent:

```bash
uv tool install "qbit-ops[mcp]"
pipx install "qbit-ops[mcp]"
```

## 🪟 On Windows

Windows is supported with Python 3.12 or newer. CI runs on Windows with
Python 3.12: lint and type checks, part of the test suite, writing the
connection file included, and `qbit-ops --help`. The steps below have not
been tried by hand on a real Windows machine.

Install [from PyPI](#-from-pypi), with `uv` or `pipx`, then in
PowerShell:

```powershell
qbit-ops init
qbit-ops status
```

The install script below is a POSIX shell script and Homebrew does not
run on Windows. The Docker commands below are written for a POSIX shell.

`qbit-ops init` and the TUI's first setup save the connection to
`%USERPROFILE%\.config\qbit-ops\.env`, or under `XDG_CONFIG_HOME` when
that variable holds an absolute path, once a leading `~` is expanded. It
holds your password or API key in plain text.
Windows has no file mode `0600`, and qbit-ops sets no permission on the
file: who can read it depends on the permissions of its folder. With
Python 3.12.4 or newer, a `qbit-ops` folder that qbit-ops creates, for
the connection or for the completion cache, is limited to your user and
administrators. A folder that already exists keeps its permissions, and
so does the folder you write a `backup export --output` file to, which
contains your tracker passkeys. To restrict access, protect the folder,
not the file: the file is replaced at each write.

## 📥 With the install script

For a machine with none of the above yet - no `uv`, `pipx`, Homebrew or
Docker, and no Python either. It installs [uv](https://docs.astral.sh/uv/),
which brings its own Python when the system has none recent enough.

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh | sh # x-release-please-version
```

A checksum is published beside the script, if you would rather read it
before running it:

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh.sha256 # x-release-please-version
```

## 🍺 With Homebrew

```bash
brew install LECOQQ/qbit-ops/qbit-ops
```

The tap ships the TUI, so there is no extra to pick. Upgrades follow the
usual `brew upgrade qbit-ops`.

## 🐳 With Docker

Runs the same CLI on amd64 and arm64, with nothing installed on the
host:

```bash
docker run --rm -it \
  -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD \
  ghcr.io/lecoqq/qbit-ops:latest status
```

The TUI needs a TTY, which `-it` already gives you:

```bash
docker run --rm -it \
  -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD \
  ghcr.io/lecoqq/qbit-ops:latest tui
```

With an API key (qBittorrent 5.2 or newer), pass `-e QBIT_HOST -e QBIT_API_KEY`
instead of the user and password.

Each release image carries a signed build provenance. To check that an
image was built from this repository, by the publishing workflow, from
the release tag:

```bash
gh attestation verify oci://ghcr.io/lecoqq/qbit-ops:<version> -R LECOQQ/qbit-ops \
  --signer-workflow LECOQQ/qbit-ops/.github/workflows/publish-container.yml \
  --source-ref refs/tags/v<version>
```

`--signer-workflow` and `--source-ref` keep an attestation produced by
another workflow, or from another ref of the repository, from passing.
Images published before that workflow ran from the tag carry the branch
as their ref: drop `--source-ref` to verify those.

qbit-ops reads hardlinks from the files themselves: mount the download folder
read-only at the path qBittorrent gives it, with
`-v /path/on/host:/downloads:ro`
([where the files are](COMMANDS.md#where-the-files-are)).

For a long-lived setup, see the
[Compose example](https://github.com/LECOQQ/qbit-ops/blob/main/docs/examples/docker-compose.yml).

## 🔌 One file per instance

The variables of a `.env` file belong to the instance its `QBIT_HOST` names.
When the shell exports a `QBIT_HOST` for another instance, nothing of that
file is used, its proxy and certificate settings included: export what the
other instance needs, or give it a file of its own. A `QBIT_HOST` line that
is empty or cannot be read counts the same way. See
[Getting connected](COMMANDS.md#-getting-connected).

One file can also hold [several instances](COMMANDS.md#several-instances),
each with its own host and credentials; `qbit-ops init --instance NAME` adds
one. The rule then holds for each: `QBIT_SEEDBOX_HOST` for `seedbox`.

## 🔑 A password from a command

`QBIT_PASSWORD_COMMAND` holds a command that prints the password, so no file
has to keep it. Set it in the shell, or in the user file:

```ini
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD_COMMAND=secret-tool lookup service qbittorrent
```

- **Never from the current directory.** A `.env` there that sets it is
  refused: qbit-ops names the file and runs nothing.
- **Order.** `QBIT_PASSWORD` of the shell, then the command, then
  `QBIT_PASSWORD` of a file. With an API key the command is not run. An
  exported empty `QBIT_PASSWORD_COMMAND` turns a file's command off.
- **A login of the shell.** Exported and not blank, `QBIT_PASSWORD_COMMAND`
  counts as a password would: no connection variable is read from the `.env`
  of the current directory, and the API key of a file is left out.
- **One instance.** A command kept for a host does not serve another:
  [one file per instance](#-one-file-per-instance).
- **When it runs.** Before connecting, once per qbit-ops process, instance
  and user. A status bar therefore runs it at each refresh, while `tui` and
  the MCP server run it once. After a failure, saving the TUI form runs it
  again; the MCP server must be restarted. `doctor` runs it, as it connects.
  `--help`, shell completion and `init` do not.
- **No shell.** The line is split into a program and its arguments, and
  quotes group words: no pipe, no `~`, no `$HOME` (in the user file, `${NAME}`
  is replaced as in any value). The program is an absolute path or a name on
  `PATH`, its first word holds no `=`, and it runs from your home folder.
- **No input.** Its standard input is closed, so a manager that reads its
  master password there needs another way to unlock.
- **Bounded.** It has 30 seconds and may print 64 KiB. A command still
  running when qbit-ops ends is killed, a status bar that gave up included.
  Only the program itself is killed: what it starts survives, and one that
  holds the output open counts as the 30 seconds running out. The command
  survives when qbit-ops is stopped by `SIGHUP`, or by `SIGTERM` unless it is
  the MCP server. If it is a script, have it `exec` the manager.
- **One line.** It prints the password alone, in UTF-8. The line ending is
  removed and spaces are kept. A failure names the program if it was found,
  never its arguments or what it printed.
- **`init` and the TUI form** write the password you type. They keep the
  command line only when the file's `QBIT_HOST` names the same instance, and
  say when the command still wins: remove its line to use what you typed. They
  also say when they removed it from a file that named no `QBIT_HOST`.

On Windows, a backslash stays as written and only quotes group words. In a
file, wrap a quoted path in single quotes:
`QBIT_PASSWORD_COMMAND='"C:\Program Files\Vault\vault.exe" read qbit'`. A
program path or a `PATH` entry without a drive is not used. `cmd.exe` reads
the path and the arguments of a `.cmd` or `.bat` file again, so such a file is
not run with `& | < > ^ % ! "` or a line end in either. None of this was tried
on a Windows machine.

## ⌨️ Then turn on completion

```bash
qbit-ops --install-completion
```

For bash, zsh, fish or PowerShell. Commands, options, and the options
whose values are a fixed set all complete; an upgrade needs no
reinstall. Your own categories, tags and tracker hosts complete too.
Only names made of letters, digits and `_ - . + : /`, not starting with
`-`, and trackers written as `host[:port]` are offered: type any other
one yourself, between quotes.
They come from a cache that fills as you use the tool. It is one file,
`completion.json`, in `$XDG_CACHE_HOME/qbit-ops/` (`~/.cache/qbit-ops/`
by default), readable by you only (not so [on Windows](#-on-windows)).
An older `.qbit-ops-completion-cache.json` next to a `.env` is no longer
read: delete it by hand. With a `QBIT_HOST` that has a query or a
fragment, although `status` shows the part before it, or that cannot be
shown (`status --format json` prints `the address in QBIT_HOST` instead),
nothing is cached and completion never asks the instance: your
categories, tags and tracker hosts do not complete.

In PowerShell, `--install-completion` also runs
`Set-ExecutionPolicy Unrestricted -Scope CurrentUser`, which relaxes
your user's script execution policy: check that you want that first.

## ⬆️ Upgrading

```bash
uv tool upgrade qbit-ops
pipx upgrade qbit-ops
brew upgrade qbit-ops
```

The install script above installs through `uv tool install`, so
`uv tool upgrade qbit-ops` upgrades it too. To remove what it
installed:

```bash
uv tool uninstall qbit-ops
```
