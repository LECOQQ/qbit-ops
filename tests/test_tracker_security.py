"""Security-hardening tests for every tracker-facing output.

Proves the security invariant: no ordinary qbit-ops command
displays a complete tracker announce URL or tracker credential by
default. Covers structural sanitization primitives
(`qbit_core.features.trackers.sanitize_tracker_text`/`describe_tracker_url`/
`redact_tracker_identity`) and no-leak coverage across every read
surface, mutation preview/confirmation/summary, stderr/exception path,
and `backup diff`. Uses unmistakable fake secrets, never real tracker
credentials.
"""

import json
import re
import time

import pytest
from typer.testing import CliRunner

from qbit_core.features.backup import (
    diff_backup_exports,
    redact_backup_diff,
)
from qbit_core.features.trackers import (
    SafeTrackerIdentity,
    describe_tracker_url,
    redact_tracker_identity,
    sanitize_tracker_text,
    tracker_message_sanitizer,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.rendering import print_error
from tests.support import FakeQbitClient, make_interactive, make_torrent

TORRENT_A = "a" * 40
TORRENT_B = "b" * 40
SECRET_PASSKEY = "SUPER_SECRET_PASSKEY_918273"
QUERY_SECRET = "QUERY_SECRET_73645"
USERINFO_SECRET = "userinfo-secret"
FULL_URL = (
    f"https://{USERINFO_SECRET}:hunter2@tracker.example:6969/"
    f"announce/{SECRET_PASSKEY}?auth={QUERY_SECRET}"
)
BARE_QUERY_SECRET = "BARE_QUERY_SECRET_5566"
BARE_QUERY_URL = f"https://tracker.example/announce?{BARE_QUERY_SECRET}"


def _assert_no_secrets(text: str) -> None:
    for marker in (SECRET_PASSKEY, QUERY_SECRET, USERINFO_SECRET, "hunter2"):
        assert marker not in text, f"leaked {marker!r} in: {text!r}"


# --- structural sanitization ----------------------------------------


def test_sanitize_strips_url_userinfo() -> None:
    assert USERINFO_SECRET not in sanitize_tracker_text(
        f"connect to https://{USERINFO_SECRET}@tracker.example/announce"
    )
    assert "hunter2" not in sanitize_tracker_text(
        "connect to https://admin:hunter2@tracker.example/announce"
    )


def test_sanitize_strips_secret_path_segments() -> None:
    result = sanitize_tracker_text(
        f"failed https://tracker.example/announce/{SECRET_PASSKEY}"
    )
    assert SECRET_PASSKEY not in result


def test_sanitize_strips_query_values() -> None:
    result = sanitize_tracker_text(
        f"failed https://tracker.example/announce?passkey={SECRET_PASSKEY}"
    )
    assert SECRET_PASSKEY not in result


def test_sanitize_strips_percent_encoded_urls() -> None:
    encoded = f"https%3A%2F%2Ftracker.example%2Fannounce%2F{SECRET_PASSKEY}"
    result = sanitize_tracker_text(f"addTrackers?urls={encoded}")
    assert SECRET_PASSKEY not in result
    assert "<redacted-url>" in result


def test_sanitize_strips_fragments() -> None:
    result = sanitize_tracker_text(
        f"https://tracker.example/announce#{SECRET_PASSKEY}"
    )
    assert SECRET_PASSKEY not in result


def test_sanitize_leaves_plain_text_untouched() -> None:
    """Sanity: ordinary prose is not mangled by the sanitizer."""
    assert sanitize_tracker_text("Connection timed out after 30s") == (
        "Connection timed out after 30s"
    )


@pytest.mark.parametrize(
    "address",
    [
        f"t.example/announce?passkey={SECRET_PASSKEY}",
        f"t.example/{SECRET_PASSKEY}/announce",
        f"t.example:6969/announce.php?torrent_pass={SECRET_PASSKEY}",
        f"192.0.2.5:8080/{SECRET_PASSKEY}/announce",
        f"url:t.example/dl?x=1&authkey={SECRET_PASSKEY},",
        f"a.b/,t.example/{SECRET_PASSKEY}/announce",
        f"passkey:{SECRET_PASSKEY}",
        f"passkey={SECRET_PASSKEY}",
        f"Movie authkey: {SECRET_PASSKEY}",
        f"torrent_pass:{SECRET_PASSKEY}",
    ],
)
def test_sanitize_strips_a_key_written_without_a_scheme(address: str) -> None:
    result = sanitize_tracker_text(f"seen {address} today")

    assert SECRET_PASSKEY not in result
    assert result.startswith("seen ")
    assert result.endswith(" today")


HEX_KEY = "0123abcd" * 4


@pytest.mark.parametrize(
    "url",
    [
        f"https://{HEX_KEY}.tracker.example/announce",
        f"https://u-{HEX_KEY}.tracker.example:443/announce",
        f"https://tracker.example/dl-{HEX_KEY}/announce",
        f"https://tracker.example/announce?key=v2.{HEX_KEY}",
    ],
    ids=["host label", "host word", "path word", "query word"],
)
def test_a_tracker_message_hides_a_key_that_is_part_of_a_word(
    url: str,
) -> None:
    sanitize = tracker_message_sanitizer([{"url": url}])

    result = sanitize(f"unknown key {HEX_KEY.upper()} here")

    assert result == "unknown key <secret> here"


@pytest.mark.parametrize(
    "message",
    [
        "tracker-2024 is down",
        "announce.my-private-tracker-name.example timed out",
        "release1 is not registered",
    ],
)
def test_a_tracker_message_keeps_the_words_of_an_ordinary_address(
    message: str,
) -> None:
    sanitize = tracker_message_sanitizer(
        [
            {"url": "https://announce.my-private-tracker-name.example/a"},
            {"url": "https://tracker-2024.example/release1-x/announce"},
        ]
    )

    assert sanitize(message) == message


@pytest.mark.parametrize(
    "text",
    [
        "qBittorrent 5.0.1 / web API 2.11",
        "localhost:8080 refused the connection",
        "/home/someone/.config/qbit-ops/.env cannot be read",
        "Some.Movie.2024/Extras and Show.S01?",
        "tracker.example/forum is down",
        "the passkey is wrong",
        "passkey: none",
        "passkey: required",
        "Show 1.5/announce",
        "Ubuntu 24.04/announce",
        "archive.org/details?id=abc",
        "host.local:8080/api?x=1",
        "The.Office.US/What?=Why",
        "Ratio.Master.v1.2/Setup?.exe=1",
        "Album 24:96@web",
        "movies/incoming/announce",
        f"info hash {HEX_KEY} is unknown",
        f"magnet:?xt=urn:btih:{HEX_KEY}",
        "the passkey is 30 days old",
    ],
)
def test_sanitize_leaves_what_only_looks_like_a_key_or_an_address(
    text: str,
) -> None:
    assert sanitize_tracker_text(text) == text


@pytest.mark.parametrize(
    "address",
    [
        f"t.example/{HEX_KEY}",
        f"t.example:2710/{HEX_KEY}",
        f"t.example/a/{HEX_KEY}",
        f"t.example/{HEX_KEY}/scrape",
        f"t.example./{HEX_KEY}/ANNOUNCE",
        f"tracker/{HEX_KEY}/announce",
        f"[::1]/{HEX_KEY}/announce",
        f"[2001:db8::5]:80/{HEX_KEY}/announce",
        f"{HEX_KEY}.t.example/announce",
        f"t.example/dl?k={HEX_KEY}",
        "t.example/announce?passkey=UNMISTAKABLE",
        "t.example/UNMISTAKABLE-7/announce",
    ],
    ids=[
        "segment",
        "port",
        "later segment",
        "scrape",
        "trailing dot",
        "bare host",
        "ipv6",
        "ipv6 port",
        "subdomain",
        "parameter value",
        "parameter name",
        "short segment before announce",
    ],
)
def test_sanitize_hides_an_address_that_carries_a_key(address: str) -> None:
    result = sanitize_tracker_text(f"seen {address} today")

    assert result.startswith("seen ")
    assert result.endswith("<redacted-url> today")
    assert HEX_KEY not in result
    assert "UNMISTAKABLE" not in result


@pytest.mark.parametrize(
    "label",
    [
        "passkey ",
        "passkey : ",
        "passkey = ",
        "passkey: '",
        'passkey="',
        "passkey is ",
        "passkey\t",
        "passkey\t:\t",
        "passkey\tis\t",
        "passkey is: ",
        "passkey is:",
        '"passkey": "',
        "torrent_passkey=",
        "pass_key=",
        "your_passkey=",
    ],
)
def test_sanitize_hides_a_key_after_its_name(label: str) -> None:
    result = sanitize_tracker_text(f"seen {label}{HEX_KEY} today")

    assert HEX_KEY not in result
    assert result.startswith(f"seen {label}<secret>")


def test_describe_tracker_url_default_port_preserved() -> None:
    safe = describe_tracker_url("https://tracker.example:443/announce")
    assert safe.identity == "tracker.example:443"
    assert safe.port == 443


def test_describe_tracker_url_non_default_port_preserved() -> None:
    safe = describe_tracker_url("https://tracker.example:6969/announce")
    assert safe.identity == "tracker.example:6969"
    assert safe.port == 6969


@pytest.mark.parametrize(
    "pseudo", ["** [DHT] **", "** [PeX] **", "** [LSD] **"]
)
def test_describe_tracker_url_handles_pseudo_trackers(pseudo: str) -> None:
    """DHT/PeX/LSD pseudo-trackers never raise and never look like a
    host."""
    safe = describe_tracker_url(pseudo)
    assert safe.host is None
    assert safe.identity in {"DHT", "PeX", "LSD"}


@pytest.mark.parametrize(
    "malformed",
    ["", "   ", "not a url!! @@ ##", "://///", "\t\n"],
)
def test_describe_tracker_url_never_raises_on_malformed_input(
    malformed: str,
) -> None:
    """Malformed tracker strings degrade safely, never raise, and never
    leak anything resembling a real credential -- garbage input can still
    produce structurally-noisy `path_shape`/`query_keys` (e.g. a stray
    literal character `urlsplit` treats as a path segment), but since
    there is no real host/credential in the input, there is nothing to
    leak."""
    safe = describe_tracker_url(malformed)
    assert isinstance(safe, SafeTrackerIdentity)
    _assert_no_secrets(str(safe))


PORT_SECRET = "PORT_SECRET_40521"
# Addresses whose host or port `urllib` refuses to read, or that have none.
_UNREADABLE_ADDRESSES = {
    "hostless": f"udp://:{PORT_SECRET}/a",
    "hostless-out-of-range": "udp://:99999/a",
    "no-scheme": f":{PORT_SECRET}/a",
    "bad-port": f"http://tracker.example:{PORT_SECRET}/a",
    "open-bracket": f"http://[{PORT_SECRET}/a",
    "nfkc": f"http://u:{PORT_SECRET}\u2100@tracker.example/a",
}


@pytest.mark.parametrize(
    "url", _UNREADABLE_ADDRESSES.values(), ids=_UNREADABLE_ADDRESSES
)
def test_describe_tracker_url_quotes_nothing_of_an_unreadable_address(
    url: str,
) -> None:
    safe = describe_tracker_url(url)

    assert safe.port is None
    assert PORT_SECRET.lower() not in str(safe).lower()


_TEMPLATE = "https://tracker.example/announce/{passkey}"


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "inspect", "--hash", TORRENT_A],
        ["torrents", "inspect", "--hash", TORRENT_A, "--format", "json"],
        ["trackers", "list"],
        ["trackers", "inspect", "--tracker", "tracker.example"],
        ["trackers", "remove", "--tracker", _TEMPLATE],
        [
            "trackers",
            "replace",
            "--source",
            "tracker.example",
            "--target",
            "https://new.example/announce",
            "--match",
            "without-query",
        ],
        [
            "trackers",
            "add-if-present",
            "--source",
            _TEMPLATE,
            "--target",
            "https://new.example/announce",
            "--match",
            "without-query",
        ],
        [
            "trackers",
            "replace-passkey",
            "--tracker",
            _TEMPLATE,
            "--passkey-stdin",
        ],
        ["backup", "export", "--match", "without-query"],
    ],
    ids=lambda command: "-".join(command[:2]),
)
@pytest.mark.parametrize(
    "url", _UNREADABLE_ADDRESSES.values(), ids=_UNREADABLE_ADDRESSES
)
def test_an_unreadable_tracker_address_stops_no_command(
    runner: CliRunner, configure_qbit_backend, url: str, command: list[str]
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "https://tracker.example/announce/old", "status": 2},
                {"url": url, "status": 2},
            ]
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, command, input="NEWPASSKEY\n")

    assert result.exit_code == 0, result.output
    # `backup export` is the one raw export: its summary names no address.
    assert PORT_SECRET not in result.output


