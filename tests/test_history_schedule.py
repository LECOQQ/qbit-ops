"""`qbit-ops history schedule` and `unschedule`: one line of a crontab."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_ops import history_schedule
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import history as history_commands
from qbit_ops.config import _forget_project_env_history
from qbit_ops.history_schedule import (
    EVERY_CHOICES,
    NoCrontabError,
    ScheduleError,
    cron_line,
    our_lines,
    read_crontab,
    recording_command,
    replace_crontab,
    try_line,
    with_line,
)
from qbit_ops.tui_preferences import TuiPreferences, save_tui_preferences
from tests.fake_web_api import FakeWebApi, fake_web_api
from tests.support import (
    install_crontab,
    make_interactive,
    make_torrent,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="there is no cron on Windows"
)

SECRET = "s3cret-value-never-in-a-crontab"
MARK = "# added by qbit-ops history schedule"
THEIRS = (
    b'# mine\nMAILTO=""\n5 4 * * *\tbackup \xe9 100\\%  \r\n\n0 0 * * * x\n'
)
# Debian's, from 12 on, and Ubuntu's list these two bytes as text.
_AS_DEBIAN = f"""#!{sys.executable}
import os, sys
from pathlib import Path

kept = Path(os.environ["HOME"], "crontab")
if sys.argv[1] == "-l":
    listed = kept.read_bytes().replace(b"\\r", b"\\\\r")
    sys.stdout.buffer.write(listed.replace(b"\\b", b"\\\\b"))
else:
    kept.write_bytes(sys.stdin.buffer.read())
"""

runner = CliRunner()


class _Desk:
    """A home, with its settings, its crontab and an installed qbit-ops."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.bin = home / "bin"
        self.kept = home / "crontab"
        self.settings = home / ".config" / "qbit-ops" / ".env"
        self.bin.mkdir()
        self.settings.parent.mkdir(parents=True)
        self.program = self.script(
            "qbit-ops",
            f"#!{sys.executable}\nfrom qbit_ops.cli.app import app\n\napp()\n",
        )
        install_crontab(self.bin)

    def script(self, name: str, text: str) -> Path:
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)
        return path

    def answer_crontab(self, text: str) -> None:
        self.script("crontab", text)

    def connect(self, host: str, **others: str) -> None:
        """Set `host`, and `others` by the name of their instance."""
        lines = [f"QBIT_INSTANCES={','.join(['default', *others])}"]
        for name, each in {"": host, **others}.items():
            prefix = f"QBIT_{name.upper()}_" if name else "QBIT_"
            lines += [
                f"{prefix}HOST={each}",
                f"{prefix}USER=user",
                f"{prefix}PASSWORD={SECRET}",
            ]
        self.settings.write_text("\n".join(lines) + "\n")
        self.settings.chmod(0o600)

    @property
    def crontab(self) -> bytes | None:
        return self.kept.read_bytes() if self.kept.exists() else None


