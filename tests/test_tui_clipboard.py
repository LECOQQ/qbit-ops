"""System-clipboard choice for the TUI copy action (issue #106).

Every path is decided from injected platform / SSH / command
availability and a fake runner, so no test touches a real clipboard.
"""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from qbit_ops.tui.clipboard import (
    choose_system_clipboard_commands,
    copy_to_system_clipboard,
)


def _which(*available: str) -> Any:
    return lambda name: f"/usr/bin/{name}" if name in available else None


class _Runner:
    """Records commands; returns the queued exit codes / exceptions."""

    def __init__(self, *outcomes: int | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def __call__(
        self, command: tuple[str, ...], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((command, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(
            args=list(command), returncode=outcome
        )


@pytest.mark.parametrize(
    ("platform", "over_ssh", "available", "expected"),
    [
        ("darwin", False, {"pbcopy"}, (("pbcopy",),)),
        ("darwin", False, set(), ()),
        ("darwin", True, {"pbcopy"}, ()),
        (
            "linux",
            False,
            {"wl-copy", "xclip"},
            (("wl-copy",), ("xclip", "-selection", "clipboard")),
        ),
        ("linux", False, {"xclip"}, (("xclip", "-selection", "clipboard"),)),
        ("linux", False, set(), ()),
        ("linux", True, {"wl-copy"}, ()),
        ("win32", False, {"pbcopy", "wl-copy"}, ()),
    ],
)
def test_choose_system_clipboard_commands(
    platform: str,
    over_ssh: bool,
    available: set[str],
    expected: tuple[tuple[str, ...], ...],
) -> None:
    assert (
        choose_system_clipboard_commands(
            platform, over_ssh=over_ssh, available_commands=available
        )
        == expected
    )


def test_copy_confirmed_by_zero_exit_and_hash_goes_on_stdin() -> None:
    runner = _Runner(0)

    assert copy_to_system_clipboard(
        "a" * 40,
        platform="linux",
        environ={},
        which=_which("wl-copy"),
        runner=runner,
    )

    ((command, kwargs),) = runner.calls
    assert command == ("wl-copy",)
    assert kwargs["input"] == "a" * 40
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL


def test_copy_falls_through_to_xclip_when_wl_copy_fails() -> None:
    runner = _Runner(1, 0)

    assert copy_to_system_clipboard(
        "a" * 40,
        platform="linux",
        environ={},
        which=_which("wl-copy", "xclip"),
        runner=runner,
    )
    assert [command for command, _ in runner.calls] == [
        ("wl-copy",),
        ("xclip", "-selection", "clipboard"),
    ]


def test_copy_unconfirmed_when_every_command_fails() -> None:
    runner = _Runner(OSError("no display"), 1)

    assert not copy_to_system_clipboard(
        "a" * 40,
        platform="linux",
        environ={},
        which=_which("wl-copy", "xclip"),
        runner=runner,
    )


def test_copy_never_runs_a_command_over_ssh() -> None:
    runner = _Runner()

    assert not copy_to_system_clipboard(
        "a" * 40,
        platform="linux",
        environ={"SSH_CONNECTION": "10.0.0.1 22 10.0.0.2 22"},
        which=_which("wl-copy"),
        runner=runner,
    )
    assert runner.calls == []


def test_copy_unconfirmed_without_any_clipboard_command() -> None:
    runner = _Runner()

    assert not copy_to_system_clipboard(
        "a" * 40,
        platform="darwin",
        environ={},
        which=_which(),
        runner=runner,
    )
    assert runner.calls == []