@pytest.mark.parametrize("empty_like", ["", "   ", "\t\n"])
def test_describe_tracker_url_empty_input_has_no_path_or_query(
    empty_like: str,
) -> None:
    """A genuinely empty tracker string has no path/query to report."""
    safe = describe_tracker_url(empty_like)
    assert safe.path_shape is None
    assert safe.query_keys == ()


def test_describe_tracker_url_query_keys_excludes_a_bare_token() -> None:
    """A `?SECRET` query with no `=` has no parameter name: the whole
    token must not become the reported key (it is a value, not a name)."""
    safe = describe_tracker_url(
        f"https://tracker.example/announce?{SECRET_PASSKEY}"
    )
    assert safe.query_keys == ()
    assert SECRET_PASSKEY not in safe.query_keys


def test_describe_tracker_url_query_keys_excludes_a_leading_bare_token() -> (
    None
):
    """A leading bare token must not leak even when a real `name=value`
    pair follows it in the same query string."""
    safe = describe_tracker_url(
        f"https://tracker.example/announce?{SECRET_PASSKEY}&x=1"
    )
    assert safe.query_keys == ("x",)


@pytest.mark.parametrize(
    "query",
    [
        f"{SECRET_PASSKEY}=1",
        f"{SECRET_PASSKEY}=",
        f"{SECRET_PASSKEY}==",
        "0123456789abcdef0123456789abcdef=1",
        "abcdefghijkl==",
        "abcdefghijkl=1",
        "%41bc123=1",
    ],
)
def test_describe_tracker_url_names_only_a_known_parameter(
    query: str,
) -> None:
    safe = describe_tracker_url(
        f"https://tracker.example/announce?{query}&info_hash=1"
    )

    assert safe.query_keys == ("<secret>", "info_hash")


