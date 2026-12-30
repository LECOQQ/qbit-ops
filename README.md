<!-- mcp-name: io.github.LECOQQ/qbit-ops -->
<p align="center">
  <img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-logo.png" alt="qbit-ops logo" width="200">
</p>

<h1 align="center">qbit-ops</h1>

<p align="center">
  <a href="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml"><img src="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-3.12-blue.svg" alt="Python"></a>
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/v/qbit-ops.svg" alt="PyPI version"></a>
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/dm/qbit-ops.svg" alt="PyPI downloads"></a>
  <a href="https://pepy.tech/projects/qbit-ops"><img src="https://img.shields.io/pepy/dt/qbit-ops?label=downloads%20total" alt="PyPI total downloads"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops"><img src="https://img.shields.io/badge/Homebrew-brew%20install-FBB040?logo=homebrew&logoColor=white" alt="Homebrew tap"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/LECOQQ/homebrew-qbit-ops/ci.yml?label=tap&logo=homebrew&logoColor=white" alt="Tap CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/pkgs/container/qbit-ops"><img src="https://img.shields.io/badge/ghcr.io-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white" alt="Container image"></a>
</p>

<p align="center"><strong>English</strong> · <a href="https://github.com/LECOQQ/qbit-ops/blob/main/README.fr.md">Français</a></p>

🧯 **A tiny qBittorrent CLI and TUI for people who don't want to nuke their
seedbox by accident.**

Inspect, diagnose and automate qBittorrent at a scale too big to manage by hand - and see exactly what a change will touch before it touches anything.

