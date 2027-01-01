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

The names in this table are the public surface, each imported from the
module of its row. Everything else is internal and may change in any
release: every other module, every underscore name, and the names a
module declares in `__all__` for the commands of qbit-ops without being
listed here.

| Module | Names |
|---|---|
| `qbit_core` | connect (`QbitConfig`, `create_qbit_client`), the errors (`QbitCoreError`, `QbitConnectionError`, `QbitAuthenticationError`, `QbitBannedError`, `InvalidInputError`), the version (`__version__`) |
| `qbit_core.errors` | what a refusal is about (`RefusalCode`) |
| `qbit_core.instances` | read the instances from the environment (`instances_from_environment`, `QbitInstance`, `declared_instances`, `default_instance`, `validate_instance_name`) and tell their variables (`instance_variables`, `InstanceVariables`, `is_instance_variable`) |
| `qbit_core.features.transfer` | read the speeds and the limits (`read_transfer_info`, `TransferInfo`, `read_transfer_settings`, `TransferSettings`), change them (`set_global_limits`, `set_alternative_limits`, `SpeedLimits`, `set_alternative_mode`), give back what was changed (`restore_transfer_settings`, `TransferChanges`, `TransferRestoreResult`, `RestoreOutcome`) |
| `qbit_core.features.torrents` | list (`list_torrent_snapshots`, or `read_torrent_items` as qBittorrent answers), select (`build_torrent_filter`, `select_torrents`), search (`search_torrents`), inspect (`inspect_torrent`, `inspect_filtered_torrents`), read the declared categories and tags (`known_categories`, `known_tags`), plan and apply a bulk action (`plan_bulk_torrent_action`, `TorrentBulkAction`, `BulkTorrentActionPlan`, `apply_bulk_torrent_action`, `PartialDeleteError`), pause and resume by hash (`pause_torrents_by_hash`, `resume_torrents_by_hash`, `BulkHashActionResult`, `HashActionOutcome`, `HashActionStatus`) |
| `qbit_core.features.trackers` | inspect and export tracker usage (`inspect_tracker`, `export_tracker_state`), plan a tracker change (`plan_tracker_addition`, `TrackerAdditionPlan`, `plan_tracker_removal`, `TrackerRemovalPlan`, `plan_tracker_replacement`, `TrackerReplacementPlan`, `plan_tracker_passkey_replacement`, `PasskeyReplacementPlan`, `TrackerMatchMode`, `AmbiguousSourceError`), apply it (`apply_tracker_addition`, `apply_tracker_removal`, `apply_tracker_replacement`, `apply_tracker_passkey_replacement`), redact an announce URL (`redact_tracker_identity`) |
| `qbit_core.features.undo` | describe what a change alters before applying it (`describe_change`, `ChangeRecord`, `RecordedTorrent`, `ValueChange`), plan and apply its undo (`plan_undo`, `UndoPlan`, `apply_undo`, `QbitUndoClient`); the caller keeps the records |
| `qbit_core.features.status` | read a snapshot of the instance (`collect_status_snapshot`, `StatusSnapshot`), watch it (`watch_status`), render it (`snapshot_to_json_dict`, `snapshot_to_csv_rows`) |
| `qbit_core.features.explain` | explain the state of a torrent or a tracker (`explain_torrent_by_hash`, `explain_torrent`, `explain_tracker`, `ExplanationReport`) as findings with their evidence and what to do next (`NextAction`) |
| `qbit_core.features.history` | turn two readings of a library into the amounts sent and received and dated events (`library_reading`, `LibraryReading`, `advance`, `RecorderState`, `Step`), keep them in memory (`RecordedHistory`, `record`) and report them (`report_history`, `HistoryGrouping`, `HistoryReport`, `history_report_to_dict`, `history_report_to_csv`); it keeps no file |
| `qbit_core.qbit.client` | tell an error of qBittorrent from another (`is_qbit_error`), a refused login from a refused request (`is_refused_login`), and a change that may still have been made (`went_unanswered`) |
| `qbit_core.qbit.protocols` | the client the functions above are typed against (`QbitTransferReader`, `QbitTransferSettingsReader`, `QbitTransferSettingsMutator`, `QbitBulkTorrentMutator`, `QbitTrackerMutator`) |
| `qbit_core.shared.inspection` | read the trackers a tracker change is planned from (`select_and_inspect`, `Inspection`) |
| `qbit_core.shared.search` | how a search matches and what it found (`SearchMode`, `SearchResults`) |
| `qbit_core.shared.selection` | which torrents to take (`TorrentFilter`, `Range`, `SelectionRequest`), which were (`Selection`), and what an empty or an ambiguous hash raises (`TorrentSelectorError`, `AmbiguousTorrentHashError`) |
| `qbit_core.shared.torrent_states` | one torrent as listed (`TorrentSnapshot`) |

