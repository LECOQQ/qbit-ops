"""Every visible command answers ``-h`` and shows examples that parse."""

import re
import shlex
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
import typer
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from qbit_ops.cli.commands import history as history_commands
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import SITE
from qbit_ops.config import APP_ENV_FILE_VARIABLE
from qbit_ops.history_schedule import cron_line
from tests.support import (
    FakeQbitClient,
    make_config,
    make_interactive,
    make_torrent,
    mutating_client_methods,
)

# Commands that write the configuration file, not the instance.
_INSTANCE_CHANGES = tuple(
    ["connection", verb] for verb in ("rename", "remove", "default")
)
# The fake hash the examples show.
_HASH = "0123456789abcdef0123456789abcdef01234567"
_TORRENT_FILE = (
    b"d4:infod6:lengthi1e4:name1:a12:piece lengthi16384e"
    b"6:pieces20:aaaaaaaaaaaaaaaaaaaaee"
)


def _torrent(torrent_hash: str, name: str, **fields: Any) -> dict[str, Any]:
    return make_torrent(hash=torrent_hash, name=name, added_on=1, **fields)


def _library(*more: dict[str, Any]) -> FakeQbitClient:
    """Something for every example to act on: each torrent answers a filter."""
    trackers = [
        {"url": url, "status": 2, "msg": "", "tier": 0}
        for url in (
            "https://tracker.example/announce",
            "https://old.example/announce/old-passkey",
        )
    ]
    return FakeQbitClient(
        torrents=[
            _torrent(_HASH, "debian.iso", category="linux", tags="keep"),
            _torrent("1" * 40, "stopped", category="linux", state="stoppedUP"),
            _torrent("2" * 40, "debian-netinst", ratio=3.0),
            *more,
        ],
        trackers_by_hash={_HASH: trackers},
        categories={"linux": {"name": "linux", "savePath": ""}},
        tags=["keep"],
    )


def _instance_without_labels() -> FakeQbitClient:
    """What `backup restore` has something to give back to."""
    return FakeQbitClient(torrents=[_torrent(_HASH, "debian.iso")])


def _visible(command: Any, path: tuple[str, ...]) -> Iterator[tuple]:
    yield path, command
    for name, sub in getattr(command, "commands", {}).items():
        if not sub.hidden:
            yield from _visible(sub, (*path, name))


_TREE = dict(_visible(typer.main.get_command(app), ()))
_COMMANDS = [p for p, c in _TREE.items() if not hasattr(c, "commands")]
_GROUPS = [p for p, c in _TREE.items() if hasattr(c, "commands")]


def _id(path: tuple[str, ...]) -> str:
    return " ".join(path) or "root"


def _shown_commands(path: tuple[str, ...]) -> list[str]:
    lines = (_TREE[path].epilog or "").splitlines()
    return [
        line.strip() for line in lines if line.strip().startswith("qbit-ops ")
    ]


@pytest.fixture(autouse=True)
def _eighty_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")


def _help(runner: CliRunner, path: tuple[str, ...], flag: str) -> str:
    result = runner.invoke(app, [*path, flag])
    assert result.exit_code == ExitCode.SUCCESS, result.output
    # CI forces colors on, whatever NO_COLOR says.
    return re.sub(r"\x1b\[[0-9;]*m", "", result.output)


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_dash_h_shows_the_same_help_as_long_form(
    runner: CliRunner, path: tuple[str, ...]
) -> None:
    assert _help(runner, path, "-h") == _help(runner, path, "--help")


@pytest.mark.parametrize("path", _COMMANDS, ids=_id)
def test_command_shows_one_or_two_examples_of_itself(
    path: tuple[str, ...],
) -> None:
    examples = _shown_commands(path)

    assert 1 <= len(examples) <= 2, examples
    for example in examples:
        assert shlex.split(example)[1 : 1 + len(path)] == list(path)