> ✨ Featured in [Self-Host Weekly](https://selfh.st/weekly/2026-08-07/) by selfh.st,
> and listed on [Up For Grabs](https://up-for-grabs.net/#/filters?tags=qbittorrent).

![qbit-ops TUI demo](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-demo.gif)

<p align="center"><em>A live transfer, a filter, and a bulk pause shown
before it is applied - then abandoned. Nothing moved.</em></p>

- 🧪 **Preview before anything changes.** Every bulk action is a dry run
  first, and the selection you previewed is exactly what `--no-dry-run`
  applies.
- 🧹 **Free space, keep what is shared.** Delete by ratio, seeder count or
  once a tracker drops it; files a kept torrent also uses stay on disk.
- 🩺 **Find out what hurts.** Tracker health across the library, stalled
  torrents, and `explain` to say why a torrent or a tracker is in that
  state.
- 🔀 **Survive a tracker that moved or died.** Rotate a leaked passkey,
  follow a new address, add a backup tracker, retire a dead one - across
  the whole library at once.
- 🖥️ **A TUI when you'd rather look.** A live overview, a search that
  tolerates typos and word order, and filters you draft before applying.
- 🤖 **Script it, or let an agent prepare.** JSON output for scripts, and an
  experimental MCP server: read-only by default, and it asks before a change.

📖 Step by step on the [project site](https://lecoqq.github.io/qbit-ops/):
change a passkey, follow a tracker that moved, free space, change machine.

![Terminal recording: a passkey replaced on 10 torrents, previewed then applied](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/cli-passkey.gif)

<p align="center"><em>A leaked passkey replaced from the command line: both
keys at hidden prompts, a preview, then the confirmed change.</em></p>

## 🚀 Get started

You need a qBittorrent instance with the Web UI enabled.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew, TUI included
uv tool install "qbit-ops[tui]"            # anywhere with Python 3.12+
```

Or:

- **pipx**: `pipx install "qbit-ops[tui]"`
- **Docker** (amd64 and arm64), nothing installed on the host:
  `docker run --rm -it -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD ghcr.io/lecoqq/qbit-ops:latest status`
- **No Python, no uv yet**: the install script brings
  [uv](https://docs.astral.sh/uv/), which brings its own Python:

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh | sh # x-release-please-version
```

The MCP extra, the script's checksum, the image provenance, Compose,
shell completion, upgrading and uninstalling are in
[Install](https://lecoqq.github.io/qbit-ops/INSTALL/).

### 🔌 Connecting

```bash
qbit-ops init
```

It asks for the host, user and password, **tests them before writing**,
and saves to `~/.config/qbit-ops/.env` with mode `0600` (not
[on Windows](https://lecoqq.github.io/qbit-ops/INSTALL/#-on-windows)).
`qbit-ops tui` opens the same form when nothing is configured yet, and
`ctrl+o` reopens it later to point at a different instance without
restarting.

Where there is no terminal - a script, a container - set the three
variables instead, and skip `init` entirely:

```bash
QBIT_HOST=http://192.168.1.10:8080
QBIT_USER=admin
QBIT_PASSWORD=…
```

On qBittorrent 5.2 or newer (Web API 2.14.1), an API key replaces the user
and password: create one in the Web UI options, then set `QBIT_HOST` and
`QBIT_API_KEY` and nothing else. `init` and the TUI form offer it too, and
`doctor` says which method is in use. A key from a file never wins over a
username, password or password command the shell provides. When both are set,
the key wins and `doctor` says the other is ignored. An older qBittorrent
refuses the key and the message points back to `QBIT_USER` and
`QBIT_PASSWORD`.

To run several qBittorrent instances, add each one with
`qbit-ops init --instance seedbox`, then give `--instance seedbox` to a
command; `qbit-ops connection list` names them, and `--instance all` or
`--instance home,seedbox` runs the commands that take it on several at once
([several instances](https://lecoqq.github.io/qbit-ops/COMMANDS/#several-instances)).

A whole file can also be swapped: `QBIT_OPS_ENV_FILE=~/.config/qbit-ops/seedbox.env`
takes precedence over a project-local `.env`, which takes precedence over
the user file. `QBIT_OPS_ENV_FILE` only counts when the shell sets it. Once
the shell exports a non-blank `QBIT_HOST`, `QBIT_USER`, `QBIT_PASSWORD`,
`QBIT_PASSWORD_COMMAND` or `QBIT_API_KEY`, no connection variable is read
from the project-local `.env`, and qbit-ops says so on stderr when the `.env`
of the current directory holds some: export them all, or use
`QBIT_OPS_ENV_FILE`. A project-local
`.env` whose connection variables are all empty (`QBIT_PASSWORD=`) supplies no
connection variable, so the user file applies in full; its display setting
is still used. `qbit-ops doctor` names the file that supplied a value, and
none when the shell supplied them all.

A file's credentials belong to the host that file names. When the shell
exports a `QBIT_HOST` for another instance, neither the user file nor
`QBIT_OPS_ENV_FILE` completes it: export the user and password, or the API
key, with the host. Case of the host name, a trailing slash and credentials
in the address do not make another instance. The scheme and the port do, as
written: `127.0.0.1:8080` and `http://127.0.0.1:8080` are not the same
one. A file without a host takes whatever host the shell gives. An empty host
line, or one that cannot be read, is not a file without a host: when the
shell exports one, that file is left aside.

Then:

```bash
qbit-ops status
qbit-ops doctor
qbit-ops tui
```


## 🎸 Greatest hits

The small dramas of a large library, and how each one can end. A command
that would change something only shows a preview, until you add
`--no-dry-run`.

### 🔑 The passkey was in the screenshot

**It is also in four hundred torrents.**

```bash
qbit-ops trackers replace-passkey
```

You type the old key, then the new one, at hidden prompts, never on the
command line. qbit-ops finds the old one wherever it sits in your tracker
URLs, shows each URL form with the key masked, and changes them all in one
go. A script
[sends both keys on standard input](https://lecoqq.github.io/qbit-ops/recipes/change-passkey/#-from-a-script).

### 🚚 Your tracker has moved

**Three hundred torrents have not heard the news.**

```bash
# it moved
qbit-ops trackers replace --source "old.example" \
  --target "https://new.example/announce/{passkey}"
# it is fading: announce to a second one as well
qbit-ops trackers add-if-present --source "dying.example" \
  --target "https://backup.example/announce"
# it is gone
qbit-ops trackers remove --tracker "dead.example"
```

On a private tracker, write `{passkey}` where your key goes: a hidden prompt
asks for it, and you never type it in the command.

### 🧹 The disk is full

**And the biggest folder also feeds a torrent you meant to keep.**

```bash
qbit-ops torrents delete --ratio-min 2 --seeded-for 90d --exclude-tag keep \
  --with-data
```

```text
Not freed: 4.0 GiB in torrents that keep their files.
Frees 4.0 GiB of 8.0 GiB selected.
Hardlinks are not detected: a file linked elsewhere frees no space.
```

Files that a torrent you keep also uses stay on disk, and the preview says
which, and how much space it expects to free. The selected torrent itself
still goes. Symlinks and a folder mounted twice go unseen too:
[check those first](https://lecoqq.github.io/qbit-ops/recipes/free-space/#-check-two-things-first).
`--not-hardlinked` leaves out the torrents with a hardlink elsewhere.

### 🌱 Ask the swarm

**A hundred people seed one ISO, three seed the other. They do not deserve
the same fate.**

```bash
# the rare ones: look before you touch
qbit-ops torrents list --seeds-max 3 --sort seeds
# the crowded ones: 20 seeders or more reported
qbit-ops torrents delete --seeds-min 20 --seeded-for 90d --with-data
# the ones a tracker has dropped
qbit-ops torrents delete --unregistered
```

The count is what the trackers last reported: a snapshot, not a promise that
the others keep seeding. A torrent with no report matches neither bound.
`--unregistered` takes a torrent only when every enabled tracker answers, in
a known wording, that it is not registered; a tracker that is merely down
does not count.

### 🩺 "Stalled", says qBittorrent

**Thank you. Very helpful.**

```bash
qbit-ops explain torrent --hash 3f2a1b
qbit-ops explain tracker --tracker tracker.example
```

`explain` says why, from what it observed, and invents no cause the evidence
does not support. When a nudge may be enough,
`qbit-ops torrents reannounce --stalled` gives one to every stalled torrent.

### 📡 One tracker is letting you down

**The trick is knowing which, and how much hangs on it.**

```bash
qbit-ops trackers status                              # health, per tracker
qbit-ops torrents pause --tracker-health critical     # pause whatever has no working tracker left
qbit-ops trackers list --verbose                      # what each one carries
```

A torrent with one working tracker left is not `critical`. Thinking of
leaving? The `Excl` column counts the torrents no other tracker carries.

### 🔎 You know you have it

**You type "ubunutu". It finds Ubuntu anyway.**

```bash
qbit-ops torrents search "iso ubunutu desktp"       # typos, word order
qbit-ops torrents pause --hash 3f2a1b               # copy the hash, then act
```

A search only reads, and its ranking never picks a target for you. Rather
tick several by hand?
[`--format lines` feeds `fzf`, and `--hashes-from` takes the answer](https://lecoqq.github.io/qbit-ops/COMMANDS/#a-list-of-hashes---hashes-from).

### ➕ Before it lands in the wrong folder

**Ask where it will go while the answer can still change.**

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' ./debian.torrent --category linux
```

### 🤖 The agent does the legwork

**It prepares. You decide.**

The experimental [MCP server](https://lecoqq.github.io/qbit-ops/MCP/) is
read-only by default. Told that your passkey changed, it hands you the
command to run in your own terminal. Add `--allow-changes`, off until you
do, and it can preview a pause, a tag or a speed limit, then apply it once
you say yes. No delete, no tracker edit. Turn it on only in a client that
shows you the question.

## 🛡️ Safety by default

- 🧪 **Dry-run first.** Nothing changes unless `--no-dry-run` is explicit.
- 🎯 **Hash-based targeting.** Mutations never guess from a fuzzy torrent name.
- 🧊 **Frozen plans.** The previewed selection is the selection that gets applied.
- 🚫 **No silent “all”.** Bulk actions require a hash, `--all`, or an explicit filter.
- ❔ **Unknown is never a match.** A value qBittorrent didn't report never widens a selection.
- 🔒 **Redacted output.** Announce URLs stay redacted in normal output; the tracker host is shown.
- ✅ **Honest results.** qbit-ops reports what was submitted or observed, not what it cannot prove.
- ↩️ **Undo.** `qbit-ops undo` puts back what a change of the CLI, the TUI or the MCP server altered. A deletion can't be undone, and its preview says so.

## 🎯 Target exactly what you mean

Filters compose - repeat one for **or**, mix different ones for **and**,
exclude with `--exclude-*` - and it's the same grammar whether you're
listing or mutating, on the command line or in the TUI.

Full field reference in [Commands](https://lecoqq.github.io/qbit-ops/COMMANDS/).

## 🔍 Watch, explain, script

```bash
qbit-ops status --watch
qbit-ops explain torrent --hash abc123
```

`explain` answers *why* a torrent or tracker is in the state it is, from
observed evidence - never a guess.

Read commands support machine-friendly output where it makes sense:

```bash
qbit-ops torrents list --format json
qbit-ops torrents stats --format json
qbit-ops status --format jsonl
```

## 🧭 How is `qbit-ops` different?

| | [qbit-ops](https://github.com/LECOQQ/qbit-ops) | [qbittorrent-cli](https://github.com/ludviglundgren/qbittorrent-cli) | [qbit_manage](https://github.com/StuffAnThings/qbit_manage) | [qbittools](https://gitlab.com/AlexKM/qbittools) |
| --- | --- | --- | --- | --- |
| Model | Safe operational toolkit | General-purpose qBittorrent CLI | Rules / background management | Task-oriented utilities |
| Interface | CLI + TUI | CLI | Config + scheduler + Web UI | CLI |
| Targeting | Composable selectors | Command / torrent specific | Rule / workflow specific | Command specific |
| Execution | SELECT → INSPECT → PLAN → APPLY | Direct qBittorrent operations | Apply configured rules | Run specialized commands |
| Safety | Dry-run-first, explicit apply | Command-dependent | Rule-driven automation | Command-dependent |
| Automation | Structured JSON + stable exit behavior | CLI / scripting | Scheduled workflows | CLI / scripting |
| Best fit | Safe bulk ops, inspection & scripting | General qBittorrent control from a terminal | Continuous library management | Specialized maintenance tasks |


> `qbit-ops` is deliberately not a daemon or background rules engine: select precisely, inspect the scope, preview the plan, then apply it.

See [PHILOSOPHY.md](https://github.com/LECOQQ/qbit-ops/blob/main/PHILOSOPHY.md) for the reasoning behind that design.

## 🖥️ TUI

The optional Textual interface provides an operational overview, torrent browsing, filters, details, explanations, and previewed low-risk bulk actions.

The overview answers "what is this machine doing" without reading a
number: a live trace of transfer in both directions, per-tracker
activity, and the instance's own counters.

```bash
qbit-ops tui
```

Filters use the same grammar as the CLI, but as a draft: set them
across four panes - Organisation, State, Measures, Trackers - and
nothing moves until you hit Apply, with the footer keeping count of
what's pending, what's invalid, and what actually landed.

| Overview | Torrents |
|---|---|
| ![Overview workspace](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/overview.webp) | ![Torrent table](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/torrents.webp) |

| Search | Filters |
|---|---|
| ![Search tolerating word order](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/search.webp) | ![Filter draft across four panes](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/filters.webp) |

| Details | Preview before Apply |
|---|---|
| ![Details for one torrent, trackers included](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/details.webp) | ![Frozen bulk-action preview](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/preview.webp) |

Press `?` or `F1` inside the TUI to see the available controls; `/` or `,` opens the search.

## 🤖 Agent-ready (experimental)

An MCP server exposes a **bounded** view of your library, so an agent can
explore it conversationally. It is **read-only by default**.

> *"What's the state of my library?"* -> *"Which torrents look
> stalled?"* -> *"Why is this one stalled?"*

<p align="center"><img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/mcp-flow.svg" alt="The AI client talks to qbit-ops-mcp on your machine, which calls the qBittorrent Web API." width="420"></p>

Step by step: [Connect an agent](https://lecoqq.github.io/qbit-ops/recipes/connect-an-agent/).

```bash
uv tool install "qbit-ops[mcp]"
```

Then point an MCP host at the `stdio` entry point - for Claude Desktop,
in its config file:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

It reads the same configuration the CLI does, so if `qbit-ops status`
works, this works.

**Seven tools, none of which changes anything.** Start broad with
`library_summary`, narrow with `find_torrents`, total a selection with
`aggregate_stats` or count its peers with `aggregate_peers`, then settle on
one torrent with `inspect_torrent` or `explain_torrent`. Answers stay small
whatever the library size, so a large one is explored by drilling down
rather than dumped whole.

**A new passkey, or a tracker that moved?** Ask the agent:
`prepare_tracker_change` says how many torrents are concerned and gives
the command to run in your own terminal, where the new passkey is typed at
a hidden prompt, never in the conversation.

**Changes, if you turn them on.** With `"args": ["--allow-changes"]`, the
agent can preview a pause, a start, a reannounce, a tag change or a rate
limit, then apply it once you confirm. No delete, no tracker edit. Enable
it only in a client that shows you the question: the client is what asks,
and it could answer on its own.

> **Experimental and personal.** This is a spike, not a supported
> surface: it may be extended, or removed. See
> [MCP server](https://lecoqq.github.io/qbit-ops/MCP/).

## 🧩 Compatibility

Container integration is tested against a fixed set of exact
qBittorrent releases - evidence for those versions, never a claim for a
range. The matrix is in
[qBittorrent compatibility](https://lecoqq.github.io/qbit-ops/COMPATIBILITY/).

Run `qbit-ops doctor` to compare your instance with the packaged
evidence.

## 🧰 Commands

```bash
qbit-ops --help
qbit-ops --version
qbit-ops version
qbit-ops torrents --help
qbit-ops trackers --help
```

A compact command overview is available in [Commands](https://lecoqq.github.io/qbit-ops/COMMANDS/).

## 📚 Documentation

| Document | Purpose |
| --- | --- |
| [Recipes](https://lecoqq.github.io/qbit-ops/) | One page per task: a new passkey, a tracker that moved, a full disk. |
| [Install](https://lecoqq.github.io/qbit-ops/INSTALL/) | Every way to install, verify and upgrade. |
| [Commands](https://lecoqq.github.io/qbit-ops/COMMANDS/) | Command overview. |
| [Errors and exit codes](https://lecoqq.github.io/qbit-ops/ERRORS_AND_EXIT_CODES/) | Exit codes and what goes to stdout or stderr. |
| [qBittorrent compatibility](https://lecoqq.github.io/qbit-ops/COMPATIBILITY/) | Tested qBittorrent versions. |
| [MCP server](https://lecoqq.github.io/qbit-ops/MCP/) | The experimental MCP server. |
| [docs/LIBRARY.md](https://github.com/LECOQQ/qbit-ops/blob/main/docs/LIBRARY.md) | Using `qbit_core` from another Python project. |
| [docs/ARCHITECTURE.md](https://github.com/LECOQQ/qbit-ops/blob/main/docs/ARCHITECTURE.md) | Layers, dependency rules and the tests that hold them. |
| [docs/DEVELOPMENT.md](https://github.com/LECOQQ/qbit-ops/blob/main/docs/DEVELOPMENT.md) | Test tiers, security scans, release and publishing. |
| [docs/ISSUES.md](https://github.com/LECOQQ/qbit-ops/blob/main/docs/ISSUES.md) | How issues are written and labeled. |
| [CONTRIBUTING.md](https://github.com/LECOQQ/qbit-ops/blob/main/CONTRIBUTING.md) | Setup, rules, agent pull requests and contribution licensing. |

## 🧑‍💻 Development

```bash
git clone https://github.com/LECOQQ/qbit-ops.git
cd qbit-ops
make install
make check-fast
make check
```

See [CONTRIBUTING.md](https://github.com/LECOQQ/qbit-ops/blob/main/CONTRIBUTING.md).

🙋 First contribution? Issues labeled [`good first issue`](https://github.com/LECOQQ/qbit-ops/labels/good%20first%20issue) are the place to start; qbit-ops is also listed on [Up For Grabs](https://up-for-grabs.net/).

⭐ If you found qbit-ops useful, a star would help other people find it.

## 📄 License

MIT - see [LICENSE](https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE).
