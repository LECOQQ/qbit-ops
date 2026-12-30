---
title: "Install qbit-ops with uv, pipx, Homebrew or Docker"
description: "Every way to install qbit-ops, the CLI and TUI for qBittorrent: Homebrew, uv, pipx, Docker, the install script or Windows, then completion and upgrades."
---

# Install

```bash
brew install LECOQQ/qbit-ops/qbit-ops    # or one of the ways below
qbit-ops init                            # connect to your qBittorrent
```

You need a qBittorrent with its Web UI enabled. uv and pipx need Python 3.12
or newer. Then see [Connect](reference/connect.md).

## 🍺 Homebrew

```bash
brew install LECOQQ/qbit-ops/qbit-ops
```

The TUI is included.

## 🐍 uv

```bash
uv tool install qbit-ops            # the command line
uv tool install "qbit-ops[tui]"     # with the TUI
uv tool install "qbit-ops[mcp]"     # with the MCP server, experimental
```

## 📦 pipx

```bash
pipx install qbit-ops
pipx install "qbit-ops[tui]"
pipx install "qbit-ops[mcp]"
```

## 🐳 Docker

For amd64 and arm64, with nothing installed on the host:

```bash
docker run --rm -it \
  -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD \
  ghcr.io/lecoqq/qbit-ops:latest status
```

- Replace `status` with `tui` for the terminal interface.
- With an API key, pass `-e QBIT_HOST -e QBIT_API_KEY`.
- For a long-lived setup, see the
  [Compose example](https://github.com/LECOQQ/qbit-ops/blob/main/docs/examples/docker-compose.yml).

Each release image has a signed build provenance. Check that it was built from
this repository, from the release tag:

```bash
gh attestation verify oci://ghcr.io/lecoqq/qbit-ops:<version> -R LECOQQ/qbit-ops \
  --signer-workflow LECOQQ/qbit-ops/.github/workflows/publish-container.yml \
  --source-ref refs/tags/v<version>
```

An older image carries a branch as its ref: drop `--source-ref` for it.

## 📥 Script

For a machine with none of the above, not even Python. It installs
[uv](https://docs.astral.sh/uv/), then qbit-ops.

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh | sh # x-release-please-version
```

To check it before you run it, a checksum is published beside it:

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh.sha256 # x-release-please-version
```

## 🪟 On Windows

Use [uv](#-uv) or [pipx](#-pipx), then in PowerShell:

```powershell
qbit-ops init
qbit-ops status
```

The script, Homebrew and the Docker commands above do not work as written on
Windows. CI runs part of the tests there; these steps have not been tried on a
real Windows machine.

**Protect your folder.** The settings file,
`%USERPROFILE%\.config\qbit-ops\.env` (or under `XDG_CONFIG_HOME`), holds your
password or API key in plain text.

- Windows has no `0600` mode, and qbit-ops sets no permission on the file.
- With Python 3.12.4 or newer, a `qbit-ops` folder that qbit-ops creates is
  limited to your user and administrators. A folder that exists keeps its
  permissions.
- The same goes for the folder of a `backup export --output` file, which holds
  your passkeys.
- Protect the folder, not the file: the file is replaced at each write.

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
| One instance | it never serves [another host](reference/connect.md#-a-file-belongs-to-its-host) |
| No shell | a program and its arguments: quotes group words, no pipe, `~` or `$HOME` |
| Program | an absolute path or a name on `PATH`, run from your home folder |
| Output | the password alone, in UTF-8, within 30 seconds and 64 KiB |
| Input | closed: the program cannot ask you for a master password |
| Runs | once per process and instance: a status bar runs it at each refresh |

- An exported empty `QBIT_PASSWORD_COMMAND` turns a file's command off.
- A failure names the program, never its arguments or what it printed.
- A command still running when qbit-ops ends is killed, unless a signal
  stopped qbit-ops. What it started is not killed: in a script, end with
  `exec`.
- `qbit-ops init` and the TUI form write the password you type, and say when
  the command still wins.
- In a user file, `${NAME}` is replaced as in any value.

On Windows, a backslash stays as written. Wrap a quoted path in single quotes:
`QBIT_PASSWORD_COMMAND='"C:\Program Files\Vault\vault.exe" read qbit'`. A
program without a drive is not used, and a `.cmd` or `.bat` file is not run
with `& | < > ^ % ! "` in its path or arguments. This has not been tried on a
Windows machine.

## ⌨️ Completion

```bash
qbit-ops --install-completion
```

For bash, zsh, fish and PowerShell. It completes commands, options, fixed
values, and your categories, tags and tracker hosts.

- Your names come from a cache in `~/.cache/qbit-ops/`, filled as you use the
  tool and readable by you only (except on Windows).
- A name with a space or another unusual character is not offered: type it
  between quotes.
- **In PowerShell**, the installation also runs
  `Set-ExecutionPolicy Unrestricted -Scope CurrentUser`. Check that you want
  that first.

## ⬆️ Upgrade

```bash
brew upgrade qbit-ops
uv tool upgrade qbit-ops      # also after the script
pipx upgrade qbit-ops
```

After the script, `uv tool uninstall qbit-ops` removes qbit-ops.
