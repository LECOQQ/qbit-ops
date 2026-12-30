"""Each surface words what the core reports in its own terms.

The core raises a code and data, or names a next step; the CLI, the MCP
server and the TUI each put their own vocabulary on it.
"""

import json
import shlex
from collections.abc import Callable
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from qbit_core.errors import InvalidInputError, RefusalCode
from qbit_core.features.explain import (
    ExplanationFinding,
    ExplanationSeverity,
    NextAction,
    NextStep,
    explain_tracker,
)
from qbit_core.features.torrents import build_torrent_filter, search_torrents
from qbit_core.features.tracker_status import (
    collect_tracker_status,
    parse_tracker_sort_field,
)
from qbit_core.features.trackers import (
    AmbiguousSourceError,
    plan_tracker_replacement,
)
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import (
    STATE_FILTER_VALUES,
    Range,
    SelectionRequest,
    TagCriterion,
    TorrentFilter,
    validate_selection_request,
    validate_torrent_filter,
)
from qbit_core.shared.sorting import parse_torrent_sort_field
from qbit_ops.cli import wording
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import explain as explain_command
from qbit_ops.command_lines import cli_command
from qbit_ops.mcp import server, tools
from qbit_ops.tui import formatting
from tests.support import FakeQbitClient, make_torrent

HASH = "a" * 40
_STATES = ", ".join(sorted(STATE_FILTER_VALUES))


def _two_identities() -> Any:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH, name="A")],
        trackers_by_hash={
            HASH: [
                {"url": "https://tracker-a.example/announce?sig=a"},
                {"url": "https://tracker-a.example/announce?sig=b"},
            ]
        },
    )
    return select_and_inspect(client, SelectionRequest())


def _replace_source(source_index: int | None) -> None:
    plan_tracker_replacement(
        _two_identities(),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
        source_index=source_index,
    )


def _filtered(**criteria: Any) -> Callable[[], object]:
    return lambda: validate_torrent_filter(TorrentFilter(**criteria))


def _built(**options: Any) -> Callable[[], object]:
    return lambda: build_torrent_filter(**options)


def _selected(**selector: Any) -> Callable[[], object]:
    return lambda: validate_selection_request(SelectionRequest(**selector))


def _overlap(value: str, option: str, exclude: str) -> str:
    return (
        f"'{value}' is required by {option} and refused by {exclude}; "
        "no torrent can satisfy both."
    )


def _range(option: str, low: object, high: object) -> str:
    return (
        f"{option}-min ({low}) is greater than {option}-max ({high}); "
        "no torrent can satisfy both."
    )


def _window(older: str, newer: str) -> str:
    return (
        f"{older} and {newer} describe an empty time window; "
        "no torrent can satisfy both."
    )


