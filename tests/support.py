"""Shared test doubles and factories for CLI-level tests."""

import ast
import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.qbit import protocols
from qbit_ops.cli.wording import cli_message
from qbit_ops.config import QbitConfig


class FakeQbitClient:
    """Provide the qBittorrent methods needed by CLI-level tests.

    `self.calls` is a generic, ordered log of every method call (name plus
    positional/keyword args) across the whole fake, used to assert that
    progress instrumentation never adds, removes, or reorders an API call.
    The narrower per-method counters/lists below serve call-site tests
    that only care about one method.
    """

    def __init__(
        self,
        *,
        torrents: list[dict[str, Any]] | None = None,
        trackers_by_hash: dict[str, list[dict[str, Any]]] | None = None,
        tracker_error_hashes: set[str] | None = None,
        include_trackers_supported: bool = False,
        qbittorrent_version: str = "5.0.1",
        api_version: str = "2.9.3",
        download_speed: int = 0,
        upload_speed: int = 0,
        all_time_downloaded: int = 0,
        all_time_uploaded: int = 0,
        global_ratio: str = "-1",
        connected_peers: int = 0,
        session_downloaded: int = 0,
        session_uploaded: int = 0,
        session_wasted: int | None = 0,
        dht_nodes: int = 0,
        download_rate_limit: int = 0,
        upload_rate_limit: int = 0,
        alt_speed_limits: bool = False,
        free_space: int = -1,
        queueing: bool = False,
        connection_status: str = "connected",
        torrents_add_error: Exception | None = None,
        torrents_add_answer: str | Mapping[str, Any] = "Ok.",
        torrents_delete_error: Exception | None = None,
        categories: dict[str, dict[str, Any]] | None = None,
        tags: Iterable[str] | None = None,
        create_category_error: Exception | None = None,
        set_category_error: Exception | None = None,
        add_tags_error: Exception | None = None,
        remove_tags_error: Exception | None = None,
        add_trackers_error: Exception | None = None,
        set_limit_error: Exception | None = None,
        global_limits: tuple[int, int] = (0, 0),
        alt_limits: tuple[int, int] = (10240, 10240),
        transfer_settings_error: Exception | None = None,
        rss_rules: dict[str, Any] | None = None,
        rss_rules_error: Exception | None = None,
        set_rule_error: Exception | None = None,
    ) -> None:
        """Store fake instance data returned to callers.

        `tracker_error_hashes` names torrents whose `torrents_trackers()`
        call raises instead of returning data. `global_ratio` defaults
        to `"-1"` and `free_space` to `-1`, matching what a freshly
        started instance actually reports on every captured version --
        both are markers, not measures, and defaulting them to a real
        number would make the sentinels invisible to every test that
        did not ask for them.

        `include_trackers_supported` mirrors the real split in the
        compatibility matrix (Web API >= 2.11.4 only). Defaults to
        `False` -- the flag is silently ignored and no `"trackers"` key
        is added, matching every test written before this parameter
        existed and keeping their `torrents_trackers_calls` counts
        unchanged. Pass `True` to simulate a capable server instead: a
        `torrents_info(include_trackers=True)` call then embeds each
        torrent's `trackers_by_hash` entry as a `"trackers"` key, and
        `inspect_trackers`/`select_and_inspect` skip the per-torrent
        fallback entirely.
        """
        self.torrents = torrents or []
        self.trackers_by_hash = trackers_by_hash or {}
        self.tracker_error_hashes = tracker_error_hashes or set()
        self.include_trackers_supported = include_trackers_supported
        self.qbittorrent_version = qbittorrent_version
        self.api_version = api_version
        self.download_speed = download_speed
        self.upload_speed = upload_speed
        self.all_time_downloaded = all_time_downloaded
        self.all_time_uploaded = all_time_uploaded
        self.global_ratio = global_ratio
        self.connected_peers = connected_peers
        self.session_downloaded = session_downloaded
        self.session_uploaded = session_uploaded
        self.session_wasted = session_wasted
        self.dht_nodes = dht_nodes
        self.download_rate_limit = download_rate_limit
        self.upload_rate_limit = upload_rate_limit
        self.alt_speed_limits = alt_speed_limits
        self.free_space = free_space
        # `server_state` keys of Web API 2.16.0, absent until a test sets them.
        self.engine_load: dict[str, Any] = {}
        # An exception in either of these is raised by the call that reads it.
        self.default_save_path: str | Exception = "/data"
        self.free_space_at: Mapping[str, int | Exception] = {}
        self.queueing = queueing
        self.connection_status = connection_status
        self.torrents_add_error = torrents_add_error
        self.torrents_add_answer = torrents_add_answer
        self.torrents_delete_error = torrents_delete_error
        self.rules = dict(rss_rules or {})
        self.rss_rules_error = rss_rules_error
        self.set_rule_error = set_rule_error
        self.categories = dict(categories or {})
        self.tags: set[str] = set(tags or ())
        self.create_category_error = create_category_error
        self.set_category_error = set_category_error
        self.add_tags_error = add_tags_error
        self.remove_tags_error = remove_tags_error
        self.add_trackers_error = add_trackers_error
        self.set_limit_error = set_limit_error
        self.preferences: dict[str, Any] = {
            "dl_limit": global_limits[0],
            "up_limit": global_limits[1],
            "alt_dl_limit": alt_limits[0],
            "alt_up_limit": alt_limits[1],
        }
        self.transfer_settings_error = transfer_settings_error
        self.speed_limits_mode_raw: Any = None
        self.speed_limits_mode_writes: list[bool | None] = []
        self.preference_writes: list[dict[str, Any]] = []
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.added_torrent_files: list[list[bytes]] = []
        self.created_categories: list[str] = []
        self.set_categories: list[tuple[str | list[str], str]] = []
        self.added_tags: list[tuple[str | list[str], list[str]]] = []
        self.removed_tags: list[tuple[str | list[str], list[str]]] = []
        self.download_limits: list[tuple[str | list[str], int]] = []
        self.upload_limits: list[tuple[str | list[str], int]] = []
        self.app_version_calls = 0
        self.app_web_api_version_calls = 0
        self.torrents_trackers_calls = 0
        self.torrents_info_calls = 0
        self.transfer_info_calls = 0
        self.sync_maindata_calls = 0
        self._maindata_rid = 0
        self._maindata_last_state: dict[str, Any] | None = None
        self._maindata_last_torrents: dict[str, dict[str, Any]] = {}
        # Set while another client uses the same session.
        self.shared_session = False
        self.paused_hashes: list[str | list[str]] = []
        self.resumed_hashes: list[str | list[str]] = []
        self.started_hashes: list[str | list[str]] = []
        self.reannounced_hashes: list[str | list[str]] = []
        self.deleted_hashes: list[tuple[str | list[str], bool]] = []
        # Peers per hash, as qBittorrent describes one.
        self.peers_by_hash: dict[str, list[dict[str, Any]]] = {}
        self.peers_error: Exception | None = None
        # File names per hash; a hash absent here lists no file.
        self.files_by_hash: dict[str, list[str]] = {}
        self.added_trackers: list[tuple[str, str | list[str]]] = []
        self.removed_trackers: list[tuple[str, list[str]]] = []
        self.edited_trackers: list[tuple[str, str, str]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def app_version(self) -> str:
        self.app_version_calls += 1
        self._record("app_version")
        return self.qbittorrent_version

    def app_web_api_version(self) -> str:
        self.app_web_api_version_calls += 1
        self._record("app_web_api_version")
        return self.api_version

    def transfer_info(self) -> dict[str, Any]:
        self.transfer_info_calls += 1
        self._record("transfer_info")
        return {
            "dl_info_speed": self.download_speed,
            "up_info_speed": self.upload_speed,
            "dl_rate_limit": self.download_rate_limit,
            "up_rate_limit": self.upload_rate_limit,
            "connection_status": self.connection_status,
            "dht_nodes": self.dht_nodes,
            "dl_info_data": self.session_downloaded,
            "up_info_data": self.session_uploaded,
        }

    def transfer_speed_limits_mode(self) -> Any:
        """Return the mode as qBittorrent does ("1"/"0"); a test can set
        `speed_limits_mode_raw` to exercise another shape."""
        self._record("transfer_speed_limits_mode")
        if self.transfer_settings_error is not None:
            raise self.transfer_settings_error
        if self.speed_limits_mode_raw is not None:
            return self.speed_limits_mode_raw
        return "1" if self.alt_speed_limits else "0"

    def transfer_set_speed_limits_mode(
        self, intended_state: bool | None = None
    ) -> None:
        self._record(
            "transfer_set_speed_limits_mode", intended_state=intended_state
        )
        if self.transfer_settings_error is not None:
            raise self.transfer_settings_error
        self.speed_limits_mode_writes.append(intended_state)
        self.alt_speed_limits = (
            not self.alt_speed_limits
            if intended_state is None
            else intended_state
        )

    def app_default_save_path(self) -> str:
        self._record("app_default_save_path")
        if isinstance(self.default_save_path, Exception):
            raise self.default_save_path
        return self.default_save_path

    def app_get_free_space_at_path(self, path: str) -> int:
        self._record("app_get_free_space_at_path", path=path)
        answer = self.free_space_at.get(path, -1)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def app_preferences(self) -> dict[str, Any]:
        self._record("app_preferences")
        if self.transfer_settings_error is not None:
            raise self.transfer_settings_error
        return dict(self.preferences)

    def app_set_preferences(
        self, prefs: Mapping[str, Any] | None = None
    ) -> None:
        self._record("app_set_preferences", prefs=prefs)
        if self.transfer_settings_error is not None:
            raise self.transfer_settings_error
        self.preference_writes.append(dict(prefs or {}))
        self.preferences.update(prefs or {})

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        """Return a fake `sync_maindata()` payload.

        Models the real delta contract: `rid=0` (and the first call
        ever, regardless of `rid`) returns the full `server_state`. Any
        other call returns only the keys whose value changed since the
        previous call -- diffed against this fake's own attributes, so
        a test can mutate one (e.g. `client.connected_peers = 9`) between
        two `sync_maindata()` calls and see only that key in the second
        payload. `self._maindata_rid` increments every call, so a test
        can assert the exact `rid` a caller echoes back.

        A full response (`full_update`, for `rid=0`, any `rid` but the
        last one sent, or any call while `shared_session`) carries
        `torrents` keyed by hash without a `hash` field and, as qBittorrent
        5.2.3 and later, with three announce booleans, then `trackers`
        (each URL of `trackers_by_hash` with its hashes), `categories` and
        `tags`: more than `torrents_info()` sends. Any other carries the
        new torrents, the changed fields of the others and
        `torrents_removed`. Empty keys are omitted.
        """
        self.sync_maindata_calls += 1
        self._record("sync_maindata", rid=rid)
        current = (
            rid == self._maindata_rid and rid != 0 and not self.shared_session
        )
        full_state = {
            "alltime_dl": self.all_time_downloaded,
            "alltime_ul": self.all_time_uploaded,
            "global_ratio": self.global_ratio,
            "total_peer_connections": self.connected_peers,
            "dl_info_data": self.session_downloaded,
            "up_info_data": self.session_uploaded,
            "total_wasted_session": self.session_wasted,
            "dht_nodes": self.dht_nodes,
            "dl_rate_limit": self.download_rate_limit,
            "up_rate_limit": self.upload_rate_limit,
            "use_alt_speed_limits": self.alt_speed_limits,
            "free_space_on_disk": self.free_space,
            "queueing": self.queueing,
            "connection_status": self.connection_status,
            "dl_info_speed": self.download_speed,
            "up_info_speed": self.upload_speed,
            **self.engine_load,
        }
        if self.session_wasted is None:
            del full_state["total_wasted_session"]
        self._maindata_rid += 1
        torrents = {
            torrent["hash"]: {
                key: value for key, value in torrent.items() if key != "hash"
            }
            for torrent in self.torrents
        }
        previous, sent = self._maindata_last_state, self._maindata_last_torrents
        if not current or previous is None:
            payload = dict(full_state)
            changed, removed = torrents, []
        else:
            payload = {
                key: value
                for key, value in full_state.items()
                if previous.get(key) != value
            }
            changed = {}
            for torrent_hash, fields in torrents.items():
                old = sent.get(torrent_hash, {})
                delta = {
                    key: value
                    for key, value in fields.items()
                    if key not in old or old[key] != value
                }
                if delta:
                    changed[torrent_hash] = delta
            removed = [key for key in sent if key not in torrents]
        self._maindata_last_state = full_state
        self._maindata_last_torrents = torrents
        response = {"server_state": payload, "rid": self._maindata_rid}
        if changed:
            response["torrents"] = changed
        if removed:
            response["torrents_removed"] = removed
        if not current or previous is None:
            response["full_update"] = True
            self._complete_full_response(response)
        return response

    def _complete_full_response(self, response: dict[str, Any]) -> None:
        """Add what only a full `sync_maindata` answer carries."""
        trackers: dict[str, list[str]] = {}
        for torrent_hash, entries in self.trackers_by_hash.items():
            for entry in entries:
                trackers.setdefault(entry["url"], []).append(torrent_hash)
        if "torrents" in response:
            response["torrents"] = {
                torrent_hash: {
                    **fields,
                    "has_tracker_warning": False,
                    "has_tracker_error": False,
                    "has_other_announce_error": False,
                }
                for torrent_hash, fields in response["torrents"].items()
            }
        if trackers:
            response["trackers"] = trackers
        if self.categories:
            response["categories"] = dict(self.categories)
        if self.tags:
            response["tags"] = sorted(self.tags)

    def torrents_info(
        self,
        torrent_hashes: list[str] | None = None,
        include_trackers: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Return fake torrents, narrowed upstream when asked.

        Mirrors `qbittorrent-api`: passing hashes filters server-side, so
        a caller that fetches one torrent does not transfer the library.
        Modelled here too, or a test could not tell the two apart.

        `include_trackers` only has an effect when
        `self.include_trackers_supported` -- see `__init__`. Each answer
        is a fresh copy, as over HTTP.
        """
        self.torrents_info_calls += 1
        self._record(
            "torrents_info",
            torrent_hashes=torrent_hashes,
            include_trackers=include_trackers,
        )
        if torrent_hashes is None:
            selected = self.torrents
        else:
            wanted = {value.lower() for value in torrent_hashes}
            selected = [
                torrent
                for torrent in self.torrents
                if str(torrent.get("hash", "")).lower() in wanted
            ]

        if not include_trackers or not self.include_trackers_supported:
            return [dict(torrent) for torrent in selected]

        return [
            {
                **torrent,
                "trackers": self.trackers_by_hash.get(
                    str(torrent.get("hash", "")), []
                ),
            }
            for torrent in selected
        ]

    def torrents_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        """Record a per-torrent tracker call that `status` must avoid."""
        self.torrents_trackers_calls += 1
        self._record("torrents_trackers", torrent_hash)
        if torrent_hash in self.tracker_error_hashes:
            raise RuntimeError(f"tracker lookup failed for {torrent_hash}")
        return self.trackers_by_hash.get(torrent_hash, [])

    def sync_torrent_peers(
        self, torrent_hash: str, rid: str | int = 0
    ) -> dict[str, Any]:
        self._record("sync_torrent_peers", torrent_hash=torrent_hash)
        if self.peers_error is not None:
            raise self.peers_error
        peers = self.peers_by_hash.get(torrent_hash, [])
        return {"peers": {f"{k}": peer for k, peer in enumerate(peers)}}

    def torrents_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        self._record("torrents_files", torrent_hash)
        return [
            {"name": name} for name in self.files_by_hash.get(torrent_hash, [])
        ]

    def torrents_pause(self, torrent_hashes: str | list[str]) -> None:
        self.paused_hashes.append(torrent_hashes)
        self._record("torrents_pause", torrent_hashes)

    def torrents_resume(self, torrent_hashes: str | list[str]) -> None:
        self.resumed_hashes.append(torrent_hashes)
        self._record("torrents_resume", torrent_hashes)

    def torrents_start(self, torrent_hashes: str | list[str]) -> None:
        self.started_hashes.append(torrent_hashes)
        self._record("torrents_start", torrent_hashes)

    def torrents_set_force_start(
        self, torrent_hashes: str | list[str], enable: bool
    ) -> None:
        self._record("torrents_set_force_start", torrent_hashes, enable)

    def torrents_reannounce(self, torrent_hashes: str | list[str]) -> None:
        self.reannounced_hashes.append(torrent_hashes)
        self._record("torrents_reannounce", torrent_hashes)

    def torrents_delete(
        self, delete_files: bool, torrent_hashes: str | list[str]
    ) -> None:
        self._record(
            "torrents_delete",
            delete_files=delete_files,
            torrent_hashes=torrent_hashes,
        )
        if self.torrents_delete_error is not None:
            raise self.torrents_delete_error
        self.deleted_hashes.append((torrent_hashes, delete_files))

    def torrents_add_trackers(
        self, torrent_hash: str, urls: str | list[str]
    ) -> None:
        self._record("torrents_add_trackers", torrent_hash, urls)
        _encode_as_the_library(*([urls] if isinstance(urls, str) else urls))
        if self.add_trackers_error is not None:
            raise self.add_trackers_error
        self.added_trackers.append((torrent_hash, urls))

    def torrents_remove_trackers(
        self,
        torrent_hash: str,
        urls: list[str],
    ) -> None:
        self.removed_trackers.append((torrent_hash, urls))
        self._record("torrents_remove_trackers", torrent_hash, tuple(urls))

    def torrents_edit_tracker(
        self,
        torrent_hash: str,
        original_url: str,
        new_url: str,
    ) -> None:
        # Like qBittorrent, refuses a new URL the torrent already has.
        entries = self.trackers_by_hash.get(torrent_hash, [])
        if any(entry.get("url") == new_url for entry in entries):
            raise qbittorrentapi.Conflict409Error()
        self.edited_trackers.append((torrent_hash, original_url, new_url))
        self._record(
            "torrents_edit_tracker", torrent_hash, original_url, new_url
        )

    def torrents_categories(self) -> dict[str, dict[str, Any]]:
        self._record("torrents_categories")
        return dict(self.categories)

    def torrents_tags(self) -> list[str]:
        """Return every fake declared tag, including ones no torrent
        carries -- mirrors `torrents_categories` for tags."""
        self._record("torrents_tags")
        return sorted(self.tags)

    def rss_rules(self) -> dict[str, Any]:
        self._record("rss_rules")
        if self.rss_rules_error is not None:
            raise self.rss_rules_error
        # A shallow copy: a malformed rule reaches the caller as it is.
        return dict(self.rules)

    def rss_set_rule(self, rule_name: str, rule_def: Mapping[str, Any]) -> None:
        self._record("rss_set_rule", rule_name)
        if self.set_rule_error is not None:
            raise self.set_rule_error
        self.rules[rule_name] = dict(rule_def)

    def torrents_create_category(self, name: str, **kwargs: Any) -> None:
        self._record("torrents_create_category", name, **kwargs)
        _encode_as_the_library(name)
        if self.create_category_error is not None:
            raise self.create_category_error
        self.created_categories.append(name)
        self.categories[name] = {"name": name}

    def torrents_set_category(
        self, torrent_hashes: str | list[str], category: str
    ) -> None:
        self._record(
            "torrents_set_category",
            torrent_hashes=torrent_hashes,
            category=category,
        )
        _encode_as_the_library(category)
        if self.set_category_error is not None:
            raise self.set_category_error
        self.set_categories.append((torrent_hashes, category))

    def torrents_add_tags(
        self, torrent_hashes: str | list[str], tags: str | list[str]
    ) -> None:
        self._record(
            "torrents_add_tags", torrent_hashes=torrent_hashes, tags=tags
        )
        tag_list = [tags] if isinstance(tags, str) else list(tags)
        _encode_as_the_library(*tag_list)
        if self.add_tags_error is not None:
            raise self.add_tags_error
        self.added_tags.append((torrent_hashes, tag_list))
        self.tags.update(tag_list)

    def torrents_remove_tags(
        self, torrent_hashes: str | list[str], tags: str | list[str]
    ) -> None:
        self._record(
            "torrents_remove_tags", torrent_hashes=torrent_hashes, tags=tags
        )
        if self.remove_tags_error is not None:
            raise self.remove_tags_error
        tag_list = [tags] if isinstance(tags, str) else list(tags)
        self.removed_tags.append((torrent_hashes, tag_list))

    def torrents_set_download_limit(
        self, torrent_hashes: str | list[str], limit: int
    ) -> None:
        self._record(
            "torrents_set_download_limit",
            torrent_hashes=torrent_hashes,
            limit=limit,
        )
        if self.set_limit_error is not None:
            raise self.set_limit_error
        self.download_limits.append((torrent_hashes, limit))

    def torrents_set_upload_limit(
        self, torrent_hashes: str | list[str], limit: int
    ) -> None:
        self._record(
            "torrents_set_upload_limit",
            torrent_hashes=torrent_hashes,
            limit=limit,
        )
        if self.set_limit_error is not None:
            raise self.set_limit_error
        self.upload_limits.append((torrent_hashes, limit))

    def torrents_add(self, **kwargs: Any) -> str | Mapping[str, Any]:
        self._record("torrents_add", **kwargs)
        if self.torrents_add_error is not None:
            raise self.torrents_add_error
        self.added_torrent_files.append(list(kwargs.get("torrent_files") or []))
        return self.torrents_add_answer


MALFORMED_DELTAS: dict[str, dict[str, Any]] = {
    "torrents_null": {"torrents": None},
    "torrents_list": {"torrents": []},
    "change_null": {"torrents": {"a" * 40: None}},
    "change_int": {"torrents": {"a" * 40: 5}},
    "change_list": {"torrents": {"a" * 40: [["state", "pausedUP"]]}},
    "removed_null": {"torrents_removed": None},
    "removed_int": {"torrents_removed": 5},
    "removed_nested": {"torrents_removed": [["a" * 40]]},
}


def _encode_as_the_library(*values: str) -> None:
    """The library encodes what it writes, and reports a value it cannot
    encode as a connection error."""
    try:
        for value in values:
            value.encode("utf-8")
    except UnicodeEncodeError:
        raise qbittorrentapi.APIConnectionError("Failed to connect.") from None


class MalformedDeltaClient(FakeQbitClient):
    """Answer `sync_maindata` with `malformed` over its partial responses,
    and over its full ones too when `malform_full` is set."""

    def __init__(
        self,
        *,
        malformed: dict[str, Any],
        malform_full: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.malformed = malformed
        self.malform_full = malform_full

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        response = super().sync_maindata(rid)
        if self.malform_full or not response.get("full_update"):
            response.update(self.malformed)
        return response


def _protocol_methods() -> dict[str, set[str]]:
    """Public methods each protocol of `qbit_core.qbit.protocols` declares."""
    return {
        name: {
            method
            for method, value in vars(protocol).items()
            if not method.startswith("_") and callable(value)
        }
        for name, protocol in vars(protocols).items()
        if isinstance(protocol, type)
        and getattr(protocol, "_is_protocol", False)
        and protocol.__module__ == protocols.__name__
    }


def declared_client_methods() -> set[str]:
    """Every client method some protocol declares."""
    return set().union(*_protocol_methods().values())


def mutating_client_methods() -> set[str]:
    """What the protocols define as a mutation: what a `*Mutator` declares
    and no other protocol does (a mutator may restate a read it needs)."""
    declared = _protocol_methods()
    mutating = set().union(
        *(m for name, m in declared.items() if name.endswith("Mutator"))
    )
    return mutating.difference(
        *(m for name, m in declared.items() if not name.endswith("Mutator"))
    )


def make_config(**overrides: Any) -> QbitConfig:
    defaults: dict[str, Any] = {
        "host": "http://admin:secret-password@localhost:8080",
        "username": "admin",
        "password": "secret-password",
    }
    defaults.update(overrides)
    return QbitConfig(**defaults)


def make_torrent(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "hash": "0123456789abcdef0123456789abcdef01234567",
        "name": "Fake Torrent",
        "state": "uploading",
        "progress": 1.0,
        "ratio": 1.0,
        "size": 1_000_000,
        "category": "",
        "dlspeed": 0,
        "upspeed": 0,
    }
    defaults.update(overrides)
    return defaults


def cli_says(fragment: str) -> Callable[[BaseException], bool]:
    """A `pytest.raises(check=...)` on a refusal as the CLI words it."""
    return lambda error: fragment in cli_message(error)


def without_comments(text: str) -> str:
    """Drop whole-line `#` comments from a Makefile, YAML or Dockerfile.

    Tests must assert on what a file *does*, never on how it describes
    itself.
    These files routinely document the very rule under test, so raw-text
    assertions can pass on a comment, or fail because one was reworded.

    Only fully-commented lines go: a trailing `## dev: ...` help tag in a
    Makefile is effective content and is preserved.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("#")
    )


def production_python_files(root: Path) -> list[Path]:
    """Recursively list production `.py` files, excluding build noise."""
    return sorted(
        path for path in root.rglob("*.py") if "__pycache__" not in path.parts
    )


def module_level_imported_roots(source: str) -> set[str]:
    """Root package of every import written at *module top level*.

    Only the module's direct statements: an import deferred inside a
    function body, the way Textual stays optional, is not one of them.
    """
    roots: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def all_imported_modules(source: str) -> set[str]:
    """Every imported module at any nesting (module-level or deferred)."""
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def install_crontab(folder: Path) -> None:
    """Put in `folder` a `crontab` that keeps one in `~/crontab`."""
    program = folder / "crontab"
    program.write_text("""#!/bin/sh
kept="${HOME:?}/crontab"
case "$1" in
-l) [ -f "$kept" ] && exec cat "$kept"
    echo "no crontab for user" >&2; exit 1 ;;
-) exec cat > "$kept" ;;
esac
exit 2
""")
    program.chmod(0o755)


def make_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the CLI behave as if a person were at the terminal."""
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.is_interactive_terminal", lambda: True
    )
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.input_is_a_terminal", lambda: True
    )


def use_windows_os(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the private-file writer the `os` of Windows before Python 3.13.

    No `fchmod` there; only that module sees the fake.
    """
    monkeypatch.setattr(
        "qbit_core.shared.private_file.os",
        SimpleNamespace(name="nt", open=os.open, replace=os.replace),
    )
