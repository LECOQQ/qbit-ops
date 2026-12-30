"""The TUI's first-run connection form.

Headless (`App.run_test()`), no real terminal and no real qBittorrent:
the connection attempt is patched at
`qbit_core.features.connection_setup.create_qbit_client`, the same seam
`tests/test_init_cli.py` uses -- so both façades are proven to go
through one domain path rather than each having its own.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from collections.abc import Callable, Iterator
from io import StringIO
from pathlib import Path
from typing import Any, NoReturn

import pytest
import qbittorrentapi
from rich.console import Console
from rich.text import Text
from textual import events
from textual.pilot import Pilot
from textual.widgets import Button, Input, Static
from textual.worker import Worker, WorkerState
from typer.testing import CliRunner

from qbit_core.config import CONNECTION_VARIABLES, QbitConfig
from qbit_core.errors import (
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_core.features.connection_setup import (
    DEFAULT_HOST,
    ENV_FILE_MODE,
    ConnectionAttempt,
    render_env_file,
)
from qbit_core.features.trackers import make_control_characters_visible
from qbit_ops import REPOSITORY_NOTICE, REPOSITORY_URL, app_services
from qbit_ops.cli.app import app as cli_app
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    ConfigError,
    _forget_project_env_history,
    describe_config_error,
    get_user_env_file,
    keep_default_name,
    load_qbit_config,
)
from qbit_ops.tui import app as tui_app
from qbit_ops.tui.app import (
    _ADDRESS_PART_DROPPED_NOTE,
    _FOLDER_HOST_NOTE,
    QbitOpsTuiApp,
)
from qbit_ops.tui.modals.help import HelpScreen
from qbit_ops.tui.modals.setup import SetupScreen
from qbit_ops.tui.state import ConnectionState
from qbit_ops.tui.widgets.status_bar import ConnectionBanner
from tests.support import FakeQbitClient, make_torrent, use_windows_os
from tests.test_init_cli import _listener
from tests.test_instances import _BOX_BY_DEFAULT, _DEFAULT_LINES, _MAIN
from tests.test_tui_app import (
    WAIT_TIMEOUT,
    _held_event,
    _release_held_calls,  # noqa: F401  (autouse: releases every held call)
    _wait_for,
)

pytestmark = pytest.mark.tui

LARGE_INTERVAL = 999.0
HOST = "http://qbit.example:8080"
USER = "operator"
PASSWORD = "s3cr3t"
EXPECTED = QbitConfig(host=HOST, username=USER, password=PASSWORD)


@pytest.fixture
def isolated_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    working_directory = tmp_path / "cwd"
    working_directory.mkdir()
    monkeypatch.chdir(working_directory)
    yield get_user_env_file()


def _connection(
    monkeypatch: pytest.MonkeyPatch, *, error: Exception | None = None
) -> list[QbitConfig]:
    attempts: list[QbitConfig] = []

    def _factory(config: QbitConfig) -> Any:
        attempts.append(config)
        if error is not None:
            raise error
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _factory
    )
    return attempts


def _app(
    *, needs_setup: bool, clients: list[FakeQbitClient] | None = None
) -> QbitOpsTuiApp:
    created = clients if clients is not None else []

    def _client_factory() -> FakeQbitClient:
        client = FakeQbitClient()
        created.append(client)
        return client

    return QbitOpsTuiApp(
        client_factory=_client_factory,
        host=None,
        refresh_interval=LARGE_INTERVAL,
        needs_setup=needs_setup,
    )


async def _settle(app: QbitOpsTuiApp, pilot: Pilot) -> None:
    await app.workers.wait_for_complete()
    await pilot.pause()


def _form(app: QbitOpsTuiApp) -> SetupScreen:
    screen = app._setup_screen()
    assert isinstance(screen, SetupScreen)
    return screen


async def _fill_form(
    app: QbitOpsTuiApp,
    pilot: Pilot,
    *,
    password: str = PASSWORD,
    api_key: str = "",
) -> None:
    """A key replaces the user and the password, as the form takes it."""
    screen = _form(app)
    screen.query_one("#setup-host", Input).value = HOST
    screen.query_one("#setup-user", Input).value = "" if api_key else USER
    screen.query_one("#setup-password", Input).value = (
        "" if api_key else password
    )
    screen.query_one("#setup-api-key", Input).value = api_key
    await pilot.pause()


async def _press(app: QbitOpsTuiApp, pilot: Pilot) -> None:
    """Press save and wait until the form has taken the press: only then
    does the connection try it starts exist, for `_settle` to wait for."""
    form = _form(app)
    submit = form.submit
    taken: list[bool] = []

    def _taken(*, force: bool = False) -> None:
        try:
            submit(force=force)
        finally:
            taken.append(force)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(form, "submit", _taken)
        form.query_one("#setup-save", Button).press()
        await _wait_for(pilot, lambda: bool(taken))


async def _press_save(app: QbitOpsTuiApp, pilot: Pilot) -> None:
    await _press(app, pilot)
    await _settle(app, pilot)
    if app._setup_screen() is None:
        # The refresh a saved form starts may not be among the workers
        # `_settle` waited for.
        await _wait_for(
            pilot,
            lambda: app.controller.state.connection
            is not ConnectionState.CONNECTING,
        )
        await _settle(app, pilot)


# --- when the form appears -----------------------------------------------


async def test_a_configured_tui_never_shows_the_form(
    isolated_target: Path,
) -> None:
    clients: list[FakeQbitClient] = []
    app = _app(needs_setup=False, clients=clients)

    async with app.run_test() as pilot:
        await _settle(app, pilot)

        assert app._setup_screen() is None
        assert clients, "a configured TUI refreshes immediately"


async def test_an_unconfigured_tui_shows_the_form_and_contacts_nothing(
    isolated_target: Path,
) -> None:
    clients: list[FakeQbitClient] = []
    app = _app(needs_setup=True, clients=clients)

    async with app.run_test() as pilot:
        await _settle(app, pilot)

        assert isinstance(app._setup_screen(), SetupScreen)
        assert clients == [], "nothing may be contacted before setup"
        # The per-second rate sampler is the one timer that reaches
        # qBittorrent on its own, and workspace visibility is rendered
        # before the form is pushed -- so it is gated on the refresh
        # having started, not on the order those two happen in.
        assert app._sample_timer is None
        status = _form(app).query_one("#setup-status", Static)
        assert str(status.content) == ""
        assert _form(app).query_one("#setup-host", Input).value == DEFAULT_HOST


def _provoke(*_: Any, **__: Any) -> NoReturn:
    raise RuntimeError("provoked")


# The places a failure is provoked, each with a password, an address or an
# announce URL in use: around the write of the form, and in code that holds
# an announce URL.
@pytest.mark.parametrize(
    "site",
    ["render", "re-read", "after-re-read", "build-config", "announce-url"],
)
def test_the_crash_trace_prints_no_local_variable(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    site: str,
) -> None:
    _connection(monkeypatch)
    app = _app(needs_setup=True)
    # Joined here: a trace prints source lines, which must not hold it.
    marker = "".join(("ZQ", "XJ"))

    async def _drive(pilot: Pilot) -> None:
        await _settle(app, pilot)
        await _fill_form(app, pilot, password=f"{marker}PW")
        address = f"http://u:{marker}ADDR@127.0.0.1:1"
        _form(app).query_one("#setup-host", Input).value = address
        if site == "announce-url":
            url = f"http://tracker.example/{marker}KEY/announce"
            app.call_later(lambda: _provoke(url))
            await pilot.pause()
            return
        if site == "render":
            monkeypatch.setattr(
                "qbit_core.features.connection_setup._encode_value", _provoke
            )
        elif site == "re-read":
            write = tui_app.write_connection_env_file

            def _write_then_break(*args: Any, **kwargs: Any) -> Path:
                written = write(*args, **kwargs)
                monkeypatch.setattr("qbit_ops.config._leaves_aside", _provoke)
                return written

            monkeypatch.setattr(
                tui_app, "write_connection_env_file", _write_then_break
            )
        elif site == "after-re-read":
            monkeypatch.setattr(app.controller, "reset_connection", _provoke)
        else:
            monkeypatch.setattr(
                "qbit_core.features.connection_setup.require_non_blank",
                _provoke,
            )
        await _press_save(app, pilot)

    app.run(headless=True, size=(120, 40), auto_pilot=_drive)

    printed = capsys.readouterr().err
    assert "provoked" in printed
    assert marker not in printed


@pytest.mark.parametrize(
    "needs_setup", [True, False], ids=["at-startup", "on-reconfigure"]
)
async def test_the_form_says_why_the_credentials_of_a_file_are_left_out(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    needs_setup: bool,
) -> None:
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text(
        'QBIT_HOST="http://file.example:8080"\n'
        'QBIT_USER="file-user"\n'
        'QBIT_PASSWORD="UNMISTAKABLE-file-pw"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("QBIT_HOST", "http://shell.example:8080")
    app = _app(needs_setup=needs_setup)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        if not needs_setup:
            await _open_reconfigure(app, pilot)

        status = str(_form(app).query_one("#setup-status", Static).content)
        for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD"):
            assert name in status
        for value in (
            "file.example",
            "shell.example",
            "file-user",
            "UNMISTAKABLE",
        ):
            assert value not in status


async def test_the_export_that_outranks_a_named_instance_is_named(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text('QBIT_INSTANCES="box"\n', encoding="utf-8")
    monkeypatch.setenv("QBIT_BOX_HOST", "http://shell.example:8080")
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        status = str(_form(app).query_one("#setup-status", Static).content)
        assert "QBIT_BOX_HOST" in status


async def test_escape_does_not_dismiss_the_form(isolated_target: Path) -> None:
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("escape")
        await pilot.pause()

        assert isinstance(app.screen, SetupScreen)


# --- the happy path ------------------------------------------------------


async def test_a_successful_form_writes_and_then_shows_the_library(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    clients: list[FakeQbitClient] = []
    app = _app(needs_setup=True, clients=clients)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        assert attempts == [EXPECTED]
        assert app._setup_screen() is None
        assert clients, "the library refresh starts once the file is written"

    assert isolated_target.read_text(encoding="utf-8") == render_env_file(
        EXPECTED
    )


async def test_the_file_the_form_writes_is_owner_only(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

    assert stat.S_IMODE(isolated_target.stat().st_mode) == ENV_FILE_MODE


API_KEY = "qbt_" + "form" + "-test-" + "marker"


async def test_a_form_with_a_key_tests_once_and_writes_only_the_key(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot, api_key=API_KEY)
        assert _form(app).query_one("#setup-api-key", Input).password is True
        await _press_save(app, pilot)

        assert attempts == [QbitConfig(host=HOST, api_key=API_KEY)]
        assert app._setup_screen() is None

    written = isolated_target.read_text(encoding="utf-8")
    assert written == render_env_file(attempts[0])
    assert "QBIT_API_KEY" in written
    assert "QBIT_USER" not in written and "QBIT_PASSWORD" not in written
    assert stat.S_IMODE(isolated_target.stat().st_mode) == ENV_FILE_MODE


async def test_the_form_never_shows_or_prefills_the_key_it_reopens_on(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(
        f'QBIT_HOST="{HOST}"\nQBIT_API_KEY="{API_KEY}"\n', encoding="utf-8"
    )
    app = _app(needs_setup=False)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)

        form = _form(app)
        key = form.query_one("#setup-api-key", Input)
        assert key.value == ""
        assert app.focused is key
        assert form.query_one("#setup-user", Input).value == ""
        shown = "".join(str(w.content) for w in form.query(Static))
        assert API_KEY not in shown


async def test_the_written_host_becomes_the_reported_instance(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale host would mislabel every refresh that follows."""
    _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        assert app.controller._host == HOST


