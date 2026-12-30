---
title: "Undo a change to your torrents"
description: "Put back what a change altered, from the record qbit-ops keeps: what can be undone, what cannot, and where the record is stored."
---

# Undo

```bash
qbit-ops undo --list              # the recorded changes, latest first
qbit-ops undo                     # preview what the latest one gets back
qbit-ops undo --no-dry-run        # put it back, after a confirmation
qbit-ops undo 3f9c1a2b            # preview a change by its ID
```

![Four steps in a row: filter, preview, apply, undo. Nothing changes during the first two. Undo puts back category, tags, limits, trackers and pause. It cannot put back a deletion or a new passkey.](../assets/change-flow.svg)

A change is a preview until `--no-dry-run`, and a riskier one then asks you to
confirm. Undo puts most changes back, but not all: the table below says which.

Every change applied by the CLI, the TUI or the MCP server is recorded.
Changes made with another client are not, and neither is a reannounce.

## ↩️ What comes back

| Comes back | Does not |
| --- | --- |
| Paused, started or forced | A deletion |
| Category and tags | Added or imported torrents |
| Speed limits per torrent | A passkey rotation |
| Added, removed or replaced trackers, restores included | An undo |

Categories and download rules that a restore creates stay, as does a category
made by `category set --create`. Restoring a category may move files.

A tracker URL is recorded only when it is a bare announce address
(`https://host/announce`, `udp://host:port`). **Any other URL may hold a
passkey: it is not written, and `undo` does not restore it.** The preview says
so.

## 🧷 How undo decides

- Without an ID, `undo` takes the latest change of this instance not yet
  undone. When that one cannot be undone, it says why and stops.
- A value changed since is left alone and named.
- After the confirmation, `undo` reads again: if anything differs from the
  preview, it restores nothing.
- A change that did not finish (killed, or with no answer from qBittorrent)
  may not have been made. `undo` warns before restoring it.
- A change that failed part way can be undone again to finish.
- Changing the instance's address or user hides its earlier changes.
- `--verbose` or `--format json` names each value to restore.
- Exit code `0` for a preview or an undo, or nothing left to restore; `1` when
  it cannot be undone or fails; `2` when there is no such change.

## 🗂️ The record

One file per change, readable only by you, in
`$XDG_STATE_HOME/qbit-ops/changes/` (`~/.local/state` by default): the latest
200 changes, 16 MiB at most.

It holds torrent names, categories, tags, limits and keyless tracker
addresses, but no password and no instance address. What reads as an address
or a `passkey:` key inside a name is left out; a key on its own is not
recognized. A very large change may drop names or not be recorded: the
confirmation warns you. A record that cannot be written is reported, and the
change still applies.