@pytest.mark.parametrize("path", _COMMANDS, ids=_id)
def test_command_that_previews_shows_the_preview_first(
    path: tuple[str, ...],
) -> None:
    if not any(p.name == "dry_run" for p in _TREE[path].params):
        return
    preview, apply = _shown_commands(path)

    assert "--no-dry-run" not in preview
    assert apply == f"{preview} --no-dry-run"


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_shown_command_stays_on_one_line_of_the_help(
    runner: CliRunner, path: tuple[str, ...]
) -> None:
    lines = [x.strip() for x in _help(runner, path, "--help").splitlines()]

    for command in _shown_commands(path):
        assert command in lines


@cache
def _shown(path: tuple[str, ...]) -> str:
    return _help(CliRunner(), path, "--help")


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_help_opens_on_what_the_command_is_for_and_its_examples(
    path: tuple[str, ...],
) -> None:
    lines = [line.strip() for line in _shown(path).splitlines()]
    usage = next(i for i, line in enumerate(lines) if "Usage:" in line)

    assert _TREE[path].help.startswith(lines[0])
    assert all(line in lines[:usage] for line in _shown_commands(path))


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_help_names_every_option_whole_in_80_columns(
    path: tuple[str, ...],
) -> None:
    words = set(_shown(path).split())

    for param in _TREE[path].params:
        if param.param_type_name == "option" and not param.hidden:
            assert {*param.opts, *param.secondary_opts} <= words


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_help_is_read_in_a_few_screens(path: tuple[str, ...]) -> None:
    """One line or two for each option: a paragraph belongs on the site."""
    assert len(_shown(path).splitlines()) <= 120


# What the client library calls, such as `torrents_info`.
_CLIENT_CALLS = {
    name
    for name in dir(qbittorrentapi.Client)
    if "_" in name.strip("_") and not name.startswith("_")
}


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_help_tells_neither_the_code_nor_the_requests(
    path: tuple[str, ...],
) -> None:
    """The reader has the command, not the source nor its `docs/`."""
    shown = " ".join(re.sub("[│╭╮╰╯─]", " ", _shown(path)).split())

    assert not _CLIENT_CALLS & set(re.findall(r"\w+", shown))
    assert not re.findall(
        r"(?i)docs/\S*|\bAPI calls?\b|\brequests?\b|\blookups?\b", shown
    )


def test_links_of_the_help_open_a_page_of_the_site() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs"
    links = {
        link
        for path in _TREE
        for link in re.findall(r"https://\S+", _shown(path))
    }
    pages = {link for link in links if link.startswith(SITE)}

    assert pages
    for page in pages:
        name = page.removeprefix(SITE).strip("/")
        assert (docs / f"{name}.md").is_file(), page


