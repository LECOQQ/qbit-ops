"""Acting on torrents from the canvas."""

from __future__ import annotations

from pathlib import Path

import pytest

from qbit_ops import changes_store
from qbit_ops.tui.state import TuiController
from tests.canvas_library import HOST, library_client

pytestmark = pytest.mark.tui


@pytest.fixture(autouse=True)
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def test_the_journal_names_the_instance_the_change_was_sent_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The command selects one instance, the screen reaches another.
    monkeypatch.setattr(changes_store, "named_instance", lambda: "home")
    client = library_client()
    controller = TuiController(
        client_factory=lambda: client, host=HOST, name="seedbox"
    )
    controller.refresh()
    read = controller.collect_aim_read()
    assert read is not None
    plan = controller.build_bulk_plan("pause", [f"{1:040x}"], read=read)

    assert controller.apply_bulk_plan(plan)

    (entry,) = changes_store.read_journal()
    assert entry.name == "seedbox"
