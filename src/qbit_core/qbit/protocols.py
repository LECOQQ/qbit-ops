"""The structural surface of a real qBittorrent client, split into
narrow read/mutate protocols composed into `QbitClient`. Destructive
removal gets its own protocol so a consumer restricted to LOW-risk
mutations cannot reach it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "QbitBulkTorrentMutator",
    "QbitClient",
    "QbitTorrentContentReader",
    "QbitTrackerMutator",
    "QbitTransferReader",
    "QbitTransferSettingsMutator",
    "QbitTransferSettingsReader",
]


@runtime_checkable
class QbitTorrentReader(Protocol):
    """Read-only torrent, category and tag introspection."""

    def torrents_info(self) -> Iterable[Any]: ...

    def torrents_trackers(self, torrent_hash: str) -> Iterable[Any]:
        """Return one torrent's tracker endpoints."""
        ...

    def torrents_categories(self) -> Mapping[str, Any]:
        """Return every category currently registered, keyed by name."""
        ...

    def torrents_tags(self) -> Iterable[str]:
        """Return every tag currently declared on the instance, including
        one no torrent carries."""
        ...


@runtime_checkable
class QbitTransferReader(Protocol):
    """Read-only global transfer/instance-statistics introspection."""

    def transfer_info(self) -> Mapping[str, Any]:
        """Return current global download/upload speeds."""
        ...

    def sync_maindata(self, rid: str | int = 0) -> Mapping[str, Any]:
        """Sync snapshot. `rid=0` (the default) returns it in full:
        `server_state`, plus `torrents` keyed by hash. Echoing back a
        nonzero `rid` from a prior call returns what changed since, and
        `torrents_removed` (see
        `qbit_core.features.status.collect_library_delta`)."""
        ...


@runtime_checkable
class QbitPeerReader(Protocol):
    """Read-only introspection of the peers of one torrent."""

    def sync_torrent_peers(self, torrent_hash: str) -> Mapping[str, Any]:
        """Return the connected peers of one torrent, under `peers`."""
        ...


@runtime_checkable
class QbitTransferSettingsReader(Protocol):
    """Read-only speed-limit settings: the alternative-mode flag and the
    global/alternative limits held in the application preferences."""

    def transfer_speed_limits_mode(self) -> Any:
        """Return whether alternative speed limits are active.

        Production returns the string `"1"`/`"0"`; other shapes exist
        across versions, so callers normalize (see
        `qbit_core.features.transfer`).
        """
        ...

    def app_preferences(self) -> Mapping[str, Any]:
        """Return the application preferences; the speed limits are
        `dl_limit`, `up_limit`, `alt_dl_limit` and `alt_up_limit`."""
        ...


@runtime_checkable
class QbitTransferSettingsMutator(Protocol):
    """Speed-limit writes. Declares the mode read as well: a write that
    must not toggle blindly has to see the current mode first. A
    consumer typed `QbitTransferSettingsReader` cannot write."""

    def transfer_speed_limits_mode(self) -> Any: ...

    def transfer_set_speed_limits_mode(
        self, intended_state: bool | None = None
    ) -> None:
        """Enable or disable alternative speed limits. On Web API < 2.8.14
        the library reads the mode then toggles, so a concurrent change
        between the two calls can invert the result."""
        ...

    def app_set_preferences(
        self, prefs: Mapping[str, Any] | None = None
    ) -> None:
        """Merge the given keys into the application preferences."""
        ...


@runtime_checkable
class QbitRssRuleReader(Protocol):
    """Read-only RSS auto-download rule introspection."""

    def rss_rules(self) -> Mapping[str, Any]:
        """Return every rule by name. A rule names its feed addresses,
        which often carry a key."""
        ...


@runtime_checkable
class QbitRssRuleMutator(Protocol):
    """RSS rule writes -- never reachable from the TUI."""

    def rss_set_rule(self, rule_name: str, rule_def: Mapping[str, Any]) -> None:
        """Add the rule, replacing one of the same name."""
        ...


@runtime_checkable
class QbitAppInfoReader(Protocol):
    """Read-only application/Web API version introspection."""

    def app_version(self) -> str: ...

    def app_web_api_version(self) -> str: ...


@runtime_checkable
class QbitDiskSpaceReader(Protocol):
    """Read-only free space introspection."""

    def app_default_save_path(self) -> str: ...

    def app_get_free_space_at_path(self, path: str) -> int:
        """Free bytes under `path`, `-1` when unknown (Web API 2.15.2)."""
        ...


