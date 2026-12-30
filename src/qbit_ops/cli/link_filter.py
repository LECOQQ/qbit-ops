"""`--not-hardlinked` on the command line: the disk read, and what it says."""

from __future__ import annotations

from qbit_core.features.hardlinks import SCAN_TIME_LIMIT_SECONDS, HardlinkScan
from qbit_core.features.link_filter import NotHardlinked
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.config import load_path_map

__all__ = ["not_hardlinked"]


def not_hardlinked() -> NotHardlinked:
    """The filter of one command, reading with the path map of the instance
    it is asked about."""
    return NotHardlinked(load_path_map, _tell)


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
