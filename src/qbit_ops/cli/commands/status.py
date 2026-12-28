"""Register the root-level `status` command."""

import contextlib
import io
import math
import threading
import time
from typing import Annotated, Any

import typer

from qbit_core.errors import QbitAuthenticationError
from qbit_core.features.status import (
    LIBRARY_REREAD_SECONDS,
    LibraryCache,
    StatusGlance,
    StatusSnapshot,
    UnreadableStatusError,
    build_unavailable_snapshot,
    collect_status_snapshot,
    collect_watched_status,
    read_status_glance,
    status_exit_code,
    watch_status,
)
from qbit_core.qbit.client import failure_text, is_qbit_error
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import OutputFormat, StatusFormat
from qbit_ops.cli.wording import in_instance_terms
from qbit_ops.config import (
    ConfigError,
    describe_config_error,
    selected_instances,
    take_ignored_connection_warning,
    with_password,
)

DEFAULT_STATUS_WATCH_INTERVAL_SECONDS = 5.0
# A bar runs this every few seconds and must not pile up.
BAR_REQUEST_TIMEOUT_SECONDS = 2.0
BAR_DEADLINE_SECONDS = 4.0
_BAR_FORMATS = (StatusFormat.bar, StatusFormat.waybar, StatusFormat.xbar)


def _classify_recoverable_qbit_failure(error: Exception):
    from qbit_ops.app_services import classify_recoverable_qbit_failure

    return classify_recoverable_qbit_failure(error)


def _collect_status_snapshot_safely() -> StatusSnapshot:
    """Collect a status snapshot, degrading to `unavailable` on failure.

    Only degrades for *recoverable* failures (`QbitAuthenticationError`,
    `QbitConnectionError`, `OSError`); any other exception is an
    unexpected programming error and is left to propagate rather than
    being silently relabelled as "unavailable" (see
    docs/ERRORS_AND_EXIT_CODES.md).
    """
    try:
        # A password command that fails reads as any configuration fault.
        config = with_password(error_boundary.load_qbit_config())
    except ConfigError as error:
        message = describe_config_error(error)
        rendering.print_error(error_boundary.about(message))
        return build_unavailable_snapshot(
            code="configuration_invalid",
            message=message,
        )

    host = config.host

    try:
        client = error_boundary.create_qbit_client(config=config)
        # The synced library alone carries the session's wasted total.
        snapshot, _ = collect_watched_status(client, host=host)
        return snapshot
    except Exception as error:
        failure = _classify_recoverable_qbit_failure(error)
        if failure is None:
            raise
        message = in_instance_terms(failure.message)
        rendering.print_error(error_boundary.about(message))
        return build_unavailable_snapshot(
            code=failure.code,
            message=message,
            host=host,
        )


class _WatchClient:
    """Cache the qBittorrent client across `status --watch` iterations,
    with the library read through it.

    Rebuilding it every cycle would re-pay the login handshake, the
    most expensive qBittorrent call, on every tick. Dropped on any
    recoverable failure so the next cycle reconnects with a fresh
    login instead of reusing a client whose session may have expired.
    A refused login (credentials, key, banned address) is kept and
    raised again without another login: retrying it every cycle would
    only add refused logins, and qBittorrent bans the address on them.
    """

    def __init__(self, host: str) -> None:
        self._client: Any | None = None
        self._refusal: QbitAuthenticationError | None = None
        self.library = LibraryCache()
        # The host of the configuration the client was last built from:
        # a reconnection reads it again, and it may name another instance.
        self.host = host

    def get(self) -> Any:
        if self._refusal is not None:
            # Without the frames of the earlier raises, which would pile up
            # on the stored object at every cycle.
            raise self._refusal.with_traceback(None)
        if self._client is None:
            config = error_boundary.load_qbit_config()
            self.host = config.host
            try:
                self._client = error_boundary.create_qbit_client(config=config)
            except QbitAuthenticationError as error:
                self._refusal = error
                raise
        return self._client

    def drop(self) -> None:
        self._client = None
        self.library = LibraryCache()


