"""Expose the bounded read-only tools over MCP, on stdio.

The only module in the repository allowed to import the MCP SDK, which
`tests/test_layering.py` (R7) enforces the way it already does for
Textual. `qbit_ops.mcp.tools` deliberately does not import it: the
bounded views stay testable, and usable, without the protocol.

Personal spike. Read-only by construction -- there is no mutating tool
to forget to guard, because none is registered.
"""

from __future__ import annotations

import asyncio
import logging
import re
import signal
import sys
import threading
from collections.abc import Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult

from qbit_core.config import (
    ANY_CREDENTIALS,
    HOST_VARIABLE,
    PASSWORD_COMMAND_VARIABLE,
)
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitConnectionError,
    RefusalCode,
)
from qbit_core.features.torrents import build_torrent_filter
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.shared.selection import STATE_FILTER_VALUES
from qbit_ops import __version__
from qbit_ops.mcp import tools


class _Server(MCPServer):
    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        # The SDK drops an argument a tool does not declare: a filter
        # dropped that way answers for the whole library.
        for tool in await self.list_tools():
            if tool.name != name:
                continue
            accepted = tool.input_schema.get("properties", {})
            if arguments.keys() - accepted.keys():
                # Names the caller sent are its data: none is repeated.
                takes = (
                    f"only takes {', '.join(accepted)}"
                    if accepted
                    else "takes no argument"
                )
                raise ToolError(
                    f"{name} {takes}. Another argument is refused, never "
                    "ignored."
                )
        return await super().call_tool(name, arguments, context)


server = _Server(
    name="qbit-ops",
    instructions=(
        "Read-only, bounded access to a qBittorrent library. Start with "
        "library_summary, narrow with find_torrents, then inspect or "
        "explain a single torrent by hash. Results are capped server-side: "
        "a large library is explored by drilling down, never by listing "
        "it whole."
    ),
    version=__version__,
)

# Derived, never copied: a state token the classifier could not produce
# would tell the model an argument exists when it does not, and
# `matched: 0` reads as "there are none" rather than "the argument was
# wrong".
_STATE_GROUPS = ", ".join(sorted(STATE_FILTER_VALUES))

_FIND_TORRENTS_DESCRIPTION = (
    "Find torrents by state group, category and/or name fragment.\n\n"
    f"`state_group` is one of qbit-ops's canonical groups ({_STATE_GROUPS}). "
    "A stopped torrent is in `stopped`, never in `downloading` or "
    "`seeding`. `category` "
    "matches exactly, and is the axis the operator defines himself -- "
    "often what separates two torrents that look identical. Results are "
    "capped server-side; `matched` tells you how many exist beyond what "
    "was returned, and `next_offset` is where to resume -- `null` once "
    "you have seen everything."
)


_INFOHASH = re.compile(r"[0-9a-fA-F]{40}")

_client_lock = threading.Lock()
_cached_client: Any | None = None
# A refused login is final for this process: every later call answers it
# without sending anything, since qBittorrent bans an address that insists.
_refused_login: QbitAuthenticationError | None = None


def _client() -> Any:
    """The one qBittorrent client for this server process, built lazily
    and reused across every tool call.

    Logging in is qBittorrent's most expensive call -- it derives the
    configured password with PBKDF2 on every attempt (measured: ~74ms
    median, versus ~2-11ms to reuse an existing session), so a fresh
    client per tool call would pay that cost on every one of them.
    Imported lazily so the module can be loaded -- and
    its tools listed -- without credentials present. Goes through
    `app_services`, not `qbit_ops.cli`: the CLI is a surface like this
    one, not a layer beneath it, and `tests/test_cli_architecture.py`
    enforces that.
    """
    global _cached_client, _refused_login
    with _client_lock:
        if _refused_login is not None:
            raise _refused_login.with_traceback(None)
        if _cached_client is None:
            from qbit_core.features.trackers import (
                make_control_characters_visible,
            )
            from qbit_ops.app_services import create_qbit_client
            from qbit_ops.config import take_ignored_connection_warning

            try:
                _cached_client = create_qbit_client()
            except QbitAuthenticationError as error:
                _refused_login = error
                raise
            finally:
                # stdout carries the protocol: a warning goes to stderr.
                warning = take_ignored_connection_warning()
                if warning:
                    # A directory name can carry control characters.
                    shown = make_control_characters_visible(warning)
                    print(f"qbit-ops: {shown}", file=sys.stderr)
        return _cached_client