# The text the CLI printed before the core stopped naming flags.
_REFUSALS: list[tuple[Callable[[], object], str]] = [
    (
        _built(completed=True, incomplete=True),
        "Use --completed or --incomplete, not both.",
    ),
    (
        _built(active=True, inactive=True),
        "Use --active or --inactive, not both.",
    ),
    (
        _built(states=["x"]),
        f"Unknown --state value 'x'. Supported values: {_STATES}.",
    ),
    (
        _built(states_excluded=["x"]),
        f"Unknown --exclude-state value 'x'. Supported values: {_STATES}.",
    ),
    (
        _built(trackers=[" "]),
        "--tracker must not be empty or whitespace-only.",
    ),
    (
        _built(trackers_excluded=[" "]),
        "--exclude-tracker must not be empty or whitespace-only.",
    ),
    (_filtered(ratio=Range(min=4, max=1)), _range("--ratio", 4, 1)),
    (_filtered(size=Range(min=4, max=1)), _range("--size", 4, 1)),
    (_filtered(progress=Range(min=4, max=1)), _range("--progress", 4, 1)),
    (_filtered(uploaded=Range(min=4, max=1)), _range("--uploaded", 4, 1)),
    (
        _filtered(seeding_time=Range(min=4, max=1)),
        _range("--seeded-for", 4, 1),
    ),
    (
        _filtered(added=Range(min=2, max=1)),
        _window("--newer-than", "--older-than"),
    ),
    (
        _filtered(last_activity=Range(min=2, max=1)),
        _window("--inactive-for", "--active-within"),
    ),
    (
        _filtered(completed_at=Range(min=2, max=1)),
        _window("--completed-before", "--completed-within"),
    ),
    (
        _filtered(categories=("v",), categories_excluded=("v",)),
        _overlap("v", "--category", "--exclude-category"),
    ),
    (
        _filtered(states=("v",), states_excluded=("v",)),
        _overlap("v", "--state", "--exclude-state"),
    ),
    (
        _filtered(save_path_prefixes=("v",), save_paths_excluded=("v",)),
        _overlap("v", "--save-path", "--exclude-save-path"),
    ),
    (
        _filtered(name_contains=("v",), name_excluded=("v",)),
        _overlap("v", "--name-contains", "--exclude-name"),
    ),
    (
        _filtered(tags=TagCriterion(any_of=("v",), all_of=(), none_of=("v",))),
        _overlap("v", "--tag/--tag-all", "--exclude-tag"),
    ),
    (
        _filtered(trackers=("v",), trackers_excluded=("v",)),
        _overlap("v", "--tracker", "--exclude-tracker"),
    ),
    (
        _filtered(trackers=("v",), has_trackers=False),
        "--no-tracker cannot be combined with --tracker: a torrent cannot "
        "both have no tracker and announce to one.",
    ),
    (
        _filtered(trackers_excluded=("v",), has_trackers=False),
        "--exclude-tracker is redundant with --no-tracker: a torrent with no "
        "tracker announces to none of them.",
    ),
    (
        _filtered(tracker_health=("healthy",), has_trackers=False),
        "--no-tracker cannot be combined with --tracker-health: a torrent "
        "with no tracker has no tracker health.",
    ),
    (
        _filtered(unregistered=True, has_trackers=False),
        "--no-tracker cannot be combined with --unregistered: a torrent with "
        "no tracker is not unregistered from one.",
    ),
    (
        _built(name_regex="("),
        "--name-regex is not a valid regular expression: missing ), "
        "unterminated subpattern at position 0.",
    ),
    (
        _selected(torrent_hash=HASH, select_all=True),
        "Use --hash alone, without --all or any other filter.",
    ),
    (
        _selected(
            select_all=True,
            filters=TorrentFilter(categories=("v",)),
        ),
        "Use --all alone, without any other filter.",
    ),
    (
        _selected(),
        "Provide --hash, --all, --hashes-from, or at least one filter "
        "(--category, --state, --tracker, --completed, --incomplete, "
        "--active, --inactive, --stalled, --errored, --unregistered, "
        "--not-hardlinked).",
    ),
    (
        lambda: search_torrents(
            FakeQbitClient(),
            "name",
            filters=TorrentFilter(trackers=("v",)),
        ),
        "torrents search does not support tracker-derived filters "
        "(trackers, trackers_excluded, tracker_health, unregistered, "
        "swarm_seeds); use `torrents list` for those criteria instead.",
    ),
    (
        lambda: collect_tracker_status(
            FakeQbitClient(), TorrentFilter(trackers_excluded=("v",))
        ),
        "--exclude-tracker is not supported by `trackers status`: this "
        "report aggregates every tracker of the selected torrents, so a "
        "tracker exclusion cannot be applied to the selection. Narrow with "
        "the torrent filters, or use --tracker to restrict the report.",
    ),
    (
        lambda: _replace_source(9),
        "--source-index 9 is out of range: 2 distinct identities found "
        "(valid range 1-2).",
    ),
]


@pytest.mark.parametrize(("refused", "expected"), _REFUSALS)
def test_the_cli_words_each_refusal_as_before(
    refused: Callable[[], object], expected: str
) -> None:
    with pytest.raises((ValueError, RuntimeError)) as error:
        refused()

    assert wording.cli_message(error.value) == expected


@pytest.mark.parametrize(
    "parse", [parse_torrent_sort_field, parse_tracker_sort_field]
)
def test_the_cli_names_its_sort_flag(parse: Callable[[str], object]) -> None:
    with pytest.raises(InvalidInputError) as error:
        parse("x")

    assert wording.cli_message(error.value).startswith(
        "Unknown --sort value 'x'. Supported values: "
    )


def test_the_cli_words_an_ambiguous_source_after_its_listing() -> None:
    with pytest.raises(AmbiguousSourceError) as error:
        _replace_source(None)

    listing = str(error.value.details["listing"])
    assert "tracker-a.example" in listing
    assert wording.cli_message(error.value) == (
        f"{listing}Choose one with --source-index, or narrow the selection "
        "with a filter."
    )


def test_every_refusal_code_has_a_cli_wording() -> None:
    assert set(wording._REFUSALS) == set(RefusalCode)


def test_an_error_without_a_code_keeps_its_text() -> None:
    assert wording.cli_message(ValueError("plain")) == "plain"


def test_a_cli_command_prints_the_cli_wording(
    configure_qbit_backend: Callable[..., None],
) -> None:
    configure_qbit_backend(client=FakeQbitClient())

    result = CliRunner().invoke(
        app, ["torrents", "list", "--ratio-min", "4", "--ratio-max", "1"]
    )

    assert result.exit_code == 1
    assert "--ratio-min (4.0)" in result.output


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_refusal_nothing_catches_names_the_cli_flag(
    configure_qbit_backend: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
) -> None:
    configure_qbit_backend(client=FakeQbitClient())
    # The parser stops a blank value: the core's own refusal of one is
    # reached behind it.
    monkeypatch.setattr(
        explain_command,
        "explain_tracker",
        lambda client, _tracker, **kwargs: explain_tracker(
            client, " ", **kwargs
        ),
    )

    result = CliRunner().invoke(
        app,
        [
            "explain",
            "tracker",
            "--tracker",
            "t.example",
            "--format",
            output_format,
        ],
    )

    assert result.exit_code == 70
    assert "--tracker" in result.output


