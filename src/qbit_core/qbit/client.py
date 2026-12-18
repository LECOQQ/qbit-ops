"""Construct and authenticate the one qBittorrent client this project builds."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import qbittorrentapi
from requests import RequestException, Session
from requests.auth import AuthBase
from requests.exceptions import SSLError
from requests.models import PreparedRequest, Response

from qbit_core.config import (
    API_KEY_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
    credential_names,
    validate_api_key,
)
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)

__all__ = [
    "create_qbit_client",
    "is_qbit_error",
    "is_request_refused",
]

_BANNED_MESSAGE = (
    "qBittorrent refused the login: this IP address is banned after too "
    "many refused logins. The ban is lifted after the duration set in "
    "qBittorrent (one hour by default) or when qBittorrent restarts. "
    "Correct {names} before trying again."
)

# The Web API of qBittorrent 5.2, the first to take an API key.
_MINIMUM_WEB_API = (2, 14, 1)
_WEB_API_VERSION = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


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
    if config.api_key:
        requests_args["auth"] = _ApiKeyAuth(validate_api_key(config.api_key))
    client = qbittorrentapi.Client(
        host=config.host,
        username=config.username,
        password=config.password,
        **extra,
    )
    # Set here, not passed, so the library's own read of
    # `QBITTORRENTAPI_API_KEY` never turns a password login into a keyless one.
    client._api_key = config.api_key

    if config.api_key:
        _check_api_key(client, config)
        return client

    try:
        client.auth_log_in()
    except Exception as error:
        if isinstance(error, qbittorrentapi.HTTP403Error):
            # What qBittorrent answers a login with once it has banned the
            # address. Its text and the library's cause stay out: neither
            # is ours to print.
            raise QbitBannedError(
                _BANNED_MESSAGE.format(names=credential_names(config))
            ) from None
        if isinstance(error, qbittorrentapi.LoginFailed):
            raise QbitAuthenticationError(
                "Authentication to qBittorrent failed. Check "
                f"{credential_names(config)}."
            ) from error
        raise _connection_failure(error, config) from error

    return client


class _ApiKeyAuth(AuthBase):
    """Send the key as a bearer token on every request but the scheme probe.

    A request-level `auth` also keeps `requests` from replacing the header
    with a `~/.netrc` entry. The library's `HEAD` that tells HTTP from HTTPS
    goes out before the scheme is known, so it never carries the key.
    """

    def __init__(self, api_key: str) -> None:
        self._header = f"Bearer {api_key}"

    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        if request.method == "HEAD":
            request.headers.pop("Authorization", None)
        else:
            request.headers["Authorization"] = self._header
        return request

    def __repr__(self) -> str:
        return "_ApiKeyAuth()"


def _check_api_key(client: Any, config: QbitConfig) -> None:
    """Prove the key with one authenticated request; a key has no login.

    A refused key is `QbitAuthenticationError` and never a ban: a 401 or a
    403 on a key counts no failed login. qBittorrent before 5.2 ignores the
    key, so its answer is a 403, or a readable old version when it
    dispenses the login; neither falls back to the password.
    """
    try:
        version = client.app_web_api_version()
    except Exception as error:
        if isinstance(
            error, (qbittorrentapi.HTTP401Error, qbittorrentapi.HTTP403Error)
        ):
            raise QbitAuthenticationError(
                "qBittorrent refused the API key. Check "
                f"{API_KEY_VARIABLE}; a key needs qBittorrent 5.2 or newer."
            ) from None
        raise _connection_failure(error, config) from error
    found = _WEB_API_VERSION.search(str(version))
    if found is None:
        return
    read = tuple(int(part or 0) for part in found.groups())
    if read < _MINIMUM_WEB_API:
        raise QbitAuthenticationError(
            f"qBittorrent reports Web API {'.'.join(map(str, read))}, which "
            "does not take an API key (qBittorrent 5.2 or newer does). Use "
            f"{USER_VARIABLE} and {PASSWORD_VARIABLE} instead."
        )


def _connection_failure(error: Exception, config: QbitConfig) -> Exception:
    """The exception that tells the caller why no answer came back."""
    if isinstance(error, _DowngradeRedirectRefused):
        return QbitConnectionError(str(error))
    if isinstance(error, qbittorrentapi.APIConnectionError):
        shown = _without_credentials(config.host)
        if isinstance(error.__context__, SSLError):
            return QbitConnectionError(
                f"The certificate of qBittorrent at {shown} was not accepted."
            )
        return QbitConnectionError(
            f"Unable to connect to qBittorrent at {shown}."
        )
    return QbitConnectionError(
        f"Unable to initialize qBittorrent client: {error}"
    )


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


def is_request_refused(error: Exception) -> bool:
    """Return whether qBittorrent answered a request 401 or 403.

    On a session already open (a key revoked, a login expired for good) that
    is a refusal of the credentials, not an unreachable host.
    """
    return isinstance(
        error, (qbittorrentapi.HTTP401Error, qbittorrentapi.HTTP403Error)
    )
