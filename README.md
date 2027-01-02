<!-- mcp-name: io.github.LECOQQ/qbit-ops -->
<p align="center">
  <img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-logo.png" alt="qbit-ops logo" width="200">
</p>

<h1 align="center">qbit-ops</h1>

<p align="center">
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/v/qbit-ops.svg" alt="PyPI version"></a>
  <a href="https://pepy.tech/projects/qbit-ops"><img src="https://img.shields.io/pepy/dt/qbit-ops?label=downloads" alt="PyPI downloads"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops"><img src="https://img.shields.io/badge/Homebrew-brew%20install-FBB040?logo=homebrew&logoColor=white" alt="Homebrew tap"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/pkgs/container/qbit-ops"><img src="https://img.shields.io/badge/ghcr.io-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white" alt="Container image"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml"><img src="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

<p align="center"><strong>English</strong> · <a href="https://github.com/LECOQQ/qbit-ops/blob/main/README.fr.md">Français</a></p>

🧯 **A tiny qBittorrent CLI and TUI for people who don't want to nuke their
seedbox by accident.**

The power user's toolbox for the jobs you run at 3 a.m.: a tracker moved, a
passkey leaked, a disk is full. Pick the torrents, see what will change, apply.
Nothing to host.

You'd rather not need it. But when something breaks or hundreds of torrents need
changing at once, it's the fire extinguisher you reach for.

![The Overview page of the TUI: a globe turns, the countries of your peers lit by what you send and receive](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-globe-anim.webp)

One tool, two ways in: a **TUI** to watch your library live, and a **command
line** to script it. Both filter the same way, and both show exactly what a
change to your torrents will touch before it touches anything.

| 🖥️ **Watch it live** | ⌨️ **Script it** |
| --- | --- |
| Your traffic on a globe, your disks as a mosaic, a year of seeding, and every action from one menu. | Every change to your torrents as a command, JSON output, stable exit codes: ready for cron, fzf and your status bar. |
| `qbit-ops tui` | `qbit-ops --help` |