# --- a failed test informs, it does not cancel ---------------------------


async def test_a_failed_connection_offers_the_write_instead_of_cancelling(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch, error=QbitConnectionError("Connection refused."))
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        screen = app._setup_screen()
        assert isinstance(screen, SetupScreen)
        assert screen.confirming is True
        assert not isolated_target.exists()

        await _press_save(app, pilot)

        assert app._setup_screen() is None

    assert isolated_target.is_file()


# --- an existing file is never overwritten unasked ------------------------


async def test_an_existing_file_is_confirmed_before_being_overwritten(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reached whenever the file exists but does not load -- including
    a file where only QBIT_PASSWORD is missing."""
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text("QBIT_HOST=http://old:1\n", encoding="utf-8")
    _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        screen = app._setup_screen()
        assert isinstance(screen, SetupScreen)
        assert screen.confirming is True
        assert (
            isolated_target.read_text(encoding="utf-8")
            == "QBIT_HOST=http://old:1\n"
        )

        await _press_save(app, pilot)

    assert isolated_target.read_text(encoding="utf-8") == render_env_file(
        EXPECTED
    )


# --- local validation ----------------------------------------------------


async def test_a_blank_answer_writes_nothing_and_keeps_the_form_open(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot, password="   ")
        await _press_save(app, pilot)

        screen = app._setup_screen()
        assert isinstance(screen, SetupScreen)
        assert screen.confirming is False
        assert attempts == [], "an invalid form must not be tested remotely"

    assert not isolated_target.exists()


# --- reconfiguring an already-running TUI ---------------------------------
#
# `SetupScreen` and `_complete_setup` are shared with first run; what is
# new here is what happens to the *running* connection: `TuiController.
# _client` is cached, so pointing `_host` at a new instance is not enough
# to make the next refresh actually use it (see `TuiController.
# reset_connection`).

OLD_HOST = "http://old.example:8080"
NEW_HOST = "http://new.example:8080"
NEW_USER = "newop"
NEW_PASSWORD = "s3cr3t2"


def _sequential_client_factory(
    clients: list[FakeQbitClient],
) -> tuple[Any, list[FakeQbitClient]]:
    """A `client_factory` that hands out `clients` in order, repeating
    the last one past the end -- so a stray extra refresh tick never
    raises `StopIteration` and fails the test for the wrong reason."""
    created: list[FakeQbitClient] = []
    remaining = iter(clients)

    def _factory() -> FakeQbitClient:
        client = next(remaining, clients[-1])
        created.append(client)
        return client

    return _factory, created


def _running_app(
    clients: list[FakeQbitClient],
) -> tuple[QbitOpsTuiApp, list[FakeQbitClient]]:
    """An already-configured app (`needs_setup=False`): the dashboard is
    live, exactly the state a reconfigure starts from."""
    factory, created = _sequential_client_factory(clients)
    app = QbitOpsTuiApp(
        client_factory=factory,
        host=OLD_HOST,
        refresh_interval=LARGE_INTERVAL,
        needs_setup=False,
    )
    return app, created


async def _open_reconfigure(app: QbitOpsTuiApp, pilot: Pilot) -> None:
    await pilot.press("ctrl+o")
    await _settle(app, pilot)


def _write_existing_env_file(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'QBIT_HOST="{OLD_HOST}"\n', encoding="utf-8")


async def test_saving_the_same_instance_keeps_the_other_lines_of_its_file(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch)
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(
        f"QBIT_HOST={HOST}\n# kept\nNO_PROXY=127.0.0.1\n", encoding="utf-8"
    )
    app = _app(needs_setup=True)
    async with app.run_test() as pilot:
        await _fill_form(app, pilot)
        await _press_save(app, pilot)
        await _press_save(app, pilot)  # the file exists: confirm

    text = isolated_target.read_text(encoding="utf-8")
    assert "# kept\nNO_PROXY=127.0.0.1\n" in text
    assert PASSWORD in text


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (
            "QBIT_INSTANCES=default,ro\n"
            f"QBIT_HOST={HOST}\nQBIT_RO_HOST=${{QBIT_HOST}}\n",
            "takes its value",
        ),
        (f'QBIT_INSTANCES="default,ro\nQBIT_HOST={HOST}\n', "cannot be read"),
    ],
    ids=["a line reads this instance", "an unread list"],
)
async def test_a_form_that_saves_nothing_does_not_say_it_wrote(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    reason: str,
) -> None:
    _connection(monkeypatch)
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(content, encoding="utf-8")
    app = _app(needs_setup=True)
    notifications: list[str] = []
    monkeypatch.setattr(
        app, "notify", lambda message, **kwargs: notifications.append(message)
    )

    async with app.run_test() as pilot:
        await _fill_form(app, pilot)
        await _press_save(app, pilot)
        await _press_save(app, pilot)  # the file exists: confirm
        status = str(_form(app).query_one("#setup-status", Static).content)

    assert reason in " ".join(status.split())
    assert notifications == []
    assert isolated_target.read_text(encoding="utf-8") == content


async def test_a_rate_sample_never_sends_a_login_of_its_own() -> None:
    logins: list[None] = []

    def _refused() -> FakeQbitClient:
        logins.append(None)
        raise QbitConnectionError("502 Bad Gateway")

    app = QbitOpsTuiApp(
        client_factory=_refused,
        host=OLD_HOST,
        refresh_interval=LARGE_INTERVAL,
    )
    async with app.run_test() as pilot:
        await _wait_for(
            pilot,
            lambda: app.controller.state.connection
            is not ConnectionState.CONNECTING,
        )
        for _ in range(3):
            app._start_rate_sample()
            await _wait_for(
                pilot,
                lambda: app._sample_worker is None
                or app._sample_worker.is_finished,
            )

    assert len(logins) == 1


async def test_a_rate_sample_with_no_open_client_is_not_a_failure() -> None:
    built: list[None] = []
    client = FakeQbitClient(torrents=[make_torrent()])

    def _refused_once() -> FakeQbitClient:
        built.append(None)
        if len(built) == 1:
            raise QbitConnectionError("502 Bad Gateway")
        return client

    app = QbitOpsTuiApp(
        client_factory=_refused_once,
        host=OLD_HOST,
        refresh_interval=LARGE_INTERVAL,
    )
    controller = app.controller

    async def _idle(pilot: Pilot) -> None:
        await _wait_for(
            pilot, lambda: not any(w.is_running for w in app.workers)
        )
        await pilot.pause()

    async def _sample(pilot: Pilot) -> WorkerState:
        app._start_rate_sample()
        worker = app._sample_worker
        assert worker is not None
        await _idle(pilot)
        return worker.state

    async with app.run_test() as pilot:
        await _wait_for(
            pilot,
            lambda: controller.state.connection
            is not ConnectionState.CONNECTING,
        )
        assert app._sample_timer is not None
        app._sample_timer.stop()
        await _idle(pilot)
        before = controller.state.connection, controller.state.last_error

        assert await _sample(pilot) is WorkerState.SUCCESS
        assert controller.state.rate_history.downloads[-1] is None
        assert (
            controller.state.connection,
            controller.state.last_error,
        ) == before
        assert len(built) == 1

        app._start_periodic_refresh()
        await _idle(pilot)
        assert await _sample(pilot) is WorkerState.SUCCESS
        assert controller.state.rate_history.downloads[-1] is not None

        # A connection change closes the session: the same non-event.
        controller.reset_connection(OLD_HOST)
        assert await _sample(pilot) is WorkerState.SUCCESS
        assert controller.state.rate_history.downloads[-1] is None
        assert len(built) == 2


async def test_reconfiguring_a_running_tui_talks_to_the_new_instance(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The central behaviour of this work item: reconfiguring while
    connected must not leave the TUI silently talking to the instance it
    was already pointed at.

    `TuiController._client` is only ever created once and then cached
    (`_ensure_client`); if `reset_connection` did not drop it, every
    refresh after this test's reconfigure would keep calling into
    `old_client`, and the assertions below on the *second* client and on
    `created` would fail instead.
    """
    _write_existing_env_file(isolated_target)
    _connection(monkeypatch)
    old_client = FakeQbitClient(categories={"old-cat": {}}, tags=["old-tag"])
    new_client = FakeQbitClient(categories={"new-cat": {}}, tags=["new-tag"])
    app, created = _running_app([old_client, new_client])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        assert created == [old_client]
        assert app.controller.state.categories_available == ("old-cat",)
        # The Overview's own per-second sampler is already running
        # against the old instance -- its readings must not survive into
        # the new instance's graph window.
        assert app.controller.state.rate_history.measured >= 1
        old_history = app.controller.state.rate_history

        await _open_reconfigure(app, pilot)
        assert isinstance(app.screen, SetupScreen)
        screen = _form(app)
        screen.query_one("#setup-host", Input).value = NEW_HOST
        screen.query_one("#setup-user", Input).value = NEW_USER
        screen.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()

        # First Save: the file already exists (this is a reconfigure,
        # not a first run) -- reported, not written yet.
        await _press_save(app, pilot)
        assert isinstance(app.screen, SetupScreen)
        assert app._setup_screen() is not None
        assert screen.confirming is True

        # Second Save: confirms the overwrite.
        await _press_save(app, pilot)

        assert app._setup_screen() is None
        assert created == [old_client, new_client], (
            "reset_connection must drop the cached client so the next "
            "refresh reconnects instead of reusing the old instance"
        )
        assert app.controller._host == NEW_HOST
        assert app.controller.state.categories_available == ("new-cat",)
        assert app.controller.state.tags_available == ("new-tag",)
        # The window is replaced, not emptied -- and that is what has to
        # be asserted. Counting what it holds was deterministic while the
        # sampler paused off the Overview; since it runs continuously, a
        # real one-second tick can land a legitimate sample of the *new*
        # instance here before this line, and did under parallel load.
        assert app.controller.state.rate_history is not old_history

    assert isolated_target.read_text(encoding="utf-8") == render_env_file(
        QbitConfig(host=NEW_HOST, username=NEW_USER, password=NEW_PASSWORD)
    )


async def test_reconfiguring_does_not_stack_a_second_refresh_timer(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: `_begin_refreshing` used to call `set_interval`
    unconditionally, so every reconfigure registered one more periodic-
    refresh timer on top of the one from startup -- permanently doubling
    (then tripling, ...) the refresh cadence rather than replacing it.
    """
    _write_existing_env_file(isolated_target)
    _connection(monkeypatch)
    app, _created = _running_app([FakeQbitClient(), FakeQbitClient()])

    interval_calls: list[Any] = []
    real_set_interval = QbitOpsTuiApp.set_interval

    def _spy(
        self: QbitOpsTuiApp, interval: float, callback: Any, **kwargs: Any
    ) -> Any:
        if callback == self._start_periodic_refresh:
            interval_calls.append(interval)
        return real_set_interval(self, interval, callback, **kwargs)

    monkeypatch.setattr(QbitOpsTuiApp, "set_interval", _spy)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        assert len(interval_calls) == 1

        await _open_reconfigure(app, pilot)
        screen = _form(app)
        screen.query_one("#setup-host", Input).value = NEW_HOST
        screen.query_one("#setup-user", Input).value = NEW_USER
        screen.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)
        await _press_save(app, pilot)

        assert app._setup_screen() is None
        assert (
            len(interval_calls) == 1
        ), "a reconfigure must not register a second periodic-refresh timer"


async def test_escape_cancels_a_reconfigure_and_keeps_the_old_connection(
    isolated_target: Path,
) -> None:
    """Unlike the first-run form, a reconfigure has a dashboard to
    return to -- escape must cancel back to it instead of being a
    no-op (see `test_escape_does_not_dismiss_the_form` for the first-run
    case, which stays a no-op)."""
    app, created = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        assert isinstance(app.screen, SetupScreen)

        await pilot.press("escape")
        await _settle(app, pilot)

        assert app._setup_screen() is None
        assert app.controller._host == OLD_HOST
        assert len(created) == 1, "cancelling must not reconnect"

    assert not isolated_target.exists()


@pytest.mark.parametrize(
    ("tried_host", "seen"),
    [(NEW_HOST, None), (f"{OLD_HOST}/", "1")],
    ids=["another instance", "the same one"],
)
async def test_the_form_tries_an_instance_without_what_a_file_set_for_another(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tried_host: str,
    seen: str | None,
) -> None:
    name = "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(
        render_env_file(QbitConfig(OLD_HOST, "o", "p")) + f"{name}=1\n",
        encoding="utf-8",
    )
    tried: list[str | None] = []

    def _factory(config: QbitConfig) -> Any:
        tried.append(os.environ.get(name))
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _factory
    )

    def _in_use() -> FakeQbitClient:
        # As the real factory does: a login is what applies the settings.
        load_qbit_config()
        return FakeQbitClient()

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=LARGE_INTERVAL,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        screen = _form(app)
        screen.query_one("#setup-host", Input).value = tried_host
        screen.query_one("#setup-user", Input).value = NEW_USER
        screen.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)

        assert tried == [seen]
        # Nothing was written: the instance in use keeps its setting.
        assert os.environ.get(name) == "1"


def _type_new_instance(app: QbitOpsTuiApp) -> None:
    screen = _form(app)
    screen.query_one("#setup-host", Input).value = NEW_HOST
    screen.query_one("#setup-user", Input).value = NEW_USER
    screen.query_one("#setup-password", Input).value = NEW_PASSWORD


@pytest.mark.parametrize("unreachable", [False, True], ids=["up", "down"])
async def test_nothing_reaches_the_instance_in_use_while_another_is_tried(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    unreachable: bool,
) -> None:
    name = "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(
        render_env_file(QbitConfig(OLD_HOST, "o", "p")) + f"{name}=1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", 0.02)
    release = _held_event()
    tried: list[str | None] = []

    def _try(config: QbitConfig) -> Any:
        tried.append(os.environ.get(name))
        assert release.wait(timeout=WAIT_TIMEOUT), "test deadlocked"
        tried.append(os.environ.get(name))
        raise QbitConnectionError(UNREACHABLE)

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _try
    )
    logins: list[None] = []
    clients: list[FakeQbitClient] = []

    def _in_use() -> FakeQbitClient:
        # As the real factory does, which reads the files at each login.
        load_qbit_config()
        logins.append(None)
        if unreachable:
            raise QbitConnectionError(UNREACHABLE)
        clients.append(FakeQbitClient())
        return clients[-1]

    def _sent() -> int:
        return len(logins) + sum(len(client.calls) for client in clients)

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=0.02,
        needs_setup=False,
    )
    ticks = {"refresh": 0, "sample": 0}
    for method, key in (
        ("_start_periodic_refresh", "refresh"),
        ("_start_rate_sample", "sample"),
    ):
        setattr(app, method, _counted(getattr(app, method), ticks, key))

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: _sent() > 0)
        await pilot.press("ctrl+o")
        await _wait_for(pilot, lambda: _form_ready(app))
        _type_new_instance(app)
        await pilot.pause()
        _form(app).query_one("#setup-save", Button).press()
        await _wait_for(pilot, lambda: bool(tried))

        before = _sent()
        goal = {key: seen + 5 for key, seen in ticks.items()}
        await _wait_for(
            pilot, lambda: all(ticks[key] >= goal[key] for key in goal)
        )
        await pilot.pause(0.05)
        assert _sent() == before

        release.set()
        await _wait_for(pilot, lambda: _sent() > before)

    assert tried == [None, None]


@pytest.mark.parametrize("left", [False, True], ids=["waited", "left"])
async def test_the_try_starts_once_the_request_under_way_is_over(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    _write_existing_env_file(isolated_target)
    attempts = _connection(monkeypatch)
    answer = _held_event()
    asked = threading.Event()

    class _Slow(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
            asked.set()
            assert answer.wait(timeout=WAIT_TIMEOUT), "test deadlocked"
            return super().sync_maindata(rid)

    client = _Slow()
    app, _ = _running_app([client])

    async with app.run_test() as pilot:
        await _wait_for(pilot, asked.is_set)
        await pilot.press("ctrl+o")
        await _wait_for(pilot, lambda: _form_ready(app))
        _type_new_instance(app)
        await pilot.pause()
        await _press(app, pilot)
        await pilot.pause(0.1)
        assert attempts == []

        if left:
            await pilot.press("escape")
            await pilot.pause()
            assert app._setup_screen() is None
        answer.set()
        await _settle(app, pilot)

        assert len(attempts) == (0 if left else 1)


@pytest.mark.parametrize("through", ["save", "reopen"])
async def test_the_form_changes_no_setting_under_a_request_in_flight(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch, through: str
) -> None:
    name = "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()
    without_setting = render_env_file(QbitConfig(OLD_HOST, "o", "p"))
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(f"{without_setting}{name}=1\n", "utf-8")
    _connection(monkeypatch)
    split = threading.Event()
    asked = threading.Event()
    answer = _held_event()
    seen: list[str | None] = []

    class _TwoSteps(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
            if split.is_set() and not asked.is_set():
                seen.append(os.environ.get(name))
                asked.set()
                assert answer.wait(timeout=WAIT_TIMEOUT), "test deadlocked"
                seen.append(os.environ.get(name))
            return super().sync_maindata(rid)

    def _in_use() -> FakeQbitClient:
        # As the real factory does, which reads the files at each login.
        load_qbit_config()
        return _TwoSteps()

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=0.02,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: os.environ.get(name) == "1")
        if through == "save":
            await pilot.press("ctrl+o")
            await _wait_for(pilot, lambda: _form_ready(app))
            _type_new_instance(app)
            await pilot.pause()
            _form(app).query_one("#setup-save", Button).press()
            await _wait_for(pilot, lambda: _form(app).confirming)
        split.set()
        await _wait_for(pilot, asked.is_set)

        if through == "save":
            _form(app).query_one("#setup-save", Button).press()
            await _wait_for(pilot, lambda: app._setup_screen() is None)
        else:
            isolated_target.write_text(without_setting, "utf-8")
            await pilot.press("ctrl+o")
            await _wait_for(pilot, lambda: _form_ready(app))
        answer.set()
        await _wait_for(pilot, lambda: len(seen) == 2)

        assert seen == ["1", "1"]
        if through == "save":
            # The next login is the one that reads the new file.
            await _wait_for(pilot, lambda: name not in os.environ)


@pytest.mark.usefixtures("windows_environment")
async def test_a_try_gives_back_a_lower_case_setting_under_windows(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "NO_PROXY"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()
    connection = render_env_file(QbitConfig(OLD_HOST, "o", "p"))
    isolated_target.parent.mkdir(parents=True, exist_ok=True)
    isolated_target.write_text(f"{connection}no_proxy=old\n", "utf-8")
    tried: list[str | None] = []

    def _try(config: QbitConfig) -> Any:
        tried.append(os.environ.get(name))
        raise QbitConnectionError(UNREACHABLE)

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _try
    )
    asked: list[str | None] = []

    class _Recording(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
            asked.append(os.environ.get(name))
            return super().sync_maindata(rid)

    def _in_use() -> FakeQbitClient:
        load_qbit_config()
        return _Recording()

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=0.02,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: bool(asked))
        await pilot.press("ctrl+o")
        await _wait_for(pilot, lambda: _form_ready(app))
        _form(app).query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        _form(app).query_one("#setup-save", Button).press()
        await _wait_for(pilot, lambda: bool(tried))
        before = len(asked)
        await _wait_for(pilot, lambda: len(asked) > before)

        assert tried == ["old"]
        assert set(asked) == {"old"}


@pytest.mark.parametrize("ending", ["answered", "left"])
async def test_a_try_uses_what_the_file_gives_at_that_moment(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    name = "NO_PROXY"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()

    def _write(host: str, value: str) -> None:
        connection = render_env_file(QbitConfig(host, "o", "p"))
        isolated_target.parent.mkdir(parents=True, exist_ok=True)
        isolated_target.write_text(f"{connection}{name}={value}\n", "utf-8")

    _write(OLD_HOST, "old")
    release = _held_event()
    tried: list[tuple[str, str | None]] = []

    def _try(config: QbitConfig) -> Any:
        tried.append((config.host, os.environ.get(name)))
        assert release.wait(timeout=WAIT_TIMEOUT), "test deadlocked"
        raise QbitConnectionError(UNREACHABLE)

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _try
    )
    asked: list[str | None] = []

    class _Recording(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
            asked.append(os.environ.get(name))
            return super().sync_maindata(rid)

    def _in_use() -> FakeQbitClient:
        # As the real factory does, which reads the files at each login.
        load_qbit_config()
        return _Recording()

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=0.02,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: bool(asked))
        _write(NEW_HOST, "new")
        await pilot.press("ctrl+o")
        await _wait_for(pilot, lambda: _form_ready(app))
        _form(app).query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        _form(app).query_one("#setup-save", Button).press()
        await _wait_for(pilot, lambda: bool(tried))
        if ending == "left":
            await pilot.press("escape")
            await pilot.pause()
        before = len(asked)
        release.set()
        await _wait_for(pilot, lambda: len(asked) > before)

        assert tried == [(NEW_HOST, "new")]
        # Nothing was saved: the instance in use has its own setting again.
        assert set(asked) == {"old"}
        assert os.environ.get(name) == "old"


async def test_a_try_of_the_instance_in_use_keeps_its_own_settings(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "NO_PROXY"
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    _forget_project_env_history()

    def _write(host: str, value: str) -> None:
        connection = render_env_file(QbitConfig(host, "o", "p"))
        isolated_target.parent.mkdir(parents=True, exist_ok=True)
        isolated_target.write_text(f"{connection}{name}={value}\n", "utf-8")

    _write(OLD_HOST, "old")
    tried: list[tuple[str, str | None]] = []

    def _try(config: QbitConfig) -> Any:
        tried.append((config.host, os.environ.get(name)))
        raise QbitConnectionError(UNREACHABLE)

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _try
    )

    def _in_use() -> FakeQbitClient:
        load_qbit_config()
        return FakeQbitClient()

    app = QbitOpsTuiApp(
        client_factory=_in_use,
        host=OLD_HOST,
        refresh_interval=60,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: os.environ.get(name) == "old")
        # The file is edited for another instance; the one in use is typed
        # back into the form.
        _write(NEW_HOST, "new")
        await pilot.press("ctrl+o")
        await _wait_for(pilot, lambda: _form_ready(app))
        _form(app).query_one("#setup-host", Input).value = OLD_HOST
        _form(app).query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        _form(app).query_one("#setup-save", Button).press()
        await _wait_for(pilot, lambda: bool(tried))
        await pilot.pause()

        assert tried == [(OLD_HOST, "old")]
        assert os.environ.get(name) == "old"


async def test_a_try_of_another_instance_takes_no_setting_of_the_file(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "unset below, restored after")
        monkeypatch.delenv(name)
    _forget_project_env_history()
    with _listener() as (port, reached), _listener() as (proxy, proxied):
        host = f"http://127.0.0.1:{port}"
        isolated_target.parent.mkdir(parents=True, exist_ok=True)
        isolated_target.write_text(
            f"QBIT_HOST={OLD_HOST}\nHTTP_PROXY=http://127.0.0.1:{proxy}\n",
            encoding="utf-8",
        )
        Path(".env").write_text(
            f"QBIT_HOST={host}\nQBIT_USER={USER}\n"
            f"QBIT_PASSWORD={PASSWORD}\n",
            encoding="utf-8",
        )
        app = _app(needs_setup=True)
        async with app.run_test() as pilot:
            await _fill_form(app, pilot)
            _form(app).query_one("#setup-host", Input).value = host
            _form(app).query_one("#setup-save", Button).press()
            await _wait_for(pilot, lambda: bool(reached or proxied))
            await _settle(app, pilot)

    assert (proxied, bool(reached)) == ([], True)


async def test_the_banner_says_what_the_command_line_says_of_a_broken_file(
    isolated_target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "broken\x1b.env"
    env_file.write_text(
        f"QBIT_HOST={OLD_HOST}\nQBIT_USER={USER}\n"
        f"QBIT_PASSWORD={PASSWORD}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    def _factory() -> FakeQbitClient:
        load_qbit_config()
        return FakeQbitClient()

    app = QbitOpsTuiApp(
        client_factory=_factory,
        host=OLD_HOST,
        refresh_interval=LARGE_INTERVAL,
        needs_setup=False,
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        env_file.write_bytes(b"\xff")
        app.controller.reset_connection(OLD_HOST)
        app._start_periodic_refresh()
        # Not `_settle`: it raises on the failed refresh itself.
        await _wait_for(
            pilot,
            lambda: (
                app.controller.state.connection is ConnectionState.CONFIG_FAILED
            ),
        )
        await _wait_for(
            pilot, lambda: not any(w.is_running for w in app.workers)
        )
        await pilot.pause()

        with pytest.raises(ConfigError) as failure:
            load_qbit_config()
        said = make_control_characters_visible(
            describe_config_error(failure.value)
        )
        assert "broken\\x1b.env" in said
        assert said in _banner(app)
        assert "\x1b" not in _banner(app)


async def test_escaping_a_reconfigure_drops_a_stale_test_result(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A setup-test worker still in flight when the operator cancels
    must not later apply its result to whatever `SetupScreen` opens
    next -- see `action_dismiss_overlay`'s `SetupScreen` branch.

    Uses a real `threading.Event` (never an arbitrary sleep, per this
    module's docstring) to hold the background connection attempt open
    until escape has definitely already been pressed.
    """
    _write_existing_env_file(isolated_target)
    release = _held_event()
    attempts: list[QbitConfig] = []

    def _blocking_factory(config: QbitConfig) -> Any:
        attempts.append(config)
        assert release.wait(timeout=WAIT_TIMEOUT), "test setup deadlocked"
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client",
        _blocking_factory,
    )
    app, _created = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)

        await _open_reconfigure(app, pilot)
        first = _form(app)
        first.query_one("#setup-host", Input).value = NEW_HOST
        first.query_one("#setup-user", Input).value = NEW_USER
        first.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press(app, pilot)
        await _wait_for(pilot, lambda: bool(attempts))

        # Cancel while that worker is still blocked on `release`.
        await pilot.press("escape")
        await pilot.pause()
        assert app._setup_screen() is None

        # Not `_open_reconfigure`/`_settle`: the first worker is still
        # blocked on `release`, so waiting for every worker here would
        # wait for it too.
        await pilot.press("ctrl+o")
        await pilot.pause()
        second = _form(app)
        assert second is not first

        release.set()
        await _settle(app, pilot)

        # The abandoned worker's result (a stale "file already exists")
        # must not have reached the screen open when it landed.
        assert second.confirming is False
        assert str(second.query_one("#setup-status", Static).content) == ""


