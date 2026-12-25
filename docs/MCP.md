---
title: "A read-only MCP server for qBittorrent"
description: "Let an AI agent look at your qBittorrent library and change nothing: a small, read-only MCP server with bounded answers. Experimental."
---

# MCP (experimental)

> **Experimental.** Its tools and their answers may still change from one
> release to the next.

An MCP server exposing a **read-only, bounded** view of a qBittorrent
library, for talking to it through an agent.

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
| `inspect_torrent` | the fields of one torrent, by full infohash |
| `explain_torrent` | why it is in that state, with its evidence and limitations |

## 🔎 Selecting

`find_torrents` and `aggregate_stats` take the same filters, and every
filter given must match:

- `state_group`, `category`, `tag`, `name_contains`, `tracker` (`host[:port]`);
- `ratio_min`, `ratio_max`, `size_min`, `size_max`, `wasted_min`;
- `older_than` (added longer ago), `seeded_for`;
- `stalled` and `unregistered`, which restrict only when `true`.

Sizes and durations are written as on the command line (`"20GB"`, `"30d"`),
and each filter means what the CLI option of the same name means.
`tracker` and `unregistered` read the trackers of each torrent the other
filters keep, so combine them with one of those on a large library.
`find_torrents` also takes `sort` and `descending`, and a sorted row shows
the figure it was sorted by.

When a bound cannot judge a torrent because the server reports no figure,
the torrent is left out and the answer counts it in `unknown_values`.

| You ask | The calls |
|---|---|
| "Which torrents over 20 GB, shared for more than 30 days, have a ratio under 1? And how much is that?" | `find_torrents` with `{"size_min": "20GB", "seeded_for": "30d", "ratio_max": 1}`, then `aggregate_stats` with the same arguments |
| "What takes the most space in my films category?" | `find_torrents` with `{"category": "films", "sort": "size", "descending": true}` |
| "Which torrents of this tracker are no longer registered?" | `find_torrents` with `{"tracker": "tracker.example.org", "unregistered": true}` |

**No tool mutates**, and none is planned here. `pause`, `delete`,
tracker edits and imports are absent by construction rather than
guarded: what a mutation means without a human at the keyboard is a
design question this spike deliberately does not answer.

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