> ✨ Featured in [Self-Host Weekly](https://selfh.st/weekly/2026-08-07/) by selfh.st,
> listed on [Up For Grabs](https://up-for-grabs.net/#/filters?tags=qbittorrent)
> and on the [qBittorrent wiki](https://github.com/qbittorrent/qBittorrent/wiki/List-of-unofficial-WebAPI-clients).

## 🚀 Get started

You need a qBittorrent with its Web UI enabled.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew
uv tool install "qbit-ops[tui]"            # anywhere with Python 3.12+
```

No Python and no uv yet? The install script brings both:

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v1.0.0/scripts/install.sh | sh # x-release-please-version
```

Then:

```bash
qbit-ops init      # asks for the address and the login, and tests them
qbit-ops tui       # look around
qbit-ops status    # or stay on the command line
```

Docker, pipx and Windows are in
[Install](https://lecoqq.github.io/qbit-ops/INSTALL/).

## 🎸 Greatest hits

The small dramas of a large library, and how each one can end. A command that
would change something only shows a preview, until you add `--no-dry-run`.

**🔑 The passkey was in the screenshot.** It is also in four hundred torrents.
You type both keys at hidden prompts, and it changes them all in one go.

```bash
qbit-ops trackers replace-passkey
```

![Terminal recording: a passkey replaced on 10 torrents, previewed then applied](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/cli-passkey-anim.webp)

**🚚 Your tracker has moved.** Three hundred torrents have not heard the news.

```bash
qbit-ops trackers replace --source "old.example" \
  --target "https://new.example/announce/{passkey}"
```

**🧹 The disk is full.** And the biggest folder also feeds a torrent you meant
to keep. Its files stay, and the preview estimates the space you get back. Add
`--not-hardlinked` to leave out what is linked elsewhere.

```bash
qbit-ops torrents delete --ratio-min 2 --seeded-for 90d --exclude-tag keep --with-data
```

**🩺 "Stalled", says qBittorrent.** Thank you. Very helpful.

```bash
qbit-ops explain torrent --hash 3f2a1b
```

**↩️ It was the wrong category.** Yesterday, on two hundred torrents.

```bash
qbit-ops undo
```

One page per task, step by step, in the
[recipes](https://lecoqq.github.io/qbit-ops/).

## 🛡️ Safety by default

- 🧪 **Preview first.** Nothing changes until you say so, and what you confirm
  is **exactly** what gets applied.
- 🚫 **No silent "all".** A bulk action needs a selection, `--all` or your yes.
- ❔ **Unknown never matches.** A value qBittorrent did not report never widens
  a selection.
- ↩️ **Undo.** It puts back what a change altered, except a deletion, an added
  torrent, a new passkey, or a tracker change whose address may hold one.
- 🔒 **No secret on screen.** Passkeys and passwords stay hidden in normal
  output.

It is not a daemon and has no rules engine: you select, you look, you apply.
[Why](https://github.com/LECOQQ/qbit-ops/blob/main/PHILOSOPHY.md).

## 🖥️ The TUI

| Torrents | Trackers |
| --- | --- |
| [![The Torrents page: a list with size, state and flow, and the torrent under the cursor](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-torrents.webp)](https://lecoqq.github.io/qbit-ops/tui/) | [![The Trackers page: which tracker does not answer, and how many torrents hang on it](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-trackers.webp)](https://lecoqq.github.io/qbit-ops/tui/) |
| Search that suggests a name when you mistype, filters that add up, and every action from one menu. | Which one is letting you down, and how much hangs on it. |

| Space | History |
| --- | --- |
| [![The Space page: only the torrents nothing else links to are lit, with what deleting them gives back](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-space-light-up.webp)](https://lecoqq.github.io/qbit-ops/tui/) | [![The History page: a calendar of what was sent each day, and the latest changes below](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-history.webp)](https://lecoqq.github.io/qbit-ops/tui/) |
| Your disks as a mosaic. Light up what nothing else uses, select it, and see what deleting it gives back. | A year of seeding, day by day. |

Several qBittorrents? Switch with `o`, or see them all together.
[Take the tour](https://lecoqq.github.io/qbit-ops/tui/).

**Seven themes**, one key: `t`. Midnight, Dusk, Aurora, Catppuccin, Ember,
Graphite, and Paper for daylight.

[![The Overview page split between the seven themes](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-themes.webp)](https://lecoqq.github.io/qbit-ops/THEMES/)

## ⌨️ The command line

Every change the TUI makes to your torrents, a command makes too, with JSON for
your scripts and
[exit codes](https://lecoqq.github.io/qbit-ops/ERRORS_AND_EXIT_CODES/) they can
trust.

```bash
# every night, from cron: tag what no tracker knows any more
qbit-ops torrents tag add gone --unregistered --no-dry-run

# pick by hand with fzf, then preview the change on what you picked
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -

# what nothing uses any more: no hardlink elsewhere, quiet for 90 days
qbit-ops torrents list --not-hardlinked --inactive-for 90d

# a year of seeding, one line per day, for your own charts
qbit-ops report --calendar --format csv > seeding.csv

# in your bar: waybar, tmux, SwiftBar
qbit-ops status --format waybar
```

See [every command](https://lecoqq.github.io/qbit-ops/COMMANDS/).

## 🎯 Filters that add up

Say exactly which torrents you mean, look at the list, then hand the same words
to the change. There are more than forty.

```bash
qbit-ops torrents list   --category films --category series --ratio-min 2 --exclude-tag keep
qbit-ops torrents delete --category films --category series --ratio-min 2 --exclude-tag keep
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

[All of them, with examples](https://lecoqq.github.io/qbit-ops/FILTERS/).

## 🤖 Or let an agent prepare

An experimental MCP server lets an AI client look around, read-only by
default. With `--allow-changes`, it can prepare a pause, a tag or a speed
limit, and applies it once you say yes. No delete, no tracker edit.

<p align="center"><img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/mcp-flow.svg" alt="The AI client talks to qbit-ops-mcp on your machine, which calls the qBittorrent Web API." width="420"></p>

[Connect an agent](https://lecoqq.github.io/qbit-ops/recipes/connect-an-agent/).

## 🧭 How is it different?

| | Best at |
| --- | --- |
| **qbit-ops** | Careful bulk changes and diagnosis, live in a TUI or in your scripts |
| [qui](https://github.com/autobrr/qui) | A web app for qBittorrent, with cross-seeding and automations |
| [qbittorrent-cli](https://github.com/ludviglundgren/qbittorrent-cli) | General control of qBittorrent from a terminal |
| [qbit_manage](https://github.com/StuffAnThings/qbit_manage) | Rules that run on a schedule |
| [qbittools](https://gitlab.com/AlexKM/qbittools) | Single-purpose maintenance commands |

## 📚 More

[Recipes](https://lecoqq.github.io/qbit-ops/) ·
[Tested qBittorrent versions](https://lecoqq.github.io/qbit-ops/COMPATIBILITY/) ·
[Use it as a Python library](https://github.com/LECOQQ/qbit-ops/blob/main/docs/LIBRARY.md) ·
[Contributing](https://github.com/LECOQQ/qbit-ops/blob/main/CONTRIBUTING.md) ·
[Good first issues](https://github.com/LECOQQ/qbit-ops/labels/good%20first%20issue) ·
[Discussions](https://github.com/LECOQQ/qbit-ops/discussions)

⭐ If qbit-ops saved you an evening, a star helps other people find it.

MIT, see [LICENSE](https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE).
