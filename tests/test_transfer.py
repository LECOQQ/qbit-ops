from __future__ import annotations

import traceback
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.errors import InvalidInputError, QbitCoreError
from qbit_core.features.transfer import (
    RestoreOutcome,
    SpeedLimits,
    TransferChanges,
    TransferRestoreResult,
    TransferSettings,
    read_transfer_info,
    read_transfer_settings,
    restore_transfer_settings,
    set_alternative_limits,
    set_alternative_mode,
    set_global_limits,
)
from tests.support import FakeQbitClient


def _mutating_calls(client: FakeQbitClient) -> list[str]:
    return [
        name
        for name, _args, _kwargs in client.calls
        if name in ("transfer_set_speed_limits_mode", "app_set_preferences")
    ]


def test_snapshot_reads_mode_and_both_limit_pairs() -> None:
    client = FakeQbitClient(
        alt_speed_limits=True,
        global_limits=(2048, 4096),
        alt_limits=(1024, 0),
    )

    assert read_transfer_settings(client) == TransferSettings(
        alternative_mode=True,
        global_limits=SpeedLimits(download=2048, upload=4096),
        alternative_limits=SpeedLimits(download=1024, upload=0),
    )
    assert _mutating_calls(client) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1", True), ("0", False), (1, True), (0, False), (True, True)],
)
def test_mode_shapes_are_normalized(raw: object, expected: bool) -> None:
    client = FakeQbitClient()
    client.speed_limits_mode_raw = raw

    assert read_transfer_settings(client).alternative_mode is expected


def test_unexpected_mode_is_a_core_error() -> None:
    client = FakeQbitClient()
    client.speed_limits_mode_raw = "maybe"

    with pytest.raises(QbitCoreError):
        read_transfer_settings(client)


def test_negative_limit_means_unlimited() -> None:
    client = FakeQbitClient(global_limits=(-1, 5120), alt_limits=(-1, -1))

    settings = read_transfer_settings(client)

    assert settings.global_limits == SpeedLimits(0, 5120)
    assert settings.alternative_limits == SpeedLimits(0, 0)


def test_missing_preference_is_an_error_not_unlimited() -> None:
    client = FakeQbitClient()
    del client.preferences["alt_up_limit"]

    with pytest.raises(QbitCoreError, match="alt_up_limit"):
        read_transfer_settings(client)


def test_an_infinite_preference_is_a_core_error() -> None:
    client = FakeQbitClient()
    client.preferences["up_limit"] = float("inf")

    with pytest.raises(QbitCoreError, match="up_limit"):
        read_transfer_settings(client)


def test_read_transfer_info_maps_the_payload() -> None:
    client = FakeQbitClient(
        download_speed=10,
        upload_speed=20,
        download_rate_limit=1024,
        upload_rate_limit=0,
        dht_nodes=7,
        session_downloaded=100,
        session_uploaded=200,
        connection_status="firewalled",
    )

    info = read_transfer_info(client)

    assert (info.download_speed, info.upload_speed) == (10, 20)
    assert (info.download_rate_limit, info.upload_rate_limit) == (1024, 0)
    assert info.connection_status == "firewalled"
    assert info.dht_nodes == 7
    assert (info.session_downloaded, info.session_uploaded) == (100, 200)


def test_set_alternative_mode_changes_then_is_idempotent() -> None:
    client = FakeQbitClient()

    assert set_alternative_mode(client, True) is True
    assert set_alternative_mode(client, True) is False
    assert client.speed_limits_mode_writes == [True]
    assert set_alternative_mode(client, False) is True
    assert client.speed_limits_mode_writes == [True, False]


def test_set_alternative_mode_writes_nothing_when_already_right() -> None:
    client = FakeQbitClient(alt_speed_limits=True)

    assert set_alternative_mode(client, True) is False
    assert _mutating_calls(client) == []


def test_limit_setters_write_only_their_own_pair() -> None:
    client = FakeQbitClient()

    set_alternative_limits(client, SpeedLimits(1024, 2048))
    set_global_limits(client, SpeedLimits(0, 4096))

    assert client.preference_writes == [
        {"alt_dl_limit": 1024, "alt_up_limit": 2048},
        {"dl_limit": 0, "up_limit": 4096},
    ]
    assert client.speed_limits_mode_writes == []


@pytest.mark.parametrize(
    "limits",
    [SpeedLimits(-1, 0), SpeedLimits(0, -5), SpeedLimits(1.5, 0)],  # type: ignore[arg-type]
)
def test_invalid_limits_fail_before_any_api_call(limits: SpeedLimits) -> None:
    client = FakeQbitClient()

    for setter in (set_alternative_limits, set_global_limits):
        with pytest.raises(InvalidInputError):
            setter(client, limits)
    assert client.calls == []