@pytest.mark.parametrize(
    ("state", "command"),
    [
        ("uploading", f"qbit-ops torrents inspect --hash {HASH}"),
        ("stalledUP", f"qbit-ops torrents reannounce --hash {HASH} --dry-run"),
        ("pausedDL", f"qbit-ops torrents start --hash {HASH} --dry-run"),
        ("queuedDL", "qbit-ops torrents list --active"),
    ],
)
def test_explain_prints_command_lines(
    configure_qbit_backend: Callable[..., None],
    state: str,
    command: str,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=HASH, name="A", state=state)]
        )
    )

    result = CliRunner().invoke(
        app, ["explain", "torrent", "--hash", HASH, "--format", "json"]
    )

    commands = json.loads(result.output)["findings"][0]["next_commands"]
    assert commands == [command]


def test_mcp_names_its_own_parameter() -> None:
    with pytest.raises(ToolError) as error:
        server._check_arguments({"state_group": "x"})

    assert str(error.value) == (
        f"Unknown state_group value 'x'. Supported values: {_STATES}."
    )


@pytest.mark.parametrize(
    ("state", "suggested"),
    [
        # A stalled upload suggests a reannounce, which MCP does not offer.
        ("stalledUP", []),
        ("uploading", [f'inspect_torrent(torrent_hash="{HASH}")']),
    ],
)
def test_mcp_suggests_only_tools_its_client_has(
    state: str, suggested: list[str]
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH, name="A", state=state)]
    )

    answer = tools.explain(client, HASH)

    assert answer is not None
    assert answer["findings"][0]["next_commands"] == suggested


_NOT_HOSTS = [
    "$(id)",
    "`id`",
    "a;b",
    "a b",
    "a|b",
    "a&b",
    "a'b",
    'a"b',
    "a\nb",
    "tracker.example\n",
    "-x",
    "tracker.example:port",
    "",
    None,
]


@pytest.mark.parametrize("host", _NOT_HOSTS, ids=repr)
@pytest.mark.parametrize(
    "action", [NextAction.TRACKER_STATUS, NextAction.INSPECT_TRACKER]
)
def test_a_tracker_command_is_not_proposed_for_what_is_no_host(
    action: NextAction, host: str | None
) -> None:
    assert cli_command(NextStep(action, host)) is None


@pytest.mark.parametrize(
    "host",
    [
        "tracker.example",
        "tracker.example:443",
        "my_tracker.example",
        "192.0.2.1:6969",
        "2001:db8::1:6969",
        "trackér.example",
    ],
)
def test_a_tracker_command_names_its_host(
    host: str, configure_qbit_backend: Callable[..., None]
) -> None:
    announced = f"[{host[:-5]}]:6969" if host.count(":") > 1 else host
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=HASH)],
            trackers_by_hash={
                HASH: [{"url": f"https://{announced}/announce", "status": 2}]
            },
        )
    )
    command = cli_command(NextStep(NextAction.TRACKER_STATUS, host))
    assert command is not None

    argv = [*shlex.split(command)[1:], "--format", "json"]

    result = CliRunner().invoke(app, argv)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["matched_torrents"] == 1
    # The command names the tracker it was proposed for, not merely one
    # the parser accepts.
    assert len(report["trackers"]) == 1


@pytest.mark.parametrize(
    "action",
    [
        NextAction.INSPECT_TORRENT,
        NextAction.REANNOUNCE_TORRENT,
        NextAction.START_TORRENT,
    ],
)
def test_a_suggested_command_keeps_its_argument_one_word(
    action: NextAction,
) -> None:
    command = cli_command(NextStep(action, "$(id); x"))

    assert command is not None
    assert "$(id); x" in shlex.split(command)


def test_a_tracker_that_names_no_host_leaves_no_command(
    configure_qbit_backend: Callable[..., None],
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=HASH, name="A", state="stalledDL")],
            trackers_by_hash={
                HASH: [{"url": "https://$(id)/announce", "status": 4}]
            },
        )
    )

    result = CliRunner().invoke(
        app, ["explain", "torrent", "--hash", HASH, "--format", "json"]
    )

    assert json.loads(result.output)["findings"][0]["next_commands"] == []


def test_the_tui_considers_nothing_without_a_command() -> None:
    finding = ExplanationFinding(
        code="TORRENT_STALLED_DOWN",
        severity=ExplanationSeverity.WARNING,
        title="Download stalled",
        explanation="A is stalled.",
        evidence=(),
        next_steps=(NextStep(NextAction.TRACKER_STATUS, "$(id)"),),
    )

    assert "Consider" not in formatting._format_finding(finding)


def test_the_tui_names_a_key_where_one_does_the_step() -> None:
    lines = {
        action: formatting._format_next_step(NextStep(action, HASH))
        for action in NextAction
    }

    with_a_key = {NextAction.INSPECT_TORRENT, NextAction.REANNOUNCE_TORRENT}
    for action, line in lines.items():
        assert line is not None
        assert ("$ qbit-ops" in line) is (action not in with_a_key)


def test_a_command_the_tui_prints_reads_the_selected_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("qbit_ops.config._selected", "box")

    line = formatting._format_next_step(NextStep(NextAction.DIAGNOSE, HASH))

    assert line == "  $ qbit-ops doctor --instance box"
