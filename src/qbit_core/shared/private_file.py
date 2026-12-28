"""Write a text file only its owner can read, where file modes exist."""

import os
import secrets
import stat
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["close_to_others", "private_mode_note", "write_private_text"]


@dataclass(frozen=True)
class _Unshown:
    """Hold a text that may be secret where a traceback prints its locals."""

    value: str = field(repr=False)


def private_mode_note() -> str:
    """Return what a success message may add about the file's mode.

    Empty on Windows, where the mode restricts nobody.
    """
    return "" if os.name == "nt" else " (0600)"


def close_to_others(directory: Path) -> None:
    """Take group and other permissions off `directory`, if it is one.

    Owner permissions are never added: a read-only directory stays so.
    """
    with suppress(OSError):
        mode = directory.stat().st_mode
        if stat.S_ISDIR(mode) and mode & 0o077:
            directory.chmod(stat.S_IMODE(mode) & ~0o077)


def write_private_text(path: Path, text: str, *, temp_prefix: str) -> None:
    """Write `text` to `path`, readable by its owner only.

    A temporary file with a random name is created exclusively in the
    destination directory, forced to `0600` before the first byte
    whatever the umask, then `os.replace()`d over `path`: a failure keeps
    any previous content and removes the temporary file when it can,
    but a killed process (`SIGTERM`, `SIGKILL`) leaves it behind. A
    symlink at `path` is replaced, never followed. A temporary name
    already taken raises `FileExistsError` and removes nothing. Any
    `OSError` is raised as it is. On Windows the mode restricts nobody:
    the directory's permissions decide who reads.
    """
    content = _Unshown(text)
    del text
    temp_path = path.parent / f"{temp_prefix}{secrets.token_hex(16)}.tmp"
    try:
        with open(
            temp_path,
            "x",
            encoding="utf-8",
            opener=lambda name, flags: os.open(name, flags, 0o600),
        ) as handle:
            # Missing on Windows before Python 3.13.
            if hasattr(os, "fchmod"):
                os.fchmod(  # pyright: ignore[reportAttributeAccessIssue]
                    handle.fileno(), 0o600
                )
            handle.write(content.value)
        os.replace(temp_path, path)
    except BaseException as error:
        if not isinstance(error, FileExistsError):
            with suppress(OSError):
                temp_path.unlink()
        raise
