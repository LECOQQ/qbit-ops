"""Test the root `tui` command's CLI-boundary behavior.

Deliberately does not launch the real Textual app (that would attach to
a real terminal) -- Textual `Pilot` interface tests live in
`tests/test_tui_canvas_*.py`. This file covers what only a real Typer
invocation can: the missing-optional-dependency message, local
validation before any client/import, and exit-code-table registration.
"""

import ast
import builtins
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest
from typer.testing import CliRunner

import qbit_ops.cli.commands.tui as tui_module
from qbit_core.config import CONNECTION_VARIABLES
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE, ExitCode
from qbit_ops.config import APP_ENV_FILE_VARIABLE
from qbit_ops.tui_preferences import (
    TuiPreferences,
    save_tui_preferences,
    tui_preferences_path,
)

# Read before `conftest.py` replaces it for each test.
_has_terminal = tui_module.has_terminal


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_tui_without_a_terminal_stops_at_once(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    monkeypatch.setattr(tui_module, "has_terminal", lambda: False)
    opened: list[object] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = runner.invoke(app, ["tui"])

    assert opened == []
    assert result.exit_code == ExitCode.INVALID_USAGE
    said = " ".join(result.stderr.split())
    assert "docker run -it" in said and "qbit-ops status" in said


@pytest.mark.skipif(os.name == "nt", reason="needs a pseudo-terminal")
@pytest.mark.parametrize("missing", [None, 0, 2])
def test_the_tui_needs_a_terminal_to_read_and_to_draw(
    missing: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TEXTUAL_DRIVER", raising=False)
    other, terminal = os.openpty()
    pipe = os.pipe()
    real = os.isatty
    monkeypatch.setattr(
        os, "isatty", lambda fd: real(pipe[0] if fd == missing else terminal)
    )

    found = _has_terminal()

    for descriptor in (other, terminal, *pipe):
        os.close(descriptor)
    assert found is (missing is None)


def test_a_driver_of_textual_replaces_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "isatty", lambda _descriptor: False)
    monkeypatch.setenv("TEXTUAL_DRIVER", "textual.drivers.web_driver:WebDriver")

    assert _has_terminal()


def test_tui_missing_extra_fails_before_creating_a_client(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    """`tui` must fail with an actionable message when Textual is absent.

    Simulates the "extra not installed" case by making `import textual`
    raise `ModuleNotFoundError`, without touching the real installed
    package or `sys.modules` (which could leak into other tests).
    """
    real_import = builtins.__import__

    def _fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "textual":
            raise ModuleNotFoundError("No module named 'textual'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _fake_import)

    client_created = {"called": False}

    def _fail_if_called() -> None:
        client_created["called"] = True

    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", _fail_if_called
    )

    result = runner.invoke(app, ["tui"])

    assert result.exit_code == ExitCode.ERROR
    assert client_created["called"] is False
    assert "Traceback" not in result.stderr
    assert "'tui' extra" in result.stderr

    # Assert on what the remediation must *do*, never on its wording: an
    # earlier version of this test pinned the literal claim "not
    # published on PyPI", which kept enforcing it long after qbit-ops
    # was on PyPI.
    #
    # The fix has a different shape per install tool, so every route a
    # user can arrive by must be offered.
    for command in ("uv tool install", "pipx", "poetry install --extras tui"):
        assert command in result.stderr, command

    # Every extras-bearing command must survive Rich, which reads square
    # brackets as markup and silently swallows an unescaped `[tui]`.
    # Asserted per command on purpose: a single "[tui] appears somewhere"
    # check stays green while one of them loses its brackets.
    for command in (
        'uv tool install "qbit-ops[tui]"',
        'pipx install --force "qbit-ops[tui]"',
    ):
        assert command in result.stderr, command

    # Deliberately no literal URL in the message: `print_error()` runs
    # every message through `sanitize_tracker_text()` unconditionally,
    # which redacts any URL-shaped text on sight -- a real clone URL
    # here would silently become "<redacted-url>", defeating the
    # remediation (found via packaging verification).
    assert "redacted" not in result.stderr.lower()

    # Nothing may claim qbit-ops is unavailable from an index: it is
    # published, and `uv tool install qbit-ops` is the documented path.
    assert "not published" not in result.stderr.lower()


@pytest.mark.parametrize(
    ("content", "said"),
    [
        (b"\xff", "is not valid UTF-8 text"),
        (
            b"QBIT_HOST=http://qbit.example:8080\nQBIT_API_KEY=a\tb\n",
            "QBIT_API_KEY holds",
        ),
    ],
    ids=["unreadable file", "invalid key"],
)
def test_tui_refuses_a_broken_configuration_as_other_commands_do(
    content: bytes,
    said: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    env_file = tmp_path / "broken.env"
    env_file.write_bytes(content)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    launched: list[object] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **options: launched.append(options),
    )

    result = runner.invoke(app, ["tui"])

    assert launched == []
    assert result.exit_code == ExitCode.INVALID_USAGE
    assert said in " ".join(result.stderr.split())


def test_tui_rejects_non_positive_interval(runner: CliRunner) -> None:
    result = runner.invoke(app, ["tui", "--interval", "0"])

    assert result.exit_code == ExitCode.ERROR
    assert "positive" in result.stderr


def test_tui_rejects_infinite_interval(runner: CliRunner) -> None:
    result = runner.invoke(app, ["tui", "--interval", "inf"])

    assert result.exit_code == ExitCode.ERROR
    assert "finite" in result.stderr


def test_tui_interval_validated_before_missing_extra_import(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    """A validation error should not depend on Textual being importable."""
    real_import = builtins.__import__

    def _fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "textual":
            raise AssertionError(
                "textual should never be imported for an invalid --interval"
            )
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _fake_import)

    result = runner.invoke(app, ["tui", "--interval", "-1"])

    assert result.exit_code == ExitCode.ERROR


def test_tui_is_registered_in_the_exit_code_table() -> None:
    assert "tui" in EXIT_CODE_TABLE


def test_tui_help_works(runner: CliRunner) -> None:
    result = runner.invoke(app, ["tui", "--help"])
    assert result.exit_code == 0
    assert "interactive TUI" in result.output


def test_app_main_source_never_imports_textual_at_module_level() -> None:
    """`qbit_ops/cli/commands/tui.py` must only import Textual lazily,
    inside `tui()`.

    A static check, independent of what other test modules already
    loaded into `sys.modules` in this process: every other command must
    remain importable/runnable without ever loading Textual.
    """
    source = Path(tui_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    for node in tree.body:  # module-level statements only, not nested
        if isinstance(node, ast.Import):
            assert not any(
                alias.name == "textual" or alias.name.startswith("textual.")
                for alias in node.names
            )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module != "textual" and not node.module.startswith(
                "textual."
            )


def test_status_doctor_and_torrents_list_never_import_textual() -> None:
    """Dynamic guarantee, in a fresh subprocess: ordinary commands never
    load Textual, whether or not the `tui` extra happens to be
    installed in this environment.
    """
    script = (
        "import sys\n"
        "from typer.testing import CliRunner\n"
        "from qbit_ops.cli.app import app\n"
        "runner = CliRunner()\n"
        'runner.invoke(app, ["status", "--quiet"])\n'
        'runner.invoke(app, ["doctor"])\n'
        'runner.invoke(app, ["torrents", "list"])\n'
        'print("textual" in sys.modules)\n'
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.stdout.strip() == "False", result.stderr


@pytest.mark.parametrize("flag", ["--canvas", "--small-caps-titles"])
def test_the_former_flags_are_refused_and_nothing_opens(
    flag: str, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    opened: list[object] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = runner.invoke(app, ["tui", flag])

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert opened == []


def test_tui_opens_on_the_configured_instance(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    opened: list[dict[str, object]] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = runner.invoke(app, ["tui", "--interval", "7"])

    assert result.exit_code == 0, result.output
    (settings,) = opened
    assert settings["refresh_interval"] == 7
    assert settings["host"]


def test_tui_without_a_connection_opens_on_the_welcome(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    for name in CONNECTION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    opened: list[dict[str, object]] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = runner.invoke(app, ["tui"])

    assert result.exit_code == 0, result.output
    (settings,) = opened
    assert settings["first_run"] is True


_SSH = {"SSH_CONNECTION": "192.0.2.1 1 192.0.2.2 22"}


@pytest.fixture
def quit_the_tui(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> Callable[..., tuple[str | None, str]]:
    """Open then quit `tui` in a terminal of these variables: the
    `COLORTERM` the TUI opened with, and what was printed once it closed."""

    def run(**variables: str) -> tuple[str | None, str]:
        kept = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("SSH_", "TEXTUAL_"))
            and name not in ("COLORTERM", "LC_TERMINAL", "NO_COLOR", "TERM")
            and name not in ("STY", "TMUX")
        }
        opened: list[str | None] = []
        monkeypatch.setattr(
            "qbit_ops.tui.canvas.app.run_canvas",
            lambda **settings: opened.append(os.environ.get("COLORTERM")),
        )
        with mock.patch.dict(os.environ, kept | variables, clear=True):
            result = runner.invoke(app, ["tui"])
        assert result.exit_code == 0, result.output
        return opened[0], result.output

    return run


@pytest.mark.parametrize(
    "term", ["xterm-ghostty", "xterm-kitty", "foot", "xterm-direct"]
)
def test_a_terminal_known_by_its_name_gets_every_colour(
    term: str, quit_the_tui: Callable[..., tuple[str | None, str]]
) -> None:
    assert quit_the_tui(TERM=term, **_SSH) == ("truecolor", "")


def test_iterm2_is_known_by_the_name_it_gives_over_ssh(
    quit_the_tui: Callable[..., tuple[str | None, str]],
) -> None:
    opened = quit_the_tui(TERM="xterm-256color", LC_TERMINAL="iTerm2", **_SSH)

    assert opened == ("truecolor", "")


@pytest.mark.parametrize(
    "variables",
    [
        {"TERM": "tmux-256color"},
        {"TERM": "screen.xterm-256color"},
        {"TERM": "xterm-256color", "STY": "1.pts-0.server"},
        {"TERM": "xterm-256color", "TMUX": "/tmp/tmux-1000/default,1,0"},
    ],
)
def test_iterm2_does_not_speak_for_a_multiplexer_it_shows(
    variables: dict[str, str],
    quit_the_tui: Callable[..., tuple[str | None, str]],
) -> None:
    opened, _ = quit_the_tui(LC_TERMINAL="iTerm2", **variables, **_SSH)

    assert opened is None


@pytest.mark.parametrize("chosen", ["", "256"])
def test_colours_chosen_by_hand_win_over_the_name_of_the_terminal(
    chosen: str, quit_the_tui: Callable[..., tuple[str | None, str]]
) -> None:
    opened = quit_the_tui(TERM="xterm-kitty", COLORTERM=chosen, **_SSH)

    assert opened == (chosen, "")


def test_the_way_to_every_colour_over_ssh_is_told_once(
    quit_the_tui: Callable[..., tuple[str | None, str]],
) -> None:
    opened, said = quit_the_tui(TERM="xterm-256color", **_SSH)

    assert opened is None
    assert "  COLORTERM=truecolor qbit-ops tui\n" in said
    # Another choice kept in between does not have it said again.
    save_tui_preferences(TuiPreferences("Dusk"))
    assert quit_the_tui(TERM="xterm-256color", **_SSH) == (None, "")


@pytest.mark.parametrize(
    "variables",
    [
        {"TERM": "xterm-256color"},
        {"TERM": "xterm-256color", "NO_COLOR": "", **_SSH},
        {"TERM": "xterm-256color", "COLORTERM": "truecolor", **_SSH},
        {"TERM": "xterm-256color", "TEXTUAL_COLOR_SYSTEM": "256", **_SSH},
        {"TERM": "xterm-256color", "TEXTUAL_DRIVER": "web", **_SSH},
        {"TERM": "dumb", **_SSH},
        {"TERM": "screen", "STY": "1.pts-0.server", **_SSH},
    ],
    ids=["local", "no-colour", "set", "textual", "served", "dumb", "screen"],
)
def test_nothing_is_told_of_colours_that_are_settled(
    variables: dict[str, str],
    quit_the_tui: Callable[..., tuple[str | None, str]],
) -> None:
    assert quit_the_tui(**variables)[1] == ""


def test_windows_is_told_nothing_of_colours_over_ssh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reached = {"TERM": "xterm-256color", **_SSH}
    monkeypatch.setattr(tui_module.sys, "platform", "linux")
    assert tui_module.may_draw_more_colours(reached)

    monkeypatch.setattr(tui_module.sys, "platform", "win32")
    assert not tui_module.may_draw_more_colours(reached)


def test_the_command_to_copy_opens_the_same_instance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in {"TERM": "xterm-256color", **_SSH}.items():
        monkeypatch.setenv(name, value)
    for name in ("COLORTERM", "NO_COLOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "qbit_ops.command_lines.selected_instance", lambda: "nas"
    )

    tui_module._tell_of_colours()

    *_, line = capsys.readouterr().out.splitlines()
    assert line == "  COLORTERM=truecolor qbit-ops tui --instance nas"


def test_colours_are_not_told_each_time_where_nothing_is_kept(
    quit_the_tui: Callable[..., tuple[str | None, str]],
) -> None:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not JSON", encoding="utf-8")

    assert quit_the_tui(TERM="xterm-256color", **_SSH) == (None, "")
