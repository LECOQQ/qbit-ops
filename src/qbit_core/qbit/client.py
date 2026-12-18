"""Construct and authenticate the one qBittorrent client this project builds."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin, urlsplit

import qbittorrentapi
from requests.models import PreparedRequest
from requests.utils import requote_uri

from qbit_core.config import QbitConfig
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitConnectionError,
)

__all__ = [
    "create_qbit_client",
    "is_qbit_error",
]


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
    location = response.headers.get("Location")
    if not response.is_redirect or not location:
        return response
    if urlsplit(response.url).scheme != "https":
        return response
    try:
        target = urlsplit(_resolve_like_requests(response.url, location))
        if target.scheme not in ("http", "https"):
            raise ValueError("unsupported scheme")
    except ValueError as error:
        # Not knowing where it leads is not a reason to follow it, and
        # `requests` failing on it later would be retried as an outage.
        raise _DowngradeRedirectRefused(
            "qBittorrent answered an https request with a redirect that "
            "cannot be read; it is refused."
        ) from error
    if target.scheme == "http":
        shown = _without_credentials(f"http://{target.netloc}")
        raise _DowngradeRedirectRefused(
            f"qBittorrent answered an https request with a redirect to "
            f"{shown}; a redirect to plain HTTP is refused."
        )
    return response


def _resolve_like_requests(base: str, location: str) -> str:
    """The URL `requests` would follow, or a `ValueError` where it fails.

    It reads the header as latin-1 then UTF-8, quotes the result and
    validates the address when it sends the next request; an error
    there is taken by the library for an outage and retried.
    """
    target = urljoin(
        base, requote_uri(location.encode("latin1").decode("utf-8"))
    )
    PreparedRequest().prepare_url(target, None)
    return target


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