async def test_a_send_during_an_abandoned_try_is_said_on_screen(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_existing_env_file(isolated_target)
    release = _held_event()
    attempts: list[QbitConfig] = []

    def _blocking_factory(config: QbitConfig) -> Any:
        attempts.append(config)
        assert release.wait(timeout=WAIT_TIMEOUT), "test setup deadlocked"
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client",
        _blocking_factory,
    )
    app, _created = _running_app([FakeQbitClient()])

    async def _send(pilot: Pilot) -> None:
        _type_new_instance(app)
        await _press(app, pilot)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        await _send(pilot)
        await _wait_for(pilot, lambda: bool(attempts))

        # A second send of the same form keeps saying that it is testing.
        await _press(app, pilot)
        status = _form(app).query_one("#setup-status", Static)
        assert "Testing" in str(status.content)

        await pilot.press("escape")
        await pilot.press("ctrl+o")
        await pilot.pause()
        await _send(pilot)
        status = _form(app).query_one("#setup-status", Static)
        assert "earlier connection test" in str(status.content)
        assert len(attempts) == 1

        release.set()
        await _settle(app, pilot)
        await _send(pilot)
        await _settle(app, pilot)
        assert len(attempts) == 2


async def test_the_setup_border_offers_escape_only_where_it_works() -> None:
    """The form is the whole application on first run: dismissing it
    would leave a TUI with no instance to talk to, so the key is refused
    there and must not be announced. Reopened from a running TUI, there
    is a dashboard behind it and cancelling is the way out."""
    first_run = _app(needs_setup=True)
    async with first_run.run_test(size=(140, 40)) as pilot:
        await _settle(first_run, pilot)
        screen = _form(first_run)
        plain = Text.from_markup(
            str(screen.query_one(f"#{screen.DIALOG_ID}").border_subtitle)
        ).plain
        assert "esc" not in plain, plain

    running = _app(needs_setup=False)
    async with running.run_test(size=(140, 40)) as pilot:
        await _settle(running, pilot)
        await pilot.press("ctrl+o")
        await _settle(running, pilot)
        screen = _form(running)
        plain = Text.from_markup(
            str(screen.query_one(f"#{screen.DIALOG_ID}").border_subtitle)
        ).plain
        assert "esc" in plain, plain


