"""Test `--unregistered`: which answers it takes, and where it applies.

The costly error is a healthy torrent selected for a removal, so most
cases here are answers that must stay an ordinary failure.
"""

import json
from typing import Any

import pytest
import typer
from typer.core import TyperCommand, TyperGroup
from typer.testing import CliRunner

from qbit_core.errors import InvalidInputError
from qbit_core.features.explain import explain_torrent, explain_tracker
from qbit_core.features.torrents import build_torrent_filter, select_torrents
from qbit_core.features.tracker_status import collect_tracker_status
from qbit_core.features.unregistered import (
    KNOWN_UNREGISTERED_MESSAGES,
    is_unregistered_message,
)
from qbit_ops.cli.app import app
from qbit_ops.command_lines import cli_command
from tests.support import FakeQbitClient, make_torrent
from tests.test_hashes_from_cli import TORRENT_MUTATIONS, _mutations

DEAD = "d" * 40
HEALTHY = "e" * 40

ONE = "https://one.example/announce"
TWO = "https://two.example/announce"
GONE = "Unregistered torrent"

# qBittorrent's `TrackerStatus` codes, written literally.
DISABLED = 0
NOT_CONTACTED = 1
WORKING = 2
UPDATING = 3
NOT_WORKING = 4
TRACKER_ERROR = 5
UNREACHABLE = 6
UNRECOGNIZED = 99


def _endpoint(url: str, status: int, message: str = "") -> dict[str, Any]:
    return {"url": url, "status": status, "msg": message}


def _client(*trackers: dict[str, Any], state: str = "stalledUP") -> Any:
    """A torrent announcing to `trackers`, beside a healthy one."""
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=DEAD, name="Dead", state=state, category="c", tags="gone"
            ),
            make_torrent(
                hash=HEALTHY,
                name="Healthy",
                state=state,
                category="c",
                tags="gone",
            ),
        ],
        trackers_by_hash={
            DEAD: list(trackers),
            HEALTHY: [_endpoint(ONE, WORKING)],
        },
        categories={"c": {}, "new": {}},
    )


def _selected(client: Any, **criteria: Any) -> list[str]:
    selection, _ = select_torrents(
        client, build_torrent_filter(unregistered=True, **criteria)
    )
    return [torrent.name for torrent in selection.matched]


# --- The wordings -----------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Unregistered torrent",
        "unregistered torrent",
        "Unregistered torrent: Dupe",
        "Unregistered torrent: Trump",
        "Torrent not registered with this tracker.",
        "torrent not registered with this tracker",
        "  TORRENT   not registered\twith this tracker  ",
        "Torrent not exists",
        "InfoHash not found.",
        "Torrent not found.",
        "Torrent has been deleted.",
        f"Torrent not registered, info_hash = {'a' * 40}",
    ],
)
def test_a_known_wording_means_unregistered(message: str) -> None:
    assert is_unregistered_message(message)
    assert _selected(_client(_endpoint(ONE, NOT_WORKING, message))) == ["Dead"]


@pytest.mark.parametrize(
    "message",
    [
        # A refused passkey or user.
        "unregistered torrent pass",
        "Passkey does not exist! Please Re-download the .torrent",
        "Passkey not found.",
        "Please LOG IN and RE-DOWNLOAD this torrent (passkey not found)",
        "Please LOG IN and RE-DOWNLOAD this torrent (user not found)",
        "User not found.",
        "Group not found.",
        "unregistered IP address",
        # A tracker that is down, or a network failure.
        "Not Found",
        "404 Not Found",
        "Host not found (authoritative)",
        "timed out",
        "skipping tracker announce (unreachable)",
        "Internal tracker error.",
        "Tracker is down for maintenance",
        "",
        # A limit, or a refused client.
        "Rate limit exceeded",
        "access denied, torrents limit reached",
        "access denied, banned client",
        "Client is not acceptable. Please use a supported client.",
        # A torrent not authorized yet.
        "Torrent not approved.",
        "Torrent is pending moderation.",
        "You do not have permission to access a PENDING In Moderation torrent.",
        "unapproved torrent",
        "Requested download is not authorized for use with this tracker.",
        # Neighbours of a known wording.
        "Torrent not found in cache, try again later",
        "Torrent not found, retry in 5 minutes",
        "Torrent not registered yet",
        "Torrent not registered with this tracker yet, wait a moment",
        "Torrent has been deleted from the queue",
        "Peer not found",
        "torrent",
        "not registered",
    ],
)
def test_a_neighbouring_answer_stays_a_failure(message: str) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, message))

    assert not is_unregistered_message(message)
    assert _selected(client) == []


