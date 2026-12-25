"""The demo targets and tapes reach the demo instance and nothing else.

A `QBIT_*` variable of the shell wins over the demo env file, and some
recorded stories confirm a deletion or a tracker change.

Everything runs on a copy of the demo, with fake `poetry`, `vhs`, `ffmpeg`
and `qbit-ops` that only note what they see. The host check runs for real.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the demo is driven by make and bash"
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TAPES = sorted(
    path.name
    for path in (REPO_ROOT / "demo").glob("*.tape")
    if re.search(r"^Output ", path.read_text(encoding="utf-8"), re.MULTILINE)
)
TYPED = re.compile(r"""Type(?:@\S+)?\s+(["'`])(.*)\1$""")
ANOTHER_INSTANCE = {
    "QBIT_HOST": "http://192.0.2.1:8080",
    "QBIT_USER": "someone",
    "QBIT_PASSWORD": "not-a-password",
    "QBIT_OPS_ENV_FILE": "/elsewhere/.env",
}

# Notes the call in `calls.jsonl` of the copy, with the `QBIT_*` it sees.
NOTE = """
def note(*argv):
    seen = {k: v for k, v in os.environ.items() if k.startswith("QBIT_")}
    with open(ROOT / "calls.jsonl", "a") as log:
        log.write(json.dumps({"argv": argv, "seen": seen}) + "\\n")
"""

POETRY = """
args = sys.argv[1:]
if args == ["env", "info", "--path"]:
    print(ROOT / "venv")
elif args == ["run", "python", "demo/assert_demo_target.py"]:
    os.execv(sys.executable, [sys.executable, "demo/assert_demo_target.py"])
elif args[:2] == ["run", "qbit-ops"]:
    note("qbit-ops", *args[2:])
"""

# The recipes move and list what `vhs` and `ffmpeg` write.
VHS = """
note("vhs", *sys.argv[1:])
for name in ("hero.gif", "still.png"):
    (ROOT / "demo/output" / name).write_bytes(b"")
"""

FFMPEG = """
pathlib.Path(sys.argv[-1]).write_bytes(b"")
"""


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


def _fake(root: Path, path: Path, body: str) -> None:
    header = (
        f"#!{sys.executable}\nimport json, os, pathlib, sys\n"
        f"ROOT = pathlib.Path({str(root)!r})\n"
    )
    _executable(path, header + NOTE + body)


def _copy_of_the_demo(root: Path, *, host: str | None) -> None:
    shutil.copy(REPO_ROOT / "Makefile", root / "Makefile")
    shutil.copytree(
        REPO_ROOT / "demo",
        root / "demo",
        ignore=shutil.ignore_patterns("generated", "output", "__pycache__"),
    )
    if host is not None:
        (root / "demo/qbit-ops.env").write_text(
            f"QBIT_HOST={host}\nQBIT_USER=demo\nQBIT_PASSWORD=demo-only\n"
        )
    _fake(root, root / "bin/poetry", POETRY)
    _fake(root, root / "bin/vhs", VHS)
    _fake(root, root / "bin/ffmpeg", FFMPEG)
    _fake(root, root / "venv/bin/qbit-ops", "note('qbit-ops', *sys.argv[1:])\n")
    _executable(
        root / "venv/bin/python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n'
    )
    (root / "bin/cat").symlink_to(shutil.which("cat") or "/bin/cat")


def _environment(root: Path, path: str) -> dict[str, str]:
    return {
        "PATH": path,
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "home/config"),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        **ANOTHER_INSTANCE,
    }


def _calls(root: Path) -> list[dict]:
    log = root / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def _make(root: Path, target: str) -> subprocess.CompletedProcess[str]:
    """Run one demo target, without the targets that need Docker."""
    return subprocess.run(
        [
            "make",
            *("-o", "demo-doctor", "-o", "demo-transfer", "-o", "sync"),
            *("MAKE=true", "DEMO_SETTLE=0", "CLI_STORIES=space"),
            target,
        ],
        cwd=root,
        env=_environment(root, f"{root}/bin:/usr/bin:/bin"),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _typed_lines(root: Path, tape: str) -> list[str]:
    """What a tape types in the shell, up to the line that opens the TUI."""
    lines: list[str] = []
    pending: list[str] = []

    def walk(path: Path) -> None:
        for raw in path.read_text(encoding="utf-8").splitlines():
            command = raw.strip()
            if command.startswith("Source "):
                walk(root / command.split()[1])
            elif typed := TYPED.match(command):
                pending.append(typed.group(2))
            elif command.split()[:1] == ["Enter"]:
                lines.append("".join(pending))
                pending.clear()

    walk(root / "demo" / tape)
    for index, line in enumerate(lines):
        if "qbit-ops tui" in line:
            return lines[: index + 1]
    return lines


def _type(root: Path, tape: str) -> None:
    """Feed a shell what `vhs demo/<tape>`, run by hand, would type.

    The shell already has a `qbit-ops` on its path, as a user's may.
    """
    subprocess.run(
        [shutil.which("bash") or "/bin/bash", "--norc", "--noprofile"],
        input="".join(f"{line}\n" for line in _typed_lines(root, tape)),
        cwd=root,
        env=_environment(root, f"{root}/venv/bin:{root}/bin"),
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    ("target", "tool"),
    [
        ("demo-tui", "qbit-ops"),
        ("demo-record", "vhs"),
        ("demo-record-cli", "vhs"),
    ],
)
def test_a_demo_target_keeps_no_variable_of_the_shell(
    tmp_path: Path, target: str, tool: str
) -> None:
    _copy_of_the_demo(tmp_path, host=None)

    done = _make(tmp_path, target)

    assert done.returncode == 0, done.stderr
    calls = _calls(tmp_path)
    assert {call["argv"][0] for call in calls} == {tool}
    demo_only = {"QBIT_OPS_ENV_FILE": f"{tmp_path}/demo/qbit-ops.env"}
    assert [call["seen"] for call in calls] == [demo_only] * len(calls)


@pytest.mark.parametrize("tape", TAPES)
def test_a_tape_run_by_hand_keeps_no_variable_of_the_shell(
    tmp_path: Path, tape: str
) -> None:
    _copy_of_the_demo(tmp_path, host=None)

    _type(tmp_path, tape)

    calls = _calls(tmp_path)
    assert calls
    demo_only = {"QBIT_OPS_ENV_FILE": "demo/qbit-ops.env"}
    assert [call["seen"] for call in calls] == [demo_only] * len(calls)


@pytest.mark.parametrize("tape", TAPES)
def test_a_tape_stops_before_qbit_ops_on_another_host(
    tmp_path: Path, tape: str
) -> None:
    _copy_of_the_demo(tmp_path, host="http://127.0.0.1:19999")

    _type(tmp_path, tape)

    assert _calls(tmp_path) == []


def test_demo_tui_refuses_another_host(tmp_path: Path) -> None:
    _copy_of_the_demo(tmp_path, host="http://127.0.0.1:19999")

    done = _make(tmp_path, "demo-tui")

    assert done.returncode != 0
    assert _calls(tmp_path) == []
