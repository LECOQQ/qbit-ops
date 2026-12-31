"""Test `qbit-ops status --watch` at the CLI level.

Covers CLI-level validation, the table and JSONL watch renderers, and a
light regression check that one-shot `status` is unaffected. The pure
`watch_status()` loop itself (ordering, timing, drift, overlap,
recovery) is tested independently of Typer/Rich in `tests/test_status.py`.

Uses injected fakes throughout -- a fake `time.sleep` that raises
`KeyboardInterrupt` after N calls to end a watch loop deterministically,
and a fake qBittorrent client -- never a real wait or a real terminal.
"""

import json
import re
from typing import Any

import pytest
import qbittorrentapi
from typer.testing import CliRunner

import qbit_ops.cli.commands.status as status_module
import qbit_ops.cli.error_boundary as error_boundary
import qbit_ops.cli.rendering as rendering
from qbit_core.errors import QbitAuthenticationError
from qbit_core.features.status import LIBRARY_REREAD_SECONDS
from qbit_ops.cli.app import app
from qbit_ops.cli.commands.status import DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from tests.support import (
    MALFORMED_DELTAS,
    FakeQbitClient,
    MalformedDeltaClient,
    make_config,
    make_torrent,
)

ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def _install_backend(
    monkeypatch: pytest.MonkeyPatch, client: FakeQbitClient
) -> None:
    monkeypatch.setattr(
        error_boundary, "load_qbit_config", lambda: make_config()
    )
    monkeypatch.setattr(
        error_boundary, "create_qbit_client", lambda config: client
    )


def _stop_after_n_sleeps(
    monkeypatch: pytest.MonkeyPatch, n: int
) -> list[float]:
    """Make `time.sleep` raise KeyboardInterrupt after `n` calls.

    Returns the list of requested sleep durations for inspection.
    """
    delays: list[float] = []

    def _fake_sleep(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) >= n:
            raise KeyboardInterrupt

    monkeypatch.setattr(status_module.time, "sleep", _fake_sleep)
    return delays