def test_every_wording_names_a_public_source() -> None:
    for known in KNOWN_UNREGISTERED_MESSAGES:
        assert known.source.startswith("https://github.com/"), known.text


# --- One torrent, several trackers ------------------------------------------


@pytest.mark.parametrize(
    "trackers",
    [
        pytest.param(
            [_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, WORKING)],
            id="another-works",
        ),
        pytest.param(
            [_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, UPDATING)],
            id="another-updating",
        ),
        pytest.param(
            [_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, NOT_CONTACTED)],
            id="another-not-contacted",
        ),
        pytest.param(
            [
                _endpoint(ONE, NOT_WORKING, GONE),
                _endpoint(TWO, NOT_WORKING, "timed out"),
            ],
            id="another-down",
        ),
        pytest.param(
            [_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, UNRECOGNIZED)],
            id="another-unrecognized",
        ),
        pytest.param([_endpoint(ONE, WORKING, GONE)], id="working"),
        pytest.param([_endpoint(ONE, NOT_CONTACTED, GONE)], id="not-contacted"),
        pytest.param([_endpoint(ONE, DISABLED, GONE)], id="disabled"),
        pytest.param([_endpoint(ONE, UNRECOGNIZED, GONE)], id="unrecognized"),
        pytest.param([], id="no-tracker"),
        pytest.param(
            [{"url": "** [DHT] **", "status": NOT_WORKING, "msg": GONE}],
            id="dht-alone",
        ),
    ],
)
def test_a_doubt_keeps_the_torrent_out(
    trackers: list[dict[str, Any]],
) -> None:
    assert _selected(_client(*trackers)) == []


@pytest.mark.parametrize(
    "beside",
    [
        {"url": "** [DHT] **", "status": WORKING, "msg": ""},
        {"url": "** [PeX] **", "status": WORKING, "msg": ""},
        {"url": "** [LSD] **", "status": WORKING, "msg": ""},
        _endpoint(TWO, DISABLED),
    ],
    ids=["dht", "pex", "lsd", "disabled"],
)
def test_what_is_no_tracker_at_work_changes_nothing(
    beside: dict[str, Any],
) -> None:
    client = _client(_endpoint(ONE, TRACKER_ERROR, GONE), beside)

    assert _selected(client) == ["Dead"]


def test_every_tracker_refusing_it_selects_the_torrent() -> None:
    client = _client(
        _endpoint(ONE, TRACKER_ERROR, GONE),
        _endpoint(TWO, UNREACHABLE, "Torrent not found."),
    )

    assert _selected(client) == ["Dead"]


@pytest.mark.parametrize(
    ("tracker", "expected"),
    [("one.example", ["Dead"]), ("two.example", [])],
)
def test_with_a_tracker_the_named_one_is_judged(
    tracker: str, expected: list[str]
) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, WORKING))

    assert _selected(client, trackers=(tracker,)) == expected


def test_two_named_trackers_must_both_refuse_it() -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), _endpoint(TWO, WORKING))

    assert _selected(client, trackers=("one.example", "two.example")) == []


def test_a_torrent_whose_trackers_cannot_be_read_is_left_out() -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))
    client.tracker_error_hashes = {DEAD}

    report = collect_tracker_status(
        client, build_torrent_filter(unregistered=True)
    )

    assert report.matched_torrents == 0


def test_no_tracker_and_unregistered_are_refused_together() -> None:
    with pytest.raises(InvalidInputError):
        build_torrent_filter(unregistered=True, has_trackers=False)


# --- Every command that selects ---------------------------------------------


def _commands(
    group: TyperGroup, path: tuple[str, ...] = ()
) -> dict[str, TyperCommand]:
    found: dict[str, TyperCommand] = {}
    for name, command in group.commands.items():
        if isinstance(command, TyperGroup):
            found |= _commands(command, (*path, name))
        else:
            assert isinstance(command, TyperCommand)
            found[" ".join((*path, name))] = command
    return found