@pytest.mark.parametrize("path", _TREE, ids=_id)
def test_shown_command_parses_with_its_own_options(
    path: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    for command in _shown_commands(path):
        tokens = shlex.split(command)[1:]
        # A group shows commands of its branch, so follow the words.
        leaf, words = _TREE[()], 0
        while words < len(tokens) and tokens[words] in getattr(
            leaf, "commands", {}
        ):
            leaf, words = leaf.commands[tokens[words]], words + 1
        assert not hasattr(leaf, "commands"), command
        arguments = tokens[words:]
        for token in arguments:
            if token.endswith((".json", ".torrent")):
                (tmp_path / token).touch()
            elif token.startswith("./"):
                (tmp_path / token).mkdir(exist_ok=True)
        context = leaf.make_context(leaf.name, arguments)
        assert not context.args, command


@pytest.mark.parametrize("path", _COMMANDS, ids=_id)
def test_shown_command_runs_as_written(
    runner: CliRunner,
    path: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    configure_qbit_backend: Any,
) -> None:
    """Parsing is not enough: a value can be refused by the command itself,
    and a filter that matches nothing never reaches the write."""
    make_interactive(monkeypatch)
    monkeypatch.chdir(tmp_path)
    # What an example reads: a torrent file, a list, a folder, backups.
    (tmp_path / "linux.torrent").write_bytes(_TORRENT_FILE)
    (tmp_path / "magnets.txt").write_text(f"magnet:?xt=urn:btih:{_HASH}\n")
    (tmp_path / "torrents").mkdir()
    (tmp_path / "torrents" / "debian.torrent").write_bytes(_TORRENT_FILE)
    # A host without credentials in it: `doctor` has nothing to warn about.
    config = make_config(host="http://localhost:8080")
    configure_qbit_backend(client=_library(), config=config)
    for name in ("backup.json", "before.json", "after.json"):
        runner.invoke(app, ["backup", "export", "--output", name])
    # What `connection` examples name.
    instances = tmp_path / "instances.env"
    instances.write_text(
        "QBIT_HOST=http://localhost:8080\nQBIT_INSTANCES=default,seedbox\n"
        "QBIT_SEEDBOX_HOST=http://localhost:8081\n"
    )
    if path[0] == "connection":
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(instances))
    # What `history` examples replace or take out, with no server for cron.
    crontab = Path.home() / "crontab"
    scheduled = cron_line("qbit-ops", 60) + "\n"
    crontab.write_text(scheduled)
    monkeypatch.setattr(history_commands, "_try", lambda line: None)

    for command in _shown_commands(path):
        words = shlex.split(command)[1:]
        # These three keep the terminal: a wizard, a screen, a watch.
        if words[0] in ("init", "tui") or "--watch" in words:
            continue
        broken = []
        # Only `resume --errored` gets one: `status` exits 2 on it.
        if words[:2] == ["torrents", "resume"]:
            broken = [_torrent("3" * 40, "errored", state="error")]
        client = _library(*broken)
        if words[:2] == ["backup", "restore"]:
            client = _instance_without_labels()
        if words[0] == "undo":
            # Something recorded to put back: a category cleared, then an
            # instance where it still is.
            configure_qbit_backend(client=client, config=config)
            runner.invoke(
                app,
                shlex.split(
                    f"torrents category clear --hash {_HASH} "
                    "--no-dry-run --yes"
                ),
            )
            client = _instance_without_labels()
            client.categories = _library().categories
        configure_qbit_backend(client=client, config=config)
        answers = "y\n"
        if words[:2] == ["trackers", "replace"]:
            answers = "new-passkey\ny\n"
        if words[:2] == ["trackers", "replace-passkey"]:
            answers = "old-passkey\nnew-passkey\ny\n"
        before = instances.read_text()
        result = runner.invoke(app, words, input=answers)

        assert (
            result.exit_code == ExitCode.SUCCESS
        ), f"{command}\n{result.output}"
        written = mutating_client_methods() & {c[0] for c in client.calls}
        if words[:2] in _INSTANCE_CHANGES:
            changed = instances.read_text() != before
            assert changed == ("--no-dry-run" in words), command
            assert not written, command
            continue
        if words[0] == "history":
            changed = crontab.read_text() != scheduled
            assert changed == ("--no-dry-run" in words), command
            assert not written, command
            continue
        assert bool(written) == ("--no-dry-run" in words), command
        if words[:2] == ["trackers", "replace"] and "--no-dry-run" in words:
            assert [new for *_, new in client.edited_trackers] == [
                "https://new.example/announce/new-passkey"
            ]


def test_replace_examples_keep_a_passkey_in_the_target() -> None:
    """Copied and applied, a bare target drops a private tracker's key."""
    targets = [
        words[words.index("--target") + 1]
        for path in _TREE
        for words in map(shlex.split, _shown_commands(path))
        if words[1:3] == ["trackers", "replace"]
    ]

    assert targets
    assert all("{passkey}" in target for target in targets), targets


@pytest.mark.parametrize("path", [p for p in _GROUPS if p], ids=_id)
def test_group_run_alone_shows_a_short_help(
    runner: CliRunner, path: tuple[str, ...]
) -> None:
    result = runner.invoke(app, list(path))

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert result.stdout == ""
    lines = [x.strip() for x in result.stderr.splitlines()]
    assert _shown_commands(path)
    assert set(_shown_commands(path)) <= set(lines)
    assert len(lines) < len(_help(runner, path, "--help").splitlines())


def test_root_run_alone_shows_a_short_help(runner: CliRunner) -> None:
    result = runner.invoke(app)

    assert result.exit_code == ExitCode.SUCCESS
    assert result.stderr == ""
    lines = [x.strip() for x in result.stdout.splitlines()]
    assert _shown_commands(())
    assert set(_shown_commands(())) <= set(lines)
    assert len(lines) < len(_help(runner, (), "--help").splitlines())