@runtime_checkable
class QbitTorrentMutator(Protocol):
    """LOW-risk torrent state mutations (see `shared.execution.MutationRisk`).

    Excludes `torrents_delete`, the one HIGH-risk exception -- see
    `QbitDestructiveMutator`.
    """

    def torrents_pause(self, torrent_hashes: str | list[str]) -> None: ...

    def torrents_start(self, torrent_hashes: str | list[str]) -> None:
        """Resume the given torrents.

        Named for the method production actually calls, not the
        `torrents_resume` alias -- see
        `qbit_core.features.torrents._call_bulk_torrent_action`.
        """
        ...

    def torrents_reannounce(self, torrent_hashes: str | list[str]) -> None: ...

    def torrents_create_category(self, name: str) -> None: ...

    def torrents_set_category(
        self, torrent_hashes: str | list[str], category: str
    ) -> None:
        """Assign a category to the given torrents (empty string clears it)."""
        ...

    def torrents_add_tags(
        self, torrent_hashes: str | list[str], tags: str | list[str]
    ) -> None: ...

    def torrents_remove_tags(
        self, torrent_hashes: str | list[str], tags: str | list[str]
    ) -> None: ...

    def torrents_set_download_limit(
        self, torrent_hashes: str | list[str], limit: int
    ) -> None:
        """Set the download rate limit for the given torrents, in bytes/s."""
        ...

    def torrents_set_upload_limit(
        self, torrent_hashes: str | list[str], limit: int
    ) -> None:
        """Set the upload rate limit for the given torrents, in bytes/s."""
        ...


@runtime_checkable
class QbitForceStartMutator(Protocol):
    """Only an undo restores the forced state."""

    def torrents_set_force_start(
        self, torrent_hashes: str | list[str], enable: bool
    ) -> None: ...


@runtime_checkable
class QbitTorrentContentReader(Protocol):
    """What judging the files of a delete reads: the library listing and
    one torrent's file list, a per-torrent read."""

    def torrents_info(self) -> Iterable[Any]: ...

    def torrents_files(self, torrent_hash: str) -> Iterable[Any]: ...


@runtime_checkable
class QbitDestructiveMutator(Protocol):
    """Irreversible torrent removal -- deliberately its own protocol.

    Kept out of `QbitTorrentMutator`: a consumer typed against that
    protocol cannot reach this method at all.
    """

    def torrents_delete(
        self, delete_files: bool, torrent_hashes: str | list[str]
    ) -> None:
        """Delete the given torrents, optionally with their files."""
        ...


@runtime_checkable
class QbitBulkTorrentMutator(
    QbitTorrentMutator,
    QbitDestructiveMutator,
    QbitTorrentContentReader,
    Protocol,
):
    """Every action `apply_bulk_torrent_action` can reach, and the reads a
    delete with data judges first; not itself a TUI-safety boundary (see
    `qbit_ops.tui.mutations.Mutations.build_bulk_plan`). Use
    `QbitTorrentMutator` instead wherever a caller itself must stay
    provably restricted to LOW-risk mutations.
    """


@runtime_checkable
class QbitTorrentImportMutator(Protocol):
    """Adding torrents -- never reachable from the TUI."""

    def torrents_add(
        self,
        *,
        urls: list[str] | None = None,
        torrent_files: list[bytes] | None = None,
        save_path: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        is_stopped: bool | None = None,
        use_auto_torrent_management: bool | None = None,
    ) -> str | Mapping[str, Any]:
        """Add the given files or links and return the server's own
        answer: a text on Web API < 2.14, a mapping of counts and
        identifiers after."""
        ...


@runtime_checkable
class QbitTrackerMutator(Protocol):
    """Tracker-list mutations -- the TUI writes them only through the core
    appliers, after a preview and a confirmation."""

    def torrents_add_trackers(
        self, torrent_hash: str, urls: str | list[str]
    ) -> None: ...

    def torrents_remove_trackers(
        self, torrent_hash: str, urls: list[str]
    ) -> None: ...

    def torrents_edit_tracker(
        self, torrent_hash: str, original_url: str, new_url: str
    ) -> None: ...


@runtime_checkable
# The composed Protocols declare disjoint methods, but for `torrents_info`,
# declared twice with one signature.
# nosemgrep: baseclass-attribute-override
class QbitClient(
    QbitTorrentReader,
    QbitTorrentContentReader,
    QbitTransferReader,
    QbitPeerReader,
    QbitTransferSettingsReader,
    QbitTransferSettingsMutator,
    QbitAppInfoReader,
    QbitDiskSpaceReader,
    QbitTorrentMutator,
    QbitForceStartMutator,
    QbitDestructiveMutator,
    QbitTorrentImportMutator,
    QbitTrackerMutator,
    QbitRssRuleReader,
    QbitRssRuleMutator,
    Protocol,
):
    """The full structural surface qbit-ops calls across all commands."""