def test_the_selector_is_offered_wherever_torrents_are_filtered() -> None:
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)
    flags = {
        name: {flag for parameter in command.params for flag in parameter.opts}
        for name, command in _commands(root).items()
    }
    filtering = {name for name, taken in flags.items() if "--stalled" in taken}
    # Choosing torrents by what a tracker answers in order to change their
    # trackers would be circular, as for `--tracker-health`.
    circular = {
        "trackers add-if-present",
        "trackers remove",
        "trackers replace",
        "trackers replace-passkey",
    }

    assert circular < filtering
    assert {n for n, f in flags.items() if "--unregistered" in f} == (
        filtering - circular
    )


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
def test_a_mutation_reaches_the_unregistered_torrent_alone(
    command: list[str],
    state: str,
    needed: list[str],
    configure_qbit_backend: Any,
) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), state=state)
    configure_qbit_backend(client=client)

    # Beside another filter: an option a command forgot to pass on would
    # widen the selection to the whole category.
    result = CliRunner().invoke(
        app,
        [
            "torrents",
            *command,
            "--category",
            "c",
            "--unregistered",
            "--no-dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    assert DEAD in _mutations(client)
    assert HEALTHY not in _mutations(client)


@pytest.mark.parametrize(
    "command",
    [["torrents", "list"], ["torrents", "inspect"]],
    ids=["list", "inspect"],
)
def test_a_listing_covers_the_unregistered_torrent_alone(
    command: list[str], configure_qbit_backend: Any
) -> None:
    configure_qbit_backend(client=_client(_endpoint(ONE, NOT_WORKING, GONE)))

    result = CliRunner().invoke(
        app, [*command, "--unregistered", "--format", "json"]
    )

    assert result.exit_code == 0, result.output
    assert "Dead" in result.stdout
    assert "Healthy" not in result.stdout


@pytest.mark.parametrize(
    ("command", "exit_code"),
    [
        (["torrents", "stats"], 0),
        (["trackers", "list"], 0),
        # A report on a failing tracker exits on its verdict.
        (["trackers", "status"], 2),
    ],
    ids=["stats", "trackers-list", "status"],
)
def test_a_count_covers_the_unregistered_torrent_alone(
    command: list[str], exit_code: int, configure_qbit_backend: Any
) -> None:
    configure_qbit_backend(client=_client(_endpoint(ONE, NOT_WORKING, GONE)))

    everything = CliRunner().invoke(app, [*command, "--format", "json"])
    narrowed = CliRunner().invoke(
        app, [*command, "--unregistered", "--format", "json"]
    )

    assert narrowed.exit_code == exit_code, narrowed.output
    assert _counts(json.loads(narrowed.stdout)) == {1}
    assert 2 in _counts(json.loads(everything.stdout))


def _counts(document: Any) -> set[int]:
    """Every torrent count a report gives, however deep."""
    found: set[int] = set()
    if isinstance(document, dict):
        for key, value in document.items():
            if key in ("torrent_count", "torrents", "matched"):
                if isinstance(value, int):
                    found.add(value)
            found |= _counts(value)
    elif isinstance(document, list):
        for value in document:
            found |= _counts(value)
    return found


@pytest.mark.parametrize(
    "other",
    [["--hash", DEAD], ["--all"]],
    ids=["hash", "all"],
)
def test_the_selector_does_not_combine_with_a_named_target(
    other: list[str], configure_qbit_backend: Any
) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))
    configure_qbit_backend(client=client)

    result = CliRunner().invoke(
        app, ["torrents", "pause", *other, "--unregistered", "--no-dry-run"]
    )

    assert result.exit_code == 1, result.output
    assert _mutations(client) == "[]"


def test_the_selector_does_not_combine_with_a_list(
    configure_qbit_backend: Any, tmp_path: Any
) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))
    configure_qbit_backend(client=client)
    listed = tmp_path / "list"
    listed.write_text(HEALTHY + "\n", encoding="utf-8")

    result = CliRunner().invoke(
        app,
        [
            "torrents",
            "pause",
            "--hashes-from",
            str(listed),
            "--unregistered",
            "--no-dry-run",
        ],
    )

    assert result.exit_code == 1, result.output
    assert _mutations(client) == "[]"


def test_a_delete_stays_a_preview(configure_qbit_backend: Any) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))
    configure_qbit_backend(client=client)

    result = CliRunner().invoke(app, ["torrents", "delete", "--unregistered"])

    assert result.exit_code == 0, result.output
    assert "Dead" in result.output
    assert "Healthy" not in result.output
    assert _mutations(client) == "[]"


# --- Explanations -----------------------------------------------------------


@pytest.mark.parametrize(
    "state", ["stalledUP", "stalledDL", "uploading", "downloading"]
)
def test_explain_says_unregistered_and_proposes_a_preview(state: str) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), state=state)

    report = explain_torrent(client, DEAD)

    assert report is not None
    (finding,) = report.findings
    assert finding.code == "TORRENT_UNREGISTERED"
    assert "unregistered" in finding.explanation
    assert GONE in finding.explanation
    assert [step.target for step in finding.next_steps] == [DEAD]


