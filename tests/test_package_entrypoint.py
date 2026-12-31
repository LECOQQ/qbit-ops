"""Characterize the package/entrypoint contract: the console command
resolves to `qbit_ops.cli.__main__:main`, importing the core package never
imports Textual, and the TUI import stays deferred until the `tui`
command is actually requested.

Module-import assertions run in a fresh subprocess (mirroring
`tests/test_errors.py`'s
`test_app_errors_importable_without_typer_or_rich_in_a_fresh_process`),
since other test modules already loaded into this pytest session's
`sys.modules` (e.g. `tests/test_tui_canvas_app.py`) would otherwise make an
in-process check meaningless.
"""

from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from qbit_ops.cli.__main__ import main
from qbit_ops.cli.app import app, reduced_to
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )


def test_console_script_entry_point_targets_the_package_main() -> None:
    """The installed `qbit-ops` script must resolve to the light `main`.

    Reads installed distribution metadata (`importlib.metadata`), not
    `pyproject.toml` -- this is the same mechanism `pipx`/an installed
    wheel uses to wire up the console command, independent of the
    source layout.
    """
    entry_points = importlib.metadata.entry_points(group="console_scripts")
    matches = [ep for ep in entry_points if ep.name == "qbit-ops"]

    assert len(matches) == 1, (
        "expected exactly one 'qbit-ops' console_scripts entry point, "
        f"found {[ep.value for ep in matches]}"
    )
    entry_point = matches[0]
    assert entry_point.value == "qbit_ops.cli.__main__:main"

    import qbit_ops.cli.__main__

    assert entry_point.load() is qbit_ops.cli.__main__.main


def test_ctrl_c_while_the_commands_load_leaves_no_traceback() -> None:
    script = (
        "import sys\n"
        "class Interrupted:\n"
        "    def find_spec(self, name, *rest):\n"
        "        if name == 'typer':\n"
        "            raise KeyboardInterrupt\n"
        "sys.meta_path.insert(0, Interrupted())\n"
        "from qbit_ops.cli.__main__ import main\n"
        "main()\n"
    )
    result = _run(script)

    assert (result.returncode, result.stderr) == (130, "")


def test_the_package_runs_as_a_module() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "qbit_ops.cli", "--version"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("qbit-ops ")


def test_importing_core_package_never_imports_textual() -> None:
    """`import qbit_ops` alone must never pull in Textual."""
    script = (
        "import sys\n"
        "import qbit_ops\n"
        "assert not any(\n"
        "    name == 'textual' or name.startswith('textual.')\n"
        "    for name in sys.modules\n"
        "), sorted(n for n in sys.modules if 'textual' in n)\n"
        "print('ok')\n"
    )
    result = _run(script)

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_importing_cli_app_defers_tui_and_textual_until_requested() -> None:
    """`import qbit_ops.cli.app` must not import `qbit_ops.tui` or Textual
    by itself.

    A second statement in the same process then imports
    `qbit_ops.tui.canvas.app` directly, proving Textual *is* actually
    available (the `tui` extra is installed in this environment) -- the
    absence above is a deliberate deferral, not a missing dependency
    masking the real test.
    """
    script = (
        "import sys\n"
        "import qbit_ops.cli.app\n"
        "assert 'qbit_ops.tui' not in sys.modules, sorted(sys.modules)\n"
        "assert not any(\n"
        "    name == 'textual' or name.startswith('textual.')\n"
        "    for name in sys.modules\n"
        "), sorted(n for n in sys.modules if 'textual' in n)\n"
        "import qbit_ops.tui.canvas.app\n"
        "assert 'qbit_ops.tui' in sys.modules\n"
        "assert any(\n"
        "    name == 'textual' or name.startswith('textual.')\n"
        "    for name in sys.modules\n"
        ")\n"
        "print('ok')\n"
    )
    result = _run(script)

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_non_tui_command_invocation_never_imports_textual() -> None:
    """Running an ordinary command must never load Textual as a side effect."""
    script = (
        "import sys\n"
        "from typer.testing import CliRunner\n"
        "from qbit_ops.cli.app import app\n"
        "result = CliRunner().invoke(app, ['status', '--help'])\n"
        "assert result.exit_code == 0, result.output\n"
        "assert not any(\n"
        "    name == 'textual' or name.startswith('textual.')\n"
        "    for name in sys.modules\n"
        "), sorted(n for n in sys.modules if 'textual' in n)\n"
        "print('ok')\n"
    )
    result = _run(script)

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