@pytest.fixture
def _environment() -> Iterator[None]:
    """Put back, after `monkeypatch` did its part, what the settings a test
    loads added: `desk` asks for this one first."""
    before = dict(os.environ)
    yield
    _forget_project_env_history()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def desk(_environment: None, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    desk = _Desk(Path.home())
    for name in list(os.environ):
        if name.startswith("QBIT_") or name == "TZ":
            del os.environ[name]
    os.environ["PATH"] = f"{desk.bin}:/usr/bin:/bin"
    monkeypatch.chdir(desk.home)
    monkeypatch.setattr(sys, "argv", [str(desk.program)])
    monkeypatch.setattr(history_schedule, "_login", lambda: ("user", desk.home))
    return desk


@pytest.fixture
def tried(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The lines run as cron would, each of them said to work."""
    lines: list[str] = []
    monkeypatch.setattr(history_commands, "_try", lines.append)
    return lines


@pytest.fixture
def web() -> Iterator[FakeWebApi]:
    with fake_web_api() as served:
        yield served


def _run(*arguments: str, answer: str = "") -> Any:
    return runner.invoke(app, ["history", *arguments], input=answer)


def _apply(*arguments: str) -> Any:
    return _run(*arguments, "--no-dry-run", "--yes")


def _line(desk: _Desk, minutes: str = "*/15", instance: str = "") -> str:
    return (
        f"{minutes} * * * * /usr/bin/env HOME={desk.home} "
        f"{desk.program} history record{instance} "
        f">/dev/null 2>&1 {MARK}"
    )


# --- the line -------------------------------------------------------------


@pytest.mark.parametrize("every", EVERY_CHOICES)
def test_the_line_runs_at_equal_intervals(every: int) -> None:
    minutes = cron_line("x", every).split(" * * * * ")[0]

    ran = [
        minute
        for minute in range(60)
        if minutes == str(minute)
        or minutes.startswith("*/")
        and minute % int(minutes[2:]) == 0
    ]

    assert ran == list(range(0, 60, every))


def test_a_percent_is_escaped_and_a_backslash_refused() -> None:
    assert cron_line("/a%b/x", 15).startswith("*/15 * * * * /a\\%b/x >")
    for path in ("/a\\b", "/a\nb"):
        with pytest.raises(ScheduleError, match="nothing was written"):
            cron_line(path, 15)


@pytest.mark.parametrize(
    "crontab",
    [b"", b"\n", THEIRS, THEIRS + b"\n\n", b"# qbit-ops history record\n"],
)
def test_adding_then_removing_the_line_gives_the_crontab_back(
    crontab: bytes,
) -> None:
    line = cron_line("x", 15)

    added = with_line(crontab, line)

    assert our_lines(added) == [line]
    assert added.endswith(b"\n")
    assert with_line(added, None) == crontab


def test_a_last_line_left_open_is_closed_first() -> None:
    assert with_line(b"0 0 * * * x", "ours") == b"0 0 * * * x\nours\n"


def test_the_line_is_replaced_where_it_was() -> None:
    old, new = cron_line("old", 5).encode(), cron_line("new", 30)
    crontab = b"a\n" + old + b"\n" + THEIRS + old + b"  \nb\n"

    assert with_line(crontab, new) == (
        b"a\n" + new.encode() + b"\n" + THEIRS + b"b\n"
    )


# --- the command it runs --------------------------------------------------


def test_the_command_carries_what_chooses_the_files_and_no_secret(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert recording_command([]) == (
        f"/usr/bin/env HOME={desk.home} {desk.program} history record"
    )

    monkeypatch.setenv("XDG_CONFIG_HOME", "/some folder/100%")
    monkeypatch.setenv("XDG_STATE_HOME", "relative/ignored")
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", "here.env")
    monkeypatch.setenv("TZ", "Europe/Paris")
    monkeypatch.setenv("QBIT_HOST", "http://user:" + SECRET + "@box:8080")
    monkeypatch.setenv("QBIT_PASSWORD", SECRET)
    monkeypatch.setenv("QBIT_API_KEY", SECRET)
    command = recording_command(["--instance", "box"])

    # Quoted whole: systemd takes no quote inside a word.
    assert " 'XDG_CONFIG_HOME=/some folder/100%' " in command
    assert shlex.split(command) == [
        "/usr/bin/env",
        f"HOME={desk.home}",
        "XDG_CONFIG_HOME=/some folder/100%",
        f"QBIT_OPS_ENV_FILE={desk.home}/here.env",
        "TZ=Europe/Paris",
        str(desk.program),
        "history",
        "record",
        "--instance",
        "box",
    ]


@pytest.mark.parametrize(
    ("installed", "on_path"),
    [
        (".local/share/uv/tools/qbit-ops/bin", True),
        ("Cellar/qbit-ops/0.10.0/libexec/bin", True),
        ("project/.venv/bin", False),
    ],
)
def test_the_line_names_the_link_that_stays_through_an_upgrade(
    desk: _Desk,
    monkeypatch: pytest.MonkeyPatch,
    installed: str,
    on_path: bool,
) -> None:
    program = desk.home / installed / "qbit-ops"
    program.parent.mkdir(parents=True)
    desk.program.rename(program)
    if on_path:
        desk.program.symlink_to(program)
    monkeypatch.setattr(sys, "argv", [str(program)])

    named = recording_command([]).split()[2]

    assert named == str(desk.program if on_path else program)


@pytest.mark.parametrize(
    "folder",
    [
        ".cache/uv/archive-v0/3f/bin",
        "Library/Caches/uv/archive-v0/3f/bin",
        "elsewhere/archive-v0/3f/bin",
        ".cache/pipx/3f/bin",
    ],
)
def test_a_program_run_from_a_cache_is_refused(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    program = desk.home / folder / "qbit-ops"
    program.parent.mkdir(parents=True)
    desk.program.rename(program)
    monkeypatch.setattr(sys, "argv", [str(program)])

    result = _apply("schedule")

    assert result.exit_code == 1
    assert 'uv tool install "qbit-ops[tui]"' in " ".join(result.stderr.split())
    assert desk.crontab is None


# --- reading and writing the crontab --------------------------------------


@pytest.mark.parametrize(
    "said",
    [
        "no crontab for user",
        "crontab: no crontab for user",
        "crontab: can't open 'user': No such file or directory",
    ],
    ids=["debian", "bsd", "busybox"],
)
def test_no_crontab_yet_reads_as_an_empty_one(desk: _Desk, said: str) -> None:
    desk.answer_crontab(f'#!/bin/sh\necho "{said}" >&2\nexit 1\n')

    assert read_crontab() == b""


@pytest.mark.parametrize(
    "answers",
    [
        'echo "You (user) are not allowed to use this program" >&2; exit 1',
        "echo \"crontab: can't open '/var/cron/user': Denied\" >&2; exit 1",
        "echo '0 0 * * * x'; echo 'no crontab for user' >&2; exit 1",
        "exit 1",
    ],
)
def test_a_crontab_that_cannot_be_read_is_never_taken_as_empty(
    desk: _Desk, tried: list[str], answers: str
) -> None:
    desk.answer_crontab(
        f'#!/bin/sh\n[ "$1" = - ] && touch {desk.kept}\n{answers}\n'
    )

    for command in ("schedule", "unschedule"):
        result = _apply(command)

        assert result.exit_code == 1
        assert "cannot be read" in result.stderr
    assert (desk.crontab, tried) == (None, [])


@pytest.mark.parametrize("command", ["schedule", "unschedule"])
def test_windows_line_ends_debian_lists_as_text_are_not_written_back(
    desk: _Desk, tried: list[str], command: str
) -> None:
    desk.answer_crontab(_AS_DEBIAN)
    ours = _line(desk).encode() + b"\r\n" if command == "unschedule" else b""
    theirs = b"SHELL=/bin/bash\r\n# note\r\n5 4 * * * backup\n"
    desk.kept.write_bytes(theirs + ours)

    for asked in ([command], [command, "--no-dry-run", "--yes"]):
        result = _run(*asked)
        assert result.exit_code == 1
        assert "Windows line ends" in result.stderr
        assert "nothing was written" in result.stderr
    assert (desk.crontab, tried) == (theirs + ours, [])

    remedy = " ".join(result.stderr.split()).split("with `")[1].split("`")[0]
    subprocess.run(["/bin/sh", "-c", remedy], check=True)
    assert _apply(command).exit_code == 0
    left = theirs.replace(b"\r", b"")
    added = _line(desk).encode() + b"\n" if command == "schedule" else b""
    assert desk.crontab == left + added


def test_our_own_line_is_known_with_a_windows_line_end(desk: _Desk) -> None:
    desk.answer_crontab(_AS_DEBIAN)
    desk.kept.write_bytes(b"a\n" + _line(desk).encode() + b"\r\nb\n")

    assert _apply("unschedule").exit_code == 0
    assert desk.crontab == b"a\nb\n"


def test_a_crontab_changed_since_it_was_shown_is_left_alone(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.kept.write_bytes(THEIRS)
    monkeypatch.setattr(
        history_commands, "_try", lambda line: desk.kept.write_bytes(b"new\n")
    )

    result = _apply("schedule")

    assert result.exit_code == 1
    assert "changed in the meantime" in result.stderr
    assert desk.crontab == b"new\n"


@pytest.mark.parametrize(
    ("writes", "said"),
    [
        ("echo 'bad minute' >&2; exit 1", "did not change: bad minute."),
        ("echo x > {kept}", "does not read back as it was written"),
        ("cat > {kept}; chmod 0 {kept}", "cannot be read back after the write"),
    ],
)
def test_a_write_that_fails_is_said(
    desk: _Desk, writes: str, said: str
) -> None:
    desk.kept.write_bytes(THEIRS)
    desk.answer_crontab(
        f'#!/bin/sh\n[ "$1" = -l ] && exec cat {desk.kept}\n'
        + writes.format(kept=desk.kept)
        + "\n"
    )

    with pytest.raises(ScheduleError) as caught:
        replace_crontab(THEIRS, THEIRS + b"0 0 * * * y\n")

    assert said in str(caught.value)
    assert "othing was written" not in str(caught.value)


@pytest.mark.parametrize("contained", [False, True])
def test_without_cron_the_command_is_given_for_another_scheduler(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, contained: bool
) -> None:
    (desk.bin / "crontab").unlink()
    monkeypatch.setenv("PATH", str(desk.bin))
    monkeypatch.setattr(history_commands, "in_a_container", lambda: contained)

    result = _run("schedule", "--every", "30")

    assert result.exit_code == 1
    assert "There is no `crontab` command here." in result.stderr
    given = f"{desk.program} history record"
    assert (given in result.stderr) is not contained
    assert ("every 30 minutes" in result.stderr) is not contained
    assert ("crontab of the host" in result.stderr) is contained
    assert _run("unschedule").exit_code == 1


def test_windows_is_given_a_command_of_its_own(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        history_schedule, "os", SimpleNamespace(**{**vars(os), "name": "nt"})
    )
    monkeypatch.setattr(
        history_schedule, "_program", lambda: r"C:\some folder\qbit-ops.exe"
    )

    assert recording_command([]) == (
        r'"C:\some folder\qbit-ops.exe" history record'
    )
    with pytest.raises(NoCrontabError):
        read_crontab()

    # What that line has no room for is said.
    assert "Set for it too" not in _run("schedule").stderr
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(desk.settings))
    said = _run("schedule").stderr.replace("\n", "")
    assert f"in this shell: QBIT_OPS_ENV_FILE={desk.settings}" in said


# --- running the line as cron does ----------------------------------------


def test_the_line_is_tried_with_what_cron_gives_it(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_PASSWORD", SECRET)
    said = desk.home / "said %"
    desk.script(
        "qbit-ops",
        f"#!/bin/sh\n{{ pwd; env; [ -t 0 ] || echo off; }} > '{said}'\n",
    )

    try_line(cron_line(recording_command([]), 15), [], time.time())

    told = said.read_text().split("\n")
    assert told[0] == str(desk.home)
    assert "off" in told
    assert {each.split("=")[0] for each in told if "=" in each} <= {
        "HOME",
        "LOGNAME",
        "PATH",
        "SHELL",
        "COLUMNS",
        "PWD",
        "OLDPWD",
        "SHLVL",
        "_",
    }
    assert "PATH=/usr/bin:/bin" in told


def test_a_line_that_never_ends_is_stopped_with_what_it_started(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_schedule, "_TRY_SECONDS", 0.5)
    pid = desk.home / "pid"
    desk.script("qbit-ops", f"#!/bin/sh\nsleep 60 & echo $! > {pid}\nwait\n")

    with pytest.raises(ScheduleError, match="did not end"):
        try_line(cron_line(recording_command([]), 15), [], time.time())

    deadline = time.monotonic() + 5
    while _runs(int(pid.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _runs(int(pid.read_text()))


def _runs(pid: int) -> bool:
    asked = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    )
    return bool(asked.stdout.strip()) and not asked.stdout.startswith("Z")


def _from_the_shell(desk: _Desk, web: FakeWebApi) -> None:
    desk.settings.unlink()
    os.environ.update(
        QBIT_HOST=web.host, QBIT_USER="user", QBIT_PASSWORD=SECRET
    )


def _another_address(desk: _Desk, web: FakeWebApi) -> None:
    kept = desk.settings.read_text()
    _from_the_shell(desk, web)
    desk.settings.write_text(kept.replace("127.0.0.1", "localhost"))


def _a_command_of_this_session(desk: _Desk, web: FakeWebApi) -> None:
    vault = desk.script("vault", '#!/bin/sh\necho "${SESSION:?locked}"\n')
    kept = desk.settings.read_text().replace(
        f"QBIT_PASSWORD={SECRET}", f"QBIT_PASSWORD_COMMAND={vault}"
    )
    desk.settings.write_text(kept)
    os.environ["SESSION"] = SECRET


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        (_from_the_shell, "QBIT_HOST"),
        (_another_address, "another qBittorrent"),
        (_a_command_of_this_session, "QBIT_PASSWORD_COMMAND"),
    ],
)
def test_a_line_cron_could_not_run_is_never_written(
    desk: _Desk,
    web: FakeWebApi,
    arrange: Callable[[_Desk, FakeWebApi], None],
    said: str,
) -> None:
    desk.connect(web.host)
    desk.kept.write_bytes(THEIRS)
    arrange(desk, web)

    result = _apply("schedule")

    told = " ".join(result.stderr.split())
    assert result.exit_code == 1, result.output
    assert "Nothing was written: the line fails when run as cron" in told
    assert said in told
    assert str(desk.settings) in result.stderr.replace("\n", "")
    assert SECRET not in result.output
    assert desk.crontab == THEIRS


def test_a_server_that_is_off_is_not_taken_for_a_line_that_fails(
    desk: _Desk,
) -> None:
    desk.connect("http://127.0.0.1:1")

    result = _apply("schedule")

    assert result.exit_code == 1
    assert "as cron runs it" not in result.stderr
    assert desk.crontab is None


# --- the commands ---------------------------------------------------------


def test_a_preview_shows_the_line_and_writes_nothing(
    desk: _Desk, tried: list[str]
) -> None:
    result = _run("schedule")

    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "To add to your crontab:",
        _line(desk),
        "Nothing was written. Run again with --no-dry-run to apply.",
    ]
    assert (desk.crontab, tried) == (None, [])


def test_the_line_is_added_replaced_then_removed(
    desk: _Desk, tried: list[str]
) -> None:
    desk.kept.write_bytes(THEIRS)

    added = _apply("schedule")
    assert added.exit_code == 0, added.output
    assert desk.crontab == THEIRS + _line(desk).encode() + b"\n"
    assert "Done: cron records the history every 15 minutes." in added.stdout

    replaced = _apply("schedule", "--every", "60")
    assert desk.crontab == THEIRS + _line(desk, "0").encode() + b"\n"
    assert replaced.stdout.splitlines()[:4] == [
        "To take out of your crontab:",
        _line(desk),
        "To add to your crontab:",
        _line(desk, "0"),
    ]
    assert tried == [_line(desk), _line(desk, "0")]

    preview = _run("unschedule")
    assert _line(desk, "0") in preview.stdout
    assert desk.crontab == THEIRS + _line(desk, "0").encode() + b"\n"

    assert _apply("unschedule").exit_code == 0
    assert desk.crontab == THEIRS

    nothing = _apply("unschedule")
    assert nothing.exit_code == 0
    assert "qbit-ops has no line in your crontab" in nothing.stdout


def test_a_line_already_there_is_tried_again_and_not_written(
    desk: _Desk, tried: list[str]
) -> None:
    assert _apply("schedule").exit_code == 0
    desk.kept.chmod(0o400)

    assert "Nothing to change." in _run("schedule").stdout
    assert tried == [_line(desk)]
    assert "It works when run as cron runs it." in _apply("schedule").stdout

    assert tried == [_line(desk)] * 2


@pytest.mark.parametrize("command", ["schedule", "unschedule"])
def test_nothing_is_written_without_an_answer(
    desk: _Desk,
    tried: list[str],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    kept = _line(desk, "0").encode() + b"\n"
    desk.kept.write_bytes(kept)

    refused = _run(command, "--no-dry-run")
    assert refused.exit_code == 1
    assert "--yes" in refused.stderr

    make_interactive(monkeypatch)
    declined = _run(command, "--no-dry-run", answer="n\n")
    assert declined.exit_code == 0
    assert "Change your crontab?" in declined.output
    assert (desk.crontab, tried) == (kept, [])

    assert _run(command, "--no-dry-run", answer="y\n").exit_code == 0
    assert desk.crontab != kept


@pytest.mark.parametrize("every", ["0", "1", "7", "45", "61", "120"])
def test_an_interval_that_does_not_cut_an_hour_is_refused(
    desk: _Desk, every: str
) -> None:
    result = _run("schedule", "--every", every)

    assert result.exit_code == 4
    *most, last = map(str, EVERY_CHOICES)
    assert f"give {', '.join(most)} or {last}." in result.stderr


def test_nothing_is_scheduled_with_no_history_kept(
    desk: _Desk, tried: list[str]
) -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))

    result = _apply("schedule")

    assert result.exit_code == 1
    assert "Keep History is off" in result.stderr
    assert (desk.crontab, tried) == (None, [])


@pytest.mark.parametrize(
    ("asked", "named"),
    [
        ([], ""),
        (["--instance", "box"], " --instance box"),
        (["--instance", "default,box"], " --instance default,box"),
        (["--instance", "all"], " --instance all"),
    ],
)
def test_the_line_records_the_instances_of_the_command(
    desk: _Desk, tried: list[str], asked: list[str], named: str
) -> None:
    desk.connect(
        "http://one.example",
        box="http://two.example",
        spare="http://three.example",
    )

    result = _run("schedule", *asked)

    assert _line(desk, instance=named) in result.stdout, result.output


# --- all of it, as a user and cron run it ---------------------------------


def test_the_scheduled_line_fills_the_calendar(
    desk: _Desk, web: FakeWebApi
) -> None:
    with fake_web_api() as box:
        _fill_the_calendar(desk, web, box)


def _has_sent(web: FakeWebApi, mebibytes: int) -> None:
    web.answers["torrents/info"] = [
        make_torrent(uploaded=mebibytes * 1024**2, downloaded=0)
    ]


def _fill_the_calendar(desk: _Desk, web: FakeWebApi, box: FakeWebApi) -> None:
    _has_sent(web, 100)
    _has_sent(box, 100)
    desk.connect(web.host, box=box.host)
    desk.kept.write_bytes(THEIRS)

    def _shell(*arguments: str) -> str:
        done = subprocess.run(
            [str(desk.program), *arguments],
            env={"HOME": str(desk.home), "PATH": os.environ["PATH"]},
            cwd=desk.home,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    applied = _shell(
        *("history", "schedule", "--instance", "all"),
        *("--no-dry-run", "--yes"),
    )
    assert "Done: cron records" in applied
    [line] = our_lines(desk.kept.read_bytes())
    assert f"* * * * /usr/bin/env HOME={desk.home} {desk.program}" in line
    # The readings are dated to the second.
    time.sleep(1.1)
    _has_sent(web, 105)
    _has_sent(box, 107)
    ran = subprocess.run(
        ["/bin/sh", "-c", line.split(None, 5)[5]],
        # As under a crontab that sets another home for all its lines.
        env={"HOME": "/", "PATH": "/usr/bin:/bin", "SHELL": "/bin/sh"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert ran.stdout + ran.stderr == ""
    calendar = _shell("report", "--calendar", "--instance", "all")
    assert "5.0 MiB" in calendar, calendar
    assert "7.0 MiB" in calendar, calendar
    _shell("history", "unschedule", "--no-dry-run", "--yes")
    assert desk.crontab == THEIRS