# --- a refused login: no retry, the cause, the form ------------------------
#
# The factory counts every login the TUI would send; both timers run on
# short intervals so several ticks of each fit in one test. Waits are on
# the number of ticks seen, never on a fixed delay.

REFUSED = "refused: the credentials are wrong"
BANNED = "refused: this address is banned"
UNREACHABLE = "unreachable: nobody answers"


class _Logins:
    """A client factory that counts logins and fails them while `error`
    is set, then hands out a working client."""

    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.logins = 0
        self.gate: threading.Event | None = None

    def __call__(self) -> FakeQbitClient:
        self.logins += 1
        if self.gate is not None:
            assert self.gate.wait(WAIT_TIMEOUT)
        if self.error is not None:
            raise self.error
        return FakeQbitClient()


def _timed_app(
    monkeypatch: pytest.MonkeyPatch, factory: Callable[[], FakeQbitClient]
) -> tuple[QbitOpsTuiApp, dict[str, int]]:
    monkeypatch.setattr("qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", 0.02)
    monkeypatch.setenv("QBIT_HOST", "http://alice:pw0rd@qbit.example:8080")
    monkeypatch.setenv("QBIT_USER", "alice")
    monkeypatch.setenv("QBIT_PASSWORD", "hunter2")
    app = QbitOpsTuiApp(
        client_factory=factory,
        host=HOST,
        refresh_interval=0.02,
        needs_setup=False,
    )
    ticks = {"refresh": 0, "sample": 0}
    for name, key in (
        ("_start_periodic_refresh", "refresh"),
        ("_start_rate_sample", "sample"),
    ):
        setattr(app, name, _counted(getattr(app, name), ticks, key))
    return app, ticks


