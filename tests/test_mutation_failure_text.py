"""Every mutating command, against an instance that answers an error and
one that stops answering: the library's own text is never said.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from packaging.version import InvalidVersion
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient, make_torrent

HASH = "a" * 40
TRACKER = "https://tracker.example/announce/OLDKEY"
BODY = "BODYMARK token BODYSECRET /srv/private"
MARKERS = ("BODYMARK", "BODYSECRET", "/srv/private", "PATHMARK")

_MUTATIONS = (
    "torrents_add",
    "torrents_add_tags",
    "torrents_add_trackers",
    "torrents_create_category",
    "torrents_delete",
    "torrents_edit_tracker",
    "torrents_pause",
    "torrents_reannounce",
    "torrents_remove_tags",
    "torrents_remove_trackers",
    "torrents_resume",
    "torrents_set_category",
    "torrents_set_download_limit",
    "torrents_set_upload_limit",
    "torrents_start",
)


def _answered_an_error() -> Exception:
    error = qbittorrentapi.InternalServerError500Error(BODY)
    error.http_status_code = 500
    return error


def _stopped_answering() -> Exception:
    return qbittorrentapi.APIConnectionError(
        "Failed to connect to qBittorrent. Connection Error: ConnectionError("
        "MaxRetryError(\"HTTPConnectionPool(host='127.0.0.1', port=1): Max "
        'retries exceeded with url: /PATHMARK/api/v2/torrents/pause"))'
    )


def _unreadable_version() -> Exception:
    # The library reads the Web API version to pick a path, and quotes
    # what it cannot parse.
    return InvalidVersion(f"Invalid version: {BODY!r}")


class _FailingClient(FakeQbitClient):
    """Answers every read, fails every mutation with `error`."""

    def __init__(self, error: Exception, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.attempted: list[str] = []
        for name in _MUTATIONS:
            setattr(self, name, self._failing(name, error))

    def _failing(self, name: str, error: Exception) -> Callable[..., Any]:
        def _fail(*args: Any, **kwargs: Any) -> Any:
            self.attempted.append(name)
            raise error

        return _fail


def _export_file(tmp_path: Path) -> str:
    path = tmp_path / "export.json"
    entry = {
        "hash": HASH,
        "name": "sample",
        "category": "movies",
        "tags": ["imported"],
        "trackers": [
            {
                "url": "https://other.example/announce",
                "status": "2",
                "disabled": False,
            }
        ],
    }
    path.write_text(json.dumps({"torrents": [entry]}), encoding="utf-8")
    return str(path)


def _torrent_file(tmp_path: Path) -> str:
    content = b"x" * 16384
    info = {
        "name": "sample",
        "piece length": 16384,
        "pieces": hashlib.sha1(content, usedforsecurity=False).digest(),
        "length": len(content),
    }
    path = tmp_path / "sample.torrent"
    path.write_bytes(bencode({"info": info}))
    return str(path)


_ALL = ("--all", "--no-dry-run")

COMMANDS: dict[str, Callable[[Path], list[str]]] = {
    "pause": lambda _: ["torrents", "pause", *_ALL],
    "resume": lambda _: ["torrents", "resume", *_ALL],
    "start": lambda _: ["torrents", "start", *_ALL],
    "reannounce": lambda _: ["torrents", "reannounce", *_ALL],
    "delete": lambda _: ["torrents", "delete", *_ALL, "--yes"],
    "tag-add": lambda _: ["torrents", "tag", "add", "new", *_ALL],
    "tag-remove": lambda _: ["torrents", "tag", "remove", "old-tag", *_ALL],
    "category-set": lambda _: [
        *("torrents", "category", "set", "new", "--create"),
        *_ALL,
    ],
    "category-clear": lambda _: ["torrents", "category", "clear", *_ALL],
    "throttle": lambda _: ["torrents", "throttle", "--down", "1MiB", *_ALL],
    "import": lambda directory: [
        *("torrents", "import", _torrent_file(directory)),
        *("--no-dry-run", "--yes"),
    ],
    "restore": lambda directory: [
        *("backup", "restore", _export_file(directory)),
        *("--no-dry-run", "--yes"),
    ],
    "tracker-add": lambda _: [
        *("trackers", "add-if-present", "--source", "tracker.example"),
        *("--target", "https://new.example/announce"),
        *("--no-dry-run", "--yes"),
    ],
    "tracker-remove": lambda _: [
        *("trackers", "remove", "--tracker", "tracker.example"),
        *("--no-dry-run", "--yes"),
    ],
    "tracker-replace": lambda _: [
        *("trackers", "replace", "--source", "tracker.example"),
        *("--target", "https://new.example/announce"),
        *("--no-dry-run", "--yes"),
    ],
    "replace-passkey": lambda _: [
        *("trackers", "replace-passkey", "--tracker"),
        "https://tracker.example/announce/{passkey}",
        *("--passkey-stdin", "--no-dry-run", "--yes"),
    ],
}


@pytest.mark.parametrize(
    "failure",
    [_answered_an_error, _stopped_answering, _unreadable_version],
    ids=["an-error-answer", "no-answer", "a-page-for-a-version"],
)
@pytest.mark.parametrize("command", COMMANDS, ids=list(COMMANDS))
def test_a_failed_mutation_never_says_the_library_text(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
    failure: Callable[[], Exception],
) -> None:
    torrent = make_torrent(
        hash=HASH,
        name="sample",
        state="pausedUP" if command in ("resume", "start") else "uploading",
        category="old",
        tags="old-tag",
        tracker=TRACKER,
    )
    client = _FailingClient(
        failure(),
        torrents=[torrent],
        trackers_by_hash={HASH: [{"url": TRACKER, "status": 2}]},
        categories={"old": {}},
        tags=["old-tag"],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, COMMANDS[command](tmp_path), input="NEWKEY\n")

    assert client.attempted, result.stdout + result.stderr
    said = result.stdout + result.stderr
    for marker in MARKERS:
        assert marker not in said


@pytest.mark.parametrize(
    "command", ["tag-add", "tag-remove", "category-set", "category-clear"]
)
def test_a_failed_action_is_not_named_by_its_internal_name(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
) -> None:
    client = _FailingClient(
        _answered_an_error(),
        torrents=[make_torrent(hash=HASH, category="old", tags="old-tag")],
        categories={"old": {}},
        tags=["old-tag"],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, COMMANDS[command](tmp_path))

    assert client.attempted, result.stdout + result.stderr
    assert command.replace("-", "_") not in result.stdout + result.stderr


_SOURCES = Path(__file__).resolve().parent.parent / "src"
# `str()` of an error of these types may be the library's own text: its
# request errors are all `OSError`s.
_BROAD = {"Exception", "BaseException", "OSError"}
# The `OSError`s of a local file, where no request is made.
_LOCAL_FILE_ERRORS = [
    "qbit_core/features/backup.py:load_export_file OSError",
    "qbit_core/features/torrent_import.py:_discover_directory OSError",
    "qbit_core/features/torrent_import.py:_discover_file OSError",
    # `zipfile` reading the disk, where a damaged archive raises any type.
    "qbit_core/features/torrent_import.py:_discover_zip Exception",
    "qbit_core/features/torrent_import.py:_discover_zip Exception",
    "qbit_core/qbit/compatibility.py:_read_packaged_manifest_text OSError",
    "qbit_ops/cli/commands/init.py:_refusing_unwritable OSError",
    "qbit_ops/tui/app.py:_complete_setup (EnvFileExistsError, OSError)",
]


def _any_error(annotation: ast.expr | None) -> bool:
    """Whether the annotation, or a member of its tuple, is that broad."""
    if isinstance(annotation, ast.Tuple):
        return any(_any_error(member) for member in annotation.elts)
    return (
        annotation is not None
        and ast.unparse(annotation).rpartition(".")[2] in _BROAD
    )


def _holders(tree: ast.Module) -> list[tuple[ast.AST, str]]:
    """Each handler or function that holds an error of any type."""
    found: list[tuple[ast.AST, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if node.name and _any_error(node.type):
                found.append((node, node.name))
        # `failure_text` is the one place that words such an error.
        elif isinstance(node, ast.FunctionDef) and node.name != "failure_text":
            found.extend(
                (node, argument.arg)
                for argument in node.args.args
                if _any_error(argument.annotation)
            )
    return found


def _reads_the_text(holder: ast.AST, name: str) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(holder):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("str", "repr")
            and any(
                isinstance(argument, ast.Name) and argument.id == name
                for argument in node.args
            )
        ) or (
            isinstance(node, ast.FormattedValue)
            and isinstance(node.value, ast.Name)
            and node.value.id == name
        ):
            lines.append(node.lineno)
    return lines


def _site(tree: ast.Module, holder: ast.AST, line: int) -> str:
    """The function that reads the text, and the type the error has."""
    functions = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.lineno <= line <= (node.end_lineno or node.lineno)
    ]
    caught = (
        ast.unparse(holder.type)
        if isinstance(holder, ast.ExceptHandler) and holder.type
        else "argument"
    )
    # `ast.walk` goes outside in: the last one is the innermost.
    return f"{functions[-1] if functions else '<module>'} {caught}"


def test_only_failure_text_words_an_error_of_any_type() -> None:
    found: list[str] = []
    for path in sorted(_SOURCES.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            f"{path.relative_to(_SOURCES).as_posix()}:"
            f"{_site(tree, holder, line)}"
            for holder, name in _holders(tree)
            for line in _reads_the_text(holder, name)
        )

    assert sorted(found) == _LOCAL_FILE_ERRORS
