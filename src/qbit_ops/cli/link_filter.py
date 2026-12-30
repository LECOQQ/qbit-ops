"""`--not-hardlinked` on the command line: what is read, and what it says."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.hardlinks import (
    SCAN_TIME_LIMIT_SECONDS,
    HardlinkScan,
    LinkLibrary,
)
from qbit_core.features.link_filter import NotHardlinked, Together
from qbit_core.features.torrents import read_torrent_items
from qbit_core.qbit.client import is_qbit_error
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.config import (
    ConfigError,
    load_path_map,
    load_qbit_config,
    reading_instance,
    selected_instance,
    selected_instances,
)

__all__ = ["not_hardlinked"]


def not_hardlinked() -> NotHardlinked:
    """The filter of one instance of a command, which reads the files of
    every instance the command reads, each with its own path map."""
    return NotHardlinked(_libraries, _tell, _together)


def _together() -> Together | None:
    if not selected_instances():
        return None
    return fleet.held("links", Together)


def _libraries(
    library: Sequence[Any], before_sending: bool
) -> tuple[str, list[LinkLibrary]]:
    """The library of the instance read and of the others of the command, as
    the Space page reads every instance on screen."""
    names, here = selected_instances(), selected_instance()
    if not names or here is None:
        return "", [LinkLibrary("", library, load_path_map())]
    # Listed once for the preview, and again before the first send.
    lists: dict[str, Sequence[Any] | None] = fleet.held(
        "lists before sending" if before_sending else "lists", dict
    )
    lists[here] = library
    others = [name for name in names if name not in lists]
    for name in others:
        lists[name] = _listed(name)
    if others:
        # The settings of the instance read, put back.
        load_qbit_config()
    return here, [
        LinkLibrary(name, torrents, load_path_map(name))
        for name in names
        if (torrents := lists[name]) is not None
    ]


def _listed(name: str) -> list[Any] | None:
    """The torrents of another instance, `None` when they cannot be listed:
    its files are then not read."""
    with reading_instance(name):
        try:
            return read_torrent_items(error_boundary.create_qbit_client())
        except (
            ConfigError,
            OSError,
            QbitAuthenticationError,
            QbitConnectionError,
        ):
            pass
        except Exception as error:
            if not is_qbit_error(error):
                raise
    rendering.print_warning(
        f"The files of {name} were not read: its torrents were not listed."
    )
    return None


def _tell(scan: HardlinkScan, unread: int, bare: int, total: int) -> None:
    """Say on stderr what could not be read, so that no result reads as
    complete when it is not."""
    if unread:
        noun = "torrent" if total == 1 else "torrents"
        verb = "is" if unread == 1 else "are"
        # Opens with the count: kept apart per instance.
        _warn(
            f"{unread} of {total} {noun} could not be checked for hardlinks "
            f"and {verb} left out."
        )
    if bare:
        sit = "sits" if bare == 1 else "sit"
        _warn(
            f"{bare} of them {sit} on a disk where no file has a second "
            "hardlink. If you don't use hardlinks there, you don't need "
            "--not-hardlinked."
        )
    if not scan.complete:
        _warn(
            "Reading hardlinks stopped after "
            f"{SCAN_TIME_LIMIT_SECONDS:.0f} seconds."
        )


def _warn(message: str) -> None:
    # A change over several instances names each warning itself.
    if not rendering.warns_by_instance():
        message = error_boundary.about(message)
    rendering.print_warning(message)
