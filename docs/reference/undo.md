---
title: "Undo a change to your torrents"
description: "Put back what a change altered, from the record qbit-ops keeps: what can be undone, what cannot, and where the record is stored."
translation: fr/reference/annuler/
---

# Undo

```bash
qbit-ops undo --list              # the recorded changes, latest first
qbit-ops undo                     # preview what the latest one gets back
qbit-ops undo --no-dry-run        # put it back, after a confirmation
qbit-ops undo 3f9c1a2b            # preview a change by its ID
```

![Four steps in a row: filter, preview, apply, undo. Nothing changes during the first two. Undo puts back category, tags, limits and pause. It cannot put back a deletion, an addition or a new passkey.](../assets/change-flow.svg)

A change is a preview until `--no-dry-run`, and a riskier one then asks you to
confirm.

Every change to a torrent applied by the CLI, the TUI or the MCP server is
recorded. Changes made with another client are not, and neither are a
reannounce and the alternative speed limits.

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
- When an undo fails part way, run it again to finish. A change is undone once.
- After you change the instance's address, `user@` included, `undo` refuses its
  earlier changes. [The same address written another
  way](connect.md#-a-file-belongs-to-its-host) stays the same instance.
- [Exit codes](../ERRORS_AND_EXIT_CODES.md#-other-commands).

## 🗂️ The record

One file per change, readable only by you, in
`$XDG_STATE_HOME/qbit-ops/changes/` (`~/.local/state` by default): the latest
200 changes, 16 MiB at most.

It holds torrent names, categories, tags, limits and keyless tracker
addresses, but no password and no instance address. A torrent name that holds
an announce address, or a key after its own name such as `passkey:`, reads
`<redacted>`; a key on its own is not recognized. A very large change may drop
names or not be recorded: the confirmation warns you. A record that cannot be
written is reported, and the change still applies.