def _drop_client() -> None:
    """Force the next `_client()` call to log in again.

    A cached client can outlive its qBittorrent session (an idle
    timeout, a restart of the instance). `_call` clears the cache on
    any recoverable failure so its retry gets a fresh login instead of
    repeating the same broken session.
    """
    global _cached_client
    with _client_lock:
        _cached_client = None


def _call(tool: Callable[..., Any], **kwargs: Any) -> Any:
    """Run one tool body against the cached client, retrying once after
    a dropped session.

    Every `@server.tool()` wrapper goes through this instead of calling
    `tools.<fn>` directly, so the retry-on-expiry policy lives in
    exactly one place. A second failure of the same kind is a real
    outage, not an expired session, and propagates. A refused login
    (credentials, key, banned address) and an unusable configuration
    propagate at once: another attempt changes neither.
    """
    global _refused_login
    from qbit_core.qbit.client import is_unreadable_answer
    from qbit_ops.app_services import classify_recoverable_qbit_failure

    for last_attempt in (False, True):
        try:
            return tool(_client(), **kwargs)
        except QbitAuthenticationError as error:
            _refused_login = error
            raise
        except Exception as error:
            failure = classify_recoverable_qbit_failure(error)
            if (
                last_attempt
                or failure is None
                or failure.code == "configuration_invalid"
                # It was answered: a second login would change nothing.
                or is_unreadable_answer(error)
            ):
                raise
            _drop_client()


def _answer(tool: Callable[..., Any], **kwargs: Any) -> Any:
    """`_call`, turning an expected failure into a reason the caller reads.

    The SDK answers any other exception with the tool name alone, so a
    programming error stays internal.
    """
    from qbit_ops.app_services import classify_recoverable_qbit_failure
    from qbit_ops.config import (
        ConfigError,
        PasswordCommandError,
        describe_config_error,
    )

    try:
        return _call(tool, **kwargs)
    except PasswordCommandError:
        # The command is not run again in this process. Its program and its
        # file are local paths too.
        reason = describe_config_error(
            ConfigError(
                f"{PASSWORD_COMMAND_VARIABLE} gave no password, and this "
                "server does not run it again. Once the password manager "
                "answers, restart this server. On the machine that runs it, "
                "'qbit-ops doctor' says what failed."
            )
        )
    except ConfigError:
        # The text of the error holds local paths, which stay on the machine.
        reason = describe_config_error(
            ConfigError(
                "the qbit-ops configuration is missing or cannot be used. It "
                f"takes {HOST_VARIABLE} and {ANY_CREDENTIALS}. On the machine "
                "that runs this server, 'qbit-ops doctor' says what is wrong "
                "and 'qbit-ops init' writes the configuration."
            )
        )
    except Exception as error:
        failure = classify_recoverable_qbit_failure(error)
        if failure is None:
            raise
        reason = failure.message
        # The library words its own errors and may copy the address in them.
        if failure.code == "qbittorrent_unavailable" and not isinstance(
            error, QbitConnectionError
        ):
            reason = "The request to qBittorrent failed."
    raise ToolError(sanitize_tracker_text(reason)) from None


def _check_filters(
    state_group: str | None,
    category: str | None,
    name_contains: str | None = None,
) -> None:
    """Refuse a filter that cannot be built, before any call."""
    try:
        build_torrent_filter(
            categories=() if category is None else [category],
            states=[state_group] if state_group else (),
            name_contains=() if name_contains is None else [name_contains],
        )
    except ValueError as error:
        raise ToolError(sanitize_tracker_text(_in_tool_terms(error))) from None