def _collect_status_snapshot_for_watch(
    cache: _WatchClient,
    *,
    list_alone: bool = False,
) -> StatusSnapshot:
    """Collect one snapshot for `status --watch`, from the torrent list
    when `list_alone`, else from the synced library.

    Unlike `_collect_status_snapshot_safely`, never prints to stderr:
    the unavailable snapshot's own health/alert already carries the
    failure, and repeating it would spam stderr on every retry. Any
    other exception is an unexpected programming error and is left to
    propagate so the watch loop stops instead of looping forever.
    """
    try:
        client = cache.get()
        if list_alone:
            return collect_status_snapshot(
                client, host=cache.host, with_disks=True
            )
        snapshot, cache.library = collect_watched_status(
            client, host=cache.host, cache=cache.library
        )
        return snapshot
    except Exception as error:
        failure = _classify_recoverable_qbit_failure(error)
        if failure is None:
            raise
        cache.drop()
        return build_unavailable_snapshot(
            code=failure.code,
            message=in_instance_terms(failure.message),
            host=cache.host,
        )


def _read_status_glance_or_none() -> StatusGlance | None:
    """`None` for whatever keeps the status from being read, silently: a
    bar shows one line, and it names no host and no cause."""
    try:
        config = error_boundary.load_qbit_config()
        client = error_boundary.create_qbit_client(
            config=config, request_timeout=BAR_REQUEST_TIMEOUT_SECONDS
        )
        return read_status_glance(client)
    except (ConfigError, UnreadableStatusError):
        return None
    except Exception as error:
        # A library error: an answer it could not read, such as a proxy
        # page. Anything else is a defect, a `TypeError` included.
        if not (
            is_qbit_error(error)
            or _classify_recoverable_qbit_failure(error) is not None
        ):
            raise
        return None


def _read_status_glance_in_time() -> StatusGlance | None:
    """`_read_status_glance_or_none` under one deadline: the library tries
    a silent server several times, each with its own timeout."""
    answers: list[StatusGlance | None] = []
    defects: list[Exception] = []

    def _read() -> None:
        try:
            answers.append(_read_status_glance_or_none())
        except Exception as error:
            defects.append(error)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    reader.join(BAR_DEADLINE_SECONDS)
    if defects:
        raise defects[0]
    return answers[0] if answers else None


def _run_status_watch(output_format: OutputFormat, interval: float) -> None:
    """Run `status --watch`: repeatedly collect, then render or serialize.

    Local invalid configuration is checked once, before the loop
    starts, and terminates immediately; temporary remote failures
    discovered *during* the loop instead produce an `unavailable`
    snapshot each time and the loop keeps retrying.
    """
    try:
        config = error_boundary.load_qbit_config()
    except ConfigError as error:
        error_boundary.fail_configuration(error)

    iteration = 0
    cache = _WatchClient(config.host)
    # From this interval on, every cycle would ask for the whole sync data
    # again: the torrent list is lighter and shows the same.
    list_alone = interval >= LIBRARY_REREAD_SECONDS

    def _collect() -> StatusSnapshot:
        return _collect_status_snapshot_for_watch(cache, list_alone=list_alone)

    try:
        if output_format is OutputFormat.table:
            with rendering.live_status_display() as update_display:

                def _emit_table(snapshot: StatusSnapshot) -> None:
                    nonlocal iteration
                    iteration += 1
                    update_display(
                        snapshot,
                        rendering.WatchRenderContext(
                            interval=interval, iteration=iteration
                        ),
                    )

                watch_status(
                    collect=_collect,
                    emit=_emit_table,
                    interval=interval,
                    sleep=time.sleep,
                    now=time.monotonic,
                )
        else:
            watch_status(
                collect=_collect,
                emit=rendering.emit_status_jsonl,
                interval=interval,
                sleep=time.sleep,
                now=time.monotonic,
            )
    except KeyboardInterrupt:
        raise typer.Exit(code=ExitCode.SUCCESS) from None
    except ConfigError as error:
        error_boundary.fail_configuration(error)
    except BrokenPipeError:
        raise  # The reader is gone: the command boundary ends it silently.
    except Exception as error:
        rendering.print_error(
            f"Unexpected error in status --watch: {failure_text(error)}"
        )
        raise typer.Exit(code=ExitCode.ERROR) from error