def _capture_watch_kwargs(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace `watch_status` with a spy that records kwargs and stops.

    Lets validation/interval-resolution tests assert on exactly what was
    passed to the loop without needing to simulate any iterations.
    """
    captured: dict = {}

    def _fake_watch_status(**kwargs: object) -> None:
        captured.update(kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(status_module, "watch_status", _fake_watch_status)
    return captured


def _make_client() -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, state="uploading")],
    )


# --- Validation --------------------------------------------------------


def test_watch_defaults_to_the_documented_positive_interval(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    captured = _capture_watch_kwargs(monkeypatch)

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == ExitCode.SUCCESS
    assert captured["interval"] == DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
    assert DEFAULT_STATUS_WATCH_INTERVAL_SECONDS > 0


@pytest.mark.parametrize("bad_interval", ["0", "-1", "nan", "inf", "-inf"])
def test_invalid_interval_values_are_rejected_before_any_api_call(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    bad_interval: str,
) -> None:
    client = _make_client()
    _install_backend(monkeypatch, client)

    result = runner.invoke(
        app, ["status", "--watch", "--interval", bad_interval]
    )

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert client.calls == []


@pytest.mark.parametrize("output_format", ["json", "csv"])
def test_watch_rejects_unsupported_formats_before_any_api_call(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
) -> None:
    client = _make_client()
    _install_backend(monkeypatch, client)

    result = runner.invoke(
        app, ["status", "--watch", "--format", output_format]
    )

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert client.calls == []


def test_watch_rejects_quiet_before_any_api_call(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _make_client()
    _install_backend(monkeypatch, client)

    result = runner.invoke(app, ["status", "--watch", "--quiet"])

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert client.calls == []


def test_interval_without_watch_is_rejected(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _make_client()
    _install_backend(monkeypatch, client)

    result = runner.invoke(app, ["status", "--interval", "3"])

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert client.calls == []


# --- Table watch ---------------------------------------------------------


def test_table_watch_creates_exactly_one_live_display(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 3)

    enter_count = 0
    real_live_status_display = rendering.live_status_display

    def _spying_live_status_display():
        nonlocal enter_count
        cm = real_live_status_display()

        class _Wrapper:
            def __enter__(self):
                nonlocal enter_count
                enter_count += 1
                return cm.__enter__()

            def __exit__(self, *exc_info):
                return cm.__exit__(*exc_info)

        return _Wrapper()

    monkeypatch.setattr(
        rendering, "live_status_display", _spying_live_status_display
    )

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == ExitCode.SUCCESS
    assert enter_count == 1


def test_table_watch_updates_the_display_instead_of_appending(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 3)

    update_calls = []
    real_live_status_display = rendering.live_status_display

    def _spying_live_status_display():
        with real_live_status_display() as update:

            def _spying_update(snapshot, watch):
                update_calls.append(watch.iteration)
                update(snapshot, watch)

            yield _spying_update

    from contextlib import contextmanager

    monkeypatch.setattr(
        rendering,
        "live_status_display",
        contextmanager(_spying_live_status_display),
    )

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == ExitCode.SUCCESS
    assert update_calls == sorted(update_calls)
    assert len(update_calls) >= 3
    assert update_calls == list(range(1, len(update_calls) + 1))


def test_table_watch_names_a_lost_connection_in_its_display(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_qbit_backend(
        client_error=QbitAuthenticationError("Login refused.")
    )
    _stop_after_n_sleeps(monkeypatch, 1)

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "Login refused." in result.stdout
    assert result.stderr == ""


def test_table_watch_never_uses_transient_spinner_or_progress(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 2)

    def _fail_if_called(*_args: object, **_kwargs: object):
        raise AssertionError("transient progress helper must not be used")

    monkeypatch.setattr(rendering, "transient_spinner", _fail_if_called)
    monkeypatch.setattr(rendering, "transient_progress", _fail_if_called)

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == ExitCode.SUCCESS


def test_table_watch_interruption_emits_no_traceback_and_exits_zero(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 2)

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == 0
    assert result.exception is None
    assert "Traceback" not in result.output


def test_table_watch_interruption_during_collection_closes_cleanly(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    class _InterruptingClient(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> Any:
            if self.sync_maindata_calls >= 1:
                raise KeyboardInterrupt
            return super().sync_maindata(rid)

    client = _InterruptingClient(torrents=[make_torrent(hash="a" * 40)])
    _install_backend(monkeypatch, client)
    # The interrupt happens during collect(), not sleep() -- but the first
    # iteration still completes and sleeps once before the second collect
    # raises, so sleep must be faked too, or this test would really wait
    # out the default 5s interval.
    slept: list[float] = []

    def _bounded_sleep(seconds: float) -> None:
        slept.append(seconds)
        assert len(slept) < 10, "the collection never interrupted the watch"

    monkeypatch.setattr(status_module.time, "sleep", _bounded_sleep)

    result = runner.invoke(app, ["status", "--watch"])

    assert result.exit_code == 0
    assert result.exception is None
    assert "Traceback" not in result.output


@pytest.mark.parametrize("output_format", ["table", "jsonl"])
def test_a_defect_during_a_watch_is_an_internal_error(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, output_format: str
) -> None:
    _install_backend(monkeypatch, _make_client())

    def _defect(**_: object) -> None:
        raise TypeError("a defect")

    monkeypatch.setattr(status_module, "watch_status", _defect)

    result = runner.invoke(
        app, ["status", "--watch", "--format", output_format]
    )

    assert result.exit_code == ExitCode.INTERNAL
    assert "Internal error: TypeError" in result.stderr


# --- JSONL watch -----------------------------------------------------------


def test_jsonl_watch_emits_one_valid_object_per_line(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert result.exit_code == 0
    lines = [line for line in result.stdout.splitlines() if line]
    assert len(lines) == 3
    for line in lines:
        payload = json.loads(line)
        assert payload["schema_version"] == "1"


def test_watch_follows_changes_without_reading_the_library_again(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, state="downloading"),
            make_torrent(hash="b" * 40, state="downloading"),
        ]
    )
    _install_backend(monkeypatch, client)
    sleeps = 0

    def _sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps == 1:
            client.torrents = [
                make_torrent(hash="b" * 40, state="stalledDL"),
            ]
        if sleeps == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(status_module.time, "sleep", _sleep)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    counts = [
        json.loads(line)["transfers"]
        for line in result.stdout.splitlines()
        if line
    ]
    assert [(c["total"], c["stalled"]) for c in counts] == [
        (2, 0),
        (1, 1),
        (1, 1),
    ]
    assert client.torrents_info_calls == 0


@pytest.mark.parametrize(
    ("interval", "read"),
    [
        (LIBRARY_REREAD_SECONDS - 0.1, "sync_maindata"),
        (LIBRARY_REREAD_SECONDS, "torrents_info"),
    ],
)
def test_watch_reads_the_list_alone_from_the_reread_interval(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    interval: float,
    read: str,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, state="downloading")]
    )
    _install_backend(monkeypatch, client)
    _stop_after_n_sleeps(monkeypatch, 2)

    result = runner.invoke(
        app,
        ["status", "--watch", "--format", "jsonl", "--interval", f"{interval}"],
    )

    reads = [
        name
        for name, _, _ in client.calls
        if name in ("sync_maindata", "torrents_info")
    ]
    assert reads == [read, read]
    assert result.exit_code == ExitCode.SUCCESS
    one_shot = runner.invoke(app, ["status", "--format", "jsonl"])
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    expected = json.loads(one_shot.stdout)
    for line in (*lines, expected):
        del line["generated_at"]
    assert expected["transfers"]["total"] == 1
    # The torrent list carries no session total: unknown there, never 0.
    session = expected.pop("session")
    assert session == {"total_wasted_session": 0}
    listed = read == "torrents_info"
    for line in lines:
        assert line.pop("session") == (
            {"total_wasted_session": None} if listed else session
        )
    assert lines == [expected, expected]


@pytest.mark.parametrize("malform_full", [False, True])
@pytest.mark.parametrize(
    "malformed", MALFORMED_DELTAS.values(), ids=MALFORMED_DELTAS.keys()
)
def test_watch_reads_the_library_over_a_malformed_delta(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    malformed: dict[str, Any],
    malform_full: bool,
) -> None:
    client = MalformedDeltaClient(
        malformed=malformed,
        malform_full=malform_full,
        torrents=[make_torrent(hash="a" * 40, state="downloading")],
    )
    _install_backend(monkeypatch, client)
    sleeps = 0

    def _sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        client.torrents = [make_torrent(hash="a" * 40, state="stalledDL")]
        if sleeps == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(status_module.time, "sleep", _sleep)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    counts = [
        json.loads(line)["transfers"]
        for line in result.stdout.splitlines()
        if line
    ]
    assert [(c["total"], c["stalled"]) for c in counts] == [(1, 0), (1, 1)]
    assert client.torrents_info_calls == (2 if malform_full else 1)


def test_emit_status_jsonl_flushes_stdout_after_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercised directly (not through `CliRunner`, which swaps `sys.stdout` for
    its own capture buffer during `invoke()` -- a patch applied before that swap
    would silently target the wrong object).
    """
    from qbit_core.features.status import build_unavailable_snapshot

    events: list[str] = []

    class _FakeStdout:
        def write(self, text: str) -> int:
            events.append(f"write:{text!r}")
            return len(text)

        def flush(self) -> None:
            events.append("flush")

    monkeypatch.setattr(rendering.sys, "stdout", _FakeStdout())

    snapshot = build_unavailable_snapshot(code="x", message="y")
    rendering.emit_status_jsonl(snapshot)

    assert "flush" in events
    assert events.index("flush") > events.index(
        next(event for event in events if event.startswith("write"))
    )


def test_jsonl_watch_keeps_stderr_empty_on_successful_iterations(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert result.exit_code == 0
    assert result.stderr == ""


def test_jsonl_watch_output_contains_no_ansi_escape_sequences(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


def test_jsonl_watch_interrupted_output_ends_after_a_complete_line(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())
    _stop_after_n_sleeps(monkeypatch, 4)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert result.exit_code == 0
    raw = result.stdout
    assert raw.endswith("\n")
    for line in raw.splitlines():
        json.loads(line)  # raises if any line is incomplete/invalid


# --- Client reuse across iterations ---------------------------------------


def test_watch_builds_the_client_once_across_iterations(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every iteration used to call `create_qbit_client()` -- and so
    log in -- again: 720 logins per hour at the default 5s interval.
    """
    client = _make_client()
    monkeypatch.setattr(
        error_boundary, "load_qbit_config", lambda: make_config()
    )
    build_calls = 0

    def _factory(config: Any) -> FakeQbitClient:
        nonlocal build_calls
        build_calls += 1
        return client

    monkeypatch.setattr(error_boundary, "create_qbit_client", _factory)
    _stop_after_n_sleeps(monkeypatch, 4)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert result.exit_code == 0
    assert build_calls == 1, "one login must serve every watch iteration"


def test_watch_reconnects_once_after_a_dropped_session(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cached client can outlive its qBittorrent session. The iteration
    that hits the expired session degrades to `unavailable` like any
    other recoverable failure; the next iteration reconnects instead of
    reusing the broken client forever.
    """
    from qbit_core.errors import QbitAuthenticationError

    class _ExpiringClient(FakeQbitClient):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            self._calls = 0

        def sync_maindata(self, rid: str | int = 0) -> Any:
            self._calls += 1
            if self._calls == 2:
                raise QbitAuthenticationError("session expired")
            return super().sync_maindata(rid)

    client = _ExpiringClient(torrents=[make_torrent(hash="a" * 40)])
    monkeypatch.setattr(
        error_boundary, "load_qbit_config", lambda: make_config()
    )
    build_calls = 0

    def _factory(config: Any) -> _ExpiringClient:
        nonlocal build_calls
        build_calls += 1
        return client

    monkeypatch.setattr(error_boundary, "create_qbit_client", _factory)
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    assert result.exit_code == 0
    assert build_calls == 2, "exactly one relogin after the drop"
    rids = [
        kwargs["rid"]
        for name, _, kwargs in client.calls
        if name == "sync_maindata"
    ]
    assert rids == [0, 0], "the kept library is dropped too"


@pytest.mark.parametrize("interval", [5.0, LIBRARY_REREAD_SECONDS])
def test_watch_keeps_its_session_over_a_failed_free_space_read(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    interval: float,
) -> None:
    client = _make_client()
    client.api_version = "2.15.2"
    client.free_space_at = {"/data": qbittorrentapi.Conflict409Error()}
    monkeypatch.setattr(
        error_boundary, "load_qbit_config", lambda: make_config()
    )
    build_calls = 0

    def _factory(config: Any) -> FakeQbitClient:
        nonlocal build_calls
        build_calls += 1
        return client

    monkeypatch.setattr(error_boundary, "create_qbit_client", _factory)
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(
        app,
        ["status", "--watch", "--format", "jsonl", "--interval", str(interval)],
    )

    seen = [
        (line["connection"]["connected"], line["transfers"]["total"])
        for line in map(json.loads, result.stdout.splitlines())
    ]
    assert seen == [(True, 1)] * 3
    assert build_calls == 1


@pytest.mark.parametrize("second_login_fails", [False, True])
def test_watch_names_the_instance_it_reconnected_to(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    second_login_fails: bool,
) -> None:
    """The configuration changes while the connection is lost: what comes
    next carries the name of the instance it was asked of."""
    first, second = "http://first.example:8080", "http://second.example:8080"
    configured = first

    class _LostClient(FakeQbitClient):
        def sync_maindata(self, rid: str | int = 0) -> Any:
            nonlocal configured
            if configured == first and rid:
                configured = second
                raise OSError("connection lost")
            return super().sync_maindata(rid)

    def _factory(config: Any) -> FakeQbitClient:
        if config.host == second:
            if second_login_fails:
                raise OSError("no answer")
            return FakeQbitClient(torrents=[make_torrent(hash="b" * 40)])
        return _LostClient(
            torrents=[
                make_torrent(hash="a" * 40),
                make_torrent(hash="c" * 40),
            ]
        )

    monkeypatch.setattr(
        error_boundary,
        "load_qbit_config",
        lambda: make_config(host=configured),
    )
    # The real factory runs: a second read of its own would reach another
    # instance than the one named.
    monkeypatch.setattr(
        "qbit_ops.app_services.load_qbit_config",
        lambda: make_config(host="http://unnamed.example:8080"),
    )
    monkeypatch.setattr("qbit_ops.app_services._create_qbit_client", _factory)
    _stop_after_n_sleeps(monkeypatch, 3)

    result = runner.invoke(app, ["status", "--watch", "--format", "jsonl"])

    seen = [
        (line["connection"]["host"], line["transfers"]["total"])
        for line in map(json.loads, result.stdout.splitlines())
    ]
    third = None if second_login_fails else 1
    assert seen == [(first, 2), (first, None), (second, third)]


# --- Regression: one-shot status is unaffected------------------------


def test_one_shot_status_table_is_unaffected_by_watch_support(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert "qbit-ops" in result.stdout
    assert "watching" not in result.stdout


def test_one_shot_status_json_is_unaffected_by_watch_support(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _make_client())

    result = runner.invoke(app, ["status", "--format", "json"])

    assert result.exit_code == StatusExitCode.HEALTHY
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "1"


def test_one_shot_status_quiet_is_unaffected_by_watch_support(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert result.stdout == ""
