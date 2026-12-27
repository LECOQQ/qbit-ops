from __future__ import annotations

import json
from pathlib import Path

import pytest

from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
    save_tui_preferences,
    tui_preferences_path,
)


@pytest.fixture(autouse=True)
def _own_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def test_nothing_chosen_reads_as_the_defaults() -> None:
    assert load_tui_preferences() == TuiPreferences()


def test_a_choice_is_read_back_from_a_private_file() -> None:
    assert save_tui_preferences(TuiPreferences(theme="Dusk"))

    assert load_tui_preferences() == TuiPreferences(theme="Dusk")
    assert tui_preferences_path().stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '{"theme": 3}'])
def test_a_damaged_file_reads_as_the_defaults(text: str) -> None:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True)
    path.write_text(text)

    assert load_tui_preferences() == TuiPreferences()


def test_what_another_version_wrote_is_kept() -> None:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True)
    path.write_text('{"later": true}')

    save_tui_preferences(TuiPreferences(theme="Ember"))

    assert json.loads(path.read_text()) == {"later": True, "theme": "Ember"}


def test_a_place_that_cannot_be_written_stops_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "file"))

    assert not save_tui_preferences(TuiPreferences(theme="Dusk"))