def register(app: typer.Typer) -> None:
    @app.command(
        **with_examples(
            "qbit-ops status", "qbit-ops status --watch --interval 10"
        )
    )
    @error_boundary.catch_internal_errors
    @fleet.reads_several
    def status(
        output_format: Annotated[
            StatusFormat,
            typer.Option(
                "--format",
                help=(
                    "Output format. bar, waybar and xbar print one short "
                    "status for a bar and exit 0 whatever the health, "
                    "offline included."
                ),
            ),
        ] = StatusFormat.table,
        quiet: Annotated[
            bool,
            typer.Option(
                "--quiet",
                help=(
                    "Suppress normal output; only the exit code reflects "
                    "health."
                ),
            ),
        ] = False,
        watch: Annotated[
            bool,
            typer.Option(
                "--watch",
                help="Repeatedly refresh the snapshot until interrupted.",
            ),
        ] = False,
        interval: Annotated[
            float | None,
            typer.Option(
                "--interval",
                help=(
                    "Seconds between refreshes with --watch "
                    f"(default: {DEFAULT_STATUS_WATCH_INTERVAL_SECONDS:g})."
                ),
            ),
        ] = None,
    ) -> None:
        """Show a bounded operational snapshot of the qBittorrent instance."""
        if selected_instances() and (watch or output_format in _BAR_FORMATS):
            error_boundary.fail_status_usage(
                "--watch and the bar formats read one instance: give "
                "--instance NAME."
            )
        if watch:
            if quiet:
                error_boundary.fail_status_usage(
                    "--quiet cannot be combined with --watch: a watch that "
                    "never prints anything has no meaningful output "
                    "contract."
                )
            if output_format not in (OutputFormat.table, OutputFormat.jsonl):
                error_boundary.fail_status_usage(
                    f"--format {output_format.value} is not supported with "
                    "--watch. Supported formats: jsonl, table."
                )

            resolved_interval = (
                interval
                if interval is not None
                else DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
            )
            if not (resolved_interval > 0) or math.isinf(resolved_interval):
                error_boundary.fail_status_usage(
                    "--interval must be a finite, positive number of "
                    "seconds."
                )

            _run_status_watch(OutputFormat(output_format), resolved_interval)
            return

        if interval is not None:
            error_boundary.fail_status_usage("--interval requires --watch.")

        if quiet and output_format != OutputFormat.table:
            error_boundary.fail_status_usage(
                "Use --quiet on its own; it already suppresses --format "
                "output."
            )

        if output_format in _BAR_FORMATS:
            # A bar's stderr stays empty: what the libraries log while the
            # status is read is dropped, and so is the warning about
            # configuration left unused. A defect is still raised.
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    glance = _read_status_glance_in_time()
            finally:
                take_ignored_connection_warning()
            # Exit 0 whatever the health: a bar hides or flags the output
            # of a command that fails.
            rendering.print_status_line(glance, output_format)
            return

        structured_format = OutputFormat(output_format)
        enabled = rendering.progress_enabled(
            output_format=structured_format,
            quiet=quiet,
            interactive=rendering.is_interactive_terminal(),
        )
        codes: list[int] = []

        def _read() -> StatusSnapshot:
            with rendering.transient_spinner(
                "Loading status...", enabled=enabled
            ):
                return _collect_status_snapshot_safely()

        def _show(snapshot: StatusSnapshot) -> None:
            if not quiet:
                rendering.render_status(snapshot, structured_format)
            invalid = any(
                a.code == "configuration_invalid" for a in snapshot.alerts
            )
            codes.append(
                StatusExitCode.INVALID_USAGE
                if invalid
                else status_exit_code(snapshot.health)
            )

        codes.append(
            fleet.report_each(structured_format, _read, _show, quiet=quiet)
        )
        exit_code = max(codes)
        raise typer.Exit(code=exit_code)