def test_bool_is_not_a_valid_limit() -> None:
    client = FakeQbitClient()

    with pytest.raises(InvalidInputError):
        set_global_limits(client, SpeedLimits(True, 0))  # type: ignore[arg-type]
    assert client.calls == []


_BEFORE = TransferSettings(
    alternative_mode=False,
    global_limits=SpeedLimits(4096, 0),
    alternative_limits=SpeedLimits(10240, 10240),
)
_WRITTEN = TransferChanges(
    alternative_mode=True,
    global_limits=SpeedLimits(2048, 2048),
    alternative_limits=SpeedLimits(1024, 1024),
)
_SETTINGS: tuple[str, ...] = (
    "alternative_mode",
    "global_limits",
    "alternative_limits",
)
_LIMITS: tuple[str, ...] = ("global_limits", "alternative_limits")


def _as_left() -> FakeQbitClient:
    """An instance still holding everything `_WRITTEN` says."""
    return FakeQbitClient(
        alt_speed_limits=True,
        global_limits=(2048, 2048),
        alt_limits=(1024, 1024),
    )


def _restore(
    client: FakeQbitClient,
    written: TransferChanges = _WRITTEN,
) -> TransferRestoreResult:
    return restore_transfer_settings(client, before=_BEFORE, written=written)


def _outcomes(result: TransferRestoreResult) -> dict[str, str]:
    return {name: getattr(result, name).value for name in _SETTINGS}


def test_restore_gives_back_what_is_still_as_written() -> None:
    client = _as_left()

    result = _restore(client)

    assert _outcomes(result) == dict.fromkeys(_SETTINGS, "restored")
    assert result.errors == ()
    assert read_transfer_settings(client) == _BEFORE


@pytest.mark.parametrize(
    ("setting", "by_hand"),
    [
        ("alternative_mode", {"mode": False}),
        ("global_limits", {"dl_limit": 8192}),
        ("global_limits", {"up_limit": 0}),
        ("alternative_limits", {"alt_dl_limit": 8192}),
        ("alternative_limits", {"alt_up_limit": 0}),
    ],
)
def test_restore_leaves_a_setting_changed_since(
    setting: str, by_hand: dict[str, Any]
) -> None:
    client = _as_left()
    changes = dict(by_hand)
    client.alt_speed_limits = changes.pop("mode", True)
    client.preferences.update(changes)
    left = read_transfer_settings(client)

    result = _restore(client)

    expected = dict.fromkeys(_SETTINGS, "restored")
    expected[setting] = "left: changed since"
    assert _outcomes(result) == expected
    now = read_transfer_settings(client)
    for name in _SETTINGS:
        kept = left if name == setting else _BEFORE
        assert getattr(now, name) == getattr(kept, name), name


@pytest.mark.parametrize(
    ("setting", "keys", "mode_writes"),
    [
        ("alternative_mode", set(), [False]),
        ("global_limits", {"dl_limit", "up_limit"}, []),
        ("alternative_limits", {"alt_dl_limit", "alt_up_limit"}, []),
    ],
)
def test_restore_never_writes_a_setting_the_caller_did_not_change(
    setting: str, keys: set[str], mode_writes: list[bool]
) -> None:
    client = _as_left()
    stated: dict[str, Any] = {setting: getattr(_WRITTEN, setting)}

    result = _restore(client, TransferChanges(**stated))

    expected = dict.fromkeys(_SETTINGS, "unchanged")
    expected[setting] = "restored"
    assert _outcomes(result) == expected
    assert {key for prefs in client.preference_writes for key in prefs} == keys
    assert client.speed_limits_mode_writes == mode_writes


@pytest.mark.parametrize(
    "written",
    [
        TransferChanges(),
        TransferChanges(
            alternative_mode=False,
            global_limits=SpeedLimits(4096, 0),
            alternative_limits=SpeedLimits(10240, 10240),
        ),
        # Stored by qBittorrent as the values held before.
        TransferChanges(
            global_limits=SpeedLimits(4100, 0),
            alternative_limits=SpeedLimits(10300, 11000),
        ),
    ],
)
def test_restore_calls_nothing_when_nothing_was_changed(
    written: TransferChanges,
) -> None:
    client = _as_left()

    result = _restore(client, written)

    assert _outcomes(result) == dict.fromkeys(_SETTINGS, "unchanged")
    assert client.calls == []


@pytest.mark.parametrize(
    ("written", "stored", "outcome"),
    [
        (5000, 4096, RestoreOutcome.RESTORED),
        (1500, 1024, RestoreOutcome.RESTORED),
        (500, 1024, RestoreOutcome.RESTORED),
        (0, -1, RestoreOutcome.RESTORED),
        (1500, 2048, RestoreOutcome.CHANGED_SINCE),
        (500, 0, RestoreOutcome.CHANGED_SINCE),
        (0, 1024, RestoreOutcome.CHANGED_SINCE),
    ],
)
def test_restore_compares_after_qbittorrent_rounding(
    written: int, stored: int, outcome: RestoreOutcome
) -> None:
    client = FakeQbitClient(alt_limits=(stored, stored))

    result = _restore(
        client,
        TransferChanges(alternative_limits=SpeedLimits(written, written)),
    )

    assert result.alternative_limits is outcome
    assert bool(client.preference_writes) is (
        outcome is RestoreOutcome.RESTORED
    )