@pytest.mark.parametrize(
    "state", ["error", "missingFiles", "stoppedUP", "queuedUP", "checkingUP"]
)
def test_an_earlier_cause_still_wins(state: str) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), state=state)

    report = explain_torrent(client, DEAD)

    assert report is not None
    assert report.findings[0].code != "TORRENT_UNREGISTERED"


def test_explain_keeps_an_unknown_wording_a_failure() -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, "timed out"))

    report = explain_torrent(client, DEAD)

    assert report is not None
    assert report.findings[0].code == "TORRENT_TRACKERS_FAILING"
    assert "unregistered" not in report.findings[0].explanation


def test_a_magnet_of_an_unregistered_torrent_says_so() -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE), state="metaDL")

    report = explain_torrent(client, DEAD)

    assert report is not None
    assert report.findings[0].code == "TORRENT_UNREGISTERED"


def test_explain_tracker_counts_what_it_no_longer_registers() -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))

    report = explain_tracker(client, "one.example")

    assert report is not None
    first, second = report.findings
    assert first.code == "TRACKER_UNREGISTERED_TORRENTS"
    assert "1 of the 2 torrents" in first.explanation
    assert GONE in first.explanation
    assert [cli_command(step) for step in first.next_steps] == [
        "qbit-ops torrents list --tracker one.example --unregistered"
    ]
    assert second.code == "TRACKER_MIXED_ENDPOINT_HEALTH"


def test_explain_tracker_that_refuses_every_torrent_keeps_its_reads() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=DEAD, name="Dead")],
        trackers_by_hash={DEAD: [_endpoint(ONE, NOT_WORKING, GONE)]},
    )

    report = explain_tracker(client, "one.example")

    assert report is not None
    refused, health = report.findings
    assert refused.code == "TRACKER_UNREGISTERED_TORRENTS"
    assert refused.severity.value == "critical"
    assert health.code == "TRACKER_ALL_ENDPOINTS_FAILING"
    assert [
        cli_command(step)
        for finding in report.findings
        for step in finding.next_steps
    ] == [
        "qbit-ops torrents list --tracker one.example --unregistered",
        "qbit-ops trackers inspect --tracker one.example",
        "qbit-ops doctor",
    ]


def test_explain_tracker_counts_nothing_it_cannot_select() -> None:
    client = _client(
        _endpoint("https://one.example:99999/announce", NOT_WORKING, GONE)
    )

    report = explain_tracker(client, "unknown")

    assert report is not None
    assert report.findings[0].code != "TRACKER_UNREGISTERED_TORRENTS"


def test_the_quoted_message_is_bounded_and_carries_no_passkey() -> None:
    passkey = "UNMISTAKABLE-PASSKEY"
    url = f"{ONE}?passkey={passkey}"
    message = f"Unregistered torrent: {passkey} {url} " + "x" * 500
    client = _client(_endpoint(url, NOT_WORKING, message))

    reports = [
        explain_torrent(client, DEAD),
        explain_tracker(client, "one.example"),
    ]

    for report in reports:
        assert report is not None
        first = report.findings[0]
        assert "unregistered" in first.explanation
        assert passkey not in repr(report)
        assert len(first.explanation) < 400


@pytest.mark.parametrize(
    ("command", "proposed"),
    [
        (
            ["explain", "torrent", "--hash", DEAD],
            f"qbit-ops torrents delete --hash {DEAD} --dry-run",
        ),
        (
            ["explain", "tracker", "--tracker", "one.example"],
            "qbit-ops torrents list --tracker one.example --unregistered",
        ),
    ],
    ids=["torrent", "tracker"],
)
def test_the_proposed_command_runs_and_changes_nothing(
    command: list[str], proposed: str, configure_qbit_backend: Any
) -> None:
    client = _client(_endpoint(ONE, NOT_WORKING, GONE))
    configure_qbit_backend(client=client)

    explained = CliRunner().invoke(app, [*command, "--format", "json"])
    document = json.loads(explained.stdout)
    assert document["findings"][0]["next_commands"] == [proposed]

    result = CliRunner().invoke(app, proposed.split()[1:])

    assert result.exit_code == 0, result.output
    assert "Dead" in result.output
    assert "Healthy" not in result.output
    assert _mutations(client) == "[]"
