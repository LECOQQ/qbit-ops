# 📚 `qbit_core` as a library

`qbit_core` is the reusable half of qbit-ops: it talks to qBittorrent and
never prints, prompts or exits. Another Python project can depend on it
without the CLI, the TUI or the MCP server (see
[docs/ARCHITECTURE.md](ARCHITECTURE.md)).

## 🔖 Version

`qbit_core.__version__` is the installed `qbit-ops` distribution version,
or `0+unknown` when the package metadata is absent (for example a bare
copy of `qbit_core/` on `PYTHONPATH`).

## 🧭 Public surface

The public surface is the names listed in `__all__`: in `qbit_core`
itself and in each module below. Anything else, including every
underscore name, is internal.

| Module | Purpose |
|---|---|
| `qbit_core` | `QbitConfig`, `create_qbit_client`, the error classes, `__version__` |
| `qbit_core.instances` | `QbitInstance`, `instances_from_environment`, `validate_instance_name` |
| `qbit_core.features.transfer` | read and change global speed limits and the alternative mode, give back what was changed (`restore_transfer_settings`) |
| `qbit_core.features.torrents` | select (`build_torrent_filter`, `select_torrents`), search (`search_torrents`), inspect (`inspect_torrent`, `inspect_filtered_torrents`), plan and apply bulk actions (`plan_bulk_torrent_action`, `apply_bulk_torrent_action`), pause and resume by hash, read the declared categories and tags, the listing as answered and one torrent's trackers (`known_categories`, `known_tags`, `read_torrent_items`, `read_torrent_trackers`) |
| `qbit_core.features.trackers` | inspect and export tracker usage (`inspect_tracker`, `export_tracker_state`), match announce URLs against a host (`has_tracker_host`), tell a tracker's health from its endpoint counts (`compute_tracker_aggregate_health`), plan and apply tracker changes (`plan_tracker_*`, `apply_tracker_*`), redact announce URLs |
| `qbit_core.features.undo` | describe what a change alters before applying it (`describe_change`), plan and apply its undo (`plan_undo`, `apply_undo`); the caller keeps the records |
| `qbit_core.features.status` | read a snapshot of the instance (`collect_status_snapshot`), watch it (`watch_status`), render it (`snapshot_to_json_dict`, `snapshot_to_csv_rows`) |
| `qbit_core.features.explain` | explain the state of a torrent or a tracker (`explain_torrent_by_hash`, `explain_torrent`, `explain_tracker`) as findings with their evidence and `next_steps` |
| `qbit_core.features.history` | turn two readings of a library into the amounts sent and received and dated events (`library_reading`, `advance`), keep them in memory (`RecordedHistory`, `record`) and report them (`report_history`, `history_report_to_dict`, `history_report_to_csv`); it keeps no file |
| `qbit_core.qbit.protocols` | the narrow client protocols the functions above are typed against |

`tests/test_qbit_core_public_surface.py` fails when a consumer imports a
name that a module's `__all__` does not declare, and when a declared name
is removed.

No message names a command-line flag. To word a refusal in its own terms,
a caller reads `qbit_core.errors.RefusalCode` in `code` and the values in
`details`. Not every refusal has a code, the value parsers' for one:
their message stands as it is, or the caller adds a sentence to it, as
the command line does with how to create the category a
`CategoryNotFoundError` names. An explanation finding names what to do
next in `next_steps`, for the caller to word in its own terms, and
`next_commands` is left empty.

## 🔒 Stability

- Versions follow the qbit-ops releases (SemVer).
- Before 1.0, a minor release may change the public surface; the
  changelog says so under its breaking-change heading.
- A name leaves `__all__` only in a release that announces it.
- Support claims name exact qBittorrent versions
  ([docs/COMPATIBILITY.md](COMPATIBILITY.md)), never a range.

## ⚡ Example: throttle, then give the settings back

