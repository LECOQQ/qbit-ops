# 🏗️ Architecture

qbit-ops ships two packages from one distribution: a reusable core
(`qbit_core`) with no UI dependency, and a thin presentation layer
(`qbit_ops`) built on top of it.

```text
CLI (Typer + Rich) ─┐
MCP (stdio) ────────┼── qbit_core: features ── shared ── qbit ── qbittorrent-api
TUI (Textual) ──────┘
```

`qbit_core` never prints, prompts, or calls `sys.exit`, and a non-UI
Python consumer can depend on it alone. See the module docstring of
`qbit_core/__init__.py` for a minimal usage example, and
[docs/LIBRARY.md](LIBRARY.md) for its public surface and stability policy.

## 📦 Package layout

```text
qbit_core/
├── features/   # user-facing use cases shared by every surface
├── shared/     # SELECT/INSPECT stages, execution policy, torrent model
├── qbit/       # qBittorrent client boundary and payload handling
├── data/       # packaged compatibility evidence
├── config.py   # QbitConfig -- connection settings, no env/dotenv logic
├── instances.py  # named instances resolved from a passed-in mapping
└── errors.py   # QbitCoreError hierarchy

qbit_ops/
├── cli/        # Typer commands, Rich rendering, exit handling
├── mcp/        # bounded tools for an agent, read-only by default
├── tui/        # Textual app: canvas/ draws, state.py reads, mutations.py sends
├── tui_preferences.py  # what the TUI remembers, never a connection value
├── changes_store.py    # the journal of applied changes, read by `undo`
├── history_store.py    # what was sent each day, read by `report`
├── history_schedule.py  # the crontab line that fills it
├── config.py   # .env/environment loading -> qbit_core.config.QbitConfig,
│               # and the changes to the instances of the user file
└── app_services.py  # create_qbit_client() env wrapper + TUI refresh glue
```

## 🔗 Dependency rules

- ⬇️ `qbit_ops/cli/`, `qbit_ops/tui/` and `qbit_ops/mcp/` must go through
  `qbit_core` to reach qBittorrent: `qbit_core.features`, and
  `qbit_core.shared.inspection` for the CLI `trackers` commands. In
  `qbit_ops`, only `app_services.py` calls the client itself.
- ⬇️ `qbit_core.features` may use `qbit_core.shared` and `qbit_core.qbit`.
- 🚫 `qbit_core.shared` does not depend on features or presentation code.
- 🚫 `qbit_core.qbit` does not depend on any `qbit_ops` surface.
- 🚫 No module under `qbit_core/` imports `qbit_ops`, Typer, Rich, or
  Textual, at any nesting.
- 🚫 No surface imports another: `mcp/` reaches a client through
  `app_services`, never through `cli/`.
- 🐢 Textual is imported only when `qbit-ops tui` is invoked, and the MCP
  SDK only by `qbit_ops/mcp/server.py` -- both extras stay optional.

These boundaries are checked by architecture tests
(`tests/test_layering.py`, `tests/test_package_layout.py`,
`tests/test_cli_architecture.py`, `tests/test_qbit_architecture.py`,
`tests/test_qbit_boundary.py`).

## 🧱 One representation per measure

`shared/torrent_states.py`'s `TorrentSnapshot` is the single
representation of a torrent's individual measures -- size, ratio,
transferred bytes, seeding time, added/completed/last-activity dates.
Readers aggregate it (`features/stats.py`) instead of re-reading raw API
objects, so two commands can never disagree about the same torrent.

The "value unknown" markers qBittorrent uses (`-1`, `-2`, and `0` on a
timestamp) are defined once, in `qbit/fields.py`, and imported by both
the filtering layer and the model. A measure a bounded filter treats as
never reported is therefore also absent from the model -- never `0`,
never 1970. `tests/test_selection_predicates.py` asserts that agreement
on the same raw payload. A marker that carries a meaning stays a value:
the share limits keep `-2` (global setting) and `-1` (no limit), and the
queue position keeps `0` (outside the queue).

`tests/test_qbit_architecture.py` refuses a raw read of a measure outside
`qbit_core/qbit/`. Each admitted read is listed there one by one with its
reason: the model itself, the filtering layer (`shared/selection.py`, which
reads optional values), the backup export artifact (size, progress and ratio
as qBittorrent sent them), and the rows the CLI renders from reports already
built from the model. The guard sees readers, `getattr`, `.get`, subscripts
and the raw-only attribute names; it does not see the attribute names a
typed model also declares (`.size`, `.progress`, `.ratio`, `.downloaded`), a
field name held in a variable outside the numeric readers, a reader or a
`.get` first bound to a local name, nor a raw torrent unpacked as a mapping.

