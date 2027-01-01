"""What keeps a request from leaving: nobody waits for it any more, or an
internal error stopped the TUI."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qbit_core.errors import QbitConnectionError

#: Why nothing is connected or sent once `ConnectionState.HALTED`.
HALTED_REFUSAL = "The TUI stopped after an internal error."

#: What the TUI only reads. Once halted, its client is asked nothing else.
_READS = frozenset(
    {
        "app_default_save_path",
        "app_get_free_space_at_path",
        "app_preferences",
        "app_version",
        "app_web_api_version",
        "rss_rules",
        "sync_maindata",
        "sync_torrent_peers",
        "torrents_categories",
        "torrents_files",
        "torrents_info",
        "torrents_tags",
        "torrents_trackers",
        "transfer_info",
        "transfer_speed_limits_mode",
    }
)


class AbandonedReadError(Exception):
    """A queued read nobody waits for any more: nothing was sent."""


class _WriteRefusedError(QbitConnectionError):
    """A write an internal error stopped: it was not sent."""


class Haltable:
    """A client which sends no write once `halted`, however many requests a
    change takes. It still reads, for the journal to keep what was sent."""

    _client: Any
    _halted: Callable[[], bool]

    def __init__(self, client: Any, halted: Callable[[], bool]) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_halted", halted)

    def __setattr__(self, name: str, value: Any) -> None:
        # What patches a client, such as `send_once`, patches this one.
        setattr(self._client, name, value)

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._client, name)
        if name.startswith("_") or name in _READS or not callable(found):
            return found

        def unless_halted(*args: Any, **kwargs: Any) -> Any:
            if self._halted():
                raise _WriteRefusedError(HALTED_REFUSAL)
            return found(*args, **kwargs)

        return unless_halted


def refused_write(error: BaseException) -> Exception:
    """The refusal behind `error`, else `error` itself."""
    link: BaseException | None = error
    while link is not None:
        if isinstance(link, _WriteRefusedError):
            return link
        link = link.__cause__
    assert isinstance(error, Exception)
    return error