_GROUPS = {group.name for group in app.registered_groups}
_START = """
import atexit, sys

stack = {"qbittorrentapi", "requests", "urllib3"}
atexit.register(lambda: print(sorted(stack & sys.modules.keys())))
from qbit_ops.cli.__main__ import main

sys.argv = ["qbit-ops", *sys.argv[1:]]
main()
"""


def _start(*args: str, **variables: str) -> list[str]:
    """What a command prints, then what it loaded of the HTTP stack."""
    result = subprocess.run(
        [sys.executable, "-c", _START, *args],
        capture_output=True,
        text=True,
        env={**os.environ, **variables},
    )
    return result.stdout.splitlines()


@pytest.mark.parametrize(
    "args", ["--version", "--help", "torrents list --help"]
)
def test_what_only_prints_loads_no_http_stack(args: str) -> None:
    *printed, loaded = _start(*args.split())

    assert printed
    assert loaded == "[]"


@pytest.mark.parametrize(
    ("typed", "offered"),
    [
        ("tor", "torrents"),
        ("history rec", "record"),
        ("torrents list --cat", "--category"),
        ("torrents list --state do", "downloading"),
    ],
)
def test_a_completion_loads_no_http_stack(typed: str, offered: str) -> None:
    printed = _start(
        _QBIT_OPS_COMPLETE="complete_bash",
        COMP_WORDS=f"qbit-ops {typed}",
        COMP_CWORD=str(len(typed.split())),
    )

    assert printed == [offered, "[]"]


@pytest.mark.parametrize(
    ("args", "line", "built"),
    [
        (["history", "record"], {}, {"history"}),
        (["status"], {}, set()),
        (["--version"], {}, set()),
        (["--help"], {}, _GROUPS),
        (["histori"], {}, _GROUPS),
        ([], {}, _GROUPS),
        ([], {"_TYPER_COMPLETE_ARGS": "qbit-ops history"}, _GROUPS),
        ([], {"_TYPER_COMPLETE_ARGS": "qbit-ops history "}, {"history"}),
        ([], {"_TYPER_COMPLETE_ARGS": "qbit-ops --version "}, _GROUPS),
        ([], {"COMP_WORDS": "qbit-ops\nhistory\nrec"}, {"history"}),
    ],
)
def test_a_start_builds_the_group_it_needs(
    args: list[str],
    line: dict[str, str],
    built: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[typer.Typer] = []
    monkeypatch.setattr(
        typer.Typer, "__call__", lambda one: started.append(one)
    )
    monkeypatch.setattr(sys, "argv", ["qbit-ops", *args])
    for name, value in line.items():
        monkeypatch.setenv(name, value)

    main()

    assert [
        {group.name for group in each.registered_groups} for each in started
    ] == [built]


@pytest.mark.parametrize("word", sorted(EXIT_CODE_TABLE))
def test_a_command_answers_as_in_the_whole_application(word: str) -> None:
    reduced = reduced_to(word.split()[0])
    assert reduced is not app

    for args in ([*word.split(), "--help"], [*word.split(), "--unknown"]):
        alone, whole = (
            CliRunner().invoke(each, args, prog_name="qbit-ops")
            for each in (reduced, app)
        )
        assert (alone.exit_code, alone.output) == (
            whole.exit_code,
            whole.output,
        )


def test_a_command_that_connects_loads_the_http_stack() -> None:
    """The witness of the two tests on what loads none."""
    *_, loaded = _start("connection", "check")

    assert loaded == "['qbittorrentapi', 'requests', 'urllib3']"


def test_pyproject_console_script_matches_the_installed_entry_point() -> None:
    """Cross-check: `pyproject.toml`'s declared script still matches reality.

    This is the only test in the suite allowed to read `pyproject.toml`
    directly -- it characterizes the *packaging configuration itself*,
    not the runtime version-resolution path, which must never read this
    file (see `tests/test_version_resolution.py`).
    """
    import tomllib

    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    scripts = pyproject["tool"]["poetry"]["scripts"]

    assert scripts == {
        "qbit-ops": "qbit_ops.cli.__main__:main",
        # Experimental MCP spike. Installed unconditionally like any
        # console script, but it only runs with the `mcp` extra present
        # -- the entry point exists, the SDK it needs may not.
        "qbit-ops-mcp": "qbit_ops.mcp.server:main",
    }
