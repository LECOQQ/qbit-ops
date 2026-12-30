"""A command reads the settings once: the host it shows and the client it
builds come from the same read."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from typer.testing import CliRunner

import qbit_ops.app_services as app_services
from qbit_core.config import QbitConfig
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.completion_live import complete_live_choices
from tests.support import FakeQbitClient, make_config, make_torrent


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count the reads made by a command and by the client it builds."""
    counted: list[str] = []

    def _reader(name: str) -> Callable[[], QbitConfig]:
        def _read() -> QbitConfig:
            counted.append(name)
            return make_config()

        return _read

    monkeypatch.setattr(error_boundary, "load_qbit_config", _reader("command"))
    monkeypatch.setattr(app_services, "load_qbit_config", _reader("client"))
    client = FakeQbitClient(torrents=[make_torrent()])
    monkeypatch.setattr(
        app_services, "_create_qbit_client", lambda *_, **__: client
    )
    return counted


@pytest.mark.parametrize(
    "args",
    [
        ["torrents", "list"],
        ["trackers", "list"],
        ["trackers", "status"],
        ["backup", "export"],
        ["doctor"],
        ["status"],
    ],
    ids=" ".join,
)
def test_a_command_reads_the_settings_once(
    reads: list[str], args: list[str]
) -> None:
    CliRunner().invoke(app, args)

    assert reads == ["command"]


def test_completion_reads_the_settings_once(reads: list[str]) -> None:
    complete_live_choices("categories")("")

    assert reads == ["command"]


def test_the_tui_builds_its_first_client_from_the_read_it_started_with(
    reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: dict[str, Any] = {}
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **options: started.update(options),
    )

    assert CliRunner().invoke(app, ["tui"]).exit_code == 0
    started["client_factory"]()

    assert reads == ["command"]
    # A later connection reads the settings as they are by then.
    started["client_factory"]()
    assert reads == ["command", "client"]
