"""Read, change and give back qBittorrent's speed limits and alternative mode.

Limits are bytes per second, `0` meaning unlimited. `read_transfer_settings`
is the snapshot a caller keeps before changing anything, and
`restore_transfer_settings` gives back what the caller says it changed,
never the whole snapshot (docs/LIBRARY.md).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from qbit_core.errors import InvalidInputError, QbitCoreError
from qbit_core.qbit.client import (
    failure_text,
    is_qbit_error,
    is_unreadable_answer,
    send_once,
)
from qbit_core.qbit.fields import (
    get_field,
    get_field_as_int,
    get_field_as_string,
)
from qbit_core.qbit.protocols import (
    QbitTransferReader,
    QbitTransferSettingsMutator,
    QbitTransferSettingsReader,
)

__all__ = [
    "RestoreOutcome",
    "SpeedLimits",
    "TransferChanges",
    "TransferInfo",
    "TransferRestoreResult",
    "TransferSettings",
    "read_transfer_info",
    "read_transfer_settings",
    "restore_transfer_settings",
    "set_alternative_limits",
    "set_alternative_mode",
    "set_global_limits",
]


@dataclass(frozen=True)
class SpeedLimits:
    """A download/upload limit pair in bytes/s; `0` means unlimited."""

    download: int
    upload: int


@dataclass(frozen=True)
class TransferSettings:
    """The speed-limit state a caller snapshots before changing it."""

    alternative_mode: bool
    global_limits: SpeedLimits
    alternative_limits: SpeedLimits


@dataclass(frozen=True)
class TransferInfo:
    """Current global transfer figures; the rate limits are those in force."""

    download_speed: int
    upload_speed: int
    download_rate_limit: int
    upload_rate_limit: int
    connection_status: str
    dht_nodes: int
    session_downloaded: int
    session_uploaded: int


@dataclass(frozen=True)
class TransferChanges:
    """What a caller changed, holding the values it wrote.

    `None` means the caller did not change that setting.
    """

    alternative_mode: bool | None = None
    global_limits: SpeedLimits | None = None
    alternative_limits: SpeedLimits | None = None


class RestoreOutcome(StrEnum):
    """What `restore_transfer_settings` did with one setting."""

    RESTORED = "restored"
    CHANGED_SINCE = "left: changed since"
    UNCHANGED = "unchanged"
    FAILED = "failed"


@dataclass(frozen=True)
class TransferRestoreResult:
    """One outcome per setting, and why a request failed.

    `errors` says why each `failed` setting failed: one message for a
    failed request, and one per limit pair the preferences could not give.
    """

    alternative_mode: RestoreOutcome
    global_limits: RestoreOutcome
    alternative_limits: RestoreOutcome
    errors: tuple[str, ...] = ()


class _SettingsRestorer(
    QbitTransferSettingsReader, QbitTransferSettingsMutator, Protocol
):
    """Reads both settings sources and writes them."""


_GLOBAL_KEYS = ("dl_limit", "up_limit")
_ALTERNATIVE_KEYS = ("alt_dl_limit", "alt_up_limit")
_KIB = 1024


def read_transfer_settings(
    client: QbitTransferSettingsReader,
) -> TransferSettings:
    """Snapshot the mode and both limit pairs, in bytes/s.

    The preferences carry bytes/s on every supported version (verified
    against the Docker matrix), although the Web API reference says
    KiB/s. A negative value means unlimited and is normalized to `0`.
    Raises `QbitCoreError` on a payload missing a field: restoring a
    guessed `0` would silently remove a limit.
    """
    mode = _parse_mode(client.transfer_speed_limits_mode())
    preferences = client.app_preferences()
    return TransferSettings(
        alternative_mode=mode,
        global_limits=_limits_from_preferences(preferences, _GLOBAL_KEYS),
        alternative_limits=_limits_from_preferences(
            preferences, _ALTERNATIVE_KEYS
        ),
    )


def read_transfer_info(client: QbitTransferReader) -> TransferInfo:
    """One `transfer_info()` call reduced to `TransferInfo`."""
    data = client.transfer_info()
    return TransferInfo(
        download_speed=get_field_as_int(data, "dl_info_speed"),
        upload_speed=get_field_as_int(data, "up_info_speed"),
        download_rate_limit=max(0, get_field_as_int(data, "dl_rate_limit")),
        upload_rate_limit=max(0, get_field_as_int(data, "up_rate_limit")),
        connection_status=get_field_as_string(data, "connection_status"),
        dht_nodes=get_field_as_int(data, "dht_nodes"),
        session_downloaded=get_field_as_int(data, "dl_info_data"),
        session_uploaded=get_field_as_int(data, "up_info_data"),
    )


def set_alternative_mode(
    client: QbitTransferSettingsMutator,
    enabled: bool,
    *,
    still_wanted: Callable[[], bool] | None = None,
) -> bool:
    """Enable or disable alternative limits; return whether it changed.

    Reads the mode first and writes nothing when it already matches, or
    when `still_wanted`, asked after that read, says no.
    Below Web API 2.8.14 the library can only toggle, so a mode change
    by someone else between its read and its toggle inverts the result.
    """
    if _parse_mode(client.transfer_speed_limits_mode()) == enabled:
        return False
    if still_wanted is not None and not still_wanted():
        return False
    with send_once(client, reads=False):
        client.transfer_set_speed_limits_mode(intended_state=enabled)
    return True


def set_alternative_limits(
    client: QbitTransferSettingsMutator, limits: SpeedLimits
) -> None:
    """Set the alternative limits (not the ones of the current mode).

    qBittorrent keeps KiB/s granularity: a value is rounded down to a
    multiple of 1024, and a non-zero value below 1024 becomes 1024.
    """
    _validate_limits(limits)
    with send_once(client, reads=False):
        client.app_set_preferences(_preferences_for(_ALTERNATIVE_KEYS, limits))


def set_global_limits(
    client: QbitTransferSettingsMutator, limits: SpeedLimits
) -> None:
    """Set the normal limits, same rounding as `set_alternative_limits`."""
    _validate_limits(limits)
    with send_once(client, reads=False):
        client.app_set_preferences(_preferences_for(_GLOBAL_KEYS, limits))


def restore_transfer_settings(
    client: _SettingsRestorer,
    *,
    before: TransferSettings,
    written: TransferChanges,
) -> TransferRestoreResult:
    """Give back `before` for what the caller changed and nobody changed since.

    The alternative mode and each limit pair are judged on their own. A
    setting is written only when its current value still equals the one
    in `written`, compared after qBittorrent's rounding to whole KiB/s.
    A setting absent from `written`, or written with the value it had in
    `before`, is `UNCHANGED` and never written. Both pairs are written by
    one request.

    The value can still change between the read and the write, and is
    then overwritten; below Web API 2.8.14 a mode change in that window
    inverts the result (see `set_alternative_mode`).

    A failed read or write does not raise: the setting is `FAILED`, never
    `RESTORED`, and the others are still handled. A failed write may
    have reached qBittorrent. Raises `InvalidInputError`, before any
    request, on a limit that is not an integer >= 0.
    """
    changed: dict[str, tuple[tuple[str, str], SpeedLimits, SpeedLimits]] = {}
    for name, keys, old, new in (
        (
            "global_limits",
            _GLOBAL_KEYS,
            before.global_limits,
            written.global_limits,
        ),
        (
            "alternative_limits",
            _ALTERNATIVE_KEYS,
            before.alternative_limits,
            written.alternative_limits,
        ),
    ):
        if new is None:
            continue
        _validate_limits(old)
        _validate_limits(new)
        if _as_stored(new) != _as_stored(old):
            changed[name] = (keys, old, new)

    errors: list[str] = []
    mode = RestoreOutcome.UNCHANGED
    if written.alternative_mode not in (None, before.alternative_mode):
        mode = _restore_mode(
            client,
            before.alternative_mode,
            written.alternative_mode,
            errors,
        )
    limits = _restore_limits(client, changed, errors)
    return TransferRestoreResult(
        alternative_mode=mode,
        global_limits=limits.get("global_limits", RestoreOutcome.UNCHANGED),
        alternative_limits=limits.get(
            "alternative_limits", RestoreOutcome.UNCHANGED
        ),
        errors=tuple(errors),
    )


def _restore_mode(
    client: _SettingsRestorer,
    old: bool,
    new: bool,
    errors: list[str],
) -> RestoreOutcome:
    try:
        if _parse_mode(client.transfer_speed_limits_mode()) != new:
            return RestoreOutcome.CHANGED_SINCE
        with send_once(client, reads=False):
            client.transfer_set_speed_limits_mode(intended_state=old)
    except Exception as error:
        errors.append(_request_failure(error))
        return RestoreOutcome.FAILED
    return RestoreOutcome.RESTORED


def _restore_limits(
    client: _SettingsRestorer,
    changed: Mapping[str, tuple[tuple[str, str], SpeedLimits, SpeedLimits]],
    errors: list[str],
) -> dict[str, RestoreOutcome]:
    if not changed:
        return {}
    try:
        preferences = client.app_preferences()
    except Exception as error:
        errors.append(_request_failure(error))
        return dict.fromkeys(changed, RestoreOutcome.FAILED)

    outcomes: dict[str, RestoreOutcome] = {}
    values: dict[str, int] = {}
    due: list[str] = []
    for name, (keys, old, new) in changed.items():
        try:
            current = _limits_from_preferences(preferences, keys)
        except QbitCoreError as error:
            errors.append(str(error))
            outcomes[name] = RestoreOutcome.FAILED
            continue
        if _as_stored(current) != _as_stored(new):
            outcomes[name] = RestoreOutcome.CHANGED_SINCE
            continue
        values.update(_preferences_for(keys, old))
        due.append(name)

    if not due:
        return outcomes
    try:
        with send_once(client, reads=False):
            client.app_set_preferences(values)
    except Exception as error:
        errors.append(_request_failure(error))
        outcomes.update(dict.fromkeys(due, RestoreOutcome.FAILED))
    else:
        outcomes.update(dict.fromkeys(due, RestoreOutcome.RESTORED))
    return outcomes


def _request_failure(error: Exception) -> str:
    """Word a failed request; re-raise anything else, a defect."""
    if not (
        isinstance(error, QbitCoreError | OSError)
        or is_qbit_error(error)
        or is_unreadable_answer(error)
    ):
        raise error
    return failure_text(error)


def _as_stored(limits: SpeedLimits) -> SpeedLimits:
    """The pair as qBittorrent keeps it (see `set_alternative_limits`)."""
    download, upload = (
        value and max(_KIB, value - value % _KIB)
        for value in (limits.download, limits.upload)
    )
    return SpeedLimits(download, upload)


def _validate_limits(limits: SpeedLimits) -> None:
    for label, value in (
        ("download", limits.download),
        ("upload", limits.upload),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise InvalidInputError(
                f"The {label} speed limit must be an integer >= 0 in "
                f"bytes/s (0 means unlimited); got {value!r}."
            )


def _preferences_for(
    keys: tuple[str, str], limits: SpeedLimits
) -> dict[str, int]:
    return {keys[0]: limits.download, keys[1]: limits.upload}


def _limits_from_preferences(
    preferences: Mapping[str, Any], keys: tuple[str, str]
) -> SpeedLimits:
    return SpeedLimits(
        download=_read_limit(preferences, keys[0]),
        upload=_read_limit(preferences, keys[1]),
    )


def _read_limit(preferences: Mapping[str, Any], key: str) -> int:
    raw = get_field(preferences, key, None)
    if raw is None or isinstance(raw, bool):
        raise QbitCoreError(
            f"qBittorrent preferences have no usable {key!r} value."
        )
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        # No chain: the cause quotes the server's answer.
        raise QbitCoreError(
            f"qBittorrent preferences hold a non-numeric {key!r} value."
        ) from None
    return max(0, value)


def _parse_mode(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    normalized = str(raw).strip().lower()
    if normalized in ("1", "true"):
        return True
    if normalized in ("0", "false"):
        return False
    raise QbitCoreError("Unexpected alternative-speed mode from qBittorrent.")
