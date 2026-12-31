"""The line of the user's crontab that has cron record the history.

One line, told from the others by the comment it ends on: every other byte
of the crontab is kept, and `replace_crontab` alone writes it.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    trusted_env_file,
    xdg_base_directory,
)
from qbit_ops.history_store import HistoryFileError, load_history

__all__ = [
    "DEFAULT_EVERY",
    "EVERY_CHOICES",
    "NoCrontabError",
    "ScheduleError",
    "cron_line",
    "in_a_container",
    "left_out",
    "our_lines",
    "read_crontab",
    "recording_command",
    "replace_crontab",
    "try_line",
    "with_line",
]

DEFAULT_EVERY = 15
#: From 5 minutes to an hour, those that cut an hour into equal parts.
EVERY_CHOICES = (5, 6, 10, 12, 15, 20, 30, 60)

_MARK = "# added by qbit-ops history schedule"
# Cron mails what a command prints. A qBittorrent off at night would send a
# mail per run, for an outage the history already holds.
_SILENT = f" >/dev/null 2>&1 {_MARK}"
_CRONTAB_SECONDS = 30
# Past the 30 seconds a password command has.
_TRY_SECONDS = 120
_NO_CRONTAB = re.compile(
    r"\bno crontab for \S|can't open '[^'/]+': No such file", re.IGNORECASE
)
# The folders uv and pipx run a program from without installing it.
_CACHE_FOLDER = re.compile(r"\.cache|Caches|(archive|environments)-v\d+")


class ScheduleError(Exception):
    """Why the crontab was left as it is, or what to check in it."""


class NoCrontabError(ScheduleError):
    """This machine has no `crontab` command."""

    def __init__(self) -> None:
        super().__init__("There is no `crontab` command here.")


def cron_line(command: str, every: int) -> str:
    """The crontab line that runs `command` every `every` minutes."""
    if "\\" in command or "\n" in command:
        raise ScheduleError(
            "A path that holds a backslash or a line break cannot be written "
            "in a crontab: nothing was written."
        )
    minutes = "0" if every == 60 else f"*/{every}"
    # Cron reads a bare `%` as the end of the command.
    escaped = command.replace("%", "\\%")
    return f"{minutes} * * * * {escaped}{_SILENT}"


def recording_command(instance: Sequence[str]) -> str:
    """The shell command that records what this process would, `instance`
    being the words that name one: with absolute paths, and the variables
    that choose the files read here."""
    words = [str(_program()), "history", "record", *instance]
    if os.name == "nt":
        # Text to show: nothing is started from it.
        # nosemgrep
        return subprocess.list2cmdline(words)
    # `env` rather than the shell sets them: a systemd unit runs none.
    settings = [f"{name}={value}" for name, value in _carried().items()]
    return shlex.join(["/usr/bin/env", *settings, *words])


def left_out() -> list[str]:
    """The variables a Windows command line cannot carry, to be said."""
    if os.name != "nt":
        return []
    carried = _carried()
    del carried["HOME"]
    return [f"{name}={value}" for name, value in carried.items()]


def _carried() -> dict[str, str]:
    """What decides here which files are read, or on which day an amount
    counts, and may be otherwise under cron. Never a secret."""
    home = Path.home()
    # Always: a crontab may set another one for all its lines.
    carried = {"HOME": str(home)}
    for name, usual in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_STATE_HOME", ".local/state"),
    ):
        folder = xdg_base_directory(name, usual)
        if folder != home / usual:
            carried[name] = str(folder)
    if os.environ.get(APP_ENV_FILE_VARIABLE):
        carried[APP_ENV_FILE_VARIABLE] = os.path.abspath(trusted_env_file())
    if zone := os.environ.get("TZ"):
        carried["TZ"] = zone
    return carried


def _login() -> tuple[str, Path]:
    """The name and the home of the user, where cron takes them."""
    if os.name == "nt":
        return "", Path.home()
    import pwd

    entry = pwd.getpwuid(os.getuid())
    return entry.pw_name, Path(entry.pw_dir)


def _program() -> Path:
    """Where `qbit-ops` stays through an upgrade: the link found on `PATH`
    rather than the versioned folder it leads to."""
    started = Path(os.path.abspath(sys.argv[0]))
    if started.stem != "qbit-ops" or not started.is_file():
        beside = shutil.which("qbit-ops", path=str(Path(sys.executable).parent))
        if beside is None:
            raise ScheduleError(
                "The `qbit-ops` command was not found: nothing was written."
            )
        started = Path(beside)
    if any(_CACHE_FOLDER.fullmatch(part) for part in started.resolve().parts):
        raise ScheduleError(
            "This qbit-ops runs from a cache, as `uvx` and `pipx run` do: "
            "cron would lose it. Install it first, with "
            '`uv tool install "qbit-ops[tui]"`.'
        )
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isabs(folder):
            continue
        found = shutil.which(started.name, path=folder)
        if found and started.samefile(found):
            return Path(found)
    return started


def in_a_container() -> bool:
    """Whether this runs in a Docker or Podman container."""
    marks = (Path("/.dockerenv"), Path("/run/.containerenv"))
    return any(mark.exists() for mark in marks)


def read_crontab() -> bytes:
    """The crontab of the user, empty when there is none."""
    answer = _run_crontab("-l")
    if answer.returncode == 0:
        return answer.stdout
    if not answer.stdout and _NO_CRONTAB.search(_said(answer)):
        return b""
    # In doubt, never taken as empty: a write would then lose it.
    raise ScheduleError(
        f"Your crontab cannot be read: {_said(answer)}. Nothing was written."
    )


def replace_crontab(before: bytes, after: bytes) -> None:
    """Write `after` where the crontab still is `before`, and read it back."""
    if read_crontab() != before:
        raise ScheduleError(
            "Your crontab changed in the meantime: nothing was written. Run "
            "the command again."
        )
    answer = _run_crontab("-", text=after)
    try:
        found = read_crontab()
    except ScheduleError:
        raise ScheduleError(
            "Your crontab cannot be read back after the write: check it with "
            "`crontab -l`."
        ) from None
    if found == after:
        return
    if found == before:
        raise ScheduleError(f"Your crontab did not change: {_said(answer)}.")
    raise ScheduleError(
        "Your crontab does not read back as it was written: check it with "
        "`crontab -l`."
    )


def _run_crontab(
    argument: str, *, text: bytes = b""
) -> subprocess.CompletedProcess[bytes]:
    program = None if os.name == "nt" else shutil.which("crontab")
    if program is None:
        raise NoCrontabError
    environment = {**os.environ, "LC_ALL": "C"}
    # Set to N, Debian's shows a header that is not in the crontab.
    environment.pop("CRONTAB_NOHEADER", None)
    try:
        # A fixed argument, and no shell.
        # nosemgrep
        return subprocess.run(
            [program, argument],
            input=text,
            capture_output=True,
            env=environment,
            timeout=_CRONTAB_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ScheduleError(
            f"`crontab {argument}` did not run to its end: check your crontab "
            "with `crontab -l`."
        ) from None


def _said(answer: subprocess.CompletedProcess[bytes]) -> str:
    said = _on_one_line(answer.stderr).rstrip(".")
    return said or f"crontab exited with code {answer.returncode}"


def _on_one_line(text: bytes) -> str:
    return " ".join(text.decode("utf-8", "replace").split())


def our_lines(crontab: bytes) -> list[str]:
    """The lines of `crontab` that end on our comment."""
    return [
        line.decode("utf-8", "replace")
        for line in crontab.split(b"\n")
        if _is_ours(line)
    ]


def _is_ours(line: bytes) -> bool:
    # A line end of Windows, as Debian's lists it, may have been added.
    return line.rstrip().removesuffix(b"\\r").endswith(_MARK.encode())


def with_line(crontab: bytes, line: str | None) -> bytes:
    """`crontab` with `line` where ours was, at the end when it had none, or
    without ours for `None`. Every other byte is kept, or it is refused."""
    lines = crontab.split(b"\n")
    ours = [index for index, each in enumerate(lines) if _is_ours(each)]
    # How Debian's lists a carriage return: written back, it would be those
    # two characters, and break a `SHELL=` for every line below it.
    if any(each.endswith(b"\\r") and not _is_ours(each) for each in lines):
        raise ScheduleError(
            "Your crontab has Windows line ends, which cannot be written back "
            "as they were: nothing was written. Take them out with "
            "`crontab -l | sed 's/\\\\r$//' | crontab -`, then run the command "
            "again."
        )
    if line is not None:
        written = os.fsencode(line)
        if ours:
            lines[ours.pop(0)] = written
        elif lines[-1]:
            lines += [written, b""]
        else:
            lines.insert(-1, written)
    for index in reversed(ours):
        del lines[index]
    return b"\n".join(lines)


def try_line(line: str, histories: Sequence[Path], since: float) -> None:
    """Run `line` as cron would, for a connection known to work from here,
    and check that each of the `histories` got a reading after `since`."""
    # What cron hands to the shell, but for the part that hides the reason.
    command = line.split(None, 5)[5].replace("\\%", "%").removesuffix(_SILENT)
    code, said = _run_as_cron(command)
    if code == 0:
        if all(_reached(path, since) for path in histories):
            return
        said = "It records another qBittorrent than the one read from here."
    raise ScheduleError(
        "Nothing was written: the line fails when run as cron runs it. "
        f"{said} Cron has neither the variables of this shell nor your "
        f"session: the settings have to be in {trusted_env_file()}, and a "
        "password command has to answer without asking."
    )


def _reached(path: Path, since: float) -> bool:
    try:
        state = load_history(path).state
    except HistoryFileError:
        return False
    return state is not None and state.seen_at >= int(since)


def _run_as_cron(command: str) -> tuple[int, str]:
    """The exit code of `command`, given what the barest cron gives one, and
    what it said on stderr."""
    if os.name == "nt":
        raise NoCrontabError
    name, home = _login()
    # A session of its own: no terminal to ask anything on, as under cron.
    # nosemgrep
    with subprocess.Popen(
        ["/bin/sh", "-c", command],
        env={
            "HOME": str(home),
            "LOGNAME": name,
            "PATH": "/usr/bin:/bin",
            "SHELL": "/bin/sh",
            # Only so that no message is cut to a width.
            "COLUMNS": "1000",
        },
        cwd=home,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            _, told = process.communicate(timeout=_TRY_SECONDS)
        except BaseException as error:
            os.killpg(process.pid, signal.SIGKILL)
            if isinstance(error, subprocess.TimeoutExpired):
                return 1, f"It did not end within {_TRY_SECONDS} seconds."
            raise
    return process.returncode, _on_one_line(told).removeprefix("✗ ERROR ")