## 🛡️ Safety-critical flows

### ✍️ Mutations

Every torrent-facing operation runs the same four stages:

```text
SELECT → INSPECT → PLAN → APPLY
```

| Stage | Owner | Cost |
| --- | --- | --- |
| SELECT | `shared/selection.py` | one `torrents_info()` |
| INSPECT | `shared/inspection.py` | one grouped `torrents_info()`, or one `torrents_trackers()` per selected torrent on an older server |
| PLAN | the operation's own `features/` module | none -- pure |
| APPLY | same module | the mutation calls only |

The grouped listing carries no DHT, PeX or LSD entry, so `backup export` and `torrents inspect` rebuild them from one extra `app_preferences()` request.

Two properties this ordering buys:

- **Bounded cost.** INSPECT only ever runs on what SELECT already
  narrowed down, so even on an older server a filtered command never
  pays one tracker lookup per torrent in the instance. A new
  `torrents_trackers()` call outside `shared/inspection.py` fails the
  test suite unless it is listed there with its reason.
- **No preview/execute drift.** PLAN is read-only and APPLY consumes
  the frozen plan; it never rescans and never silently changes the
  target set. One delete is checked again: with data and filtered on
  hardlinks, it reads the disk again and sends nothing unless it would still
  do what the preview said.

Plans and their change types stay typed per operation. Only SELECT and
INSPECT are shared -- a generic change type would defeat the
per-operation redaction rules that keep full announce URLs out of any
preview, log, or summary.

Around this, `shared/execution.py` decides whether a plan previews,
prompts, applies, or is refused (dry-run by default), and the TUI adds
a refresh after APPLY.

Each change goes out once: `send_once` turns off the client library's
retry, but still lets it renew a refused session. `record_and_apply` sets
it for every plan; adding a torrent and writing the speed settings set it
themselves. All pass `reads=False`: what a change reads is still retried,
once listed in `_CHANGE_NOTHING`.

APPLY goes through `changes_store.record_and_apply`, from `run_mutation`
in the CLI, `tui/mutations.py` and `tui/backup.py` in the TUI and
`mcp/actions.py` in the MCP server. It reads the values the plan alters
(`features/undo.py`) and writes them before the first mutation call, so a
killed process leaves them. After a change that failed, it reads them again
to keep only what was altered. It keeps every value when the change was
interrupted or a call left unanswered, as qBittorrent may still carry it out,
and when the login was refused, as it then reads nothing more. A journal that
cannot be written never stops the change. A reannounce, which alters no value,
leaves no record; neither does `switch_alternative_limits` of the TUI, which
alters no torrent. `undo` builds its plan again after its question, and applies
only a plan equal to the one shown.

A TUI preview runs SELECT again: its plan is built from a complete
`torrents_info()` read taken for it, never from the listing the screen
keeps between refreshes. A read the operator escaped opens nothing, and
neither does one from another client than the one that listed the rows
selected: every reconnection builds a new client, so a preview asked while
reconnecting or after a refused login opens nothing, and APPLY sends
nothing to a client built after the read. On the same client, a preview
asked for or built while the screen is not current (such as after the
connection failed once the read had answered) opens stale and cannot be
applied.

### 🤖 MCP bounds

An MCP tool result lands in the model's context whole -- there is no
`jq` between the two. So `qbit_ops/mcp/tools.py` caps every listing at
`MAX_LIMIT` and defaults to `DEFAULT_LIMIT`, paging with `next_offset`
instead of dropping the rest: a safety invariant, not a preference a
client can raise.

`preview_action` and `apply_action` are registered only when the server is
started with `--allow-changes`; the other tools change nothing. The preview
keeps the frozen plan in the server process and `apply_action` takes its
identifier alone: the plan leaves at its first use, the user is asked
through MCP elicitation, and nothing is sent again after an unknown
outcome.

The SDK runs each tool in a thread, and all of them share one client: a lock
in `server.py` gives it to one call at a time, and a call cancelled while it
waits asks qBittorrent nothing.

### 🌍 The TUI

`qbit-ops tui` opens `qbit_ops/tui/canvas/`, an interface drawn cell by
cell.

```text
canvas/app.py      # the Textual application: timers and workers
canvas/screen.py   # its only widget: sends the cells that changed
canvas/shell.py    # tabs, footer, windows, a lost connection
canvas/pages/      # one module per tab
canvas/windows/    # what opens above a page
canvas/globe.py    # the globe; camera.py turns it, flow.py lights it
canvas/frame.py    # the grid of cells everything draws into
canvas/palettes.py # the themes
```

