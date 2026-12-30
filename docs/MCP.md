---
title: "An MCP server for qBittorrent, read-only by default"
description: "Let an AI agent look at your qBittorrent library, and change it only with your approval: a small MCP server with bounded answers. Experimental."
---

# MCP (experimental)

> **Experimental.** Its tools and their answers may still change from one
> release to the next.

An MCP server exposing a **bounded** view of a qBittorrent library, for
talking to it through an agent. It is **read-only by default**. Started
with [`--allow-changes`](#-changes-off-by-default), it can also apply a few
bulk actions, each one on your approval.

## 🚫 What it is not

It is not the qbit-ops CLI over MCP. The CLI exposes dozens of filter
options on `torrents list` alone; the tools below take the ones that
cover what a library holds and what it shares back. Every parameter is
read by the model at all times, so the rest stays in the CLI.

The reason: an MCP tool result cannot be piped through `jq` or `head` --
it lands in the model's context whole. Listing a large library would
spend the agent's whole budget before it has a question. So the surface
is built around drill-down:

    library_summary  ->  find_torrents  ->  inspect_torrent
                                        ->  explain_torrent

Each step returns enough to choose the next one.

## 🧰 Tools

| Tool | Answers |
|---|---|
| `library_summary` | counts, health and alerts, in fixed size |
| `find_torrents` | the torrents matching the filters, sorted on request, one page at a time |
| `aggregate_stats` | totals over the same filters, so nobody adds bytes by hand |
| `aggregate_peers` | the peers of the torrents exchanging data, counted by country, client or source |
| `inspect_torrent` | the fields of one torrent, by full infohash |
| `explain_torrent` | why it is in that state, with its evidence and limitations |
| `prepare_tracker_change` | the command for a new passkey, or for a tracker that moved |

None of these changes anything. With `--allow-changes`, two more are
offered: `preview_action` and `apply_action`.

`aggregate_peers` keeps no peer address or port: a peer connected on three
torrents counts as three peers. A client name is written by the peer: one
that is not of the form in [Peers](reference/status-and-reports.md#-peers) counts as
unknown.

## 🔑 A new passkey, a tracker that moved

Tell the agent that your passkey changed, or that a tracker moved.
`prepare_tracker_change` answers how many torrents announce to that host,
names a few of them, and gives the `qbit-ops` command to **run in your own
terminal**. That command previews, `--no-dry-run` applies it, and the new
passkey is typed there at a hidden prompt.

| You say | The call | The command you get |
|---|---|---|
| "My passkey on tracker.example.org changed" | `{"tracker": "tracker.example.org"}` | `qbit-ops trackers replace-passkey --tracker "https://tracker.example.org/announce/{passkey}"` |
| "old.example.org moved to new.example.org" | `{"tracker": "old.example.org", "new_host": "new.example.org"}` | `qbit-ops trackers replace --source old.example.org --target "https://new.example.org/announce/{passkey}"` |

The address of a moved tracker is a guess: replace it with the one the
tracker gives, keeping `{passkey}` where the key goes. When the current
addresses have no single shape, the passkey command asks for the old and
the new key instead. With several instances configured, every command the
server suggests names the one it reads with `--instance`.

The tool has no input for a passkey: it takes bare hosts in ASCII (the
`xn--` form of an internationalized name), refuses anything else without
repeating it, and puts no announce address in its answer.
Never paste a passkey or an announce address in the conversation: the agent
does not need it.

## 🔎 Selecting

`find_torrents`, `aggregate_stats` and `aggregate_peers` take the same
filters, and every filter given must match:

- `state_group`, `category`, `tag`, `name_contains`, `tracker` (`host[:port]`:
  the port counts when the announce address writes one);
- `ratio_min`, `ratio_max`, `size_min`, `size_max`, `wasted_min`;
- `older_than` (added longer ago), `seeded_for`;
- `stalled` and `unregistered`, which restrict only when `true`.

Sizes and durations are written as on the command line (`"20GB"`, `"30d"`),
and each filter means what the CLI option of the same name means. An empty
text is refused, never read as no filter.
`tracker` and `unregistered` read the trackers of each torrent the other
filters keep, so combine them with one of those on a large library.
`find_torrents` also takes `sort` and `descending`, and a sorted row shows
the figure it was sorted by.

When a bound cannot judge a torrent because the server reports no figure,
the torrent is left out and the answer counts it in `unknown_values`. Each
bound counts on its own, before `tracker` and `unregistered`: the figure
can be more than what they would have kept, and it does not say which
torrents.

| You ask | The calls |
|---|---|
| "Which torrents over 20 GB, shared for more than 30 days, have a ratio under 1? And how much is that?" | `find_torrents` with `{"size_min": "20GB", "seeded_for": "30d", "ratio_max": 1}`, then `aggregate_stats` with the same arguments |
| "What takes the most space in my films category?" | `find_torrents` with `{"category": "films", "sort": "size", "descending": true}` |
| "Which torrents of this tracker are no longer registered?" | `find_torrents` with `{"tracker": "tracker.example.org", "unregistered": true}` |

The cap is applied server-side and is not negotiable from the client: a
request for five thousand torrents comes back as one bounded page, and
`next_offset` says where to resume. Every match stays reachable -- depth
is paid in calls, never in context.

A call that cannot be answered comes back as an error that says why: an
unknown state group, an argument the tool does not take (a filter is never
silently dropped), a malformed hash (a full infohash has 40 characters), a hash
no torrent has, a refused login, a configuration or a connection that does not
work. An unexpected failure is answered with the tool name only.
A configuration error carries no local path: `qbit-ops doctor`, on the machine
that runs the server, says what is wrong.

## ✋ Changes, off by default

Without `--allow-changes`, the tools that change something do not exist.
The argument is the only way to turn them on, and any other argument stops
the server.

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

**Enable it only in a client that shows you the question**: the client is
what asks, and it could answer on its own.

1. `preview_action` takes an `action` and the filters of `find_torrents`,
   at least one. Nothing changes. It counts and names some of the torrents
   concerned, and gives a `plan_id`.
2. `apply_action` takes that `plan_id` alone. The server asks you to
   confirm, starting with the action and its share of the library
   (`pause 3 of 4 torrents?`, which shows a filter that keeps everything),
   then the filters and some names. Only a yes applies it, to the torrents
   of the preview.

| `action` | Also takes |
|---|---|
| `pause`, `start`, `reannounce` | nothing |
| `tag_add`, `tag_remove` | `tags`, up to ten, each one the question can show as written |
| `throttle` | `download_limit`, `upload_limit` or both (`"500KB"`, `"unlimited"`) |

Nothing else is offered: no delete, no tracker, category or location
change, no instance setting.

A change applied by the server is recorded like one of the CLI:
`qbit-ops undo`, in your terminal, previews what it would put back
([undoing a change](reference/undo.md)). A reannounce alters
nothing and is not recorded. When the record cannot be written, the change
is applied anyway and the answer says so in `warnings`.

A plan is used once, whatever you answer, waits ten minutes in the server
process, and applies only to the qBittorrent address it was made on. Only
the last few are kept.

A client that cannot ask gets `not_applied` and the equivalent `qbit-ops`
command. That command previews, `--no-dry-run` applies it, and it selects
the torrents again. No command is written for a value that shells read
differently.

After your yes, the answer says `sent`, which means qBittorrent took the
request and does not confirm the change, or `unknown`, when the request
failed after it may have been sent: nothing is sent again after that. Only
a request refused for an expired session, which did nothing, is sent once
more after logging in.

## 🚀 Install and run

The server uses the official
[Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk),
declared as an optional extra so a normal install never pulls it in:

```bash
uv tool install "qbit-ops[mcp]"
pipx install "qbit-ops[mcp]"
```

From a clone, `poetry install -E mcp`.

Then point an MCP host at the `stdio` entry point. For Claude Desktop,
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

It reads the same configuration the CLI does (`.env`, or
`QBIT_HOST` with `QBIT_USER`/`QBIT_PASSWORD` or `QBIT_API_KEY`), so if
`qbit-ops status` works, this works. A warning about ignored variables goes
to stderr, never stdout, which carries the protocol. A refused login is not
retried, and later tool calls answer it without sending anything: restart the
server once the access is corrected. A configuration that cannot be used is
not retried either; an outage or an expired session is retried once. qbit-ops
neither displays nor logs the key or the password itself, and masks the key in
what the server sends back.