def _counted(original: Any, ticks: dict[str, int], key: str) -> Any:
    def counted() -> None:
        ticks[key] += 1
        original()

    return counted


async def _after_ticks(
    app: QbitOpsTuiApp, pilot: Pilot, ticks: dict[str, int], count: int = 4
) -> None:
    """Let both timers fire `count` more times, then let workers end."""
    goal = {key: seen + count for key, seen in ticks.items()}
    await _wait_for(pilot, lambda: all(ticks[k] >= goal[k] for k in goal))
    # Not `wait_for_complete`: it raises on the sampler's own failures
    # while the host is unreachable.
    await _wait_for(pilot, lambda: not any(w.is_running for w in app.workers))
    await pilot.pause()


def _form_ready(app: QbitOpsTuiApp) -> bool:
    """The form is open and its cursor has landed on a field."""
    screen = app._setup_screen()
    return (
        screen is not None
        and bool(screen.query("#setup-password"))
        and app.focused is not None
    )


def _banner(app: QbitOpsTuiApp) -> str:
    return str(app.query_one("#banner", ConnectionBanner).content)


@pytest.mark.parametrize(
    "error",
    [QbitAuthenticationError(REFUSED), QbitBannedError(BANNED)],
    ids=["credentials", "ban"],
)
async def test_a_refused_login_is_sent_once_and_the_form_opens(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    factory = _Logins(error)
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: _form_ready(app))
        await _after_ticks(app, pilot, ticks)

        assert factory.logins == 1
        assert str(error) in _banner(app)
        assert "restart" not in _banner(app).lower()
        assert "ctrl+o" in _banner(app)
        form = _form(app)
        assert form.query_one("#setup-host", Input).value == (
            "http://qbit.example:8080"
        )
        assert form.query_one("#setup-user", Input).value == "alice"
        password = form.query_one("#setup-password", Input)
        assert password.value == ""
        assert app.focused is password
        shown = "".join(str(w.content) for w in form.query(Static))
        assert "hunter2" not in shown and "pw0rd" not in shown


