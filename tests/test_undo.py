"""Undo: the record of each kind of change, and the way back."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from qbit_core.features.backup import (
    apply_backup_restore,
    plan_backup_restore,
)
from qbit_core.features.torrents import (
    TorrentBulkAction,
    apply_bulk_torrent_action,
    plan_bulk_torrent_action,
)
from qbit_core.features.trackers import (
    apply_tracker_addition,
    apply_tracker_removal,
    apply_tracker_replacement,
    plan_tracker_addition,
    plan_tracker_removal,
    plan_tracker_replacement,
)
from qbit_core.features.undo import (
    ChangeRecord,
    UndoPlan,
    apply_undo,
    describe_change,
    foretold_notes,
    irreversible_reason,
    is_recordable_tracker,
    keep_applied,
    plan_undo,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest
from tests.support import FakeQbitClient, make_torrent

PUBLIC_TRACKER = "udp://tracker.example.org:1337/announce"
OTHER_TRACKER = "https://other.example.net/announce"


class LiveClient(FakeQbitClient):
    """A fake that keeps what it is told, so a change can be read back."""

    def __init__(self, torrents: list[dict[str, Any]], **options: Any) -> None:
        super().__init__(torrents=torrents, **options)

    def _each(self, torrent_hashes: Any) -> list[dict[str, Any]]:
        wanted = (
            {torrent_hashes}
            if isinstance(torrent_hashes, str)
            else set(torrent_hashes)
        )
        return [t for t in self.torrents if t["hash"] in wanted]

    def torrents_pause(self, torrent_hashes: Any) -> None:
        super().torrents_pause(torrent_hashes)
        for torrent in self._each(torrent_hashes):
            torrent["state"] = "stoppedUP"

    def torrents_start(self, torrent_hashes: Any) -> None:
        super().torrents_start(torrent_hashes)
        for torrent in self._each(torrent_hashes):
            torrent["state"] = "uploading"

    def torrents_set_force_start(
        self, torrent_hashes: Any, enable: bool
    ) -> None:
        super().torrents_set_force_start(torrent_hashes, enable)
        for torrent in self._each(torrent_hashes):
            torrent["state"] = "forcedUP" if enable else "uploading"

    def torrents_set_category(self, torrent_hashes: Any, category: str) -> None:
        super().torrents_set_category(torrent_hashes, category)
        for torrent in self._each(torrent_hashes):
            torrent["category"] = category

    def torrents_add_tags(self, torrent_hashes: Any, tags: Any) -> None:
        super().torrents_add_tags(torrent_hashes, tags)
        for torrent in self._each(torrent_hashes):
            self._set_tags(torrent, self._tags(torrent) | set(tags))

    def torrents_remove_tags(self, torrent_hashes: Any, tags: Any) -> None:
        super().torrents_remove_tags(torrent_hashes, tags)
        for torrent in self._each(torrent_hashes):
            self._set_tags(torrent, self._tags(torrent) - set(tags))

    @staticmethod
    def _tags(torrent: dict[str, Any]) -> set[str]:
        return {t.strip() for t in torrent["tags"].split(",") if t.strip()}

    @staticmethod
    def _set_tags(torrent: dict[str, Any], tags: set[str]) -> None:
        torrent["tags"] = ", ".join(sorted(tags))

    def torrents_set_download_limit(
        self, torrent_hashes: Any, limit: int
    ) -> None:
        super().torrents_set_download_limit(torrent_hashes, limit)
        for torrent in self._each(torrent_hashes):
            torrent["dl_limit"] = limit

    def torrents_set_upload_limit(
        self, torrent_hashes: Any, limit: int
    ) -> None:
        super().torrents_set_upload_limit(torrent_hashes, limit)
        for torrent in self._each(torrent_hashes):
            torrent["up_limit"] = limit

    def torrents_add_trackers(self, torrent_hash: str, urls: Any) -> None:
        super().torrents_add_trackers(torrent_hash, urls)
        tier = 0
        for line in urls.split("\n") if isinstance(urls, str) else urls:
            if not line:
                tier += 1
                continue
            self.trackers_by_hash[torrent_hash].append(tracker(line, tier))

    def torrents_remove_trackers(
        self, torrent_hash: str, urls: list[str]
    ) -> None:
        super().torrents_remove_trackers(torrent_hash, urls)
        self.trackers_by_hash[torrent_hash] = [
            entry
            for entry in self.trackers_by_hash[torrent_hash]
            if entry["url"] not in urls
        ]

    def torrents_edit_tracker(
        self, torrent_hash: str, original_url: str, new_url: str
    ) -> None:
        super().torrents_edit_tracker(torrent_hash, original_url, new_url)
        for entry in self.trackers_by_hash[torrent_hash]:
            if entry["url"] == original_url:
                entry["url"] = new_url


def tracker(url: str, tier: int = 0) -> dict[str, Any]:
    return {"url": url, "tier": tier, "status": 2, "msg": ""}


def torrent(torrent_hash: str, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "hash": torrent_hash,
        "name": f"name-{torrent_hash}",
        "state": "uploading",
        "category": "",
        "tags": "",
        "dl_limit": 0,
        "up_limit": 0,
    }
    values.update(fields)
    return make_torrent(**values)


def change(
    client: LiveClient,
    action: TorrentBulkAction,
    operation: MutationOperation,
    **options: Any,
) -> ChangeRecord:
    plan = plan_bulk_torrent_action(client, action, select_all=True, **options)
    record = describe_change(client, operation, plan)
    apply_bulk_torrent_action(client, plan)
    assert record is not None
    return record


def undo(client: LiveClient, record: ChangeRecord) -> UndoPlan:
    plan = plan_undo(client, record)
    apply_undo(client, plan)
    return plan


def snapshot(client: LiveClient) -> list[dict[str, Any]]:
    return [dict(t) for t in client.torrents]


def states(client: LiveClient) -> list[str]:
    return [t["state"] for t in client.torrents]


def test_pause_resumes_only_what_it_paused_and_restores_force_start() -> None:
    client = LiveClient(
        [
            torrent("a"),
            torrent("b", state="forcedUP"),
            torrent("c", state="stoppedUP"),
        ]
    )

    record = change(client, "pause", MutationOperation.TORRENTS_PAUSE)
    undo(client, record)

    assert states(client) == ["uploading", "forcedUP", "stoppedUP"]


@pytest.mark.parametrize(
    ("action", "operation"),
    [
        ("resume", MutationOperation.TORRENTS_RESUME),
        ("start", MutationOperation.TORRENTS_START),
    ],
)
def test_resume_pauses_only_what_it_resumed(
    action: TorrentBulkAction, operation: MutationOperation
) -> None:
    client = LiveClient([torrent("a", state="stoppedUP"), torrent("b")])

    undo(client, change(client, action, operation))

    assert states(client) == ["stoppedUP", "uploading"]


@pytest.mark.parametrize(
    ("action", "operation", "options"),
    [
        (
            "category_set",
            MutationOperation.TORRENTS_CATEGORY_SET,
            {"category": "new"},
        ),
        ("category_clear", MutationOperation.TORRENTS_CATEGORY_CLEAR, {}),
        ("tag_add", MutationOperation.TORRENTS_TAG_ADD, {"tags": ("x", "y")}),
        (
            "tag_remove",
            MutationOperation.TORRENTS_TAG_REMOVE,
            {"tags": ("x", "y")},
        ),
        (
            "throttle",
            MutationOperation.TORRENTS_THROTTLE,
            {"download_limit": 500, "upload_limit": 0},
        ),
    ],
)
def test_every_value_change_goes_there_and_back(
    action: TorrentBulkAction,
    operation: MutationOperation,
    options: dict[str, Any],
) -> None:
    client = LiveClient(
        [
            torrent("a", category="old", tags="x", dl_limit=100, up_limit=9),
            torrent("b", tags="x, y"),
            torrent("c", category="new", up_limit=7),
        ],
        categories={"old": {}, "new": {}},
    )
    before = snapshot(client)

    record = change(client, action, operation, **options)
    assert snapshot(client) != before
    undo(client, record)

    assert snapshot(client) == before


@pytest.mark.parametrize(
    ("action", "operation", "options", "edit"),
    [
        (
            "pause",
            MutationOperation.TORRENTS_PAUSE,
            {},
            {"state": "forcedUP"},
        ),
        (
            "category_set",
            MutationOperation.TORRENTS_CATEGORY_SET,
            {"category": "new"},
            {"category": "old"},
        ),
        (
            "throttle",
            MutationOperation.TORRENTS_THROTTLE,
            {"download_limit": 500},
            {"dl_limit": 900},
        ),
        (
            "throttle",
            MutationOperation.TORRENTS_THROTTLE,
            {"upload_limit": 500},
            {"up_limit": 900},
        ),
    ],
)
def test_a_value_changed_since_stays_and_is_named(
    action: TorrentBulkAction,
    operation: MutationOperation,
    options: dict[str, Any],
    edit: dict[str, Any],
) -> None:
    client = LiveClient(
        [torrent("a", category="first"), torrent("b", category="first")],
        categories={"first": {}, "new": {}, "old": {}},
    )
    record = change(client, action, operation, **options)
    client.torrents[0].update(edit)

    plan = undo(client, record)

    assert [left.name for left in plan.left] == ["name-a"]
    assert [t.hash for t in plan.changes] == ["b"]
    assert all(client.torrents[0][key] == value for key, value in edit.items())


def test_a_tag_dropped_since_is_not_touched_and_others_stay() -> None:
    client = LiveClient([torrent("a", tags="mine")])
    record = change(
        client,
        "tag_add",
        MutationOperation.TORRENTS_TAG_ADD,
        tags=("x", "y"),
    )
    client.torrents[0]["tags"] = "later, mine, y"

    plan = undo(client, record)

    assert client.torrents[0]["tags"] == "later, mine"
    assert plan.already == 1


def test_a_gone_torrent_is_named_and_the_rest_restored() -> None:
    client = LiveClient([torrent("a"), torrent("b")])
    record = change(client, "pause", MutationOperation.TORRENTS_PAUSE)
    del client.torrents[0]

    plan = undo(client, record)

    assert [gone.name for gone in plan.gone] == ["name-a"]
    assert states(client) == ["uploading"]


def test_a_category_that_no_longer_exists_is_named() -> None:
    client = LiveClient([torrent("a", category="old")], categories={"new": {}})
    record = change(
        client,
        "category_set",
        MutationOperation.TORRENTS_CATEGORY_SET,
        category="new",
    )

    plan = undo(client, record)

    assert plan.changes == ()
    assert len(plan.left) == 1
    assert client.torrents[0]["category"] == "new"


def test_undoing_twice_does_nothing_the_second_time() -> None:
    client = LiveClient([torrent("a")])
    record = change(client, "pause", MutationOperation.TORRENTS_PAUSE)
    undo(client, record)
    client.calls.clear()

    plan = undo(client, record)

    assert plan.changes == ()
    assert plan.already == 1
    assert not [c for c in client.calls if c[0] == "torrents_start"]


def test_a_failed_change_keeps_only_what_was_altered() -> None:
    client = LiveClient([torrent("a"), torrent("b")])
    record = change(client, "pause", MutationOperation.TORRENTS_PAUSE)
    client.torrents[1]["state"] = "uploading"

    applied = keep_applied(client, record)

    assert applied is not None
    assert [t.hash for t in applied.torrents] == ["a"]
    assert applied.count == 1
    client.torrents[0]["state"] = "uploading"
    assert keep_applied(client, record) is None


@pytest.mark.parametrize(
    "url",
    [
        PUBLIC_TRACKER,
        OTHER_TRACKER,
        "http://tracker.example.org/announce.php",
        "udp://[2001:db8::1]:6969",
        "udp://open.tracker-example.org:80/",
    ],
)
def test_a_bare_announce_url_may_be_recorded(url: str) -> None:
    assert is_recordable_tracker(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example.org/UNMISTAKABLEPASSKEY/announce",
        "https://t.example.org/announce/UNMISTAKABLEPASSKEY",
        "https://t.example.org/announce?passkey=UNMISTAKABLE-KEY",
        "https://t.example.org/announce?x=1",
        "https://t.example.org/announce#UNMISTAKABLE-KEY",
        "https://user:UNMISTAKABLE-KEY@t.example.org/announce",
        "https://unmistakablepasskey000111.example.org/announce",
        "https://a1b2c3d4e5f6.example.org/announce",
        "https://t.example.org/a1b2",
        "https://[0123456789abcdef0123456789abcdef]/announce",
        "udp://[2001:db8:::1]:6969",
        "t.example.org/announce",
        "https://t.example.org/announce\nhttps://x/UNMISTAKABLE-KEY",
        "",
    ],
)
def test_anything_else_is_refused(url: str) -> None:
    assert not is_recordable_tracker(url)


SOURCE_TRACKER = "https://source.example.com/announce"
TARGET_TRACKER = "https://target.example.com/announce"
KEYED_TRACKER = "https://keyed.example.com/announce/UNMISTAKABLEPASSKEY0001"


def tracked(*trackers: tuple[str, int]) -> LiveClient:
    return LiveClient(
        [torrent("a")],
        trackers_by_hash={"a": [tracker(url, tier) for url, tier in trackers]},
    )


def urls(client: LiveClient) -> dict[str, int]:
    return {
        entry["url"]: entry["tier"] for entry in client.trackers_by_hash["a"]
    }


def tracker_change(
    client: LiveClient, operation: MutationOperation
) -> tuple[ChangeRecord, Any]:
    inspection = select_and_inspect(client, SelectionRequest())
    if operation is MutationOperation.TRACKERS_REMOVE:
        plan: Any = plan_tracker_removal(inspection, SOURCE_TRACKER)
        apply: Any = apply_tracker_removal
    elif operation is MutationOperation.TRACKERS_REPLACE:
        plan = plan_tracker_replacement(
            inspection, SOURCE_TRACKER, TARGET_TRACKER
        )
        apply = apply_tracker_replacement
    else:
        plan = plan_tracker_addition(inspection, SOURCE_TRACKER, TARGET_TRACKER)
        apply = apply_tracker_addition
    record = describe_change(client, operation, plan)
    apply(client, plan)
    assert record is not None
    return record, plan


@pytest.mark.parametrize(
    ("operation", "trackers"),
    [
        (
            MutationOperation.TRACKERS_REMOVE,
            ((PUBLIC_TRACKER, 0), (SOURCE_TRACKER, 2)),
        ),
        (
            MutationOperation.TRACKERS_REPLACE,
            ((PUBLIC_TRACKER, 0), (SOURCE_TRACKER, 1)),
        ),
        (
            MutationOperation.TRACKERS_REPLACE,
            ((SOURCE_TRACKER, 1), (TARGET_TRACKER, 3)),
        ),
        (
            MutationOperation.TRACKERS_ADD_IF_PRESENT,
            ((PUBLIC_TRACKER, 0), (SOURCE_TRACKER, 1)),
        ),
    ],
)
def test_every_tracker_change_goes_there_and_back(
    operation: MutationOperation, trackers: tuple[tuple[str, int], ...]
) -> None:
    client = tracked(*trackers)
    before = urls(client)

    record, _ = tracker_change(client, operation)
    assert urls(client) != before
    undo(client, record)

    assert urls(client) == before


def test_a_replacement_edited_since_stays_and_is_named() -> None:
    client = tracked((SOURCE_TRACKER, 0))
    record, _ = tracker_change(client, MutationOperation.TRACKERS_REPLACE)
    client.trackers_by_hash["a"].append(tracker(SOURCE_TRACKER))

    plan = undo(client, record)

    assert plan.changes == ()
    assert [(x.hash, x.reason) for x in plan.left] == [
        ("a", "trackers changed since")
    ]
    assert set(urls(client)) == {SOURCE_TRACKER, TARGET_TRACKER}


@pytest.mark.parametrize(
    "operation",
    [
        MutationOperation.TRACKERS_REMOVE,
        MutationOperation.TRACKERS_ADD_IF_PRESENT,
    ],
)
def test_a_tracker_already_back_is_not_written_again(
    operation: MutationOperation,
) -> None:
    client = tracked((SOURCE_TRACKER, 0))
    record, _ = tracker_change(client, operation)
    client.trackers_by_hash["a"] = [tracker(SOURCE_TRACKER)]
    client.calls.clear()

    plan = undo(client, record)

    assert plan.already == 1
    assert plan.changes == ()
    assert {name for name, *_ in client.calls} == {
        "torrents_info",
        "torrents_trackers",
    }


@pytest.mark.parametrize(
    "operation",
    [MutationOperation.TRACKERS_REMOVE, MutationOperation.TRACKERS_REPLACE],
)
def test_a_keyed_tracker_is_not_recorded_and_it_is_said(
    operation: MutationOperation,
) -> None:
    client = tracked((KEYED_TRACKER, 0))
    inspection = select_and_inspect(client, SelectionRequest())
    plan: Any = (
        plan_tracker_removal(inspection, KEYED_TRACKER)
        if operation is MutationOperation.TRACKERS_REMOVE
        else plan_tracker_replacement(inspection, KEYED_TRACKER, TARGET_TRACKER)
    )

    record = describe_change(client, operation, plan)

    assert record is not None
    assert "UNMISTAKABLE" not in repr(record)
    assert [t.changes for t in record.torrents] == [()]
    assert len(foretold_notes(operation, plan)) == 1
    assert record.kept == foretold_notes(operation, plan)


QUERY_KEYED = "https://target.example.com/announce?passkey=UNMISTAKABLE-KEY"
PATH_KEYED = "https://target.example.com/announce/UNMISTAKABLEPASSKEY0002"
ODD_SHAPE = "https://target.example.com/tracker/announce"


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (SOURCE_TRACKER, QUERY_KEYED),
        (SOURCE_TRACKER, PATH_KEYED),
        (SOURCE_TRACKER, ODD_SHAPE),
        (KEYED_TRACKER, TARGET_TRACKER),
        (KEYED_TRACKER, QUERY_KEYED),
    ],
)
def test_a_replacement_with_an_unwritten_url_is_not_recorded_by_half(
    source: str, target: str
) -> None:
    client = tracked((source, 0), (PUBLIC_TRACKER, 1))
    inspection = select_and_inspect(client, SelectionRequest())
    plan = plan_tracker_replacement(inspection, source, target)

    record = describe_change(client, MutationOperation.TRACKERS_REPLACE, plan)
    apply_tracker_replacement(client, plan)
    after = urls(client)
    assert record is not None
    undone = undo(client, record)

    assert [t.changes for t in record.torrents] == [()]
    assert undone.changes == ()
    assert urls(client) == after
    notes = foretold_notes(MutationOperation.TRACKERS_REPLACE, plan)
    assert record.kept == notes
    assert len(notes) == 1
    assert "UNMISTAKABLE" not in repr(record)


def test_a_batch_records_only_the_replacements_it_can_write_whole() -> None:
    # `a` already has the new tracker: nothing unwritten goes in there.
    client = LiveClient(
        [torrent("a"), torrent("b")],
        trackers_by_hash={
            "a": [tracker(SOURCE_TRACKER), tracker(QUERY_KEYED, 1)],
            "b": [tracker(SOURCE_TRACKER)],
        },
    )
    inspection = select_and_inspect(client, SelectionRequest())
    plan = plan_tracker_replacement(inspection, SOURCE_TRACKER, QUERY_KEYED)

    record = describe_change(client, MutationOperation.TRACKERS_REPLACE, plan)
    apply_tracker_replacement(client, plan)
    assert record is not None
    undo(client, record)

    assert [e["url"] for e in client.trackers_by_hash["a"]] == [
        QUERY_KEYED,
        SOURCE_TRACKER,
    ]
    assert [e["url"] for e in client.trackers_by_hash["b"]] == [QUERY_KEYED]
    assert [bool(t.changes) for t in record.torrents] == [True, False]
    assert record.kept == foretold_notes(
        MutationOperation.TRACKERS_REPLACE, plan
    )
    assert record.kept[0].startswith("1 torrent(s)")


def test_a_record_without_names_takes_them_from_the_library() -> None:
    client = LiveClient([torrent("a"), torrent("b")])
    record = change(client, "pause", MutationOperation.TORRENTS_PAUSE)
    nameless = replace(
        record,
        torrents=tuple(replace(t, name="") for t in record.torrents),
    )
    client.torrents[1]["name"] = "https://x.example.org/?passkey=UNMISTAKABLE"

    plan = plan_undo(client, nameless)

    assert [t.name for t in plan.changes] == ["name-a", "<redacted>"]


def test_a_category_created_by_the_change_is_said_to_stay() -> None:
    client = LiveClient([torrent("a", category="old")])
    client.categories = {"old": {}}
    plan = plan_bulk_torrent_action(
        client,
        "category_set",
        select_all=True,
        category="new",
        category_needs_creation=True,
    )

    record = describe_change(
        client, MutationOperation.TORRENTS_CATEGORY_SET, plan
    )

    assert plan.category_needs_creation
    assert record is not None
    assert len(record.kept) == 1


def test_a_restore_is_undone_category_tags_and_trackers() -> None:
    client = tracked((PUBLIC_TRACKER, 0))
    client.categories = {"movies": {}}
    before = (snapshot(client), urls(client))
    export = {
        "torrents": [
            {
                "hash": "a",
                "name": "name-a",
                "category": "movies",
                "tags": ["kept", "restored"],
                "trackers": [{"url": PUBLIC_TRACKER}, {"url": OTHER_TRACKER}],
            }
        ]
    }
    plan = plan_backup_restore(client, export)

    record = describe_change(client, MutationOperation.BACKUP_RESTORE, plan)
    apply_backup_restore(client, plan)
    assert record is not None
    assert snapshot(client) != before[0]
    undo(client, record)

    assert (snapshot(client), urls(client)) == before


@pytest.mark.parametrize("operation", MutationOperation)
def test_every_operation_has_a_record_but_a_reannounce(
    operation: MutationOperation,
) -> None:
    one = SimpleNamespace(
        hash="a",
        name="name-a",
        info_hash="a",
        display_name="name-a",
        size=1,
        changes=(),
        urls=(PUBLIC_TRACKER,),
        replace_url=PUBLIC_TRACKER,
        remove_urls=(),
        category="new",
        added_tags=("x",),
        added_trackers=(OTHER_TRACKER,),
    )
    # Holds what the plan of any operation does.
    plan = SimpleNamespace(
        changes=(one,),
        category_changes=(one,),
        tag_changes=(one,),
        tracker_changes=(one,),
        ready=(one,),
        sources=("a.torrent",),
        target_tracker=OTHER_TRACKER,
        category="new",
        category_needs_creation=False,
        categories_to_create=(),
        rule_changes=(),
        tags=("x",),
        download_limit=1,
        upload_limit=1,
    )

    record = describe_change(None, operation, plan)

    if operation is MutationOperation.TORRENTS_REANNOUNCE:
        assert record is None
    else:
        assert record is not None
        assert (record.action, record.count) == (operation.value, 1)


def test_a_delete_record_says_it_cannot_be_undone() -> None:
    client = LiveClient([torrent("a")])
    plan = plan_bulk_torrent_action(client, "delete", select_all=True)

    record = describe_change(client, MutationOperation.TORRENTS_DELETE, plan)

    assert record is not None
    assert record.kept == ("A deletion can't be undone.",)
    assert irreversible_reason(MutationOperation.TORRENTS_DELETE)