```python
import os

from qbit_core import create_qbit_client
from qbit_core.features.transfer import (
    SpeedLimits,
    TransferChanges,
    read_transfer_settings,
    restore_transfer_settings,
    set_alternative_limits,
    set_alternative_mode,
)
from qbit_core.instances import instances_from_environment

instance = instances_from_environment(os.environ)[0]
client = create_qbit_client(instance.config)

before = read_transfer_settings(client)  # before touching anything
throttle = SpeedLimits(download=1024, upload=1024)
set_alternative_limits(client, throttle)
set_alternative_mode(client, True)
...  # playback happens

result = restore_transfer_settings(
    client,
    before=before,
    written=TransferChanges(alternative_mode=True, alternative_limits=throttle),
)
print(result.alternative_mode, result.alternative_limits, result.errors)
```

`restore_transfer_settings` gives back only what `TransferChanges` names,
and only where the current value is still the one written. The alternative
mode, the global limits and the alternative limits are judged on their own:
a person may switch the mode off and leave the limits. Download and upload
of one pair go together. Each setting gets one `RestoreOutcome`:

| Outcome | Meaning |
|---|---|
| `restored` | the value held before was written back |
| `left: changed since` | the current value is no longer the one written: left alone |
| `unchanged` | not named, or written with the value it already had: never written |
| `failed` | a read or a write failed, `errors` says why: do not count it as given back |

A failed request does not raise, and the other settings are still handled.
In a pair that `written` names, a limit that is not an integer >= 0, there
or in `before`, raises `InvalidInputError` before any request. A failed
write may nevertheless have reached qBittorrent. A value can change between
the read and the write and is then overwritten; below Web API 2.8.14 a mode
change in that window inverts the result. To retry, name only the settings
that `failed`: one already restored reads as changed since.

Limits are **bytes per second**, `0` meaning unlimited. qBittorrent
reports an unlimited limit as a negative number on some paths; it is
normalized to `0`. The Web API reference says KiB/s for the preferences,
but every tested version exchanges bytes/s
([docs/COMPATIBILITY.md](COMPATIBILITY.md)). qBittorrent stores whole
KiB: a written value is rounded down to a multiple of 1024 (a non-zero
value below 1024 becomes 1024). The helper compares after that rounding;
to compare by hand, write whole KiB.

## ⏱️ Request timeout

`create_qbit_client(config, request_timeout=15.0)` applies a timeout in
seconds to every request, so a frozen qBittorrent cannot block a
long-running consumer. The default `None` sets none.

A login that qBittorrent refuses raises `QbitAuthenticationError` (or
`QbitBannedError`), at creation or on an open session. That client sends no
other login: build a new one once the access is corrected.
`is_refused_login(error)` tells this case from a refused request.

## 🖧 Several instances

```text
QBIT_INSTANCES=main,second
QBIT_MAIN_HOST=http://localhost:8080
QBIT_MAIN_USER=admin
QBIT_MAIN_PASSWORD=...
QBIT_SECOND_HOST=...
```

Names are 1 to 32 characters among `a-z`, `0-9`, `-`, `_`; the variable
prefix is the name uppercased with `-` as `_`. Without `QBIT_INSTANCES`,
`QBIT_HOST`, `QBIT_USER` and `QBIT_PASSWORD` give one `default`
instance. A non-blank `QBIT_<NAME>_API_KEY` (`QBIT_API_KEY` for `default`)
replaces the user and password of that instance, and needs qBittorrent 5.2
or newer. `instances_from_environment` takes the mapping as an argument
and reads nothing itself; errors name variables, never their values.

`declared_instances` gives the listed names, `default_instance` the one to
use when none is named (`QBIT_DEFAULT_INSTANCE`, else the first listed), and
`instance_variables` the variables a name is read from. A listed `default`
reads `QBIT_HOST` and its neighbours unless a `QBIT_DEFAULT_*` setting is
there. `is_instance_variable` tells the settings of an instance from the
shared ones.