async def test_an_unreachable_host_is_retried_and_opens_no_form(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = _Logins(QbitConnectionError(UNREACHABLE))
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        await _after_ticks(app, pilot, ticks)

        assert factory.logins >= 3
        assert app._setup_screen() is None
        assert UNREACHABLE in _banner(app)


async def test_escape_closes_the_form_and_nothing_reopens_or_retries(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = _Logins(QbitAuthenticationError(REFUSED))
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: _form_ready(app))
        await pilot.press("escape")
        await _after_ticks(app, pilot, ticks)

        assert app._setup_screen() is None
        assert factory.logins == 1
        assert "ctrl+o" in _banner(app)

        await pilot.press("ctrl+o")
        await pilot.pause()
        assert _form(app).query_one("#setup-user", Input).value == "alice"


async def test_an_open_modal_is_not_replaced_by_the_form(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = _Logins(QbitAuthenticationError(REFUSED))
    factory.gate = _held_event()
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        app.action_toggle_help()
        await pilot.pause()
        help_screen = app.screen
        factory.gate.set()
        await _wait_for(pilot, lambda: "ctrl+o" in _banner(app))
        await _after_ticks(app, pilot, ticks)

        assert app.screen is help_screen
        assert app._setup_screen() is None
        await pilot.press("escape")
        await _after_ticks(app, pilot, ticks)
        assert app._setup_screen() is None, "the form was already offered"
        assert factory.logins == 1


async def test_the_form_sends_one_login_and_the_refresh_restarts(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    factory = _Logins(QbitAuthenticationError(REFUSED))
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: _form_ready(app))
        _form(app).query_one("#setup-password", Input).value = "new-secret"
        factory.error = None
        await _press_save(app, pilot)
        await _wait_for(pilot, lambda: app.controller.state.status is not None)
        await _after_ticks(app, pilot, ticks)

        assert len(attempts) == 1, "the form's own login, sent once"
        # One refused, one after the save. A refusal still in flight when
        # the form saved lands afterwards and drops the new client
        # (`apply_refresh_failure`): at most one more login, no loop.
        assert 2 <= factory.logins <= 3
        assert app._setup_screen() is None
        assert "visible" not in app.query_one("#banner").classes


async def test_a_failed_test_waits_and_save_anyway_sends_no_second_login(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch, error=QbitAuthenticationError(REFUSED))
    factory = _Logins(QbitAuthenticationError(REFUSED))
    app, ticks = _timed_app(monkeypatch, factory)

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: _form_ready(app))
        _form(app).query_one("#setup-password", Input).value = "typo"
        await _press_save(app, pilot)

        screen = _form(app)
        assert screen.confirming is True
        assert REFUSED in str(screen.query_one("#setup-status", Static).content)
        assert len(attempts) == 1
        await _after_ticks(app, pilot, ticks)
        assert len(attempts) == 1, "a failure waits for a new action"

        await _press_save(app, pilot)
        assert len(attempts) == 1, "Save anyway tests nothing"

        # The saved value is masked by an exported variable (the factory
        # keeps being refused): one more login, never a loop of forms.
        await _after_ticks(app, pilot, ticks)
        assert factory.logins == 2
        assert app._setup_screen() is None
        assert "ctrl+o" in _banner(app)


class _Expiring(_Logins):
    """Logins that work until `expire()`; from then on every login is
    refused and the clients already handed out report their session as
    ended."""

    def __init__(self) -> None:
        super().__init__(None)
        self.expired = False

    def __call__(self) -> FakeQbitClient:
        super().__call__()
        return _ExpiringClient(self)

    def expire(self) -> None:
        self.expired = True
        self.error = QbitAuthenticationError(REFUSED)


class _ExpiringClient(FakeQbitClient):
    def __init__(self, session: _Expiring) -> None:
        super().__init__()
        self._session = session

    def sync_maindata(self, rid: str | int = 0) -> Any:
        if self._session.expired:
            raise QbitAuthenticationError("session ended")
        return super().sync_maindata(rid)


async def test_a_session_that_ends_and_is_then_refused_logs_in_once_more(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Expiring()
    app, ticks = _timed_app(monkeypatch, session)

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: app.controller.state.status is not None)
        assert session.logins == 1

        session.expire()
        await _wait_for(pilot, lambda: _form_ready(app))
        await _after_ticks(app, pilot, ticks)

        assert session.logins == 2, "the refused login, then nothing"
        assert str(REFUSED) in _banner(app)
        assert "ctrl+o" in _banner(app)


async def test_a_session_that_ended_is_logged_in_again_on_the_next_tick(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One timer at a time: with the sampler parked, only the periodic
    refresh can send the one login a lost session is still owed."""
    monkeypatch.setattr(
        "qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", LARGE_INTERVAL
    )
    session = _Expiring()
    app = QbitOpsTuiApp(
        client_factory=session, host=HOST, refresh_interval=LARGE_INTERVAL
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        session.expired = True
        app._start_periodic_refresh()
        await _settle(app, pilot)
        assert app.controller.state.connection is ConnectionState.AUTH_FAILED

        session.expired = False
        app._start_periodic_refresh()
        await _settle(app, pilot)

        assert session.logins == 2
        assert app.controller.state.connection is ConnectionState.CONNECTED


class _Refusing:
    """Logins always succeed; while `refusals` lasts, the requests of an
    open session are answered 403."""

    def __init__(self) -> None:
        self.logins = 0
        self.refusals = 0
        session = self

        class _Client(FakeQbitClient):
            def sync_maindata(self, rid: str | int = 0) -> Any:
                if session.refusals:
                    session.refusals -= 1
                    raise qbittorrentapi.Forbidden403Error()
                return super().sync_maindata(rid)

        self._client = _Client

    def __call__(self) -> FakeQbitClient:
        self.logins += 1
        return self._client(torrents=[make_torrent()])


async def test_a_session_still_refused_after_its_login_waits_for_the_operator(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Refusing()
    app, ticks = _timed_app(monkeypatch, session)  # both timers running

    async with app.run_test() as pilot:
        await _wait_for(pilot, lambda: app.controller.state.status is not None)
        assert session.logins == 1

        session.refusals = 10_000
        await _wait_for(pilot, lambda: _form_ready(app))
        await _after_ticks(app, pilot, ticks, count=8)

        assert session.logins == 2
        assert app.controller.state.connection is ConnectionState.AUTH_FAILED
        # A detail read on a focus change sends no login either.
        with pytest.raises(QbitAuthenticationError):
            app.controller.collect_tracker_details("a" * 40)
        assert session.logins == 2


async def test_a_refresh_that_succeeds_gives_the_next_ended_session_its_login(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", LARGE_INTERVAL
    )
    session = _Refusing()
    app = QbitOpsTuiApp(
        client_factory=session, host=HOST, refresh_interval=LARGE_INTERVAL
    )

    async def tick(pilot: Pilot) -> None:
        app._start_periodic_refresh()
        await _settle(app, pilot)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        session.refusals = 1
        await tick(pilot)  # the session ended
        await tick(pilot)  # its one login, and it works
        assert app.controller.state.connection is ConnectionState.CONNECTED
        assert session.logins == 2

        session.refusals = 10_000
        for _ in range(4):
            await tick(pilot)

        assert session.logins == 3


class _Slow(FakeQbitClient):
    """`transfer_info()` blocks while `hold` is set."""

    def __init__(self) -> None:
        super().__init__(download_speed=5, upload_speed=5)
        self.hold = False
        self.entered = threading.Event()
        self.release = _held_event()

    def transfer_info(self) -> Any:
        if self.hold:
            self.entered.set()
            self.release.wait(WAIT_TIMEOUT)
        return super().transfer_info()


async def test_a_rate_sample_of_the_old_instance_is_not_recorded(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", LARGE_INTERVAL
    )
    old = _Slow()
    clients: list[FakeQbitClient] = [old]
    app = QbitOpsTuiApp(
        client_factory=lambda: clients[0],
        host=HOST,
        refresh_interval=LARGE_INTERVAL,
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        old.hold = True
        app._start_rate_sample()
        await _wait_for(pilot, old.entered.is_set)

        clients[0] = FakeQbitClient()
        await pilot.press("ctrl+o")
        await pilot.pause()
        app.submit_setup(
            host=HOST, username=USER, password=PASSWORD, force=True
        )
        # Two seconds of the new window pass while the old read is held.
        app._start_rate_sample()
        app._start_rate_sample()
        old.release.set()
        await _settle(app, pilot)

        assert app.controller.state.rate_history.measured == 0


async def test_a_rate_sample_handled_after_the_next_one_began_is_dropped(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_ops.tui.app.GRAPH_SAMPLE_INTERVAL_SECONDS", LARGE_INTERVAL
    )
    new = _Slow()
    clients: list[FakeQbitClient] = [
        FakeQbitClient(download_speed=5, upload_speed=5)
    ]
    app = QbitOpsTuiApp(
        client_factory=lambda: clients[0],
        host=HOST,
        refresh_interval=LARGE_INTERVAL,
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        handle = app._on_sample_worker_state_changed
        held: list[Worker.StateChanged] = []
        monkeypatch.setattr(app, "_on_sample_worker_state_changed", held.append)
        app._start_rate_sample()
        await _settle(app, pilot)
        old = [e for e in held if e.state is WorkerState.SUCCESS]
        assert len(old) == 1

        new.hold = True
        clients[0] = new
        await pilot.press("ctrl+o")
        await pilot.pause()
        app.submit_setup(
            host=HOST, username=USER, password=PASSWORD, force=True
        )
        app._start_rate_sample()  # the next second asks the new instance
        await _wait_for(pilot, new.entered.is_set)
        handle(old[0])

        assert app.controller.state.rate_history.measured == 0
        new.release.set()


async def test_the_lists_follow_the_instance_a_reconnection_reads(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config_file(isolated_target, FIRST)
    wire = _Wire(monkeypatch)
    wire.categories = {OLD_HOST: "old-shelf", NEW_HOST: "new-shelf"}
    app, _ = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        assert app.controller.state.categories_available == ("old-shelf",)
        # Written by someone else, then the connection drops.
        _config_file(isolated_target, (NEW_HOST, USER, PASSWORD, ""))
        wire.drops = 1
        for _ in range(2):
            app._start_periodic_refresh()
            await _settle(app, pilot)

        assert app.controller.state.categories_available == ("new-shelf",)


async def test_reconnecting_names_the_host_without_its_credentials(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config_file(isolated_target, FIRST)
    _Wire(monkeypatch)
    app, notifications = _configured_app(monkeypatch)
    said: list[str] = []
    show = SetupScreen.show_message

    def recorded(screen: SetupScreen, message: str) -> None:
        said.append(message)
        show(screen, message)

    monkeypatch.setattr(SetupScreen, "show_message", recorded)
    host = "http://me:userinfo-marker@new.example:8080"

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _reconfigure(app, pilot, (host, USER, PASSWORD, ""))

    assert any("new.example" in message for _, message in notifications)
    assert any("new.example" in message for message in said)
    assert "userinfo-marker" not in repr((notifications, said))


async def test_the_label_follows_the_configuration_a_reconnection_reads(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config_file(isolated_target, FIRST)
    wire = _Wire(monkeypatch)
    app, _ = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        # Written by someone else, then the connection drops.
        _config_file(isolated_target, (NEW_HOST, USER, PASSWORD, ""))
        wire.drops = 1
        for _ in range(2):
            app._start_periodic_refresh()
            await _settle(app, pilot)

        assert wire.reads[-1][0] == NEW_HOST
        status = app.controller.state.status
        assert status is not None and status.host == NEW_HOST


async def test_reconfiguring_with_an_unreadable_file_opens_an_empty_form(
    isolated_target: Path,
) -> None:
    _write_existing_env_file(isolated_target)
    isolated_target.chmod(0)
    if os.access(isolated_target, os.R_OK):
        pytest.skip("this user reads any file")
    app, _ = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)

        host = _form(app).query_one("#setup-host", Input)
        assert host.value == DEFAULT_HOST
        assert app.focused is host


@pytest.mark.parametrize(
    ("address", "noted"),
    [("http://alice:pw0rd@qbit.example:8080", True), (HOST, False)],
    ids=["credentials-in-the-address", "plain-address"],
)
async def test_the_form_says_when_the_address_lost_its_credentials(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    address: str,
    noted: bool,
) -> None:
    monkeypatch.setenv("QBIT_HOST", address)
    monkeypatch.setenv("QBIT_USER", "alice")
    monkeypatch.setenv("QBIT_PASSWORD", "hunter2")
    app, _ = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)

        status = str(_form(app).query_one("#setup-status", Static).content)
        assert status == (_ADDRESS_PART_DROPPED_NOTE if noted else "")
        assert "pw0rd" not in status


_LOGIN_LINES = 'QBIT_USER="alice"\nQBIT_PASSWORD="UNMISTAKABLE-pw"\n'
_FILE_LINES = f'QBIT_HOST="{HOST}"\n{_LOGIN_LINES}'


@pytest.mark.parametrize(
    ("files", "exported", "noted"),
    [
        ({"folder": _FILE_LINES}, {}, True),
        ({"user": _FILE_LINES}, {}, False),
        (
            {},
            {"QBIT_HOST": HOST, "QBIT_USER": "a", "QBIT_PASSWORD": "b"},
            False,
        ),
        ({"other": _FILE_LINES}, {APP_ENV_FILE_VARIABLE: "other"}, False),
        ({"folder": _FILE_LINES}, {APP_ENV_FILE_VARIABLE: ".env"}, True),
        (
            {"folder": _LOGIN_LINES},
            {APP_ENV_FILE_VARIABLE: ".env", "QBIT_HOST": HOST},
            False,
        ),
    ],
    ids=[
        "folder-file",
        "user-file",
        "shell",
        "chosen-file",
        "chosen-folder-file",
        "shell-host-with-folder-login",
    ],
)
async def test_the_form_says_when_the_host_comes_from_the_folder_env_file(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    exported: dict[str, str],
    noted: bool,
) -> None:
    paths = {
        "folder": Path(".env"),
        "user": isolated_target,
        "other": Path("other"),
    }
    for name, content in files.items():
        paths[name].parent.mkdir(parents=True, exist_ok=True)
        paths[name].write_text(content, encoding="utf-8")
    for variable, value in exported.items():
        monkeypatch.setenv(variable, value)
    app, _ = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)

        form = _form(app)
        assert form.query_one("#setup-host", Input).value == HOST
        status = str(form.query_one("#setup-status", Static).content)
        assert status == (_FOLDER_HOST_NOTE if noted else "")


async def test_the_form_opens_when_the_current_folder_is_gone(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A file chosen by an absolute path is still read then."""
    chosen = tmp_path / "chosen.env"
    chosen.write_text(_FILE_LINES, encoding="utf-8")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(chosen))
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    app, _ = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)

        form = _form(app)
        assert form.query_one("#setup-host", Input).value == HOST
        assert str(form.query_one("#setup-status", Static).content) == ""


