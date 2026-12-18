"""Construct and authenticate the one qBittorrent client this project builds."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import qbittorrentapi
from requests import RequestException, Session
from requests.models import PreparedRequest, Response

from qbit_core.config import QbitConfig
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)

__all__ = [
    "create_qbit_client",
    "is_qbit_error",
]

_BANNED_MESSAGE = (
    "qBittorrent refused the login: this IP address is banned after too "
    "many refused logins. The ban is lifted after the duration set in "
    "qBittorrent (one hour by default) or when qBittorrent restarts. "
    "Correct QBIT_USER and QBIT_PASSWORD before trying again."
)


def create_qbit_client(
    config: QbitConfig, *, request_timeout: float | None = None
) -> Any:
    """Create and authenticate a qBittorrent API client from `config`.

    Never prints or exits: raises `QbitAuthenticationError`/
    `QbitConnectionError` for the caller. No `.env`/environment
    knowledge -- callers resolve a `QbitConfig` first.

    `request_timeout` (seconds, applied to every request including the
    login) keeps a frozen qBittorrent from blocking a long-running
    consumer; `None` keeps the library default (no timeout).

    The https-to-http redirect guard is a response hook set here; a caller
    that passes its own `requests_args={"hooks": ...}` to a request
    replaces it, by its own choice.
    """
    requests_args: dict[str, Any] = {
        "hooks": {"response": [_refuse_downgrade_redirect]}
    }
    if request_timeout is not None:
        if request_timeout <= 0:
            raise InvalidInputError(
                "request_timeout must be greater than 0 seconds."
            )
        requests_args["timeout"] = request_timeout
    extra: dict[str, Any] = {"REQUESTS_ARGS": requests_args}
    if config.host.lower().startswith("https://"):
        # Left alone, the library retries a failed HTTPS handshake over
        # HTTP, so the login could go in clear text to whatever answers
        # HTTP on that port. Other hosts keep the library's detection,
        # which can only move them from HTTP to HTTPS.
        extra["FORCE_SCHEME_FROM_HOST"] = True
    client = qbittorrentapi.Client(
        host=config.host,
        username=config.username,
        password=config.password,
        **extra,
    )

    try:
        client.auth_log_in()
    except Exception as error:
        if isinstance(error, _DowngradeRedirectRefused):
            raise QbitConnectionError(str(error)) from error
        if isinstance(error, qbittorrentapi.HTTP403Error):
            # What qBittorrent answers a login with once it has banned the
            # address. Its text and the library's cause stay out: neither
            # is ours to print.
            raise QbitBannedError(_BANNED_MESSAGE) from None
        if isinstance(error, qbittorrentapi.LoginFailed):
            raise QbitAuthenticationError(
                "Authentication to qBittorrent failed. Check QBIT_USER and "
                "QBIT_PASSWORD."
            ) from error
        if isinstance(error, qbittorrentapi.APIConnectionError):
            shown = _without_credentials(config.host)
            raise QbitConnectionError(
                f"Unable to connect to qBittorrent at {shown}."
            ) from error

        raise QbitConnectionError(
            f"Unable to initialize qBittorrent client: {error}"
        ) from error

    return client


class _DowngradeRedirectRefused(qbittorrentapi.APIConnectionError):
    """An `https://` answer redirected the request to plain `http://`.

    An `APIError`, so the library raises it at once instead of retrying.
    """


def _refuse_downgrade_redirect(response: Any, *_: Any, **__: Any) -> Any:
    """Refuse an https-to-http redirect before the next request is sent.

    Runs as a response hook, which `requests` calls on every hop, so a
    login, any later request and every step of a redirect chain are
    covered. Left alone, `requests` repeats a 307 or 308 POST over
    HTTP with its body: the login's username and password.
    """
    if not response.is_redirect or not response.headers.get("Location"):
        return response
    if not _is_https(response.url):
        return response
    shown: str | None = None
    try:
        url = _next_request_url(response)
        if _is_https(url):
            # Not a verdict: an address `requests` cannot send is refused
            # here once, instead of failing later and being retried as an
            # outage.
            PreparedRequest().prepare_url(url, None)
            return response
        if url.lower().startswith("http://"):
            shown = _without_credentials(f"http://{urlsplit(url).netloc}")
    except (RequestException, ValueError):
        # Not knowing where it leads is not a reason to follow it. The
        # cause is dropped: it quotes the address the server sent.
        raise _unreadable_redirect() from None
    if shown is None:
        raise _unreadable_redirect()
    raise _DowngradeRedirectRefused(
        f"qBittorrent answered an https request with a redirect to "
        f"{shown}; a redirect to plain HTTP is refused."
    )


def _is_https(url: str) -> bool:
    """`Session.get_adapter`'s test for the https adapter."""
    return url.lower().startswith("https://")


def _unreadable_redirect() -> _DowngradeRedirectRefused:
    return _DowngradeRedirectRefused(
        "qBittorrent answered an https request with a redirect that "
        "cannot be read; it is refused."
    )


def _next_request_url(response: Any) -> str:
    """The address of the request `requests` prepares after `response`.

    Asked of `requests` itself, so the guard judges what would be sent and
    not its own reading of the `Location`. The session is a throwaway
    that reads no environment and sends nothing. `requests` reads and
    closes the response it is given, so it gets a detached copy with an
    empty body already read: the real body is left to the library, which
    retries a read that fails.
    """
    detached = Response()
    detached.status_code = response.status_code
    detached.url = response.url
    detached.headers = response.headers.copy()
    detached.request = response.request
    detached._content = b""
    detached._content_consumed = True
    session = Session()
    session.trust_env = False
    try:
        redirects = session.resolve_redirects(
            detached, response.request, yield_requests=True
        )
        return str(next(redirects).url)
    finally:
        session.close()


def _without_credentials(host: str) -> str:
    """`host` without the `user:password@` it may carry, for messages."""
    scheme, separator, rest = host.partition("://")
    if not separator:
        scheme, rest = "", host
    authority, slash, path = rest.partition("/")
    shown = authority.rpartition("@")[2]
    return f"{scheme}{separator}{shown}{slash}{path}"


def is_qbit_error(error: Exception) -> bool:
    """Return whether an exception is a `qbittorrentapi.APIError`.

    Deliberately narrow: callers still handle
    `QbitAuthenticationError`/`QbitConnectionError`/`OSError` themselves.
    """
    return isinstance(error, qbittorrentapi.APIError)