The public attributes of a listed class are part of it. An attribute may
hold a type that is not listed: read it there, do not import it. Of
`RecorderState`, `RecordedHistory` and `Step`, only the way from one
function to the next is part of it: `RecordedHistory()` starts empty, its
`state` is what `advance` takes, `record` adds the `Step` to it. What else
they hold may change in any release. `library_reading` takes what
`read_torrent_items` returns, not snapshots.

After its first parameter, call a function with the parameters by name:
their order may change.

These serve the commands of qbit-ops alone, and stay internal:

- `not_hardlinked` of `build_torrent_filter` and of `TorrentFilter`;
- `listed` of `plan_bulk_torrent_action` and of `SelectionRequest`;
- `send_while` and `sign_in_timeout` of `create_qbit_client`;
- `target_templated` of `plan_tracker_replacement`;
- `snapshots` of `library_reading`;
- `on_unread` of `explain_tracker`.

`tests/test_qbit_core_public_surface.py` fails when a listed name is no
longer in its module, and when the signature of a listed function holds a
type that is not listed.

No message names a command-line flag. To word a refusal in its own terms,
a caller reads `qbit_core.errors.RefusalCode` in `code` and the values in
`details`. Not every refusal has a code, the value parsers' for one:
their message stands as it is, or the caller adds a sentence to it. An
explanation finding names what to do next in `next_steps`, for the caller
to word in its own terms, and `next_commands` is left empty.

## 🔒 Stability

- Versions follow the qbit-ops releases (SemVer): from 1.0, a listed name
  leaves only in a major release, which announces it. A minor release may
  add an attribute to a listed class, or a value to a listed enumeration:
  expect one you do not know.
- Before 1.0, a minor release may change the public surface; the
  changelog says so under its breaking-change heading.
- Support claims name exact qBittorrent versions
  ([docs/COMPATIBILITY.md](COMPATIBILITY.md)), never a range.

## 🚨 Errors

A value that cannot be used raises `InvalidInputError`, and a source tracker
with several addresses `AmbiguousSourceError`. An empty hash raises a
`TorrentSelectorError`, and so does the start of a hash that several torrents
share, where a function takes one. An unknown hash raises nothing: what the
function returns says so.

A request that fails raises an error that `is_qbit_error` recognises, or a
`QbitCoreError`. An `apply_*` function raises a `RuntimeError` instead, and
its `__cause__` is the error that `is_qbit_error` and `is_refused_login`
read. `apply_undo` and `apply_tracker_passkey_replacement` leave no cause:
its text could hold a key.

`went_unanswered` reads any of them as raised. When it is true, the change
may still have been made: look before sending it again. When it is false,
qBittorrent refused the request or never got it. Any request before it went
through: a change of several torrents, or of two limits, may be half made.
`PartialDeleteError` sorts the torrents of a delete into `removed`, `refused`
and `unconfirmed`.

`pause_torrents_by_hash`, `resume_torrents_by_hash` and
`restore_transfer_settings` do not raise when their change fails: what they
return says so.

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
set_alternative_limits(client, limits=throttle)
set_alternative_mode(client, enabled=True)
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