def _fail(client: FakeQbitClient, method: str, error: Exception) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    setattr(client, method, refuse)


@pytest.mark.parametrize(
    ("method", "failed"),
    [
        ("transfer_speed_limits_mode", ("alternative_mode",)),
        ("transfer_set_speed_limits_mode", ("alternative_mode",)),
        ("app_preferences", _LIMITS),
        ("app_set_preferences", _LIMITS),
    ],
)
def test_restore_says_what_a_failed_request_left_out(
    method: str, failed: tuple[str, ...]
) -> None:
    client = _as_left()
    _fail(client, method, qbittorrentapi.APIConnectionError("refused"))

    result = _restore(client)

    expected = dict.fromkeys(_SETTINGS, "restored")
    expected.update(dict.fromkeys(failed, "failed"))
    assert _outcomes(result) == expected
    assert len(result.errors) == 1
    assert client.speed_limits_mode_writes == (
        [] if "alternative_mode" in failed else [False]
    )
    assert len(client.preference_writes) == (failed != _LIMITS)


@pytest.mark.parametrize(
    "method",
    [
        "transfer_speed_limits_mode",
        "transfer_set_speed_limits_mode",
        "app_preferences",
        "app_set_preferences",
    ],
)
def test_restore_errors_do_not_quote_the_answer(method: str) -> None:
    client = _as_left()
    _fail(
        client,
        method,
        qbittorrentapi.HTTP500Error("body: UNMISTAKABLE-ANSWER-TEXT"),
    )

    result = _restore(client)

    assert len(result.errors) == 1
    assert "UNMISTAKABLE" not in result.errors[0]


@pytest.mark.parametrize("unreadable", ["mode", "limit"])
def test_an_unreadable_answer_stays_out_of_transfer_errors(
    unreadable: str,
) -> None:
    client = _as_left()
    answer = "<html>UNMISTAKABLE-ANSWER-TEXT</html>"
    if unreadable == "mode":
        client.speed_limits_mode_raw = answer
    else:
        client.preferences["dl_limit"] = answer

    result = _restore(client)
    with pytest.raises(QbitCoreError) as caught:
        read_transfer_settings(client)

    assert len(result.errors) == 1
    assert "UNMISTAKABLE" not in result.errors[0]
    printed = "".join(traceback.format_exception(caught.value))
    assert "UNMISTAKABLE" not in printed


@pytest.mark.parametrize(
    "method", ["transfer_speed_limits_mode", "app_set_preferences"]
)
def test_restore_does_not_report_a_defect_as_a_failure(method: str) -> None:
    client = _as_left()
    _fail(client, method, TypeError("defect"))

    with pytest.raises(TypeError):
        _restore(client)


def test_restore_keeps_going_past_an_unreadable_value() -> None:
    client = _as_left()
    client.speed_limits_mode_raw = "maybe"
    del client.preferences["up_limit"]

    result = _restore(client)

    assert _outcomes(result) == {
        "alternative_mode": "failed",
        "global_limits": "failed",
        "alternative_limits": "restored",
    }
    assert len(result.errors) == 2
    assert client.preference_writes == [
        {"alt_dl_limit": 10240, "alt_up_limit": 10240}
    ]
    assert client.speed_limits_mode_writes == []


@pytest.mark.parametrize("answer", [None, "", [], {"dl_limit": "fast"}])
def test_restore_writes_no_limit_from_a_malformed_answer(
    answer: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _as_left()
    monkeypatch.setattr(client, "app_preferences", lambda: answer)

    result = _restore(client)

    assert _outcomes(result) == {
        "alternative_mode": "restored",
        "global_limits": "failed",
        "alternative_limits": "failed",
    }
    assert len(result.errors) == 2
    assert client.preference_writes == []


@pytest.mark.parametrize(
    ("before", "written"),
    [
        (_BEFORE, TransferChanges(global_limits=SpeedLimits(-1, 0))),
        (_BEFORE, TransferChanges(alternative_limits=SpeedLimits(0, True))),
        (
            TransferSettings(False, SpeedLimits(0, 0), SpeedLimits(-5, 0)),
            TransferChanges(True, alternative_limits=SpeedLimits(1024, 0)),
        ),
    ],
)
def test_restore_refuses_an_invalid_limit_before_any_call(
    before: TransferSettings, written: TransferChanges
) -> None:
    client = _as_left()

    with pytest.raises(InvalidInputError):
        restore_transfer_settings(client, before=before, written=written)
    assert client.calls == []