- Only `app.py` and `screen.py` know Textual. A page draws into a `Frame`
  from the state, so a test reads an image without a terminal.
- A page tells how long its image holds (`pace()`), and nothing is drawn
  before.
- Text from the server goes through `formatting.visible` before it is
  drawn.
- After each refresh, and only if the page on screen shows them, the peers
  of the 24 busiest torrents are read, one call each; no call starts after
  1.5 seconds. `qbit_core.features.peers`, which `qbit-ops peers` and the
  MCP tool read too, keeps no address: a peer is reduced as it is read to its
  country, client software, source and rates.
- `tui/state.py` holds the state and the reads, and sends no change.
  `tui/mutations.py` plans and sends every change, `tui/backup.py` writes a
  backup and restores one. The controller lends them its client for one piece
  of work at a time (`remote_operation`), never to a page or a window.
- `tui/data.py` holds what is read besides the library, each datum known,
  not read yet or unreadable, from the function the matching command uses.
  Trackers are read every 4 minutes, one call per torrent on a server that
  lists none with the library, free space every 5 minutes, and at the refresh
  that finds a path new in use. The undo journal, the space by path and the
  history file cost no call.
- A read still under way on quit runs on a thread that does not hold the
  process back.
- `canvas/data/` is the map, built by `scripts/build_world_map.py` from
  Natural Earth, which is in the public domain.

### 🧵 TUI workers

Blocking qBittorrent calls run outside Textual's event loop. Refreshes and mutations share one coordination boundary to avoid overlapping remote operations and stale UI updates.

A periodic refresh keeps the library of its own connection and follows it
through `sync_maindata` deltas, so an unchanged library is not transferred
again. That kept list is for display only. The TUI reads it whole again
with `torrents_info()`:

- on the first refresh, and after a failed refresh or a reconnection, which
  drop it;
- when qBittorrent answers with a `full_update`, as it does when another
  client shares the session (every client of one API key does);
- after a mutation made from the TUI, except one added torrent, which the next
  delta brings;
- when a delta does not have the expected shape;
- every 60 seconds (`LIBRARY_REREAD_SECONDS`), because a rename, a speed
  limit or an edited tracker list may reach no delta.

A `full_update` is not a substitute for that read: on an existing session
qBittorrent answers it from its own snapshot, with the same gaps.

`status --watch` keeps a list of the same kind on its own client but shows
counts, states, speeds and the session's wasted total only, so that snapshot
is enough: it takes a `full_update` as the library. Every 60 seconds it asks for a full answer
(`rid=0`), because a removal can be lost on a shared session. A full answer
it did not ask for means the server no longer holds this client's cursor,
because another client uses the session or because the session is new (a
new login after a 403). Every answer may then be a full
one, heavier than `torrents_info()` since it also lists trackers, categories
and tags, so the cycles until the next of those requests read
`torrents_info()` alone. A delta of the wrong shape is replaced by that read
too. With an interval of 60 seconds or more, every cycle would ask for a full
answer: the watch then reads `torrents_info()` alone, and the wasted total,
which only `sync/maindata` serves, is unavailable there. A one-shot `status`
takes that one full answer to have it.

The watch reads the free space every 5 minutes, as the TUI does: a call per
path in use. A path new in use is read at once, one shown without a figure
after 60 seconds. Before Web API 2.15.2 the only figure comes with `sync/maindata`, at
every cycle.

The client library asks for the version of the Web API before many of its
calls. `create_qbit_client` keeps the answer until a new login, a request sent
again, another application version or 60 seconds, whichever comes first. The
TUI asks both versions again every 60 seconds too: a server updated between
two refreshes breaks no request.

That library also builds an object of its own from each answer, which takes
longer than reading it. The commands, the TUI and the MCP server do without:
`app_services.create_qbit_client` has its client hand over the dictionaries
and lists qBittorrent sent. A client taken from `qbit_core` gives the objects,
which a program may read by attribute. The core works with both, since it
reads a field by its key.

### 🧪 Compatibility evidence

Exact qBittorrent test evidence is packaged in:

```text
qbit_core/data/qbittorrent-matrix.toml
```

Both the Docker matrix and `qbit-ops doctor` read the same source.

## 📚 More detail

- [Compatibility](COMPATIBILITY.md)
- [Errors and exit codes](ERRORS_AND_EXIT_CODES.md)
- [MCP](MCP.md)
- [Contributing](../CONTRIBUTING.md)