def _in_tool_terms(error: ValueError) -> str:
    """Word a refused filter with the parameter the client has."""
    if (
        isinstance(error, InvalidInputError)
        and error.code is RefusalCode.UNKNOWN_STATE
    ):
        return (
            f"Unknown state_group value '{error.details['value']}'. "
            f"Supported values: {error.details['supported']}."
        )
    if (
        isinstance(error, InvalidInputError)
        and error.code is RefusalCode.BLANK_TEXT
    ):
        parameter = str(error.details["criterion"]).replace("-", "_")
        return f"The {parameter} parameter was given an empty text."
    return str(error)


def _one_torrent(tool: Callable[..., Any], torrent_hash: str) -> Any:
    """The answer about one torrent, or why there is none."""
    if not _INFOHASH.fullmatch(torrent_hash.strip()):
        raise ToolError(
            "Malformed torrent hash: give the full infohash, "
            "40 hexadecimal characters."
        )
    found = _answer(tool, torrent_hash=torrent_hash)
    if found is None:
        raise ToolError("Torrent not found: no torrent has this hash.")
    return found


@server.tool()
def library_summary() -> dict[str, Any]:
    """Counts, health and alerts for the whole library. Fixed size.

    In by_state, completed is not a find_torrents state_group. seeding
    and downloading also count stopped torrents, which the find_torrents
    state_group of the same name leaves to stopped.
    """
    return _answer(tools.library_summary)


@server.tool(description=_FIND_TORRENTS_DESCRIPTION)
def find_torrents(
    state_group: str | None = None,
    category: str | None = None,
    name_contains: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    _check_filters(state_group, category, name_contains)
    return _answer(
        tools.find_torrents,
        state_group=state_group,
        category=category,
        name_contains=name_contains,
        limit=limit,
        offset=offset,
    )


@server.tool()
def aggregate_stats(
    state_group: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """Totals over a selection: sizes, transfer, ratio, seeding time.

    Use this instead of adding up fields from `find_torrents` yourself.
    Same filters, fixed-size answer whatever the selection.
    """
    _check_filters(state_group, category)
    return _answer(
        tools.aggregate_stats, state_group=state_group, category=category
    )


@server.tool()
def inspect_torrent(torrent_hash: str) -> dict[str, Any] | None:
    """One torrent's state, sizes, rates, limits and tags, by full infohash.

    Server folders and swarm details are not returned.
    """
    return _one_torrent(tools.inspect_torrent, torrent_hash)


@server.tool()
def explain_torrent(torrent_hash: str) -> dict[str, Any] | None:
    """Why this torrent is in its current state, with evidence.

    Uses qbit-ops's own diagnostic rules, so the answer matches what
    `qbit-ops explain torrent` would say.
    """
    return _one_torrent(tools.explain, torrent_hash)


def quiet_http_logs() -> None:
    """Keep the HTTP library from copying addresses and headers to the log."""
    logging.getLogger("urllib3").setLevel(logging.ERROR)


def _stop_password_commands_on_sigterm() -> None:
    """A signal runs no `atexit`: kill the command waited for, then end as
    the signal would have. A `SIGTERM` already ignored or handled stays so."""
    # Only the main thread may set a handler.
    if threading.current_thread() is not threading.main_thread():
        return
    if signal.getsignal(signal.SIGTERM) != signal.SIG_DFL:
        return
    from qbit_ops.config import stop_password_commands

    def stop(signum: int, _: object) -> None:
        # A second one would run over this one and wait for its lock.
        signal.signal(signum, signal.SIG_IGN)
        stop_password_commands()
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)

    signal.signal(signal.SIGTERM, stop)


def main() -> None:
    """Run the server on stdio -- the transport an MCP host launches."""
    quiet_http_logs()
    _stop_password_commands_on_sigterm()
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