@pytest.mark.parametrize(
    ("configured", "offered"),
    [
        ("//user:UNMISTAKABLE-pw@qbit.example:8080", "//qbit.example:8080"),
        ("//user:UNMISTAKABLE-pw@qbit.example", "//qbit.example"),
        ("user:UNMISTAKABLE-pw@qbit.example", "qbit.example"),
        (
            "http://user:UNMISTAKABLE-pw@[fe80::1%eth0]:8080",
            "http://[fe80::1%eth0]:8080",
        ),
        ("http://qbit.example:8080/a@b", ""),
        ("http://user:UNMISTAKABLE-pw@qbit.example/a@b", ""),
        ("https:user:UNMISTAKABLE-pw@qbit.example:8080", ""),
        ("http://user:UNMISTAKABLE/pw@qbit.example", ""),
        ("http://user:UNMISTAKABLE-pw@[", ""),
        ("http://user:UNMISTAKABLE\uff20qbit.example", ""),
        ("http://user:1/UNMISTAKABLE\uff20qbit.example", ""),
    ],
    ids=[
        "double-slash-with-port",
        "double-slash",
        "no-scheme",
        "ipv6-zone",
        "at-in-path",
        "userinfo-and-at-in-path",
        "scheme-without-slashes",
        "slash-in-password",
        "bracket",
        "fullwidth-at",
        "fullwidth-at-after-slash",
    ],
)
async def test_saving_an_untouched_host_never_writes_a_display_text(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    configured: str,
    offered: str,
) -> None:
    _connection(monkeypatch)
    isolated_target.parent.mkdir(parents=True)
    before = (
        f'QBIT_HOST="{configured}"\nQBIT_USER="alice"\n'
        'QBIT_PASSWORD="UNMISTAKABLE-old"\n'
    )
    isolated_target.write_text(before, encoding="utf-8")
    app, _ = _running_app([FakeQbitClient()])

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        screen = _form(app)
        host_field = screen.query_one("#setup-host", Input)
        prefilled = host_field.value
        if not offered:
            # Nothing to keep: the cursor waits on the host, and the note
            # does not say that a part of the address was left out.
            assert app.focused is host_field
            note = str(screen.query_one("#setup-status", Static).content)
            assert note != _ADDRESS_PART_DROPPED_NOTE
        screen.query_one("#setup-password", Input).value = PASSWORD
        await _press_save(app, pilot)
        if app._setup_screen() is not None and screen.confirming:
            await _press_save(app, pilot)

        written = isolated_target.read_text(encoding="utf-8")
        if offered:
            assert f'QBIT_HOST="{offered}"\n' in written
        else:
            assert written == before
        assert prefilled == offered


async def test_enter_sends_the_keys_typed_ahead_of_it(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        field = _form(app).query_one("#setup-password", Input)
        field.value = ""
        field.focus()
        await pilot.pause()

        for key in [*"typed", "enter"]:
            character = key if len(key) == 1 else None
            app.post_message(events.Key(key, character))
        await _wait_for(pilot, lambda: bool(attempts))
        await _settle(app, pilot)

        assert [config.password for config in attempts] == ["typed"]


async def test_enter_in_a_field_tests_and_saves(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        _form(app).query_one("#setup-password", Input).focus()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: app._setup_screen() is None)

        assert len(attempts) == 1


async def test_enter_on_the_quit_button_quits_instead_of_saving(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch)
    app = _app(needs_setup=True)
    exits: list[bool] = []
    monkeypatch.setattr(app, "exit", lambda *a, **k: exits.append(True))

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        _form(app).query_one("#setup-quit", Button).focus()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: bool(exits))

        assert attempts == []
        assert app._setup_screen() is not None


async def test_enter_in_a_field_tests_even_after_a_failed_test(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _connection(monkeypatch, error=QbitAuthenticationError(REFUSED))
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot, password="typo")
        await _press_save(app, pilot)
        assert _form(app).confirming is True
        assert len(attempts) == 1

        _form(app).query_one("#setup-password", Input).value = "corrected"
        _form(app).query_one("#setup-password", Input).focus()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(attempts) == 2)
        await _settle(app, pilot)

        assert attempts[1].password == "corrected"
        assert _form(app).confirming is True
        assert not isolated_target.exists()


