"""The canvas: alternative limits, backing up and restoring an instance."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from qbittorrentapi import APIConnectionError
from typer.testing import CliRunner

from qbit_core.features.backup import BackupExportError
from qbit_ops import changes_store
from qbit_ops.cli.app import app
from qbit_ops.history_store import note_backup
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import MOVING, STILL, Instance, run_now
from qbit_ops.tui.canvas.windows.backup import BackUpWindow, RestoreWindow
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.state import ConnectionState, TuiController
from qbit_ops.tui_preferences import TuiPreferences, save_tui_preferences
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    shell_on,
    wait,
)
from tests.support import FakeQbitClient, make_config
from tests.test_tui_canvas_instances import (
    SIZE,
    _app,
    _other_library,
    _ready,
    _screen,
    _until,
    listed,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["listed", "target"]

_LIMITS_CALLS = (
    "transfer_speed_limits_mode",
    "transfer_set_speed_limits_mode",
)


class _Work:
    """A `run` that keeps each work until the test runs it, one at a time
    as the application does."""

    def __init__(self) -> None:
        self.waiting: list[Callable[[], None]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self.waiting:
            return False

        def run() -> None:
            self.waiting.clear()
            run_now(work, done)

        self.waiting.append(run)
        return True

    def finish(self) -> None:
        self.waiting[0]()


class _Instances:
    """`home` on screen and `attic` beside it, each on its own client."""

    def __init__(self, **shell: Any) -> None:
        self.clients = {"home": library_client(), "attic": library_client()}
        # A connection opened later reads `clients` again.
        self.controllers = {
            name: TuiController(
                client_factory=lambda name=name: self.clients[name], host=HOST
            )
            for name in self.clients
        }
        self.controllers["attic"].refresh()
        self.current = "home"
        self.shell = Shell(
            self.controllers["home"],
            instances=self.rows,
            member=self.controllers.__getitem__,
            **shell,
        )
        read_again(self.shell)
        wait(self.shell, 6)

    def rows(self) -> list[Instance]:
        return [
            Instance(name, "127.0.0.1:1", each.state, name == self.current)
            for name, each in self.controllers.items()
        ]

    def manage(self, *keys: str) -> None:
        for key in ("o", "o", *keys):
            self.shell.press_key(key)
        assert isinstance(self.shell.stage.window, InstancesWindow)

    def writes(self) -> dict[str, list[bool | None]]:
        return {
            name: client.speed_limits_mode_writes
            for name, client in self.clients.items()
        }


def _limit_calls(client: FakeQbitClient) -> list[str]:
    return [name for name, _, _ in client.calls if name in _LIMITS_CALLS]


def _last(shell: Shell) -> str:
    return screen(shell).split("\n")[-1]


# -- alternative limits -------------------------------------------------------


def test_space_on_a_row_changes_that_instance_and_names_it() -> None:
    both = _Instances()
    both.manage("down")

    both.shell.press_key("space")

    assert both.writes() == {"home": [], "attic": [True]}
    assert "Alternative limits are on for attic" in screen(both.shell)
    # Read before the write, and again after it.
    assert _limit_calls(both.clients["attic"]) == [
        "transfer_speed_limits_mode",
        "transfer_set_speed_limits_mode",
        "transfer_speed_limits_mode",
    ]


def test_what_is_said_is_what_was_read_back() -> None:
    both = _Instances()
    both.manage()
    # The server keeps answering "off", whatever it is asked.
    both.clients["home"].speed_limits_mode_raw = "0"

    both.shell.press_key("space")

    said = screen(both.shell)
    assert "limits are off for home" in said
    assert "limits are on for" not in said


def test_what_was_said_of_a_row_leaves_with_the_mode_it_said() -> None:
    both = _Instances()
    client = both.clients["attic"]
    both.manage("down")
    both.shell.press_key("space")
    both.controllers["attic"].refresh()
    assert "limits are on for attic" in screen(both.shell)

    client.alt_speed_limits = False  # switched off elsewhere
    both.controllers["attic"].refresh()

    assert "limits are on" not in screen(both.shell)


def test_what_was_said_of_a_row_leaves_when_it_goes_silent() -> None:
    both = _Instances()
    both.manage("down")
    both.shell.press_key("space")
    assert "limits are on for attic" in screen(both.shell)

    both.controllers["attic"].apply_refresh_failure(
        qbittorrentapi.APIConnectionError("gone")
    )

    said = screen(both.shell)
    assert "limits are on" not in said
    assert "Check that qBittorrent is running there" in said


def test_a_change_not_confirmed_is_said_until_the_mode_is_read_again() -> None:
    def read_all() -> None:
        for controller in both.controllers.values():
            controller.refresh()

    # As in the application, the failure is followed at once by a reading.
    both = _Instances(refresh=read_all)
    client = both.clients["attic"]

    def lost(intended_state: bool | None = None) -> None:
        raise APIConnectionError("gone")

    client.transfer_set_speed_limits_mode = lost  # type: ignore[method-assign]
    both.manage("down")
    both.shell.press_key("space")
    # Long enough to be read, whatever was read since.
    wait(both.shell, 5)
    assert "limits for attic not confirmed" in screen(both.shell)

    # Silent: whether the change went through is still unknown.
    both.controllers["attic"].apply_refresh_failure(APIConnectionError("gone"))
    wait(both.shell, 5)
    assert "limits for attic not confirmed" in screen(both.shell)

    both.controllers["attic"].refresh()

    assert "not confirmed" not in screen(both.shell)


def test_a_refusal_of_a_row_leaves_when_it_answers_again() -> None:
    both = _Instances()
    both.controllers["attic"].state.connection = ConnectionState.RECONNECTING
    both.manage("down")
    both.shell.press_key("space")
    assert "attic is not answering." in screen(both.shell)

    both.controllers["attic"].refresh()

    assert "attic is not answering." not in screen(both.shell)


@pytest.mark.parametrize("where", ["overview", "window"])
def test_two_quick_presses_send_one_change(where: str) -> None:
    held = _Work()
    both = _Instances(run=held)
    if where == "window":
        both.manage()

    both.shell.press_key("space")
    both.shell.press_key("space")
    held.finish()
    assert both.writes()["home"] == [True]

    # Before the next reading reaches the screen, still the same wish.
    both.shell.press_key("space")
    held.finish()

    assert both.writes()["home"] == [True]


@pytest.mark.parametrize(
    ("connection", "said"),
    [
        (ConnectionState.CONNECTING, "attic is not answering."),
        (ConnectionState.RECONNECTING, "attic is not answering."),
        (ConnectionState.AUTH_FAILED, "attic: login refused."),
        (ConnectionState.CONFIG_FAILED, "attic: not configured."),
        (ConnectionState.HALTED, "attic: internal error."),
    ],
)
def test_nothing_is_sent_to_an_instance_that_gives_nothing(
    connection: ConnectionState, said: str
) -> None:
    both = _Instances()
    both.controllers["attic"].state.connection = connection
    both.manage("down")
    calls = len(both.clients["attic"].calls)

    both.shell.press_key("space")

    assert len(both.clients["attic"].calls) == calls
    assert f"{said} Nothing was changed." in screen(both.shell)


@pytest.mark.parametrize("way", ["escape", "leaving", "another window"])
def test_nothing_is_sent_once_the_window_is_left(way: str) -> None:
    held, left = _Work(), [False]
    both = _Instances(run=held, leaving=lambda: left[0])
    both.manage("down")
    both.shell.press_key("space")

    if way == "escape":
        both.shell.press_key("escape")
    elif way == "leaving":
        left[0] = True
    else:
        both.shell.press_key("+")
    held.finish()

    assert both.writes() == {"home": [], "attic": []}
    assert _limit_calls(both.clients["attic"]) == []


@pytest.mark.parametrize("way", ["escape", "leaving", "another window"])
def test_nothing_is_sent_when_it_is_left_while_the_mode_is_read(
    way: str,
) -> None:
    left = [False]
    both = _Instances(leaving=lambda: left[0])
    both.manage("down")
    client = both.clients["attic"]
    read = client.transfer_speed_limits_mode

    def then_left() -> str:
        if way == "escape":
            both.shell.press_key("escape")
        elif way == "leaving":
            left[0] = True
        else:
            both.shell.press_key("+")
        return read()

    client.transfer_speed_limits_mode = then_left  # type: ignore[method-assign]

    both.shell.press_key("space")

    assert both.writes() == {"home": [], "attic": []}
    assert "Alternative limits" not in screen(both.shell)


@pytest.mark.parametrize("way", ["another instance", "leaving"])
def test_nothing_is_sent_from_the_overview_once_it_is_left(way: str) -> None:
    held, left = _Work(), [False]
    both = _Instances(run=held, leaving=lambda: left[0])
    both.shell.press_key("space")

    if way == "leaving":
        left[0] = True
    else:
        both.current = "attic"
    held.finish()

    assert both.writes() == {"home": [], "attic": []}


def test_the_overview_changes_the_instance_on_screen() -> None:
    both = _Instances()

    both.shell.press_key("space")
    said = screen(both.shell)
    read_again(both.shell)
    home = both.controllers["home"]
    rates = home.collect_transfer_rates()
    assert rates is not None
    home.settle_rate_sample(home.open_rate_slot(), rates)
    # Past the notice: what is left is what the page reads.
    wait(both.shell, 7)

    assert both.writes() == {"home": [True], "attic": []}
    assert "Alternative limits are on for home" in said
    after = screen(both.shell)
    assert "Alternative limits are on" in after and "for home" not in after


def test_a_change_that_fails_says_so_and_quotes_no_key() -> None:
    both = _Instances()
    client = both.clients["home"]

    def refused(intended_state: bool | None = None) -> None:
        url = "https://t.example/UNMISTAKABLE-key/announce"
        raise APIConnectionError(f"refused {url}")

    client.transfer_set_speed_limits_mode = refused  # type: ignore[method-assign]

    both.shell.press_key("space")

    said = screen(both.shell)
    assert "Alternative limits for home not confirmed" in said
    assert "UNMISTAKABLE" not in said


def test_space_is_announced_where_it_acts() -> None:
    both = _Instances()
    # The Overview leaves it to its help, as the mockup does.
    assert "space" not in _last(both.shell)
    both.shell.press_key("?")
    said = screen(both.shell)
    assert re.search(r"Alternative Limits +space", said)
    both.shell.press_key("escape")

    both.manage()
    assert "space Alternative Limits" in _last(both.shell)

    # The entry that adds an instance has no limits.
    both.shell.press_key("down")
    both.shell.press_key("down")
    assert "space" not in _last(both.shell)
    both.shell.press_key("space")
    assert both.writes() == {"home": [], "attic": []}


@pytest.mark.parametrize(
    ("limited", "switch"),
    [(False, "●━━━"), (True, "━━━●")],
    ids=["off", "on"],
)
def test_the_limits_of_a_row_are_shown_as_a_switch(
    limited: bool, switch: str
) -> None:
    both = _Instances()
    both.clients["attic"].alt_speed_limits = limited
    both.controllers["attic"].refresh()
    both.manage("down")
    shown = rf"Alternative Limits +{switch} +│"
    assert re.search(shown, screen(both.shell))

    # Muted, it keeps what was last read.
    both.controllers["attic"].state.connection = ConnectionState.RECONNECTING

    said = screen(both.shell)
    assert "as Last Read" in said and re.search(shown, said)


def test_a_lone_shell_has_one_instance_to_change() -> None:
    client = library_client()
    shell = shell_on(client)

    shell.press_key("space")

    assert client.speed_limits_mode_writes == [True]
    assert "Alternative limits are on" in screen(shell)


@pytest.mark.parametrize("limited", [False, True], ids=["off", "on"])
def test_arriving_says_limited_in_place_of_the_time_left(
    limited: bool,
) -> None:
    client = library_client()
    client.alt_speed_limits = limited
    shell = shell_on(client)

    arriving = [
        line
        for line in screen(shell).splitlines()
        if re.search(r"example-[12]\.iso", line)
    ]
    assert ["limited" in line for line in arriving] == [limited] * 2


async def test_the_application_changes_the_instance_of_the_row(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "o")
        await _until(pilot, lambda: "2 torrents" in _screen(app))

        await pilot.press("down", "space")

        await _until(pilot, lambda: "limits are on for nas" in _screen(app))
        assert nas.speed_limits_mode_writes == [True]
        assert home.speed_limits_mode_writes == []


# -- the queue ----------------------------------------------------------------


def _queued(client: FakeQbitClient, downloads: int, uploads: int) -> None:
    client.preferences.update(
        queueing_enabled=True,
        max_active_downloads=downloads,
        max_active_uploads=uploads,
    )


def _queue_reads(client: FakeQbitClient) -> int:
    return sum(call[0] == "app_preferences" for call in client.calls)


def test_the_window_reads_the_queue_of_the_row_under_its_cursor() -> None:
    both = _Instances()
    _queued(both.clients["home"], 5, 20)
    _queued(both.clients["attic"], 3, 8)
    both.manage()
    wait(both.shell, 0.2)
    assert "5 down, 20 up" in screen(both.shell)
    assert _queue_reads(both.clients["attic"]) == 0

    for key in ("down", "up", "down"):
        both.shell.press_key(key)
        wait(both.shell, 0.2)

    said = screen(both.shell)
    assert "3 down, 8 up" in said and "5 down, 20 up" not in said
    assert _queue_reads(both.clients["home"]) == 1
    assert _queue_reads(both.clients["attic"]) == 1


def test_a_muted_instance_keeps_the_queue_last_read_and_is_not_asked() -> None:
    both = _Instances()
    _queued(both.clients["attic"], 3, 8)
    both.manage("down")
    wait(both.shell, 0.2)
    both.controllers["attic"].state.connection = ConnectionState.RECONNECTING
    both.shell.press_key("escape")
    before = _queue_reads(both.clients["attic"])

    both.manage("down")
    wait(both.shell, 0.2)

    assert "3 down, 8 up" in screen(both.shell)
    assert _queue_reads(both.clients["attic"]) == before


def test_the_queue_of_another_configuration_is_not_kept() -> None:
    both = _Instances()
    _queued(both.clients["home"], 5, 20)
    both.manage()
    wait(both.shell, 0.2)
    controller = both.controllers["home"]

    controller.reset_connection(HOST)

    assert controller.state.queue is None


# -- backing up ---------------------------------------------------------------

_KEY_URL = "https://t.example/UNMISTAKABLE-key/announce"


@pytest.fixture
def home_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`~`, empty."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _proposed(home: Path, name: str) -> Path:
    return home / f"qbit-ops-{name}-{date.today().isoformat()}.json"


def _exported(client: FakeQbitClient) -> bool:
    return any(
        name == "torrents_info" and kwargs.get("include_trackers")
        for name, _, kwargs in client.calls
    )


def _type(shell: Shell, path: str) -> None:
    assert isinstance(shell.stage.window, (BackUpWindow, RestoreWindow))
    for _ in range(200):
        shell.press_key("backspace")
    for character in path:
        shell.press_key("space" if character == " " else character)


def test_a_backup_holds_what_the_export_command_writes(
    runner: CliRunner,
    configure_qbit_backend,
    home_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = library_client(
        rss_rules={"films": {"enabled": True}},
        trackers_by_hash={f"{1:040x}": [{"url": _KEY_URL, "status": 2}]},
    )
    configure_qbit_backend(client=client)
    monkeypatch.setattr(
        "qbit_ops.tui.backup.load_qbit_config", lambda **_: make_config()
    )
    theirs, ours = home_folder / "theirs.json", home_folder / "ours.json"
    result = runner.invoke(app, ["backup", "export", "--output", str(theirs)])
    assert result.exit_code == 0

    summary = TuiController(client_factory=lambda: client).backups.write_backup(
        ours
    )

    written = [json.loads(each.read_text()) for each in (theirs, ours)]
    for each in written:
        del each["metadata"]["exported_at"]
    assert written[0] == written[1]
    assert summary == written[0]["summary"]
    # The keys are in the file, and in nothing handed back.
    assert _KEY_URL in ours.read_text()
    assert "UNMISTAKABLE" not in str(summary)
    if os.name != "nt":
        assert ours.stat().st_mode & 0o777 == 0o600


def test_b_backs_up_the_instance_of_the_row(home_folder: Path) -> None:
    both = _Instances()
    both.manage("down")

    both.shell.press_key("b")
    wait(both.shell, 0.1)
    before = screen(both.shell)
    both.shell.press_key("enter")

    assert "Back Up attic" in before and "5 torrents" in before
    assert f"~/{_proposed(home_folder, 'attic').name}" in before
    assert "It holds your tracker keys" in before
    written = json.loads(_proposed(home_folder, "attic").read_text())
    assert written["summary"]["torrents"] == 5
    assert _exported(both.clients["attic"])
    assert not _exported(both.clients["home"])
    assert both.shell.stage.window is None
    assert "Backed up attic, 5 torrents to ~/qbit-ops-attic" in screen(
        both.shell
    )


#: What the client connected to says of itself, another address than the
#: configuration read on the way.
_REACHED = "http://reached.example:1"


def test_a_backup_names_the_address_it_was_read_from(
    home_folder: Path,
) -> None:
    both = _Instances()
    both.clients["attic"].host = _REACHED  # type: ignore[attr-defined]
    both.manage("down")

    both.shell.press_key("b")
    wait(both.shell, 0.1)
    both.shell.press_key("enter")

    written = json.loads(_proposed(home_folder, "attic").read_text())
    assert written["metadata"]["qbit_host"] == _REACHED


@pytest.mark.parametrize(
    ("written", "another"), [(_REACHED, False), (HOST, True)]
)
def test_a_backup_file_is_compared_with_the_address_connected_to(
    home_folder: Path, written: str, another: bool
) -> None:
    both = _Instances()
    both.clients["attic"].host = _REACHED  # type: ignore[attr-defined]
    both.manage("down")
    both.shell.press_key("r")
    path = _backup_file(home_folder, metadata={"qbit_host": written})

    _type(both.shell, str(path))
    wait(both.shell, 0.1)

    assert _value(both.shell, "Tags Added") == "1"
    assert ("another address" in screen(both.shell)) is another


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("~/held.json", "that file exists"),
        ("~/dangling.json", "that file exists"),
        ("~/folder", "it is a folder"),
        ("~/absent/new.json", "its folder does not exist"),
    ],
)
def test_a_backup_replaces_nothing(
    home_folder: Path, typed: str, said: str
) -> None:
    (home_folder / "held.json").write_text("kept")
    (home_folder / "folder").mkdir()
    (home_folder / "dangling.json").symlink_to(home_folder / "nowhere")
    both = _Instances()
    both.manage()
    both.shell.press_key("b")

    _type(both.shell, typed)
    both.shell.press_key("enter")

    assert said in screen(both.shell)
    assert isinstance(both.shell.stage.window, BackUpWindow)
    assert (home_folder / "held.json").read_text() == "kept"
    assert (home_folder / "dangling.json").is_symlink()
    assert not (home_folder / "nowhere").exists()
    assert not _exported(both.clients["home"])


def test_a_file_that_appears_during_the_read_is_kept(
    home_folder: Path,
) -> None:
    client = library_client()
    target = home_folder / "late.json"
    read = client.torrents_info

    def meanwhile(*args: Any, **kwargs: Any) -> Any:
        target.write_text("theirs")
        return read(*args, **kwargs)

    client.torrents_info = meanwhile  # type: ignore[method-assign]
    controller = TuiController(client_factory=lambda: client)

    with pytest.raises(BackupExportError, match="exists"):
        controller.backups.write_backup(target)

    assert target.read_text() == "theirs"


@pytest.mark.parametrize("way", ["escape", "leaving", "another instance"])
def test_nothing_is_written_once_the_backup_window_is_left(
    home_folder: Path, way: str
) -> None:
    held, left = _Work(), [False]
    both = _Instances(run=held, leaving=lambda: left[0])
    both.manage("down")
    both.shell.press_key("b")
    wait(both.shell, 0.1)
    both.shell.press_key("enter")

    if way == "escape":
        both.shell.press_key("escape")
    elif way == "leaving":
        left[0] = True
    else:
        both.shell.stage.close()
    held.finish()

    assert list(home_folder.iterdir()) == []
    assert not _exported(both.clients["attic"])
    assert "Backed up" not in screen(both.shell)


def test_leaving_stops_the_read_of_a_large_library(
    home_folder: Path,
) -> None:
    client = library_client()
    left = [False]
    read = client.torrents_trackers

    def one(torrent_hash: str) -> Any:
        left[0] = True
        return read(torrent_hash)

    client.torrents_trackers = one  # type: ignore[method-assign]
    controller = TuiController(client_factory=lambda: client)

    held = controller.backups.write_backup(
        home_folder / "cut.json", lambda: not left[0]
    )

    assert held is None
    assert list(home_folder.iterdir()) == []
    assert [name for name, _, _ in client.calls].count("rss_rules") == 0


def test_quitting_waits_for_the_file_to_be_written(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemons: list[bool] = []
    monkeypatch.setattr(
        "qbit_ops.tui.backup.write_export_file",
        lambda path, state: daemons.append(threading.current_thread().daemon),
    )
    controller = TuiController(client_factory=library_client)
    # As the application works: on a thread that quitting does not wait for.
    worker = threading.Thread(
        target=controller.backups.write_backup,
        args=(home_folder / "held.json",),
        daemon=True,
    )

    worker.start()
    worker.join(10)

    assert daemons == [False]


def test_a_backup_that_fails_says_so_and_quotes_no_key(
    home_folder: Path,
) -> None:
    both = _Instances()

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"refused {_KEY_URL}")

    both.manage()
    both.shell.press_key("b")
    both.clients["home"].torrents_info = refused  # type: ignore[method-assign]
    both.shell.press_key("enter")

    said = screen(both.shell)
    assert "refused" in said and "UNMISTAKABLE" not in said
    assert isinstance(both.shell.stage.window, BackUpWindow)
    assert list(home_folder.iterdir()) == []


def test_rules_that_cannot_be_read_are_said(home_folder: Path) -> None:
    both = _Instances()
    both.clients["home"].rss_rules_error = APIConnectionError("no")
    both.manage()
    both.shell.press_key("b")
    wait(both.shell, 0.1)
    before = screen(both.shell)

    both.shell.press_key("enter")

    assert "unknown" in before
    assert "without its RSS rules" in screen(both.shell)
    written = json.loads(_proposed(home_folder, "home").read_text())
    assert written["rss_rules"] is None


def test_a_relative_file_says_its_folder(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home_folder / "here").mkdir()
    monkeypatch.chdir(home_folder / "here")
    both = _Instances()
    both.manage()
    both.shell.press_key("b")
    assert "In /" not in screen(both.shell)

    _type(both.shell, "mine.json")
    before = screen(both.shell)
    both.shell.press_key("enter")

    assert "/here" in before
    assert (home_folder / "here" / "mine.json").is_file()
    assert "/here/mine.json" in screen(both.shell)


def _under(shell: Shell, said: str) -> tuple[str, str]:
    """What the sheet holds on the line under `said`, and the line after."""
    lines = screen(shell).split("\n")
    at = next(at for at, line in enumerate(lines) if said in line)
    where = lines[at].index(said)
    left = lines[at].rfind("│", 0, where)
    right = lines[at].index("│", where)
    return lines[at + 1][left + 1 : right], lines[at + 2]


def _row_of(shell: Shell, said: str) -> int:
    lines = screen(shell).split("\n")
    return next(at for at, line in enumerate(lines) if said in line)


def test_the_warnings_of_a_backup_stand_off_its_buttons(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home_folder / "here").mkdir()
    monkeypatch.chdir(home_folder / "here")
    both = _Instances()
    both.manage()
    both.shell.press_key("b")
    wait(both.shell, 0.1)
    under, then = _under(both.shell, "keep it like a password.")
    assert not under.strip() and "╭────────────────╮" in then
    top = _row_of(both.shell, "Back Up home")

    _type(both.shell, "mine.json")

    under, then = _under(both.shell, "/here")
    assert not under.strip() and "╭────────────────╮" in then
    # The line that appears does not move what is above it.
    assert _row_of(both.shell, "Back Up home") == top


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"metadata": {"qbit_host": "https://other.example"}},
    ],
)
def test_the_warnings_of_a_restore_stand_off_its_buttons(
    home_folder: Path, fields: dict[str, Any]
) -> None:
    both = _restoring(_backup_file(home_folder, **fields))

    # The last of the notes, several lines down.
    under, then = _under(both.shell, "will not restore that change.")

    assert not under.strip() and "╭────────────────╮" in then


@pytest.mark.parametrize(
    "typed",
    [
        "~/passkey=UNMISTAKABLE0123.json",
        "passkey=UNMISTAKABLE0123.json",
        "{home}/passkey=UNMISTAKABLE0123.json",
    ],
)
def test_the_end_message_quotes_no_key_of_a_file_name(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    monkeypatch.chdir(home_folder)
    both = _Instances()
    both.manage("down")
    both.shell.press_key("b")

    _type(both.shell, typed.format(home=home_folder))
    both.shell.press_key("enter")
    shown = screen(both.shell)

    assert (home_folder / "passkey=UNMISTAKABLE0123.json").is_file()
    assert "Backed up attic, 5 torrents to " in shown
    assert "UNMISTAKABLE" not in shown


@pytest.mark.parametrize(
    "connection",
    [ConnectionState.RECONNECTING, ConnectionState.AUTH_FAILED],
)
def test_b_opens_nothing_on_an_instance_that_gives_nothing(
    connection: ConnectionState,
) -> None:
    both = _Instances()
    both.controllers["attic"].state.connection = connection
    both.manage("down")

    both.shell.press_key("b")

    assert isinstance(both.shell.stage.window, InstancesWindow)
    assert "Nothing was changed." in screen(both.shell)


def test_b_is_announced_on_an_instance_only() -> None:
    both = _Instances()
    both.manage()
    assert "b Back Up" in _last(both.shell)

    both.shell.press_key("down")
    both.shell.press_key("down")
    assert "Back Up" not in _last(both.shell)
    both.shell.press_key("b")

    assert isinstance(both.shell.stage.window, InstancesWindow)


async def test_the_application_backs_up_the_instance_of_the_row(
    listed: None, home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_NAS_USER", "operator")
    monkeypatch.setenv("QBIT_NAS_PASSWORD", "UNMISTAKABLE-password")
    home, nas = library_client(), _other_library()
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "o")
        await _until(pilot, lambda: "2 torrents" in _screen(app))
        await pilot.press("down", "b")
        await _until(pilot, lambda: "RSS Rules" in _screen(app))

        await pilot.press("enter")

        await _until(pilot, lambda: "Backed up nas" in _screen(app))
        written = json.loads(_proposed(home_folder, "nas").read_text())
        assert written["summary"]["torrents"] == 2
        assert written["metadata"]["qbit_user"] == "operator"


# -- restoring ----------------------------------------------------------------

_WRITE_CALLS = (
    "torrents_create_category",
    "torrents_set_category",
    "torrents_add_tags",
    "torrents_add_trackers",
    "rss_set_rule",
)


def _hash(number: int) -> str:
    return f"{number:040x}"


def _backup_file(folder: Path, **fields: Any) -> Path:
    """One torrent to fill in, one whose category stays, one as it is, one
    not there, and one rule."""
    held = {
        "metadata": {"qbit_host": HOST},
        "torrents": [
            {
                "hash": _hash(1),
                "category": "films",
                "tags": ["kept"],
                "trackers": [{"url": _KEY_URL}],
            },
            {"hash": _hash(2), "category": "films"},
            {"hash": _hash(3)},
            {"hash": "f" * 40},
        ],
        "rss_rules": {"UNMISTAKABLE-rule": {"enabled": True}},
        **fields,
    }
    path = folder / "held.json"
    path.write_text(json.dumps(held))
    return path


def _categorised(client: FakeQbitClient) -> FakeQbitClient:
    client.torrents[1]["category"] = "other"
    return client


def _writes(client: FakeQbitClient) -> list[str]:
    return [name for name, _, _ in client.calls if name in _WRITE_CALLS]


def _restoring(path: Path | str, **shell: Any) -> _Instances:
    """The restore window of `attic`, `path` typed and read."""
    both = _Instances(**shell)
    _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(path))
    wait(both.shell, 0.1)
    _arm(both.shell)
    return both


def _arm(shell: Shell) -> None:
    """Draw the preview and the image after it, which starts the delay of
    "Restore", then wait it out."""
    screen(shell)
    wait(shell, 0.05)
    screen(shell)
    wait(shell, 1.1)


def _lit(shell: Shell) -> bool:
    """Whether the footer offers "enter Restore", not dimmed."""
    frame = shell.draw(120, 36)
    row = frame.text().splitlines()[-1]
    at = row.find("enter Restore")
    return at >= 0 and frame.rows[-1][at].ink != shell.stage.palette.faint


def _value(shell: Shell, label: str) -> str:
    found = re.search(rf"{label}\s+(\S+)", screen(shell))
    return "" if found is None else found[1].strip("│")


def test_r_previews_then_restores_the_instance_of_the_row(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    preview = screen(both.shell)
    assert _writes(both.clients["attic"]) == []

    both.shell.press_key("enter")

    assert "Restore attic" in preview
    assert "UNMISTAKABLE" not in preview
    assert "1 rule is on" in preview
    assert _writes(both.clients["attic"]) == [
        "torrents_create_category",
        "torrents_set_category",
        "torrents_add_tags",
        "torrents_add_trackers",
        "rss_set_rule",
    ]
    assert _writes(both.clients["home"]) == []
    assert both.shell.stage.window is None
    assert "Restored attic: 1 torrent and 1 RSS rule changed" in screen(
        both.shell
    )


def test_the_preview_counts_what_changes_and_what_does_not_come_back(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))

    counts = {
        label: _value(both.shell, label)
        for label in (
            "Categories Created",
            "Categories Filled In",
            "Tags Added",
            "Trackers Added",
            "RSS Rules Added",
            "Already the Same",
            "Not Here, Left Out",
            "Other Category, Kept",
        )
    }

    assert list(counts.values()) == ["1"] * 8


def test_a_category_to_create_is_listed_only_when_there_is_one(
    home_folder: Path,
) -> None:
    both = _Instances()
    both.clients["attic"].categories["films"] = {"name": "films"}
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)

    assert "Categories Created" not in screen(both.shell)
    assert _value(both.shell, "Categories Filled In") != ""


def test_a_restore_writes_nothing_more_after_an_internal_error(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    create = client.torrents_create_category

    def stopped(**kwargs: Any) -> Any:
        both.controllers["attic"].state.connection = ConnectionState.HALTED
        return create(**kwargs)

    client.torrents_create_category = stopped  # type: ignore[method-assign]

    both.shell.press_key("enter")

    assert _writes(client) == ["torrents_create_category"]


@pytest.mark.parametrize("way", ["a failure", "a stop"])
def test_a_category_created_is_not_nothing_changed(
    home_folder: Path, way: str
) -> None:
    both = _restoring(_backup_file(home_folder, rss_rules=None))
    client = both.clients["attic"]
    client.torrents = client.torrents[1:2]
    client.torrents[0]["category"] = ""
    client.torrents[0]["hash"] = _hash(2)
    both.shell.press_key("enter")  # the library changed: shown again
    _arm(both.shell)
    if way == "a failure":
        client.set_category_error = RuntimeError("refused")
    else:
        send = client.torrents_create_category

        def then_left(name: str, **kwargs: Any) -> None:
            both.shell.press_key("escape")
            send(name, **kwargs)

        client.torrents_create_category = then_left  # type: ignore[method-assign]

    both.shell.press_key("enter")

    assert client.created_categories == ["films"]
    said = screen(both.shell)
    assert "1 category created" in said
    assert "nothing changed" not in said


def test_a_category_that_stays_is_listed_only_when_there_is_one(
    home_folder: Path,
) -> None:
    both = _Instances()
    both.manage()
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)

    assert "Other Category" not in screen(both.shell)
    assert _value(both.shell, "Already the Same") == "1"


_UNSOURCED = "This file does not say where it comes from."


@pytest.mark.parametrize(
    ("address", "said"),
    [
        (HOST, None),
        (f"{HOST}/", None),
        ("https://other.example:8080", "https://other.example:8080"),
        ("http://[", _UNSOURCED),
        ("https://u:UNMISTAKABLE-pass@b.example", "https://b.example"),
        ("https://a\x1b[2J\u202eb.example", _UNSOURCED),
        ("https://b\u202e.example", "https://b\\u202e.example"),
        (12, _UNSOURCED),
        (None, _UNSOURCED),
        ("", _UNSOURCED),
        ("   ", _UNSOURCED),
    ],
)
def test_a_file_of_another_address_is_said(
    home_folder: Path, address: Any, said: str | None
) -> None:
    both = _restoring(
        _backup_file(home_folder, metadata={"qbit_host": address})
    )

    shown = screen(both.shell)

    assert ("another address" in shown) is (said not in (None, _UNSOURCED))
    assert (_UNSOURCED in shown) is (said == _UNSOURCED)
    assert said is None or said in shown
    assert "Restore attic" in shown
    assert "\x1b" not in shown and "\u202e" not in shown
    assert "UNMISTAKABLE" not in shown


@pytest.mark.parametrize("metadata", [{}, None, "old", []])
def test_a_file_without_its_origin_is_said(
    home_folder: Path, metadata: Any
) -> None:
    both = _restoring(_backup_file(home_folder, metadata=metadata))

    assert _UNSOURCED in screen(both.shell)


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (260, 80)])
def test_every_warning_leaves_the_buttons_on_screen(
    home_folder: Path, size: tuple[int, int]
) -> None:
    address = "https://seen-first." + "long." * 1000 + "seen-last.example"
    path = _backup_file(
        home_folder,
        metadata={"qbit_host": address},
        rss_rules={
            "UNMISTAKABLE-rule": {"enabled": True},
            "held": {"mustContain": "film"},
        },
    )
    both = _restoring(path)
    client = both.clients["attic"]
    client.rules["held"] = {"mustContain": "show"}
    both.shell.press_key("enter")  # shown again: everything is said at once
    _arm(both.shell)

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("gone " * 1000)

    client.torrents_info = refused  # type: ignore[method-assign]
    both.shell.press_key("enter")

    shown = screen(both.shell, *size)

    for said in (
        "gone",
        "The instance changed",
        "1 rule is on",
        "another address: ",
        "https://seen-first.",
        "seen-last.example",
        "1 rule differs",
        "Categories Created",
        "Other Category, Kept",
        # The whole sheet is on screen, down to its own bottom edge.
        "╰" + "─" * (RestoreWindow.width - 2) + "╯",
        "Restore attic",
    ):
        assert said in shown
    assert shown.count("╭────────────────╮") == 2
    # The fullest sheet is whole on screen, so its button still lights.
    _arm(both.shell)
    assert _lit(both.shell)


@pytest.mark.parametrize("times", [1700, 5000])
@pytest.mark.parametrize(
    "unseen",
    [
        "\u200d",
        "\u0301",
        "\u1160",
        "\ufe0f",
        # Of no width either, and where a text is split into words.
        "\u2028",
        "\u2029",
        "\u200d\u2028",
        "\u200d\u2029",
        "\u0301\u2028",
        "\u0301\u2029",
    ],
)
def test_a_character_of_no_width_in_the_address_takes_no_line(
    home_folder: Path, unseen: str, times: int
) -> None:
    address = f"https://a{unseen * times}.example"
    both = _restoring(
        _backup_file(home_folder, metadata={"qbit_host": address})
    )

    shown = screen(both.shell, 120, 36)

    for said in (
        "Restore attic",
        "1 rule is on",
        "another address: ",
        ".example",
        "Categories Created",
        "Other Category, Kept",
        "╰" + "─" * (RestoreWindow.width - 2) + "╯",
    ):
        assert said in shown
    assert shown.count("╭────────────────╮") == 2
    assert "esc" in shown.splitlines()[-1]


def test_a_long_address_is_bounded_as_the_preview_is_read(
    home_folder: Path,
) -> None:
    address = f"https://seen-first.{'a' * 2_000_000}.seen-last.example"
    path = _backup_file(home_folder, metadata={"qbit_host": address})
    controller = TuiController(client_factory=library_client, host=HOST)

    preview = controller.backups.read_restore_preview(path)

    assert preview is not None and preview.other_address is not None
    assert preview.other_address.startswith("https://seen-first.")
    assert preview.other_address.endswith(".seen-last.example")
    assert len(preview.other_address) <= 1200


def test_no_separator_stays_in_the_address_of_another_instance(
    home_folder: Path,
) -> None:
    address = "https://a\u200d\u2028b\u200d\u2029c.example"
    path = _backup_file(home_folder, metadata={"qbit_host": address})
    controller = TuiController(client_factory=library_client, host=HOST)

    preview = controller.backups.read_restore_preview(path)

    assert preview is not None and preview.other_address is not None
    assert ".example" in preview.other_address
    assert preview.other_address.splitlines() == [preview.other_address]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (260, 80)])
def test_a_refused_send_keeps_the_warnings(
    home_folder: Path, size: tuple[int, int]
) -> None:
    both = _restoring(
        _backup_file(
            home_folder, metadata={"qbit_host": "https://other.example"}
        )
    )
    client = both.clients["attic"]

    def lost(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"gone {_KEY_URL} " * 9)

    client.torrents_info = lost  # type: ignore[method-assign]
    both.shell.press_key("enter")

    shown = screen(both.shell, *size)

    for said in ("gone", "1 rule is on", "another address", "Restore attic"):
        assert said in shown
    assert "UNMISTAKABLE" not in shown
    assert shown.count("╭────────────────╮") == 2


def test_a_restore_on_an_empty_library_adds_the_rules_alone(
    home_folder: Path,
) -> None:
    both = _Instances()
    client = both.clients["attic"]
    client.torrents = []
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    assert _value(both.shell, "Not Here, Left Out") == "4"
    _arm(both.shell)

    both.shell.press_key("enter")

    assert _writes(client) == ["rss_set_rule"]
    assert "Restored attic: 1 RSS rule changed" in screen(both.shell)


def test_a_lost_instance_is_said_and_nothing_is_sent(
    home_folder: Path,
) -> None:
    both = _Instances()
    client = both.clients["attic"]
    both.manage("down")

    def lost(*args: Any, **kwargs: Any) -> Any:
        raise qbittorrentapi.APIConnectionError(f"gone {_KEY_URL}")

    client.torrents_info = lost  # type: ignore[method-assign]
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    both.shell.press_key("enter")

    said = screen(both.shell)
    assert isinstance(both.shell.stage.window, RestoreWindow)
    assert "UNMISTAKABLE" not in said and "Reading" not in said
    assert _writes(client) == []


def test_a_failed_preview_is_read_again(home_folder: Path) -> None:
    both = _Instances()
    client = both.clients["attic"]
    read = client.torrents_info

    def lost_once(*args: Any, **kwargs: Any) -> Any:
        client.torrents_info = read  # type: ignore[method-assign]
        raise qbittorrentapi.APIConnectionError("gone")

    client.torrents_info = lost_once  # type: ignore[method-assign]
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    screen(both.shell)
    assert "enter Try Again" in _last(both.shell)

    both.shell.press_key("enter")
    wait(both.shell, 0.1)

    assert _value(both.shell, "Tags Added") == "1"
    assert "enter Try Again" not in _last(both.shell)
    assert _writes(client) == []


def test_categories_answered_by_a_text_are_said_unreadable(
    home_folder: Path,
) -> None:
    both = _Instances()
    client = both.clients["attic"]
    client.torrents_categories = lambda: "Forbidden"  # type: ignore
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)

    said = " ".join(screen(both.shell).replace("│", " ").split())

    assert "not a list of categories" in said
    assert "'str'" not in said and "unexpected" not in said
    assert _writes(client) == []


@pytest.mark.parametrize(
    "held",
    [
        "not json",
        "[]",
        '{"torrents": 3}',
        '{"torrents": [{"hash": "a", "tags": "one"}]}',
        "[" * 100_000,
    ],
    ids=["text", "list", "no torrents", "tags", "nested"],
)
def test_what_is_not_a_backup_is_refused(home_folder: Path, held: str) -> None:
    (home_folder / "held.json").write_text(held)
    both = _restoring("~/held.json")

    both.shell.press_key("enter")

    assert "This is not a qbit-ops backup." in screen(both.shell)
    assert isinstance(both.shell.stage.window, RestoreWindow)
    assert both.clients["attic"].calls.count(("rss_rules", (), {})) == 0
    assert _writes(both.clients["attic"]) == []


def test_what_is_not_a_backup_is_a_warning_with_nothing_to_send(
    home_folder: Path,
) -> None:
    (home_folder / "held.json").write_text("not json")
    both = _restoring("~/held.json")
    wait(both.shell, 2)
    frame = both.shell.draw(120, 36)
    said = "This is not a qbit-ops backup."
    row, line = next(
        (row, line)
        for row, line in enumerate(frame.text().splitlines())
        if said in line
    )

    assert frame.rows[row][line.index(said)].ink == (
        both.shell.stage.palette.warning
    )
    button = next(
        (row, line.rindex("Restore"))
        for row, line in enumerate(frame.text().splitlines())
        if "Cancel" in line and "Restore" in line
    )
    assert frame.rows[button[0]][button[1]].ink == (
        both.shell.stage.palette.faint
    )
    assert "Try Again" not in frame.text()
    assert "enter" not in _last(both.shell)


@pytest.mark.parametrize(
    "failing",
    [OSError(5, "Input/output error"), FileNotFoundError(2, "gone")],
    ids=["cut while read", "gone since it was seen"],
)
def test_a_read_that_fails_keeps_its_retry(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch, failing: OSError
) -> None:
    path = _backup_file(home_folder)
    read = Path.read_text
    failed: list[Path] = []

    def fails_once(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path and not failed:
            failed.append(self)
            raise failing
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fails_once)
    both = _Instances()
    _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(path))
    wait(both.shell, 0.1)

    assert failed == [path]
    assert "The file cannot be read." in screen(both.shell)
    assert "not a qbit-ops backup" not in screen(both.shell)
    assert "enter Try Again" in _last(both.shell)

    both.shell.press_key("enter")
    wait(both.shell, 0.1)

    assert _value(both.shell, "Tags Added") == "1"
    assert _writes(both.clients["attic"]) == []


@pytest.mark.parametrize("typed", ["~/absent.json", "~/folder"])
def test_a_path_that_names_no_file_reads_nothing(
    home_folder: Path, typed: str
) -> None:
    (home_folder / "folder").mkdir()
    both = _restoring(typed)

    both.shell.press_key("enter")

    assert "No file there." in screen(both.shell)
    assert _writes(both.clients["attic"]) == []


def test_a_file_that_adds_nothing_cannot_be_restored(
    home_folder: Path,
) -> None:
    both = _restoring(
        _backup_file(home_folder, torrents=[{"hash": _hash(3)}], rss_rules=None)
    )

    both.shell.press_key("enter")

    said = screen(both.shell)
    assert "Nothing to restore." in said
    assert "they could not be read" in said
    assert isinstance(both.shell.stage.window, RestoreWindow)


def test_a_change_in_the_instance_is_shown_before_anything_is_sent(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    # Someone files the torrent meanwhile: the restore must not move it.
    client.torrents[0]["category"] = "theirs"

    both.shell.press_key("enter")

    assert _writes(client) == []
    assert "The instance changed" in screen(both.shell)
    assert _value(both.shell, "Categories Filled In") == "0"
    _arm(both.shell)

    both.shell.press_key("enter")

    assert "torrents_set_category" not in _writes(client)
    assert "torrents_add_tags" in _writes(client)


def test_enter_sends_nothing_as_the_preview_arrives(
    home_folder: Path,
) -> None:
    held = _Work()
    both = _restoring(_backup_file(home_folder), run=held)
    client = both.clients["attic"]
    held.finish()  # the preview arrives, not drawn yet

    both.shell.press_key("enter")
    assert not held.waiting
    assert not _lit(both.shell)
    wait(both.shell, 0.1)
    both.shell.press_key("enter")  # drawn, too soon
    assert not held.waiting

    _arm(both.shell)
    assert _lit(both.shell)
    both.shell.press_key("enter")
    held.finish()

    assert _writes(client) != []


def test_two_quick_presses_do_not_send_a_changed_preview(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    client.torrents[0]["category"] = "theirs"

    both.shell.press_key("enter")  # shows the change
    screen(both.shell)
    wait(both.shell, 0.15)
    both.shell.press_key("enter")

    assert _writes(client) == []
    assert "The instance changed" in screen(both.shell)


@pytest.mark.parametrize("pressed", ["while read", "as drawn"])
def test_a_held_enter_never_restores(home_folder: Path, pressed: str) -> None:
    held = _Work()
    both = _restoring(_backup_file(home_folder), run=held)
    client = both.clients["attic"]
    if pressed == "while read":
        both.shell.press_key("enter")
    held.finish()
    screen(both.shell)
    wait(both.shell, 0.1)

    both.shell.press_key("enter")
    assert not held.waiting
    wait(both.shell, 0.66)  # a terminal waits before it repeats a key
    for _ in range(60):
        both.shell.press_key("enter")
        assert not held.waiting
        screen(both.shell)
        wait(both.shell, 0.05)

    assert _writes(client) == []


@pytest.mark.parametrize("way", ["a refused send", "the path retyped"])
def test_the_delay_starts_over(home_folder: Path, way: str) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    if way == "a refused send":
        read = client.torrents_info

        def lost(*args: Any, **kwargs: Any) -> Any:
            client.torrents_info = read  # type: ignore[method-assign]
            raise qbittorrentapi.APIConnectionError("gone")

        client.torrents_info = lost  # type: ignore[method-assign]
        both.shell.press_key("enter")
    else:
        both.shell.press_key("x")
        screen(both.shell)
        both.shell.press_key("backspace")
    screen(both.shell)
    wait(both.shell, 0.15)

    both.shell.press_key("enter")

    assert _writes(client) == []
    _arm(both.shell)
    both.shell.press_key("enter")
    assert _writes(client) != []


@pytest.mark.parametrize("small", [(119, 36), (120, 35)])
def test_the_delay_starts_over_after_a_terminal_too_small(
    home_folder: Path, small: tuple[int, int]
) -> None:
    both = _Instances()
    client = _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    screen(both.shell)
    wait(both.shell, 0.05)
    screen(both.shell, *small)
    wait(both.shell, 3.0)
    screen(both.shell)

    both.shell.press_key("enter")

    assert _writes(client) == []
    _arm(both.shell)
    both.shell.press_key("enter")
    assert _writes(client) != []


def test_an_armed_restore_waits_again_at_another_size(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    assert _lit(both.shell)

    screen(both.shell, 160, 45)
    both.shell.press_key("enter")

    assert _writes(client) == []
    screen(both.shell, 160, 45)
    wait(both.shell, 0.05)
    screen(both.shell, 160, 45)
    wait(both.shell, 1.1)
    screen(both.shell, 160, 45)
    both.shell.press_key("enter")
    assert _writes(client) != []


def test_another_key_starts_the_wait_of_restore_over(
    home_folder: Path,
) -> None:
    both = _Instances()
    client = _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    screen(both.shell)
    wait(both.shell, 0.05)
    screen(both.shell)
    wait(both.shell, 0.6)

    both.shell.press_key("down")
    wait(both.shell, 0.6)
    screen(both.shell)
    both.shell.press_key("enter")

    assert _writes(client) == []


@pytest.mark.parametrize("images", [1, 2, 5])
def test_stalls_do_not_light_the_button(home_folder: Path, images: int) -> None:
    both = _Instances()
    client = _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    # Each image takes two seconds, and an `enter` typed meanwhile is read
    # between two of them.
    for _ in range(images):
        screen(both.shell)
        both.shell.advance(both.shell.stage.now + 2.0)

    both.shell.press_key("enter")

    assert _writes(client) == []
    _arm(both.shell)
    both.shell.press_key("enter")
    assert _writes(client) != []


def test_the_delay_starts_on_the_image_after_the_preview(
    home_folder: Path,
) -> None:
    both = _Instances()
    client = _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    screen(both.shell)
    wait(both.shell, 1.1)

    both.shell.press_key("enter")

    assert _writes(client) == []


def test_a_window_taller_than_the_screen_never_restores(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_ops.tui.backup.foretold",
        lambda *_: ("A note of the plan.",) * 30,
    )
    both = _restoring(_backup_file(home_folder))

    assert "enter Restore" not in _last(both.shell)
    both.shell.press_key("enter")

    assert _writes(both.clients["attic"]) == []


def test_the_window_repaints_until_the_button_is_lit(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    both.clients["attic"].torrents[0]["category"] = "theirs"
    window = both.shell.stage.window
    assert window is not None
    wait(both.shell, 2)
    assert window.pace() == STILL

    both.shell.press_key("enter")  # a changed preview
    assert window.pace() == MOVING
    _arm(both.shell)

    assert window.pace() == STILL


def test_a_preview_is_not_written_on_a_connection_opened_since(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    both.controllers["attic"].reset_connection(HOST)

    both.shell.press_key("enter")

    assert "The instance changed" in screen(both.shell)
    assert _writes(both.clients["attic"]) == []


@pytest.mark.parametrize("way", ["escape", "leaving", "another window"])
def test_nothing_is_restored_once_the_restore_window_is_left(
    home_folder: Path, way: str
) -> None:
    held, left = _Work(), [False]
    both = _restoring(
        _backup_file(home_folder), run=held, leaving=lambda: left[0]
    )
    held.finish()  # the preview
    _arm(both.shell)
    both.shell.press_key("enter")
    assert held.waiting

    if way == "escape":
        both.shell.press_key("escape")
    elif way == "leaving":
        left[0] = True
    else:
        both.shell.stage.close()
    held.finish()

    assert _writes(both.clients["attic"]) == []
    assert "Restored" not in screen(both.shell)


@pytest.mark.parametrize(
    "during",
    ["torrents_create_category", "torrents_add_tags"],
)
def test_leaving_during_a_restore_sends_nothing_more(
    home_folder: Path, during: str
) -> None:
    both = _restoring(_backup_file(home_folder))
    client = both.clients["attic"]
    send = getattr(client, during)

    def then_left(*args: Any, **kwargs: Any) -> Any:
        both.shell.press_key("escape")
        return send(*args, **kwargs)

    setattr(client, during, then_left)

    both.shell.press_key("enter")

    assert _writes(client)[-1] == during
    assert "Restore of attic stopped" in screen(both.shell)


def test_leaving_stops_the_preview_of_a_large_library(
    home_folder: Path,
) -> None:
    client = library_client()
    left = [False]
    read = client.torrents_trackers

    def one(torrent_hash: str) -> Any:
        left[0] = True
        return read(torrent_hash)

    client.torrents_trackers = one  # type: ignore[method-assign]
    controller = TuiController(client_factory=lambda: client)
    trackers = [{"url": _KEY_URL}]
    path = _backup_file(
        home_folder,
        torrents=[{"hash": _hash(n), "trackers": trackers} for n in (1, 2, 3)],
    )

    held = controller.backups.read_restore_preview(path, lambda: not left[0])

    assert held is None
    assert client.torrents_trackers_calls == 1


def test_what_failed_is_counted_and_quotes_no_key(home_folder: Path) -> None:
    both = _restoring(_backup_file(home_folder))
    both.clients["attic"].add_tags_error = RuntimeError(f"refused {_KEY_URL}")

    both.shell.press_key("enter")

    said = screen(both.shell)
    assert "attic: 1 failed" in said and "UNMISTAKABLE" not in said


_WRITE_ERRORS = (
    "create_category_error",
    "set_category_error",
    "add_tags_error",
    "add_trackers_error",
    "set_rule_error",
)


def test_a_restore_whose_answers_are_all_lost_is_not_confirmed(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    for named in _WRITE_ERRORS:
        setattr(both.clients["attic"], named, APIConnectionError("gone"))

    both.shell.press_key("enter")

    said = screen(both.shell)
    assert "attic: 5 not confirmed. " in said
    assert "nothing changed" not in said and "failed" not in said


def test_a_restore_with_one_lost_answer_counts_it_apart(
    home_folder: Path,
) -> None:
    both = _restoring(_backup_file(home_folder))
    both.clients["attic"].add_tags_error = APIConnectionError("gone")

    both.shell.press_key("enter")

    said = screen(both.shell)
    assert "attic: 1 not confirmed, " in said and "changed" in said
    assert "nothing changed" not in said and "failed" not in said


@pytest.mark.parametrize(
    ("errors", "outcome"),
    [
        ({"add_tags_error": RuntimeError("no")}, "1 failed, nothing changed."),
        ({"add_tags_error": APIConnectionError("no")}, "1 not confirmed. "),
        (
            {
                "add_tags_error": APIConnectionError("no"),
                "add_trackers_error": RuntimeError("no"),
            },
            "1 failed, 1 not confirmed. ",
        ),
    ],
    ids=["refused", "lost", "both"],
)
def test_a_restore_that_wrote_nothing_known_says_which(
    home_folder: Path, errors: dict[str, Exception], outcome: str
) -> None:
    # One write for each error.
    held: dict[str, Any] = {"hash": _hash(1), "tags": ["kept"]}
    if "add_trackers_error" in errors:
        held["trackers"] = [{"url": _KEY_URL}]
    both = _restoring(_backup_file(home_folder, torrents=[held], rss_rules={}))
    for named, error in errors.items():
        setattr(both.clients["attic"], named, error)

    both.shell.press_key("enter")

    assert f"attic: {outcome}" in screen(both.shell)


def test_a_restore_is_kept_in_the_history(
    home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home_folder / "state"))
    both = _restoring(_backup_file(home_folder))

    both.shell.press_key("enter")

    (entry,) = changes_store.read_journal()
    assert entry.state == "applied"
    assert entry.record is not None
    assert entry.record.action == "backup_restore"


def test_the_preview_waits_for_the_work_under_way(home_folder: Path) -> None:
    held = _Work()
    both = _Instances(run=held)
    held(lambda: None, lambda *_: None)  # another request under way
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(home_folder)))
    wait(both.shell, 0.1)
    assert _value(both.shell, "Tags Added") == ""

    held.finish()
    wait(both.shell, 0.1)
    held.finish()

    assert _value(both.shell, "Tags Added") == "1"


async def test_the_application_restores_the_instance_of_the_row(
    listed: None, home_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, nas = library_client(), _other_library()
    tagged = nas.torrents[0]["hash"]
    path = _backup_file(
        home_folder,
        torrents=[{"hash": tagged, "tags": ["kept"]}],
        rss_rules=None,
    )
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "o")
        await _until(pilot, lambda: "2 torrents" in _screen(app))
        await pilot.press("down", "r")
        window = app.shell.stage.window
        assert isinstance(window, RestoreWindow)
        app.shell.paste(str(path))
        await _until(
            pilot,
            lambda: (re.search(r"Tags Added\s+1\b", _screen(app)) is not None),
        )
        await _until(pilot, window.ready)

        await pilot.press("enter")

        await _until(pilot, lambda: "Restored nas" in _screen(app))
        assert nas.added_tags == [(tagged, ["kept"])]
        assert home.added_tags == []


def _replaced(both: _Instances, change: str) -> FakeQbitClient:
    """`attic` changes behind the open window: the next connection reads
    settings edited, or finds none under that name any more."""
    other = _categorised(library_client())
    both.clients["attic"] = other
    if change != "edited":
        del both.clients["attic"]  # renamed or removed: nothing to build
    both.controllers["attic"].reset_connection(HOST)
    if change == "edited":
        both.controllers["attic"].refresh()  # listed before the confirm
    return other


_CHANGES = ["edited", "renamed or removed"]


@pytest.mark.parametrize("change", _CHANGES)
def test_a_backup_is_not_read_through_a_connection_opened_since(
    home_folder: Path, change: str
) -> None:
    both = _Instances()
    former = both.clients["attic"]
    both.manage("down")
    both.shell.press_key("b")
    other = _replaced(both, change)

    both.shell.press_key("enter")

    assert not _exported(former) and not _exported(other)
    assert not _proposed(home_folder, "attic").exists()


@pytest.mark.parametrize("change", _CHANGES)
def test_a_restore_is_not_written_through_a_connection_opened_since(
    home_folder: Path, change: str
) -> None:
    both = _restoring(_backup_file(home_folder))
    former = both.clients["attic"]
    other = _replaced(both, change)

    both.shell.press_key("enter")

    assert _writes(former) == [] and _writes(other) == []


@pytest.mark.parametrize("asked_for", ["b", "r"], ids=["backup", "restore"])
def test_another_instance_on_screen_gets_nothing_of_what_was_confirmed(
    home_folder: Path, asked_for: str
) -> None:
    held = _Work()
    both = _Instances(run=held)
    _categorised(both.clients["home"])
    both.manage()
    both.shell.press_key(asked_for)
    if asked_for == "r":
        _type(both.shell, str(_backup_file(home_folder)))
        wait(both.shell, 0.1)
        held.finish()  # the preview arrives
        _arm(both.shell)
    assert "home" in screen(both.shell)

    both.shell.press_key("enter")
    both.current = "attic"  # on screen, before the work has run
    held.finish()

    # A backup and a restore both read the RSS rules; a refresh never.
    reads = {
        name: "rss_rules" in [call for call, _, _ in client.calls]
        for name, client in both.clients.items()
    }
    assert reads == {"home": True, "attic": False}
    assert _writes(both.clients["attic"]) == []
    assert bool(_writes(both.clients["home"])) is (asked_for == "r")


@pytest.fixture
def state_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No history of another test, and no preference left to the next."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _back_up_window(both: _Instances) -> str:
    """The Back Up window of the instance on screen, opened anew."""
    both.shell.press_key("escape")
    both.shell.press_key("escape")
    both.manage()
    both.shell.press_key("b")
    wait(both.shell, 0.1)
    return screen(both.shell)


def _last_backup(said: str) -> str | None:
    words = r"never|today|yesterday|\d+ days ago"
    found = re.search(rf"Last Backup +({words})", said)
    return found and found.group(1)


def test_back_up_says_when_the_instance_was_last_backed_up(
    home_folder: Path, state_folder: None
) -> None:
    both = _Instances()
    never = _back_up_window(both)
    both.shell.press_key("enter")

    assert "Back Up home" in never and _last_backup(never) == "never"
    assert _proposed(home_folder, "home").exists()
    assert _last_backup(_back_up_window(both)) == "today"


@pytest.mark.parametrize(
    ("days", "said"), [(1, "yesterday"), (12, "12 days ago")]
)
def test_the_last_backup_is_said_as_an_age(
    state_folder: None, days: int, said: str
) -> None:
    noon = datetime.now().astimezone().replace(hour=12)
    note_backup(HOST, int((noon - timedelta(days=days)).timestamp()))

    assert _last_backup(_back_up_window(_Instances())) == said


def test_the_history_kept_for_less_time_does_not_drop_the_last_backup(
    state_folder: None,
) -> None:
    save_tui_preferences(TuiPreferences(keep_history="3months"))
    noon = datetime.now().astimezone().replace(hour=12)
    note_backup(HOST, int((noon - timedelta(days=400)).timestamp()))

    assert _last_backup(_back_up_window(_Instances())) == "400 days ago"


def test_a_backup_that_failed_is_not_the_last_backup(
    home_folder: Path, state_folder: None
) -> None:
    both = _Instances()

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("no")

    _back_up_window(both)
    both.clients["home"].torrents_info = refused  # type: ignore[method-assign]
    both.shell.press_key("enter")

    assert not _proposed(home_folder, "home").exists()
    assert _last_backup(_back_up_window(both)) == "never"


def test_no_history_kept_means_no_backup_is_known(
    home_folder: Path, state_folder: None
) -> None:
    note_backup(HOST, 1_700_000_000)
    save_tui_preferences(TuiPreferences(keep_history="off"))
    both = _Instances()

    before = _back_up_window(both)
    both.shell.press_key("enter")

    assert _proposed(home_folder, "home").exists()
    after = _back_up_window(both)
    assert _last_backup(before) == _last_backup(after) == "never"