def test_describe_tracker_url_query_keys_still_reports_a_blank_value() -> None:
    """The fix must not regress the legitimate case: `passkey=` (a real
    name with a blank value) still reports `passkey` as a key."""
    safe = describe_tracker_url("https://tracker.example/announce?passkey=")
    assert safe.query_keys == ("passkey",)


def test_sanitize_handles_upstream_message_with_complete_url() -> None:
    """An upstream exception message containing a full URL is fully
    redacted, not just its scheme prefix."""
    upstream = (
        "HTTPConnectionPool(host='localhost', port=8080): Max retries "
        f"exceeded with url: /api/v2/torrents/addTrackers?urls={FULL_URL}"
    )
    result = sanitize_tracker_text(upstream)
    _assert_no_secrets(result)


def test_redact_tracker_identity_strips_userinfo() -> None:
    result = redact_tracker_identity(
        f"https://{USERINFO_SECRET}:hunter2@tracker.example:6969/announce"
    )
    assert result == "https://tracker.example:6969"
    _assert_no_secrets(result)


# --- Fixtures --------------------------------------------------------------


def _client_with_secret_tracker(*, status: int = 4) -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={
            TORRENT_A: [
                {
                    "url": FULL_URL,
                    "status": status,
                    "msg": f"failed to reach {FULL_URL}",
                }
            ]
        },
    )


