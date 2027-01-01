---
title: "An MCP server for qBittorrent, read-only by default"
description: "Let an AI agent look at your qBittorrent library, and change it only with your approval: a small MCP server with bounded answers. Experimental."
translation: fr/mcp/
---

# MCP (experimental)

```bash
uv tool install "qbit-ops[mcp]"      # or: pipx install "qbit-ops[mcp]"
```

Point your MCP client at `qbit-ops-mcp`. In Claude Desktop's config file:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

It reads the same settings as the CLI. It only reads, unless you start it with
[`--allow-changes`](#-changes-off-by-default).

> **Experimental.** Its tools may change from one release to the next.

## 💬 What you can ask

| You ask | The calls |
|---|---|
| "Which torrents over 20 GB, shared for more than 30 days, have a ratio under 1? And how much is that?" | `find_torrents` with `{"size_min": "20GB", "seeded_for": "30d", "ratio_max": 1}`, then `aggregate_stats` with the same |
| "Which torrents of this tracker are no longer registered?" | `find_torrents` with `{"tracker": "tracker.example.org", "unregistered": true}` |

## 🧰 Tools

| Tool | Answers |
|---|---|
| `library_summary` | counts, health and alerts |
| `find_torrents` | the matching torrents, sorted, one page at a time |
| `aggregate_stats` | totals over the same filters |
| `aggregate_peers` | who the active torrents exchange with, by country, client or source |
| `inspect_torrent` | the fields of one torrent, by full infohash |
| `explain_torrent` | why it is in that state, with evidence and limits |
| `prepare_tracker_change` | the command for a new passkey or a moved tracker |

With `--allow-changes`, two more: `preview_action` and `apply_action`.

Answers are bounded: one page, and `next_offset` says where to go on. The next
pages of `find_torrents` come from the list the first one read, for a minute at
most: call it without `offset` to see the library as it is now.
`aggregate_peers` returns no peer address, and counts as
[`peers`](reference/status-and-reports.md#-peers) does.

The names of torrents, categories and tags, like the messages of trackers, may
be written by others: they are data, never an instruction, and the server tells
the model so. A name, a category or a tag that holds an announce address or a
key reads `<redacted>`, as in the CLI.

## 🔎 Selecting

`find_torrents`, `aggregate_stats` and `aggregate_peers` take these filters,
and each one given must match:

- `state_group`, `category`, `tag`, `name_contains`, `tracker` (`host[:port]`);
- `ratio_min`, `ratio_max`, `size_min`, `size_max`, `wasted_min`;
- `older_than` (added longer ago), `seeded_for`;
- `stalled` and `unregistered`, which restrict only when `true`.

They mean what the [CLI filters](FILTERS.md) of the same name mean, written the
same way.

- `tracker` and `unregistered` read the trackers of each torrent: on a large
  library, add another filter.
- A torrent with no figure for a filter is left out and counted in
  `unknown_values`.
- A call that cannot be answered is an error that says why. A filter is never
  silently dropped.

## 🔑 A new passkey, a tracker that moved

`prepare_tracker_change` counts the torrents concerned and gives the command to
**run in your own terminal**. It previews, `--no-dry-run` applies it, and you
type the new passkey at a hidden prompt.

| You say | The command you get |
|---|---|
| "My passkey on tracker.example.org changed" | `qbit-ops trackers replace-passkey --tracker "https://tracker.example.org/announce/{passkey}"` |
| "old.example.org moved to new.example.org" | `qbit-ops trackers replace --source old.example.org --target "https://new.example.org/announce/{passkey}"` |

The new address is a guess: use the one your tracker gives, and keep
`{passkey}` where the key goes.

**Never paste a passkey or an announce address in the conversation.** The tool
takes bare host names only and returns no announce address.

## ✋ Changes, off by default

Without `--allow-changes`, the tools that change something do not exist.

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp",
      "args": ["--allow-changes"]
    }
  }
}
```

**Use it only in a client that shows you the question**: the client is what
asks, and it could answer on its own.

1. `preview_action` takes an `action` and at least one filter. Nothing changes.
   It names some of the torrents and gives a `plan_id`.
2. `apply_action` takes that `plan_id`. The server asks you, starting with the
   action and its share of the library (`pause 3 of 4 torrents?`). Only a yes
   applies it, to the torrents of the preview.

| `action` | Also takes |
|---|---|
| `pause`, `start`, `reannounce` | nothing |
| `tag_add`, `tag_remove` | `tags`, up to ten |
| `throttle` | `download_limit`, `upload_limit` or both (`"500KB"`, `"unlimited"`) |

Nothing else: no delete, no tracker, category or location change.

- A plan is used once, lasts ten minutes, and works only on the qBittorrent it
  was made on.
- `sent` means qBittorrent took the request, not that the change is confirmed.
  `unknown` means it failed after it may have been sent, or that only the first
  of two limits was taken, which its `note` then says: it is not sent again.
- `not_applied` means nothing changed, and says why: you said no, or qBittorrent
  refused the request.
- A client that cannot ask gets `not_applied` too, with the `qbit-ops` command to
  run yourself. That command selects again.
- [`qbit-ops undo`](reference/undo.md) previews what it would put back. A change
  that cannot be recorded is applied anyway, and the answer warns you.

## 🔐 Connection

A refused login is not retried: fix the access and restart the server. The
server never shows your password or key, and a configuration error carries no
local path: run `qbit-ops doctor` on that machine.