async def test_first_setup_includes_repository_notice_in_write_notification(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch)
    app = _app(needs_setup=True)
    notifications: list[str] = []
    monkeypatch.setattr(
        app, "notify", lambda message, **kwargs: notifications.append(message)
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        assert app._setup_screen() is None
        assert len(notifications) == 1
        assert f"Wrote {isolated_target} (0600)." in notifications[0]
        assert REPOSITORY_NOTICE in notifications[0]


async def test_windows_setup_writes_the_file_and_promises_no_mode(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch)
    use_windows_os(monkeypatch)
    app = _app(needs_setup=True)
    notifications: list[str] = []
    monkeypatch.setattr(
        app, "notify", lambda message, **kwargs: notifications.append(message)
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        assert app._setup_screen() is None
        assert f"Wrote {isolated_target}." in notifications[0]
        assert isolated_target.exists()


async def test_reconfigure_omits_repository_notice_from_notifications(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_existing_env_file(isolated_target)
    _connection(monkeypatch)
    app, _ = _running_app([FakeQbitClient(), FakeQbitClient()])
    notifications: list[str] = []
    monkeypatch.setattr(
        app, "notify", lambda message, **kwargs: notifications.append(message)
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        screen = _form(app)
        screen.query_one("#setup-host", Input).value = NEW_HOST
        screen.query_one("#setup-user", Input).value = NEW_USER
        screen.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)
        await _press_save(app, pilot)

        assert app._setup_screen() is None
        assert notifications
        assert all(REPOSITORY_URL not in msg for msg in notifications)


async def test_a_write_failure_omits_repository_notice(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection(monkeypatch)

    def _fail_write(*args: Any, **kwargs: Any) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(
        "qbit_ops.tui.app.write_connection_env_file", _fail_write
    )
    app = _app(needs_setup=True)
    notifications: list[str] = []
    monkeypatch.setattr(
        app, "notify", lambda message, **kwargs: notifications.append(message)
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press_save(app, pilot)

        screen = _form(app)
        status = str(screen.query_one("#setup-status", Static).content)
        assert "disk full" in status
        assert REPOSITORY_URL not in status
        assert all(REPOSITORY_URL not in msg for msg in notifications)


# --- the host actually reached after ctrl+o ------------------------------
#
# The real client factory runs: only `qbittorrentapi.Client` is replaced, so
# what reaches the fake is what the configuration loader handed over.

Login = tuple[str, str, str, str]  # host, user, password, API key


class _Wire:
    """Every `qbittorrentapi.Client` built, and which one was read."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reads: list[Login] = []
        self.built: list[tuple[str, str, str]] = []  # host, user, password
        self.drops = 0  # how many reads find the connection gone
        self.categories: dict[str, str] = {}  # one per host
        wire = self

        class _Instance(FakeQbitClient):
            _api_key = ""

            def __init__(
                self, host: str, username: str, password: str, **_: Any
            ) -> None:
                # A web API that takes a key (qBittorrent 5.2).
                super().__init__(api_version="2.14.1")
                self.host = host
                self.settings = (host, username, password)
                wire.built.append(self.settings)

            def auth_log_in(self) -> None:
                pass

            def torrents_categories(self) -> Any:
                name = wire.categories.get(self.host)
                return {name: {}} if name else {}

            def sync_maindata(self, rid: str | int = 0) -> Any:
                if wire.drops:
                    wire.drops -= 1
                    raise qbittorrentapi.APIConnectionError("dropped")
                wire.reads.append((*self.settings, self._api_key))
                return super().sync_maindata(rid)

        monkeypatch.setattr(
            "qbit_core.qbit.client.qbittorrentapi.Client", _Instance
        )


def _config_file(target: Path, login: Login) -> None:
    host, username, password, api_key = login
    config = QbitConfig(
        host=host, username=username, password=password, api_key=api_key
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_env_file(config), encoding="utf-8")


def _configured_app(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[QbitOpsTuiApp, list[tuple[str, str]]]:
    """The app as `qbit-ops tui` builds it: default client factory."""
    app = QbitOpsTuiApp(host=OLD_HOST, refresh_interval=LARGE_INTERVAL)
    notifications: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app,
        "notify",
        lambda message, severity="information", **_: notifications.append(
            (severity, str(message))
        ),
    )
    return app, notifications


async def _reconfigure(app: QbitOpsTuiApp, pilot: Pilot, login: Login) -> None:
    host, username, password, api_key = login
    await _open_reconfigure(app, pilot)
    form = _form(app)
    form.query_one("#setup-host", Input).value = host
    form.query_one("#setup-user", Input).value = username
    form.query_one("#setup-password", Input).value = password
    form.query_one("#setup-api-key", Input).value = api_key
    await pilot.pause()
    await _press_save(app, pilot)
    if app._setup_screen() is not None:  # confirm replacing the file
        await _press_save(app, pilot)
    assert app._setup_screen() is None


FIRST: Login = (OLD_HOST, USER, PASSWORD, "")


@pytest.mark.parametrize(
    "steps",
    [
        [(NEW_HOST, USER, PASSWORD, "")],
        [(OLD_HOST, USER, NEW_PASSWORD, "")],
        [(OLD_HOST, "", "", API_KEY), FIRST],
        [(NEW_HOST, NEW_USER, NEW_PASSWORD, ""), (HOST, USER, PASSWORD, "")],
    ],
    ids=["host", "password", "key-and-back", "twice"],
)
@pytest.mark.parametrize("named", [False, True], ids=["default", "env-file"])
async def test_ctrl_o_reloads_the_configuration_it_wrote(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    steps: list[Login],
    named: bool,
) -> None:
    if named:
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(isolated_target))
    _config_file(isolated_target, FIRST)
    wire = _Wire(monkeypatch)
    app, notifications = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        assert wire.reads == [FIRST]
        for step in steps:
            await _reconfigure(app, pilot, step)
            assert wire.reads[-1] == step
            status = app.controller.state.status
            assert status is not None and status.host == step[0]

    assert [m for severity, m in notifications if severity == "warning"] == []
    assert not any(name in os.environ for name in CONNECTION_VARIABLES)


async def test_a_file_for_another_instance_is_not_used_at_start_up(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`qbit-ops tui` opens the form, and only what is typed there reaches
    the shell's host."""
    _config_file(isolated_target, FIRST)
    monkeypatch.setenv("QBIT_HOST", NEW_HOST)
    wire = _Wire(monkeypatch)
    started: dict[str, Any] = {}
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **kwargs: started.update(kwargs),
    )
    assert CliRunner().invoke(cli_app, ["tui"]).exit_code == 0
    assert (started["first_run"], started["host"]) == (True, None)
    app = QbitOpsTuiApp(
        host=started["host"],
        client_factory=started["client_factory"],
        refresh_interval=LARGE_INTERVAL,
        needs_setup=started["first_run"],
    )
    monkeypatch.setattr(app, "notify", lambda *args, **kwargs: None)

    async with app.run_test() as pilot:
        await pilot.pause()
        assert app._setup_screen() is not None
        assert wire.built == []

        form = _form(app)
        form.query_one("#setup-host", Input).value = NEW_HOST
        form.query_one("#setup-user", Input).value = NEW_USER
        form.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)
        if app._setup_screen() is not None:  # confirm replacing the file
            await _press_save(app, pilot)
        await _settle(app, pilot)

        assert wire.reads[-1] == (NEW_HOST, NEW_USER, NEW_PASSWORD, "")

    assert {login[2] for login in wire.built} == {NEW_PASSWORD}


@pytest.mark.parametrize("source", ["shell", "env-file"])
async def test_what_outranks_the_written_file_keeps_winning_and_is_said(
    isolated_target: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    # The typed instance, spelled otherwise: it is not a contradiction.
    exported = "HTTP://NEW.EXAMPLE:8080/"
    if source == "shell":
        # The file names the exported instance, so it may complete it.
        _config_file(isolated_target, (NEW_HOST, USER, PASSWORD, ""))
        monkeypatch.setenv("QBIT_HOST", exported)
        winner: Login = (exported, USER, NEW_PASSWORD, "")
    else:
        _config_file(isolated_target, FIRST)
        winner = FIRST
        other = tmp_path / "named.env"
        _config_file(other, FIRST)
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(other))
    wire = _Wire(monkeypatch)
    app, notifications = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _reconfigure(app, pilot, (NEW_HOST, USER, NEW_PASSWORD, ""))

        assert wire.reads[-1] == winner
        status = app.controller.state.status
        # The label names the instance reached, not the one typed.
        assert status is not None and status.host == winner[0]

    assert [m for severity, m in notifications if severity == "warning"]
    assert os.environ.get("QBIT_HOST") == (
        exported if source == "shell" else None
    )


async def _expect_refusal(app: QbitOpsTuiApp, pilot: Pilot) -> None:
    """Save once: the form stays open and names the variable, not its value."""
    await _press_save(app, pilot)
    status = str(_form(app).query_one("#setup-status", Static).content)
    assert "QBIT_HOST" in status and "Unset" in status
    assert "old.example" not in status


@pytest.mark.parametrize("key", [False, True], ids=["password", "api-key"])
async def test_ctrl_o_refuses_a_host_the_shell_contradicts(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch, key: bool
) -> None:
    _config_file(isolated_target, FIRST)
    written = isolated_target.read_text(encoding="utf-8")
    monkeypatch.setenv("QBIT_HOST", OLD_HOST)
    wire = _Wire(monkeypatch)
    app, _ = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        form = _form(app)
        form.query_one("#setup-host", Input).value = NEW_HOST
        form.query_one("#setup-user", Input).value = "" if key else USER
        form.query_one("#setup-password", Input).value = (
            "" if key else NEW_PASSWORD
        )
        form.query_one("#setup-api-key", Input).value = API_KEY if key else ""
        await pilot.pause()
        await _press_save(app, pilot)
        await pilot.pause()
        if app._setup_screen() is not None:
            await _press_save(app, pilot)

        assert wire.built == [FIRST[:3]]  # the launch's, nothing since
        assert isolated_target.read_text(encoding="utf-8") == written
        await _expect_refusal(app, pilot)


async def test_the_confirming_save_is_refused_too(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config_file(isolated_target, FIRST)
    written = isolated_target.read_text(encoding="utf-8")
    wire = _Wire(monkeypatch)
    app, _ = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        form = _form(app)
        form.query_one("#setup-host", Input).value = NEW_HOST
        form.query_one("#setup-user", Input).value = USER
        form.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)  # tested, then asks: the file exists
        monkeypatch.setenv("QBIT_HOST", OLD_HOST)
        built = list(wire.built)

        await _expect_refusal(app, pilot)

        assert wire.built == built
        assert isolated_target.read_text(encoding="utf-8") == written


async def test_a_first_run_refuses_a_host_the_shell_contradicts(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_HOST", OLD_HOST)
    wire = _Wire(monkeypatch)
    app = QbitOpsTuiApp(
        host="", needs_setup=True, refresh_interval=LARGE_INTERVAL
    )

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        form = _form(app)
        form.query_one("#setup-host", Input).value = NEW_HOST
        form.query_one("#setup-user", Input).value = USER
        form.query_one("#setup-password", Input).value = NEW_PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)

        assert wire.built == []
        assert not isolated_target.exists()
        await _expect_refusal(app, pilot)


async def test_a_defect_during_the_connection_test_halts_the_form(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _request(*_: Any, **__: Any) -> Any:
        raise TypeError("a real programming defect")

    monkeypatch.setattr("requests.Session.request", _request)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        # Not `_press_save`: it raises on the failed worker.
        _form(app).query_one("#setup-save", Button).press()
        await _wait_for(
            pilot,
            lambda: app.controller.state.connection is ConnectionState.HALTED,
        )
        await pilot.pause()

        status = str(_form(app).query_one("#setup-status", Static).content)
        assert "Testing" not in status
        assert "TypeError" in status
        assert "TypeError" in _banner(app)
        assert not isolated_target.exists()


async def test_a_form_saved_after_an_internal_error_restarts_nothing(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config_file(isolated_target, FIRST)
    wire = _Wire(monkeypatch)
    app, _ = _configured_app(monkeypatch)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _open_reconfigure(app, pilot)
        app._show_fatal(TypeError("a real programming defect"))

        form = _form(app)
        form.query_one("#setup-host", Input).value = NEW_HOST
        form.query_one("#setup-user", Input).value = USER
        form.query_one("#setup-password", Input).value = PASSWORD
        await pilot.pause()
        await _press_save(app, pilot)
        await _press_save(app, pilot)  # confirm replacing the file

        assert app._setup_screen() is None
        assert app.controller.state.connection is ConnectionState.HALTED
        assert wire.reads == [FIRST]
        assert NEW_HOST in isolated_target.read_text(encoding="utf-8")


# --- what a crash trace shows while the file is written ------------------


def _provoke_a_defect(*args: object) -> NoReturn:
    del args  # the trace shows locals: hold nothing
    raise RuntimeError("provoked")


@pytest.mark.parametrize("confirmed", [False, True], ids=["new", "replace"])
@pytest.mark.parametrize("secret_in", ["password", "api-key", "host"])
@pytest.mark.parametrize(
    "broken",
    [
        "qbit_core.shared.private_file.os.fchmod",
        "qbit_core.shared.private_file.os.replace",
    ],
)
async def test_the_crash_trace_of_a_failed_write_shows_no_secret(
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    secret_in: str,
    confirmed: bool,
) -> None:
    """The TUI's crash trace prints the local variables of every frame."""
    marker = "ZQXJ"
    monkeypatch.setenv("COLUMNS", "300")
    _connection(monkeypatch)
    if confirmed:
        _config_file(isolated_target, FIRST)
    app = _app(needs_setup=True)
    rendered = StringIO()
    render_trace = app._fatal_error

    def _fatal_error() -> None:
        render_trace()
        console = Console(file=rendered, width=300, color_system=None)
        for renderable in app._exit_renderables:
            console.print(renderable)

    monkeypatch.setattr(app, "_fatal_error", _fatal_error)

    with pytest.raises(Exception, match="provoked"):
        async with app.run_test() as pilot:
            await _settle(app, pilot)
            form = _form(app)
            credentials = f"o:{marker}@" if secret_in == "host" else ""
            form.query_one("#setup-host", Input).value = (
                f"http://{credentials}h:1"
            )
            key = marker if secret_in == "api-key" else ""
            password = marker if secret_in == "password" else "p"
            form.query_one("#setup-api-key", Input).value = key
            form.query_one("#setup-user", Input).value = "" if key else "o"
            form.query_one("#setup-password", Input).value = (
                "" if key else password
            )
            await pilot.pause()
            if confirmed:
                await _press_save(app, pilot)
            monkeypatch.setattr(broken, _provoke_a_defect)
            await _press(app, pilot)
            await _settle(app, pilot)

    trace = rendered.getvalue()
    assert "temp_prefix" in trace, "the trace must reach the writer's frame"
    assert marker not in trace, [
        line for line in trace.splitlines() if marker in line
    ]


async def test_a_connection_saved_under_the_help_closes_the_form(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = threading.Event()
    release = threading.Event()

    def _held_attempt(_config: QbitConfig) -> ConnectionAttempt:
        held.set()
        release.wait(timeout=60)
        return ConnectionAttempt(ok=True)

    monkeypatch.setattr(tui_app, "try_connection", _held_attempt)
    app = _app(needs_setup=True)

    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot)
        await _press(app, pilot)
        await _wait_for(pilot, held.is_set)
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)

        release.set()
        await _settle(app, pilot)

        assert app._setup_screen() is None
        assert len(app.screen_stack) == 1


def test_a_list_written_elsewhere_does_not_part_the_header_from_the_server(
    isolated_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forget_project_env_history()
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text(_DEFAULT_LINES)
    _connection(monkeypatch)
    asked: list[QbitConfig] = []

    def connect(config: QbitConfig, **_: object) -> FakeQbitClient:
        asked.append(config)
        return FakeQbitClient()

    monkeypatch.setattr(app_services, "_create_qbit_client", connect)
    shown: list[str | None] = []

    async def through_the_form(app: QbitOpsTuiApp) -> None:
        async with app.run_test() as pilot:
            await _settle(app, pilot)
            isolated_target.write_text(_BOX_BY_DEFAULT)  # another terminal
            await _open_reconfigure(app, pilot)
            _form(app).query_one("#setup-password", Input).value = PASSWORD
            await _press_save(app, pilot)
            await _press_save(app, pilot)  # the file exists: said, then done
            assert app._setup_screen() is None
            shown.append(app.controller._host)

    def launch(**given: Any) -> None:
        app = QbitOpsTuiApp(
            client_factory=given["client_factory"],
            host=given["host"],
            refresh_interval=LARGE_INTERVAL,
            needs_setup=given["first_run"],
            before_setup=keep_default_name,
        )
        asyncio.run(through_the_form(app))

    monkeypatch.setattr("qbit_ops.tui.canvas.app.run_canvas", launch)
    try:
        result = CliRunner().invoke(cli_app, ["tui"])

        assert result.exit_code == 0, result.output
        assert shown == [asked[-1].host] == [_MAIN.host]
    finally:
        _forget_project_env_history()