# --- trackers list ------------------------------------------------


@pytest.mark.parametrize("fmt", ["table", "json", "jsonl", "csv"])
def test_trackers_list_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, fmt: str
) -> None:
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(app, ["trackers", "list", "--format", fmt])

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


# --- trackers inspect ------------------------------------------------


@pytest.mark.parametrize("fmt", ["table", "json", "jsonl", "csv"])
def test_trackers_inspect_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, fmt: str
) -> None:
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(
        app,
        [
            "trackers",
            "inspect",
            "--tracker",
            "tracker.example",
            "--format",
            fmt,
        ],
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


@pytest.mark.parametrize("fmt", ["table", "json", "jsonl", "csv"])
def test_trackers_inspect_never_leaks_a_bare_query_passkey(
    runner: CliRunner, configure_qbit_backend, fmt: str
) -> None:
    """A `?<passkey>` tracker (no `=`) must not have its value echoed as
    a `query_keys` entry."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={TORRENT_A: [{"url": BARE_QUERY_URL, "status": 2}]},
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "inspect",
            "--tracker",
            "tracker.example",
            "--format",
            fmt,
        ],
    )

    assert BARE_QUERY_SECRET not in result.stdout
    assert BARE_QUERY_SECRET not in result.stderr


# --- trackers status --------------------------------------------------


@pytest.mark.parametrize("fmt", ["table", "json", "jsonl", "csv"])
def test_trackers_status_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, fmt: str
) -> None:
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(app, ["trackers", "status", "--format", fmt])

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


# --- torrents inspect ---------------------------------------------


@pytest.mark.parametrize("fmt", ["table", "json", "jsonl"])
def test_torrents_inspect_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, fmt: str
) -> None:
    """`torrents inspect --hash` never renders a raw tracker URL."""
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(
        app,
        ["torrents", "inspect", "--hash", TORRENT_A, "--format", fmt],
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


# --- mutation previews/confirmations/summaries ----------------------


def test_add_if_present_confirmation_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_interactive(monkeypatch)
    client = _client_with_secret_tracker(status=2)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "add-if-present",
            "--source",
            FULL_URL,
            "--target",
            FULL_URL,
            "--no-dry-run",
        ],
        input="n\n",
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


def test_remove_confirmation_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_interactive(monkeypatch)
    client = _client_with_secret_tracker(status=2)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "remove", "--tracker", FULL_URL, "--no-dry-run"],
        input="n\n",
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


def test_replace_confirmation_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_interactive(monkeypatch)
    client = _client_with_secret_tracker(status=2)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace",
            "--source",
            FULL_URL,
            "--target",
            "https://other.example/announce",
            "--no-dry-run",
        ],
        input="n\n",
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


def test_replace_ambiguous_source_refusal_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """Two torrents each carrying a distinct passkey under the same host
    is exactly what --source's host matching cannot safely pick one
    from -- the refusal must name neither secret, and must surface as a
    clean, actionable error rather than an internal one."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A, name="A"),
            make_torrent(hash=TORRENT_B, name="B"),
        ],
        trackers_by_hash={
            TORRENT_A: [
                {"url": f"https://tracker.example/announce/{SECRET_PASSKEY}"}
            ],
            TORRENT_B: [
                {"url": "https://tracker.example/announce/OTHER-SECRET-PASSKEY"}
            ],
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace",
            "--source",
            "tracker.example",
            "--target",
            "https://other.example/announce",
        ],
    )

    assert result.exit_code == ExitCode.ERROR
    assert "Internal error" not in result.stdout
    assert "Internal error" not in result.stderr
    assert "--source-index" in result.stdout + result.stderr
    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)
    assert "OTHER-SECRET-PASSKEY" not in result.stdout
    assert "OTHER-SECRET-PASSKEY" not in result.stderr


def test_mutation_verbose_summary_never_leaks_secrets(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _client_with_secret_tracker(status=2)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "remove", "--tracker", FULL_URL, "--verbose"],
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


# --- stderr / exception messages -----------------------------------


def test_print_error_sanitizes_embedded_urls(
    capsys: pytest.CaptureFixture[str],
) -> None:
    print_error(f"Failed to connect: {FULL_URL}")

    shown = capsys.readouterr().err
    assert "<redacted-url>" in shown
    _assert_no_secrets(shown)


def test_apply_failure_sanitizes_upstream_exception(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:

    class _ExplodingClient(FakeQbitClient):
        def torrents_add_trackers(self, *args, **kwargs):  # type: ignore[override]
            raise RuntimeError(f"connection error requesting {FULL_URL}")

    client = _ExplodingClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={TORRENT_A: [{"url": FULL_URL, "status": 2}]},
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "add-if-present",
            "--source",
            FULL_URL,
            "--target",
            "https://other.example/announce",
            "--no-dry-run",
            "--yes",
        ],
    )

    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


def test_config_error_sanitizes_embedded_userinfo(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A `QBIT_HOST`-shaped config error never echoes embedded credentials."""
    from qbit_ops.config import ConfigError

    configure_qbit_backend(
        config_error=ConfigError(
            "Invalid QBIT_HOST: https://admin:hunter2@localhost:8080"
        )
    )

    result = runner.invoke(app, ["trackers", "list"])

    assert "hunter2" not in result.stdout
    assert "hunter2" not in result.stderr


# --- progress descriptions ---------------------------------------------


def test_progress_descriptions_never_leak_secrets(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Progress bar/spinner text never embeds tracker data (it is always
    a static message, but this pins that down for every tracker read
    command)."""
    make_interactive(monkeypatch)
    configure_qbit_backend(client=_client_with_secret_tracker())

    for argv in (
        ["trackers", "list"],
        ["trackers", "status"],
        ["trackers", "inspect", "--tracker", "tracker.example"],
    ):
        result = runner.invoke(app, argv)
        _assert_no_secrets(result.stdout)
        _assert_no_secrets(result.stderr)


# --- backup diff ---------------------------------------------------------


def test_backup_diff_default_output_never_leaks_secrets(tmp_path) -> None:
    baseline = {
        "torrents": [
            {
                "hash": TORRENT_A,
                "name": "A",
                "normalized_trackers": [FULL_URL],
            }
        ],
        "tracker_usage": {FULL_URL: 1},
    }
    target = {
        "torrents": [
            {
                "hash": TORRENT_A,
                "name": "A",
                "normalized_trackers": [
                    "https://tracker.example/announce/OTHER"
                ],
            }
        ],
        "tracker_usage": {"https://tracker.example/announce/OTHER": 1},
    }
    report = diff_backup_exports(baseline, target)
    redacted = redact_backup_diff(report)

    _assert_no_secrets(json.dumps(redacted))


def test_backup_diff_cli_default_never_leaks_secrets(
    runner: CliRunner, tmp_path
) -> None:
    baseline_file = tmp_path / "baseline.json"
    target_file = tmp_path / "target.json"
    baseline_file.write_text(
        json.dumps(
            {
                "torrents": [
                    {
                        "hash": TORRENT_A,
                        "name": "A",
                        "normalized_trackers": [FULL_URL],
                    }
                ],
                "tracker_usage": {FULL_URL: 1},
            }
        )
    )
    target_file.write_text(
        json.dumps(
            {
                "torrents": [
                    {"hash": TORRENT_A, "name": "A", "normalized_trackers": []}
                ],
                "tracker_usage": {},
            }
        )
    )

    for fmt in ("table", "json", "jsonl"):
        result = runner.invoke(
            app,
            [
                "backup",
                "diff",
                str(baseline_file),
                str(target_file),
                "--format",
                fmt,
            ],
        )
        _assert_no_secrets(result.stdout)
        _assert_no_secrets(result.stderr)


def test_backup_diff_reveal_sensitive_shows_raw_values(
    runner: CliRunner, tmp_path
) -> None:
    """`--reveal-sensitive` is the documented, explicit opt-in to see raw
    tracker URLs in a diff -- confirms it actually does so, so the
    default-safe claim above is a real contrast, not a no-op flag."""
    baseline_file = tmp_path / "baseline.json"
    target_file = tmp_path / "target.json"
    baseline_file.write_text(
        json.dumps(
            {
                "torrents": [
                    {
                        "hash": TORRENT_A,
                        "name": "A",
                        "normalized_trackers": [FULL_URL],
                    }
                ],
                "tracker_usage": {FULL_URL: 1},
            }
        )
    )
    target_file.write_text(
        json.dumps(
            {
                "torrents": [
                    {"hash": TORRENT_A, "name": "A", "normalized_trackers": []}
                ],
                "tracker_usage": {},
            }
        )
    )

    result = runner.invoke(
        app,
        [
            "backup",
            "diff",
            str(baseline_file),
            str(target_file),
            "--format",
            "json",
            "--reveal-sensitive",
        ],
    )

    assert SECRET_PASSKEY in result.stdout


# --- export contract tests -------------------------------------------


def test_trackers_export_is_safe_by_default(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(app, ["trackers", "export", "--format", "json"])

    _assert_no_secrets(result.stdout)
    payload = json.loads(result.stdout)
    for torrent in payload["torrents"]:
        assert "trackers" not in torrent  # raw field removed entirely


def test_trackers_export_has_no_sensitive_opt_in_flag(
    runner: CliRunner,
) -> None:
    """There is no `--include-sensitive` escape hatch on `trackers
    export` -- the raw-export use case is served by `backup export`
    instead, so no such flag was added."""
    result = runner.invoke(app, ["trackers", "export", "--help"])

    assert "--include-sensitive" not in result.output
    assert "--reveal-sensitive" not in result.output


@pytest.mark.parametrize(
    "letters", ["a", "a1", "%3a", "a.", "a.b/", "a.b/,", "a.b/?", "passkey "]
)
def test_sanitize_tracker_text_takes_linear_time_on_a_long_run_of_letters(
    letters: str,
) -> None:
    """A long text with no space or address must not freeze the caller:
    a pattern that restarts from every letter takes quadratic time."""
    text = letters * (64_000 // len(letters))
    started = time.perf_counter()

    sanitize_tracker_text(text)

    assert time.perf_counter() - started < 3


def test_backup_export_is_the_sole_raw_export_and_is_opt_in_by_command(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """The one raw-URL export path is a distinct, clearly-named command
    (`backup export`), never the default of a read-only tracker command,
    and its own table summary never echoes raw values."""
    configure_qbit_backend(client=_client_with_secret_tracker())

    result = runner.invoke(app, ["backup", "export"])

    assert result.exit_code == 0
    _assert_no_secrets(result.stdout)


# --- replace-passkey: two keys, neither one ever written -------------

OLD_KEY = "UNMISTAKABLE-OLD-PASSKEY"
NEW_KEY = "UNMISTAKABLE-NEW-PASSKEY"
_BOTH_KEYS = f"{OLD_KEY}\n{NEW_KEY}\n"


def _client_holding_the_old_key(
    client_class: type[FakeQbitClient] = FakeQbitClient,
) -> FakeQbitClient:
    return client_class(
        torrents=[
            make_torrent(hash=TORRENT_A, name="A"),
            make_torrent(hash=TORRENT_B, name="B"),
        ],
        trackers_by_hash={
            TORRENT_A: [
                {
                    "url": f"https://t.example/announce/{OLD_KEY}",
                    "status": 2,
                }
            ],
            TORRENT_B: [
                {
                    "url": f"https://{OLD_KEY}.t.example/announce",
                    "status": 2,
                }
            ],
        },
    )


@pytest.mark.parametrize(
    ("options", "replaced", "removed"),
    [
        ([], "would replace URLs", "would remove URLs"),
        (["--no-dry-run", "--yes"], "replaced URLs", "removed URLs"),
    ],
    ids=["preview", "applied"],
)
def test_replace_passkey_shows_the_old_urls_it_removes(
    runner: CliRunner,
    configure_qbit_backend,
    options: list[str],
    replaced: str,
    removed: str,
) -> None:
    client = _client_holding_the_old_key()
    client.trackers_by_hash[TORRENT_A].append(
        {"url": f"https://t.example/announce/{NEW_KEY}", "status": 2}
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin", *options],
        input=f"{OLD_KEY}\n{NEW_KEY}\n",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    shown = " ".join(result.output.split())
    assert re.search(rf"{replaced}\W+1\b", shown), shown
    assert re.search(rf"{removed}\W+1\b", shown), shown
    _assert_no_key(result)
    if options:
        assert client.removed_trackers == [
            (TORRENT_A, [f"https://t.example/announce/{OLD_KEY}"])
        ]


def _client_holding(*keys: str) -> FakeQbitClient:
    """One torrent per key, each with that key in its announce path."""
    hashes = [f"{index:040x}" for index in range(len(keys))]
    return FakeQbitClient(
        torrents=[
            make_torrent(hash=torrent_hash, name="t") for torrent_hash in hashes
        ],
        trackers_by_hash={
            torrent_hash: [
                {"url": f"https://t.example/announce/{key}", "status": 2}
            ]
            for torrent_hash, key in zip(hashes, keys, strict=True)
        },
    )


@pytest.mark.parametrize(
    ("keys", "count"),
    [
        ([OLD_KEY], 0),
        ([OLD_KEY, f"x{OLD_KEY}"], 1),
        ([OLD_KEY, f"x{OLD_KEY}", OLD_KEY.lower(), f"%55{OLD_KEY[1:]}"], 3),
        ([OLD_KEY.lower()], 1),
        ([NEW_KEY, f"{OLD_KEY}_v2"], 1),
    ],
    ids=["exact", "glued", "audit-shapes", "other-case-only", "beside-new"],
)
def test_replace_passkey_counts_the_old_key_it_leaves_written_otherwise(
    runner: CliRunner,
    configure_qbit_backend,
    keys: list[str],
    count: int,
) -> None:
    configure_qbit_backend(client=_client_holding(*keys))

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin"],
        input=f"{OLD_KEY}\n{NEW_KEY}\n",
    )

    shown = " ".join(result.output.split())
    found = re.search(r"old key written otherwise\W+(\d+)", shown)
    assert (int(found.group(1)) if found else 0) == count, shown
    _assert_no_key(result)


@pytest.mark.parametrize(
    ("keys", "said"),
    [
        ([NEW_KEY, NEW_KEY], True),
        ([NEW_KEY, OLD_KEY], False),
        ([NEW_KEY, OLD_KEY.lower()], False),
    ],
    ids=["only-the-new-one", "both", "old-written-otherwise"],
)
def test_replace_passkey_says_when_no_url_holds_the_old_key(
    runner: CliRunner,
    configure_qbit_backend,
    keys: list[str],
    said: bool,
) -> None:
    configure_qbit_backend(client=_client_holding(*keys))

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin"],
        input=f"{OLD_KEY}\n{NEW_KEY}\n",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    shown = " ".join(result.output.split())
    assert ("swapped" in shown) is said, shown
    _assert_no_key(result)


def test_replace_passkey_interrupted_says_how_far_it_got(
    runner: CliRunner, configure_qbit_backend
) -> None:
    class _Interrupted(FakeQbitClient):
        def torrents_edit_tracker(
            self, torrent_hash: str, original_url: str, new_url: str
        ) -> None:
            if self.edited_trackers:
                raise KeyboardInterrupt
            super().torrents_edit_tracker(torrent_hash, original_url, new_url)

    client = _client_holding_the_old_key(_Interrupted)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin", "--no-dry-run"]
        + ["--yes"],
        input=f"{OLD_KEY}\n{NEW_KEY}\n",
    )

    assert result.exit_code == 130, result.output
    shown = " ".join(result.output.split())
    assert "1 of 2 torrent(s) were updated" in shown
    assert "same command again" in shown
    _assert_no_key(result)


def _assert_no_key(result: object) -> None:
    text = f"{result.output} {result.exception!r}".lower()  # type: ignore[attr-defined]
    for key in (OLD_KEY, NEW_KEY):
        assert key.lower() not in text, f"leaked a key in: {text!r}"


@pytest.mark.parametrize(
    "options",
    [[], ["--verbose"], ["--no-dry-run", "--yes", "--verbose"]],
    ids=["preview", "verbose", "applied"],
)
def test_replace_passkey_takes_both_keys_on_stdin_and_shows_neither(
    runner: CliRunner, configure_qbit_backend, options: list[str]
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin", *options],
        input=_BOTH_KEYS,
    )

    assert result.exit_code == 0, result.output
    assert "https://t.example/announce/<key>" in result.output
    assert "https://<key>.t.example/announce" in result.output
    assert len(client.edited_trackers) == (2 if "--yes" in options else 0)
    _assert_no_key(result)


def test_replace_passkey_asks_for_the_old_key_then_the_new_one(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)
    make_interactive(monkeypatch)
    asked: list[str] = []
    answers = iter([OLD_KEY, NEW_KEY])

    def _ask(label: str) -> str:
        asked.append(label)
        return next(answers)

    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", _ask)

    result = runner.invoke(app, ["trackers", "replace-passkey"])

    assert result.exit_code == 0, result.output
    assert asked == ["Old passkey", "New passkey"]
    assert "https://t.example/announce/<key>" in result.output
    _assert_no_key(result)


@pytest.mark.parametrize("interactive_output", [False, True])
def test_replace_passkey_never_prompts_without_a_terminal_input(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    interactive_output: bool,
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)
    if interactive_output:
        # stderr on a terminal, stdin still a pipe.
        monkeypatch.setattr(
            "qbit_ops.cli.rendering.is_interactive_terminal", lambda: True
        )

    def _never(label: str) -> str:
        raise AssertionError("prompted")

    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", _never)

    result = runner.invoke(
        app, ["trackers", "replace-passkey"], input=_BOTH_KEYS
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "--passkey-stdin" in result.output
    assert client.calls == []
    _assert_no_key(result)


@pytest.mark.parametrize(
    "typed",
    [
        "",
        f"{OLD_KEY}\n",
        OLD_KEY,
        f"\n{NEW_KEY}\n",
        f"{OLD_KEY}\n\n",
        f"{OLD_KEY}\n{OLD_KEY}\n",
        f"{OLD_KEY} \n{NEW_KEY}\n",
        f"{OLD_KEY}\n{NEW_KEY}/x\n",
        f"{OLD_KEY}\n{NEW_KEY}\x1b\n",
        f"shortkey\n{NEW_KEY}\n",
    ],
)
def test_replace_passkey_refuses_bad_keys_before_any_call(
    runner: CliRunner, configure_qbit_backend, typed: str
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "replace-passkey", "--passkey-stdin"], input=typed
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert client.calls == []
    _assert_no_key(result)


@pytest.mark.parametrize(
    ("template", "typed", "expected"),
    [
        (False, f"{OLD_KEY}\n{NEW_KEY}\nmy_user_name\n", "two lines"),
        (False, f"{OLD_KEY}\nmy_user_name\n{NEW_KEY}\n", "two lines"),
        (False, f"{OLD_KEY}\n{NEW_KEY}\n\nmy_user_name", "two lines"),
        (False, f"{OLD_KEY}\n{NEW_KEY}\n \n", "two lines"),
        (True, f"{OLD_KEY}\n{NEW_KEY}\n", "one line"),
        (True, f"{NEW_KEY}\nmy_user_name\n", "one line"),
        (True, f"{NEW_KEY}\n\n{OLD_KEY}", "one line"),
    ],
)
def test_replace_passkey_refuses_more_lines_than_it_reads(
    runner: CliRunner,
    configure_qbit_backend,
    template: bool,
    typed: str,
    expected: str,
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)
    arguments = ["--tracker", "https://t.example/announce/{passkey}"]

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin", "--no-dry-run"]
        + ["--yes"]
        + (arguments if template else []),
        input=typed,
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert client.calls == []
    message = " ".join(result.output.split())
    assert expected in message
    assert "head -n 1" in message
    assert "my_user_name" not in result.output
    _assert_no_key(result)


@pytest.mark.parametrize("trailing", ["", "\n", "\r\n\r\n"])
def test_replace_passkey_accepts_trailing_empty_lines(
    runner: CliRunner, configure_qbit_backend, trailing: str
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin"],
        input=f"{OLD_KEY}\n{NEW_KEY}\n{trailing}",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output


def test_replace_passkey_refuses_stdin_that_is_not_text(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_holding_the_old_key())

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin"],
        input=b"\xff\xfe\n\xff\n",
    )

    assert result.exit_code == ExitCode.ERROR, result.output


@pytest.mark.parametrize(
    "arguments",
    [
        [OLD_KEY],
        [OLD_KEY, NEW_KEY],
        [f"--passkey={NEW_KEY}"],
        [f"--old-passkey={OLD_KEY}"],
        [f"--passkey-stdin={NEW_KEY}"],
        ["--tracker", f"https://t.example/announce/{OLD_KEY}"],
        ["--tracker", f"https://t.example:{OLD_KEY}/{{passkey}}"],
    ],
)
def test_replace_passkey_never_echoes_a_key_given_as_an_argument(
    runner: CliRunner, configure_qbit_backend, arguments: list[str]
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "replace-passkey", *arguments], input=_BOTH_KEYS
    )

    refused_by_the_parser = arguments[0] != "--tracker"
    assert result.exit_code == (
        ExitCode.INVALID_USAGE if refused_by_the_parser else ExitCode.ERROR
    ), result.output
    assert client.calls == []
    _assert_no_key(result)


@pytest.mark.parametrize(
    "template",
    [
        "https://t.example/announce",
        "https://[t.example/{passkey}",
        "https://{passkey}.t.example/announce",
    ],
)
def test_replace_passkey_reports_a_malformed_template_as_usage(
    runner: CliRunner, configure_qbit_backend, template: str
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace-passkey",
            "--tracker",
            template,
            "--passkey-stdin",
        ],
        input=f"{NEW_KEY}\n",
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "Internal error" not in result.output
    assert client.calls == []
    _assert_no_key(result)


@pytest.mark.parametrize(
    "typed", ["a/b", "a?b", "a b", "a\x1bb", ".", "..", "a%2Fb", "a%b"]
)
def test_replace_passkey_template_refuses_a_key_that_would_break_the_url(
    runner: CliRunner, configure_qbit_backend, typed: str
) -> None:
    client = _client_holding_the_old_key()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace-passkey",
            "--tracker",
            "https://t.example/announce/{passkey}",
            "--passkey-stdin",
        ],
        input=f"{typed}\n",
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert client.calls == []


def test_replace_passkey_template_says_what_it_does_not_cover(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=TORRENT_A, name="A"),
                make_torrent(hash=TORRENT_B, name="B"),
            ],
            trackers_by_hash={
                TORRENT_A: [
                    {"url": f"https://t.example/announce/{OLD_KEY}"},
                ],
                TORRENT_B: [{"url": "http://t.example/x"}],
            },
        )
    )

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace-passkey",
            "--tracker",
            "https://t.example/announce/{passkey}",
            "--passkey-stdin",
        ],
        input=f"{NEW_KEY}\n",
    )

    assert result.exit_code == 0, result.output
    assert re.search(r"not covered\W+1\b", result.output), result.output
    _assert_no_key(result)


def test_replace_passkey_failure_mid_way_names_no_key(
    runner: CliRunner, configure_qbit_backend
) -> None:
    class _FailsOnSecond(FakeQbitClient):
        def torrents_edit_tracker(self, *args, **kwargs):  # type: ignore[override]
            if self.edited_trackers:
                raise RuntimeError(f"refused {OLD_KEY} then {NEW_KEY}")
            super().torrents_edit_tracker(*args, **kwargs)

    client = _client_holding_the_old_key(_FailsOnSecond)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "replace-passkey",
            "--passkey-stdin",
            "--no-dry-run",
            "--yes",
        ],
        input=_BOTH_KEYS,
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "1 of 2" in result.output
    _assert_no_key(result)


def test_replace_passkey_exits_no_match_when_no_url_holds_the_old_key(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_holding_the_old_key())

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin"],
        input=f"UNMISTAKABLE-ABSENT-PASSKEY\n{NEW_KEY}\n",
    )

    assert result.exit_code == ExitCode.NO_MATCH, result.output
    assert "UNMISTAKABLE-ABSENT-PASSKEY" not in result.output
