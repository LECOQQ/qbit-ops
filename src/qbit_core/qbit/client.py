"""Construct and authenticate the one qBittorrent client this project builds."""

from __future__ import annotations

import importlib
import os
import re
import ssl
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import cache
from http.client import responses
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from urllib.request import (
    proxy_bypass_environment,  # type: ignore[attr-defined]
)

from packaging.version import InvalidVersion

from qbit_core.config import (
    ANY_CREDENTIALS,
    API_KEY_VARIABLE,
    HOST_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
    certificate_check_off_by,
    credential_names,
    validate_api_key,
)
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_core.qbit.address import split_host

if TYPE_CHECKING:
    import qbittorrentapi
    import requests
    import requests.auth
else:

    class _Late:
        """A module loaded once something is read from it: `--help` and the
        completion of a command send nothing."""

        def __init__(self, name: str) -> None:
            self._name = name

        def __getattr__(self, attribute: str) -> Any:
            return getattr(importlib.import_module(self._name), attribute)

    qbittorrentapi = _Late("qbittorrentapi")
    requests = _Late("requests")

__all__ = [
    "UNENCODABLE_VALUE_MESSAGE",
    "UNREADABLE_ANSWER_MESSAGE",
    "RecoverableFailure",
    "classify_recoverable_qbit_failure",
    "create_qbit_client",
    "failure_motif",
    "failure_text",
    "is_error_answer",
    "is_qbit_error",
    "is_refused_login",
    "is_request_refused",
    "is_unreadable_answer",
    "keep_answers_plain",
    "send_once",
    "unauthorized_cause",
    "went_unanswered",
]

_BANNED_MESSAGE = (
    "qBittorrent refused the login: this IP address is banned after too "
    "many refused logins. The ban is lifted after the duration set in "
    "qBittorrent (one hour by default) or when qBittorrent restarts. "
    "Correct {names} before trying again."
)

_DEFAULT_PORTS = {"http": 80, "https": 443}
# What a gateway answers with when qBittorrent did not, though the request may
# have reached it. Cloudflare has its own; its 521, 523, 525 and 526 say that
# the request never did.
_GATEWAY_STATUSES = (502, 503, 504, 520, 522, 524)
# The Web API of qBittorrent 5.2, the first to take an API key.
_MINIMUM_WEB_API = (2, 14, 1)
_WEB_API_VERSION = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")
_LIBRARY_KEY_VARIABLE = "QBITTORRENTAPI_API_KEY"
_LOGIN_PATH = "/auth/login"
_PROBED_PATH = "/api/v2/"
# Seconds, and the library asks twice: a front end answers at once, and an API
# that does not is asked again by the login.
_PROBE_TIMEOUT = 1.0
# Followed for one request: enough for HTTPS, a trailing slash and a cookie
# set on the way.
_MAX_REDIRECTS = 5
# Seconds the version of the Web API is kept for.
_API_VERSION_SECONDS = 60.0
# What answered the login of the current thread: whether one is running,
# whether the last answer is a page, whether it is a 401.
_login_watch = threading.local()
# qBittorrent answers 401 to a `Host` header it refuses, as to a credential.
_HOST_CHECK = (
    "qBittorrent also answers 401 when its Host header validation does not "
    f"accept the address in {HOST_VARIABLE}."
)
# What may come before the first `<` of a page: a byte order mark, blanks.
_BEFORE_A_PAGE = b"\xef\xbb\xbf \t\r\n"
# How a list of objects starts, empty or not.
_LIST_OF_OBJECTS = re.compile(rb"(?:\xef\xbb\xbf)?\s*\[\s*[{\]]")
_AN_OBJECT = re.compile(rb"(?:\xef\xbb\xbf)?\s*\{")
# What an answer holds whatever the version: an object, with the cursor of a
# `sync` answer and the two rates of `transfer/info`. The RSS rules must be
# one too: read as none, a restore would write over them.
_ALWAYS_SENT = {
    "/rss/rules": (),
    "/sync/maindata": (re.compile(rb'"rid"\s*:\s*\d'),),
    "/sync/torrentPeers": (re.compile(rb'"rid"\s*:\s*\d'),),
    "/transfer/info": (
        re.compile(rb'"dl_info_speed"\s*:\s*\d'),
        re.compile(rb'"up_info_speed"\s*:\s*\d'),
    ),
}
# "v5.0.0", "v5.1.0beta1" or "2.11.4".
_A_VERSION = re.compile(rb"(?:\xef\xbb\xbf)?\s*v?\d+\.\d[\w.+-]*\s*")
UNREADABLE_ANSWER_MESSAGE = (
    f"The answer from the address in {HOST_VARIABLE} could not be read."
)
UNENCODABLE_VALUE_MESSAGE = (
    "A value holds a character that cannot be encoded, so the request was "
    "not sent."
)

# The requests that change nothing, which may be sent again. Any other counts
# as a change, one qbit-ops does not know included.
_CHANGE_NOTHING = frozenset(
    {
        "app/defaultSavePath",
        "app/getFreeSpaceAtPath",
        "app/preferences",
        "app/version",
        "app/webapiVersion",
        "auth/login",
        "rss/rules",
        "sync/maindata",
        "sync/torrentPeers",
        "torrents/categories",
        "torrents/files",
        "torrents/info",
        "torrents/tags",
        "torrents/trackers",
        "transfer/info",
        "transfer/speedLimitsMode",
    }
)
# Whether the reads of the current thread are sent once too, `None` outside
# `send_once`.
_sending_once = threading.local()


def _login_errors() -> tuple[type[Exception], ...]:
    """What a network can do to a request: `requests` errors are `OSError`s,
    a malformed address is a `ValueError`. Anything else is a defect."""
    return OSError, ValueError, qbittorrentapi.APIError


@contextmanager
def send_once(client: Any, *, reads: bool = True) -> Iterator[None]:
    """Within the block, this thread's requests to `client` are sent once,
    or, without `reads`, those that change something.

    The library sends a request again after a cut connection or an HTTP
    5xx, which a mutation must not. A refused session is still renewed:
    that request did nothing.

    The error says the same as outside the block: `APIConnectionError` for no
    answer, an `HTTPError` with its status for a 5xx.
    """
    request = getattr(client, "_request", None)
    if request is not None and not getattr(request, "_sends_once", False):
        client._request = _never_resent(request)
    outer = getattr(_sending_once, "reads", None)
    _sending_once.reads = reads
    try:
        yield
    finally:
        _sending_once.reads = outer


def _never_resent(request: Callable[..., Any]) -> Callable[..., Any]:
    def send(*args: Any, **kwargs: Any) -> Any:
        try:
            return request(*args, **kwargs)
        except Exception as error:
            asked = (kwargs["api_namespace"], kwargs["api_method"])
            read = "/".join(asked) in _CHANGE_NOTHING
            if read:
                vars(error)["changed_nothing"] = True
            reads = getattr(_sending_once, "reads", None)
            if reads is None or (read and not reads):
                raise
            # The library sends again after an `HTTP5XXError`, and after what
            # is none of its own errors.
            said = "The request failed, and is not sent again."
            if isinstance(error, qbittorrentapi.HTTP5XXError):
                answered = qbittorrentapi.HTTPError(
                    said, request=error.request, response=error.response
                )
                answered.http_status_code = error.http_status_code
                raise answered from error
            if not isinstance(error, qbittorrentapi.APIError):
                raise qbittorrentapi.APIConnectionError(said) from error
            raise

    send._sends_once = True  # type: ignore[attr-defined]
    return send


# `check` of the client whose request this thread is making.
_writing = threading.local()


def _check_a_write(event: str, _: Any) -> None:
    # Raised by `http.client` once connected, right before each write: the
    # one moment past a slow handshake or proxy tunnel.
    if event == "http.client.send":
        check = getattr(_writing, "check", None)
        if check is not None:
            check()


@cache
def _hear_writes() -> None:
    """Once per process: an audit hook cannot be removed."""
    sys.addaudithook(_check_a_write)


def _checked_at_each_write(
    request: Callable[..., Any], check: Callable[[], None]
) -> Callable[..., Any]:
    def send(*args: Any, **kwargs: Any) -> Any:
        outer = getattr(_writing, "check", None)
        _writing.check = check
        try:
            return request(*args, **kwargs)
        finally:
            _writing.check = outer

    return send


def create_qbit_client(
    config: QbitConfig,
    *,
    request_timeout: float | None = None,
    send_while: Callable[[], bool] | None = None,
    sign_in_timeout: float | None = None,
) -> Any:
    """Create and authenticate a qBittorrent API client from `config`.

    Never prints or exits: raises `QbitAuthenticationError`/
    `QbitConnectionError` for the caller. Reads no `.env` file: callers
    resolve a `QbitConfig` first.

    `request_timeout` (seconds, applied to every request including the
    login) keeps a frozen qBittorrent from blocking a long-running
    consumer; `None` keeps the library default (15.1 s per read).
    `sign_in_timeout` sets it for the first sign-in alone. `send_while` is
    asked before a request leaves, and again once connected, before it is
    written: once it returns False, none of this client does any more, and
    it may make the request wait.

    The redirect guard is a response hook set here; a caller that passes
    its own `requests_args={"hooks": ...}` to a request replaces it, by its
    own choice.
    """
    guard = _RedirectGuard()
    hooks: list[Any] = [guard, _refuse_unreadable_answer]
    requests_args: dict[str, Any] = {"hooks": {"response": hooks}}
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
    settings = os.environ if config.network is None else config.network
    verify = certificate_check_off_by(settings) is None
    if not verify:
        # Said here too, or `urllib3` would warn at every request.
        extra["VERIFY_WEBUI_CERTIFICATE"] = False
    if config.api_key:
        api_key = validate_api_key(config.api_key)
        requests_args["auth"] = _ApiKeyAuth(api_key)
        # Before the redirect guard, so a refused redirect is masked too.
        hooks.insert(0, _masking_hook(api_key))
    else:
        hooks.insert(0, _blank_login_error)
    if send_while is not None:
        gate = _SentWhile(send_while, requests_args.get("auth"))
        requests_args["auth"] = gate
        hooks.insert(0, gate.check)
    client = qbittorrentapi.Client(
        host=config.host,
        username=config.username,
        password=config.password,
        **extra,
    )
    # Set here, not passed, so the library's own read of
    # `QBITTORRENTAPI_API_KEY` never turns a password login into a keyless one.
    if config.api_key or os.environ.get(_LIBRARY_KEY_VARIABLE):
        # Without the attribute the assignment below would do nothing: a key
        # would not be sent, and one the library reads itself could not be
        # kept out of a password login.
        if not hasattr(client, "_api_key"):
            raise QbitConnectionError(
                "The installed qbittorrent-api does not take an API key the "
                "way qbit-ops sets it. Install the version qbit-ops requires."
                if config.api_key
                else f"{_LIBRARY_KEY_VARIABLE} is set, and the installed "
                "qbittorrent-api cannot be kept from using it. Unset it, or "
                "install the version qbit-ops requires."
            )
    client._api_key = config.api_key
    _keep_the_api_version(client)
    _watch_what_is_sent(client, guard, config.network, verify)
    if send_while is not None:
        _hear_writes()
        client._request = _checked_at_each_write(client._request, gate.check)
    if hasattr(type(client), "_request"):  # A test double may have none.
        # `went_unanswered` tells a read from a change by it.
        client._request = _never_resent(client._request)
    sign_in: dict[str, Any] = {}
    if sign_in_timeout is not None:
        sign_in["requests_args"] = {"timeout": sign_in_timeout}

    if config.api_key:
        _check_api_key(client, config, guard, sign_in)
        return client

    _keep_the_session_cookie(client)
    _send_a_refused_login_once(client, config)
    try:
        client.auth_log_in(**sign_in)
    except _login_errors() as error:
        raise _connection_failure(error, config, guard) from _shown_cause(error)

    return client


def keep_answers_plain(client: Any) -> None:
    """Have `client` hand over the dictionaries and lists qBittorrent sent.

    The library builds an object of its own from each of them, which takes
    longer than reading them and gives the same values. Those objects also
    have methods and name two fields otherwise (`reannounce_in`, the `id` of a
    file): `create_qbit_client` leaves them to the program it gives a client.

    An answer of another shape than asked for is read as the library reads it.
    """
    # Asked of the class: asking the client would call a test double.
    if not hasattr(type(client), "_cast"):
        return
    from qbittorrentapi.definitions import Dictionary, List

    convert = client._cast

    def cast(response: Any, response_class: type, **kwargs: Any) -> Any:
        for built, shape in ((List, list), (Dictionary, dict)):
            if issubclass(response_class, built):
                answer = convert(
                    response, response_class, SIMPLE_RESPONSES=True
                )
                if isinstance(answer, shape):
                    return answer
        return convert(response, response_class, **kwargs)

    client._cast = cast


def _keep_the_api_version(client: Any) -> None:
    """Ask for the version of the Web API once per connection.

    The library asks again before each call that older servers lack. The
    answer is dropped when the connection starts over (a login, a request
    sent again), when the server gives another application version, and after
    a minute: with an API key, a server updated between two requests may show
    no other sign.
    """
    # Asked of the class: asking the client would call a test double.
    if not hasattr(type(client), "_initialize_context"):
        return
    kept: dict[str, Any] = {}
    start_over = client._initialize_context
    ask_application = client.app_version
    ask_api = client.app_web_api_version

    def started_over() -> None:
        nonlocal kept
        kept = {}
        start_over()

    def application_version(**kwargs: Any) -> str:
        nonlocal kept
        said = ask_application(**kwargs)
        if kept.setdefault("application", said) != said:
            kept = {"application": said}
        return said

    def api_version(**kwargs: Any) -> str:
        # Whatever drops `kept` during the request drops its answer too.
        known, now = kept, time.monotonic()
        if "api" not in known or now - known["at"] >= _API_VERSION_SECONDS:
            known.update(api=ask_api(**kwargs), at=now)
        return known["api"]

    client._initialize_context = started_over
    client.app_version = application_version
    client.app_web_api_version = api_version


def _goes_direct(url: str, network: Mapping[str, str | None]) -> bool:
    """Whether the `NO_PROXY` of `network` covers `url`, as `requests` reads
    it: its own function writes it to the environment, which threads share."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    lower, upper = network.get("no_proxy"), network.get("NO_PROXY")
    for covered in (lower or upper or "").replace(" ", "").split(","):
        if requests.utils.is_ipv4_address(host):
            if covered == host or (
                requests.utils.is_valid_cidr(covered)
                and requests.utils.address_in_network(host, covered)
            ):
                return True
        elif covered := covered.lstrip("."):
            if any(
                f".{name}".endswith(f".{covered}")
                for name in (host, f"{host}:{parts.port}")
            ):
                return True
    # Then as the standard library reads it, which `requests` asks as well.
    listed = (upper if lower is None else lower) or ""
    return proxy_bypass_environment(host, {"no": listed})


def _own_route(
    url: str, network: Mapping[str, str | None] | None
) -> dict[str, Any]:
    """The `proxies` and `verify` of a request for `url` when `network` is
    not what the process has: what `requests` and the library would read, had
    the environment held it. Empty when they read the same by themselves."""
    if network is None or all(
        os.environ.get(name) == value for name, value in network.items()
    ):
        return {}

    def named(kind: str) -> str:
        value = network.get(f"{kind}_proxy")
        if value is None:
            value = network.get(f"{kind}_PROXY".upper())
        return value or ""

    proxy = named(urlsplit(url).scheme) or named("all")
    direct = not proxy or _goes_direct(url, network)
    bundle = network.get("REQUESTS_CA_BUNDLE") or network.get("CURL_CA_BUNDLE")
    return {
        "proxies": {} if direct else {"all": proxy},
        "verify": bundle or certificate_check_off_by(network) is None,
    }


def _watch_what_is_sent(
    client: Any,
    guard: _RedirectGuard,
    network: Mapping[str, str | None] | None,
    verify: bool,
) -> None:
    """Send the library's `HEAD`, which tells HTTP from HTTPS, with no
    `Authorization` header and no cookie, at every hop; every request to the
    HTTPS address `guard` saw the server announce, once it did; and everything
    through the proxy of `network`, certificates checked as `verify` says.

    Set on each session: this one, and those the library builds again.
    """
    # Asked of the class: asking the client would call a test double.
    if not hasattr(type(client), "_trigger_session_initialization"):
        return
    reset = client._trigger_session_initialization

    def watched() -> None:
        reset()
        address = client._url
        build = type(address).build_base_url

        # The library keeps the scheme of the last probe, never the port.
        def base_url(*args: Any, **kwargs: Any) -> str:
            base = build(address, *args, **kwargs)
            if guard.https_address is None:
                return base
            parts = urlsplit(base)
            user, at, _ = parts.netloc.rpartition("@")
            there = f"{user}{at}{guard.https_address}"
            return parts._replace(scheme="https", netloc=there).geturl()

        address.build_base_url = base_url
        session = client._session
        # The library knows that the variable is set, not what it says.
        session.verify = verify
        session.max_redirects = _MAX_REDIRECTS
        send = session.send

        # `requests` sends every hop through here, with its headers set.
        def checked(request: requests.PreparedRequest, **kwargs: Any) -> Any:
            url = request.url or ""
            own = _own_route(url, network)
            if own:
                # `requests` adds that of the environment on a redirect.
                request.headers.pop("Proxy-Authorization", None)
            kwargs.update(own)
            if request.method != "HEAD":
                return send(request, **kwargs)
            request.headers.pop("Authorization", None)
            request.headers.pop("Cookie", None)
            try:
                return send(request, **kwargs)
            finally:
                if (
                    kwargs.get("allow_redirects")
                    and url.startswith("http:")
                    and guard.host is not None
                    and not guard.api_seen
                ):
                    # `guard` reads where the API is from the answer.
                    api = request.copy()
                    api.url = f"{url.rstrip('/')}{_PROBED_PATH}"
                    asked = {
                        "allow_redirects": False,
                        "timeout": _PROBE_TIMEOUT,
                    }
                    with suppress(requests.RequestException, ValueError):
                        send(api, **kwargs | asked)

        session.send = checked

    client._trigger_session_initialization = watched
    watched()


def _keep_the_session_cookie(client: Any) -> None:
    """Keep the session cookie when the library rebuilds its session.

    It does so before sending a request again after a 5xx: without the
    cookie, that second request is answered 403, and a server failure reads
    as refused credentials.
    """
    # Asked of the class: asking the client would call a test double.
    if not hasattr(type(client), "_trigger_session_initialization"):
        return
    reset = client._trigger_session_initialization

    def kept() -> None:
        session = client._http_session
        reset()
        if session is not None and session.cookies:
            client._session.cookies.update(session.cookies)

    client._trigger_session_initialization = kept


def _send_a_refused_login_once(client: Any, config: QbitConfig) -> None:
    """Report a refused login as such, and never send another.

    The library signs in again by itself after a `403`: wrapping the method
    covers that login as well as the first one. Logins take their turn, so
    calls that lose the session together send one refused login between
    them. The lock is reentrant: with its unsupported-version check on, the
    library logs in again from inside a login.
    """
    log_in = client.auth_log_in
    refusal: QbitAuthenticationError | None = None
    turn = threading.RLock()

    def guarded(*args: Any, **kwargs: Any) -> None:
        nonlocal refusal
        with turn:
            if refusal is not None:
                # Without the frames of the earlier raises, which would pile
                # up on the stored object.
                raise refusal.with_traceback(None)
            _login_watch.page = False
            _login_watch.unauthorized = False
            nested = getattr(_login_watch, "running", False)
            _login_watch.running = True
            try:
                log_in(*args, **kwargs)
            except qbittorrentapi.HTTP403Error:
                # What qBittorrent answers a login with once it has banned
                # the address. Its text and the library's cause stay out:
                # neither is ours to print.
                refusal = QbitBannedError(
                    _BANNED_MESSAGE.format(names=credential_names(config))
                )
            except qbittorrentapi.LoginFailed:
                # The library says this of a page too, which is not a refusal:
                # nothing is kept, and the next call signs in. Any other
                # answer stays one, so no login is repeated to it.
                if _login_watch.page:
                    raise QbitConnectionError(
                        UNREADABLE_ANSWER_MESSAGE
                    ) from None
                said = (
                    "Authentication to qBittorrent failed. Check "
                    f"{credential_names(config)}."
                )
                if _login_watch.unauthorized:
                    said = f"{said} {_HOST_CHECK}"
                refusal = QbitAuthenticationError(said)
            except qbittorrentapi.APIError as error:
                vars(error)["failed_login"] = True
                raise
            else:
                return
            finally:
                _login_watch.running = nested
            # A mark, not a subclass: callers match the two classes exactly.
            vars(refusal)["refused_login"] = True
            raise refusal from None

    client.auth_log_in = guarded


def _masking_hook(secret: str) -> Any:
    """A response hook that replaces `secret` in what the server sent back.

    A server that echoes the request puts the key in the body, the reason
    or a header, and every error text and report is built from them. The
    one place they all enter is the response. The reason and the headers are
    masked before the body is read. A body that cannot be read fails as it
    would in the library, which then retries as before; for a redirect,
    whose body `requests` reads with a fallback, the hook steps aside so the
    fallback still applies.
    """
    needle = secret.encode("latin-1")  # a valid key is Latin-1

    def hook(response: Any, *_: Any, **__: Any) -> Any:
        vars(response)["credential_names"] = API_KEY_VARIABLE
        if response.reason:
            response.reason = response.reason.replace(secret, "***")
        for name, value in list(response.headers.items()):
            if secret in value:
                response.headers[name] = value.replace(secret, "***")
        try:
            body = response.content
        except (
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
            RuntimeError,
        ):
            if response.is_redirect:
                return response
            raise
        response._content = body.replace(needle, b"***")
        return response

    return hook


def _is_a_page(content: bytes) -> bool:
    return content.lstrip(_BEFORE_A_PAGE).startswith(b"<")


def _refuse_unreadable_answer(response: Any, *_: Any, **__: Any) -> Any:
    """Refuse a 200 answer that cannot be what was asked for.

    The library hands any text over as a version or a save path, a page such
    as a proxy's included, and reads any JSON value as a list or an object,
    an empty one included: no torrents, no trackers, or a library at rest.
    """
    if response.status_code != 200:
        return response
    path = urlsplit(response.url).path
    if path.endswith("/app/defaultSavePath") and _is_a_page(response.content):
        raise qbittorrentapi.APIError(UNREADABLE_ANSWER_MESSAGE)
    if path.endswith(("/app/version", "/app/webapiVersion")):
        if not _A_VERSION.fullmatch(response.content):
            # The library's own error for an answer it cannot read.
            refused = qbittorrentapi.APIError(UNREADABLE_ANSWER_MESSAGE)
            # A text in another form, or a page put in place of the answer.
            vars(refused)["unexpected_version"] = not _is_a_page(
                response.content
            )
            raise refused
        return response
    if path.endswith(("/torrents/info", "/torrents/trackers")):
        readable = bool(_LIST_OF_OBJECTS.match(response.content))
    else:
        fields = next(
            (sent for end, sent in _ALWAYS_SENT.items() if path.endswith(end)),
            None,
        )
        readable = fields is None or bool(
            _AN_OBJECT.match(response.content)
            and all(field.search(response.content) for field in fields)
        )
    if not readable:
        # Not JSON: the library says it could not read the answer.
        response._content = b"<"
    return response


def _blank_login_error(response: Any, *_: Any, **__: Any) -> Any:
    """Drop the body of a refused login, and keep the status.

    The library signs in again by itself after a `403`, and its error text
    quotes the answer. A server that copies the login it received into an
    error answer would put the password in it. The status says what the
    library and qbit-ops read: a ban, a refusal. The body of an answer
    below 400 is left alone: `Ok.` and `Fails.` are read as they are.

    Also notes whether the last answer is a page, such as a proxy's, which
    qBittorrent never writes to a login, or a 401. A redirect may lead the
    login to another path, so every answer given during a login is looked at
    and emptied when it is an error.
    """
    _login_watch.page = response.status_code < 300 and _is_a_page(
        response.content
    )
    _login_watch.unauthorized = response.status_code == 401
    if response.status_code >= 400 and (
        getattr(_login_watch, "running", False)
        or urlsplit(response.url).path.endswith(_LOGIN_PATH)
    ):
        response.content  # noqa: B018 -- read, so the connection is freed
        response._content = b""
        response.reason = responses.get(response.status_code, "")
    # A later refusal of this answer names the credential in use alone.
    vars(response)[
        "credential_names"
    ] = f"{USER_VARIABLE} and {PASSWORD_VARIABLE}"
    return response


class _ApiKeyAuth:
    """Send the key as a bearer token on every request but the scheme probe.

    A request-level `auth` also keeps `requests` from replacing the header
    with a `~/.netrc` entry. The library's `HEAD` that tells HTTP from HTTPS
    goes out before the scheme is known, so it never carries the key.
    """

    def __init__(self, api_key: str) -> None:
        self._header = f"Bearer {api_key}"

    def __call__(
        self, request: requests.PreparedRequest
    ) -> requests.PreparedRequest:
        if request.method == "HEAD":
            request.headers.pop("Authorization", None)
        else:
            request.headers["Authorization"] = self._header
        return request

    def __repr__(self) -> str:
        return "_ApiKeyAuth()"


class _SentWhile:
    """Let a request leave, or a redirect be followed, only while `wanted`.

    Without one of its own, a request is signed as `requests` signs one that
    was given no `auth`.
    """

    def __init__(
        self, wanted: Callable[[], bool], auth: _ApiKeyAuth | None
    ) -> None:
        self._wanted = wanted
        self._auth = auth

    def __call__(
        self, request: requests.PreparedRequest
    ) -> requests.PreparedRequest:
        self.check()
        if self._auth is not None:
            return self._auth(request)
        url = request.url or ""
        read = requests.utils
        login = read.get_netrc_auth(url) or read.get_auth_from_url(url)
        if any(login):
            return requests.auth.HTTPBasicAuth(*login)(request)
        return request

    def check(self, *_: Any, **__: Any) -> None:
        if not self._wanted():
            raise qbittorrentapi.APIError("The request was given up.")

    def __repr__(self) -> str:
        return "_SentWhile()"


def _check_api_key(
    client: Any,
    config: QbitConfig,
    guard: _RedirectGuard,
    sign_in: dict[str, Any],
) -> None:
    """Prove the key with one authenticated request; a key has no login.

    A refused key is `QbitAuthenticationError` and never a ban: a 401 or a
    403 on a key counts no failed login. qBittorrent before 5.2 ignores the
    key, so its answer is a 403, or a readable old version when it
    dispenses the login; neither falls back to the password.
    """
    try:
        version = client.app_web_api_version(**sign_in)
    except _login_errors() as error:
        if isinstance(
            error, (qbittorrentapi.HTTP401Error, qbittorrentapi.HTTP403Error)
        ):
            said = (
                "qBittorrent refused the API key. Check "
                f"{API_KEY_VARIABLE}; a key needs qBittorrent 5.2 or newer."
            )
            if isinstance(error, qbittorrentapi.HTTP401Error):
                said = f"{said} {_HOST_CHECK}"
            raise QbitAuthenticationError(said) from None
        if not is_unreadable_answer(error):
            raise _connection_failure(error, config, guard) from _shown_cause(
                error
            )
        # A page: refused below, as any answer that is no version.
        version = ""
    found = _WEB_API_VERSION.fullmatch(str(version).strip())
    if found is None:
        # A proxy page, an empty answer: not qBittorrent, so not a verdict
        # on the key either. The answer is not quoted.
        raise QbitConnectionError(
            f"The server at {_tried_address(config.host)} did not answer like "
            f"qBittorrent. Check {HOST_VARIABLE}."
        )
    read = tuple(int(part or 0) for part in found.groups())
    if read < _MINIMUM_WEB_API:
        raise QbitAuthenticationError(
            f"qBittorrent reports Web API {'.'.join(map(str, read))}, which "
            "does not take an API key (qBittorrent 5.2 or newer does). Use "
            f"{USER_VARIABLE} and {PASSWORD_VARIABLE} instead."
        )


class _InvalidAddress(QbitConnectionError):
    """The address cannot be read: another attempt changes nothing."""


def _connection_failure(
    error: Exception,
    config: QbitConfig,
    guard: _RedirectGuard | None = None,
) -> Exception:
    """The exception that tells the caller why no answer came back, or the
    programming error that the library reported as a connection error.

    When no answer came after a probe `guard` refused, the refusal is what is
    said: it names the address to set.
    """
    if isinstance(error, _RedirectRefused):
        return QbitConnectionError(failure_text(error))
    # The library wraps whatever a request raised in a connection error.
    raised: BaseException = error
    if isinstance(error, qbittorrentapi.APIConnectionError):
        raised = error.__context__ or error
    shown = _tried_address(config.host)
    # A proxy or a redirect raises `ValueError` too.
    if isinstance(raised, ValueError) and not _address_reads(config.host):
        return _InvalidAddress(
            f"Unable to use {shown} as the address of qBittorrent. Check "
            f"{HOST_VARIABLE}."
        )
    if isinstance(raised, Exception) and not isinstance(
        raised, _login_errors()
    ):
        if not (isinstance(raised, TypeError) and _proxy_without_host(config)):
            return raised
    if isinstance(error, qbittorrentapi.HTTPError):
        # It did answer, so it is not said unreachable.
        answered = QbitConnectionError(_answered_text(error, f" at {shown}"))
        # Marked as `refused_login` is, for `failure_motif`: a gateway's
        # answer says qBittorrent gave none.
        vars(answered)["unanswered"] = not is_error_answer(error)
        return answered
    if isinstance(error, qbittorrentapi.APIConnectionError):
        if guard and guard.probe_refusal:
            return QbitConnectionError(failure_text(guard.probe_refusal))
        moved = bool(guard and guard.https_address)
        if config.host.lower().startswith("https://"):
            moved = False
        lost = QbitConnectionError(
            _unreachable_text(error, raised, shown, moved_to_https=moved)
        )
        vars(lost)["unanswered"] = not _certificate_refused(error)
        return lost
    return QbitConnectionError(
        f"Unable to initialize qBittorrent client. Check {HOST_VARIABLE} and "
        "the proxy settings of the environment."
    )


def _unreachable_text(
    error: Exception,
    raised: BaseException,
    shown: str,
    *,
    moved_to_https: bool = False,
) -> str:
    """Why no answer came from `shown`, in qbit-ops' words."""
    if _certificate_refused(error):
        return f"The certificate of qBittorrent at {shown} was not accepted."
    if moved_to_https and not isinstance(raised, requests.ReadTimeout):
        return (
            f"Unable to connect to qBittorrent at {shown} over HTTPS, which "
            f"that server uses. Set {HOST_VARIABLE} to its https:// address."
        )
    if isinstance(raised, requests.Timeout):
        return f"No answer in time from qBittorrent at {shown}."
    return f"Unable to connect to qBittorrent at {shown}."


def _answered_text(error: qbittorrentapi.HTTPError, where: str = "") -> str:
    """Name an HTTP error by its status, never by what the answer holds."""
    status = getattr(error, "http_status_code", None)
    named = "an HTTP error" if status is None else f"HTTP {status}"
    return f"qBittorrent{where} answered with {named}."


def failure_text(error: BaseException) -> str:
    """Say a failed request in qbit-ops' words.

    The library's own text quotes the path it asked for, or the body the
    server answered: neither is said. An HTTP error is named by its status,
    an unanswered request by the setting that holds the address, never by
    the host it tried. The exception is left as raised, its cause chained.
    Any other error keeps its text.
    """
    if isinstance(error, qbittorrentapi.HTTPError):
        return _answered_text(error)
    # Its text quotes the whole answer, such as a proxy's page.
    if is_unreadable_answer(error):
        return UNREADABLE_ANSWER_MESSAGE
    # The redirect guard raises a connection error with a text of its own.
    if isinstance(error, _RedirectRefused) or not isinstance(
        error, qbittorrentapi.APIConnectionError
    ):
        return str(error)
    # Raised before anything was sent: the server was never asked.
    if isinstance(error.__context__, UnicodeEncodeError):
        return UNENCODABLE_VALUE_MESSAGE
    # A redirect may have sent the request to another address than the
    # configured one: the setting is named instead.
    return _unreachable_text(
        error, error.__context__ or error, f"the address in {HOST_VARIABLE}"
    )


def _requested_url(host: str, scheme: str) -> str:
    """The URL the library asks `requests` for, built from `host`."""
    if not host.lower().startswith(("http:", "https:", "//")):
        host = f"//{host}"
    return urlsplit(host)._replace(scheme=scheme).geturl()


def _address_reads(host: str) -> bool:
    """Whether a request can be addressed to `host` at all."""
    from urllib3.util import parse_url

    try:
        prepared = requests.PreparedRequest()
        prepared.prepare_url(_requested_url(host, "http"), None)
        name = parse_url(str(prepared.url)).host or ""
        name.encode("idna")
    except ValueError:
        return False
    return not any(character.isspace() for character in name)


def _proxy_without_host(config: QbitConfig) -> bool:
    """Whether the proxy for the host of `config` has a user part and no
    host, on which `requests` fails with a `TypeError`."""
    for scheme in ("http", "https"):
        url = _requested_url(config.host, scheme)
        own = _own_route(url, config.network)
        proxies = (
            own["proxies"] if own else requests.utils.get_environ_proxies(url)
        )
        proxy = requests.utils.select_proxy(url, proxies)
        if proxy:
            try:
                requests.utils.prepend_scheme_if_needed(proxy, "http")
            except TypeError:
                return True
            except ValueError:
                continue
    return False


def _certificate_refused(error: BaseException) -> bool:
    """Whether the chain behind `error` holds a refused certificate.

    Another TLS failure (a handshake, a protocol mismatch) is not one, and
    must not be reported as one.
    """
    seen: set[int] = set()
    link: BaseException | None = error
    while link is not None and id(link) not in seen:
        if isinstance(link, ssl.SSLCertVerificationError):
            return True
        seen.add(id(link))
        link = link.__cause__ or link.__context__
    return False


class _RedirectRefused(Exception):
    """A redirect qbit-ops does not take for an answer: off the configured
    server, unreadable, or with no address. Raised by `_refused`."""


def _refused(text: str) -> _RedirectRefused:
    """An `APIError` as well, so the library raises it at once instead of
    retrying."""
    return _library_refusal()(text)


@cache
def _library_refusal() -> type[_RedirectRefused]:
    bases = (_RedirectRefused, qbittorrentapi.APIConnectionError)
    return type(_RedirectRefused.__name__, bases, {})


def _shown_cause(error: Exception) -> Exception | None:
    """The cause a failure to connect keeps in its trace.

    Only our own refusal, whose text is ours. Any other cause carries what
    the server answered, which a password is not masked from.
    """
    return error if isinstance(error, _RedirectRefused) else None


def _destination(url: str) -> tuple[str, str, int] | None:
    """`(scheme, host, port)` a request for `url` goes to, or `None` when
    there is none to compare: no host, a scheme other than HTTP or HTTPS,
    or a port that is not one.

    Read by `urlsplit`, as the adapter does to choose where to connect.
    """
    try:
        split = urlsplit(url)
        port = split.port
    except ValueError:
        return None
    scheme = split.scheme.lower()
    # Already lowercased, all but an IPv6 zone, which keeps its case.
    host = split.hostname or ""
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    return scheme, host, _DEFAULT_PORTS[scheme] if port is None else port


def _stays_on_the_server(url: str, next_url: str) -> bool:
    """Whether a redirect from `url` to `next_url` keeps the same host and
    port, or moves that host from HTTP to HTTPS, on any port."""
    asked, followed = _destination(url), _destination(next_url)
    if asked is None or followed is None or asked[1] != followed[1]:
        return False
    if asked[0] == followed[0]:
        return asked[2] == followed[2]
    return asked[0] == "http"


@dataclass
class _RedirectGuard:
    """Refuse a redirect off the configured server before it is followed.

    The library's `HEAD`, which tells HTTP from HTTPS, is the exception: it
    carries nothing (`_watch_what_is_sent`), and the library keeps only the
    scheme it ends on, for the configured server. So it is followed, but
    never off HTTPS. Its first refusal is kept, to be said if the connection
    fails. The requests after it are judged like any other.

    Whatever the request, `https_address` keeps the first `host[:port]` where
    the configured host, and no other, is seen to have its API over HTTPS, at
    the same path: only the host and the port move.
    When `/` is, HTTPS counts at the `configured` address only: it may lead to
    a portal, which must not be sent a credential. No other page counts.

    One instance per client.
    """

    probe_refusal: _RedirectRefused | None = None
    https_address: str | None = None
    host: str | None = None
    configured: str | None = None
    base: str = ""
    api_seen: bool = False

    def __call__(self, response: Any, *_: Any, **__: Any) -> Any:
        probe = getattr(response.request, "method", None) == "HEAD"
        if not self.api_seen:
            self._look_for_https(response, probe)
        try:
            return _check_redirect(response)
        except _RedirectRefused as refusal:
            if not probe:
                raise
            self.probe_refusal = self.probe_refusal or refusal
            if (
                response.url.startswith("https:")
                and response.is_redirect
                and not _leads_to_https(response)
            ):
                response.headers.pop("Location")
            return response

    def _look_for_https(self, response: Any, probe: bool) -> None:
        root = probe and _PROBED_PATH not in response.url
        seen = [response.url]
        if response.is_redirect:
            with suppress(requests.RequestException, ValueError):
                seen.append(_next_request_url(response))
        for url in seen:
            to = _destination(url)
            if to is None:
                continue
            parts = urlsplit(url)
            address = parts.netloc.split("@")[-1]
            # The first answer always comes from the configured host.
            if self.host is None:
                self.host, self.configured = to[1], address
                self.base = parts.path.partition(_PROBED_PATH)[0].rstrip("/")
            if to[0] != "https" or to[1] != self.host:
                continue
            api = f"{self.base}{_PROBED_PATH}"
            self.api_seen = f"{parts.path}/".startswith(api)
            if self.api_seen:
                self.https_address = address
                return
            if root:
                self.https_address = self.configured


def _leads_to_https(response: Any) -> bool:
    """Whether the redirect in `response` can be read and stays on HTTPS."""
    try:
        return _next_request_url(response).startswith("https:")
    except (requests.RequestException, ValueError):
        return False


def _check_redirect(response: Any) -> Any:
    """Raise `_RedirectRefused` unless `response` may be followed.

    Called from the response hook, which `requests` runs on every hop, so
    the scheme probe, a login, any later request and every step of a
    redirect chain are covered. Each hop must keep the host and port of the
    one before it, or move that host from HTTP to HTTPS.

    A redirect with no address is refused too: `requests` hands it back as
    it is, and the library reads it as an answer.
    """
    status = response.status_code
    if 300 <= status < 400 and not response.headers.get("Location"):
        raise _refused(
            f"qBittorrent answered with HTTP {status} and no address to "
            f"follow. Check {HOST_VARIABLE}."
        )
    if not response.is_redirect:
        return response
    followed: tuple[str, str, int] | None = None
    shown: str | None = None
    try:
        url = _next_request_url(response)
        if _stays_on_the_server(response.url, url):
            # Not a verdict: an address `requests` cannot send is refused
            # here once, instead of failing later and being retried as an
            # outage.
            requests.PreparedRequest().prepare_url(url, None)
            return response
        followed = _destination(url)
        # Without the scheme: a façade masks a URL, target and all.
        shown = _shown_address(url)
    except (requests.RequestException, ValueError):
        # Not knowing where it leads is not a reason to follow it. The
        # cause is dropped: it quotes the address the server sent.
        raise _unreadable_redirect() from None
    if followed is None or shown is None:
        raise _unreadable_redirect()
    if followed[0] == "http" and response.url.lower().startswith("https://"):
        raise _refused(
            f"qBittorrent answered an https request with a redirect to plain "
            f"HTTP at {shown}; it is refused."
        )
    raise _refused(
        f"qBittorrent answered with a redirect to another address, "
        f"{followed[0].upper()} at {shown}; it is not followed. Set "
        f"{HOST_VARIABLE} to that address if it is your qBittorrent."
    )


def _shown_address(url: str) -> str | None:
    """The `host[:port]` of `url` that can be said, or `None`.

    `split_host` says nothing of an address with an "@" in its path or query,
    which may mean it was cut inside a password. The authority is then read
    alone, and said only for a dotted name or a bracketed IPv6 address,
    which a user name cut short from its password seldom is.
    """
    parts = split_host(url)
    if parts:
        return parts[1]
    split = urlsplit(url)
    parts = split_host(f"{split.scheme}://{split.netloc}")
    if parts and ("." in parts[1] or parts[1].startswith("[")):
        return parts[1]
    return None


def _unreadable_redirect() -> _RedirectRefused:
    return _refused(
        "qBittorrent answered with a redirect that cannot be read; it is "
        f"refused. Check {HOST_VARIABLE}."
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
    detached = requests.Response()
    detached.status_code = response.status_code
    detached.url = response.url
    detached.headers = response.headers.copy()
    detached.request = response.request
    detached._content = b""
    detached._content_consumed = True
    session = requests.Session()
    session.trust_env = False
    try:
        redirects = session.resolve_redirects(
            detached, response.request, yield_requests=True
        )
        following = next(redirects, None)
        if following is None:  # an empty `Location`
            raise ValueError("no address to follow")
        return str(following.url)
    finally:
        session.close()


def _tried_address(host: str) -> str:
    """The `host[:port]` of `host`, for a connection error.

    Without the scheme, so a surface that masks addresses leaves it
    readable. A host that cannot be split safely is named by its setting.
    """
    parts = split_host(host)
    if parts is None:
        return f"the address in {HOST_VARIABLE}"
    return parts[1]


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


def unauthorized_cause(error: BaseException) -> Exception | None:
    """Return the answer of HTTP 401 behind `error`, itself or a cause of it.

    qBittorrent also gives it to a request whose Host header it refuses, so
    it says more than a refused credential.
    """
    link: BaseException | None = error
    while link is not None:
        if isinstance(link, qbittorrentapi.HTTP401Error):
            return link
        link = link.__cause__
    return None


def is_refused_login(error: Exception) -> bool:
    """Return whether qBittorrent refused a login itself.

    No other login is owed then: it would be refused too, and counts
    towards a ban.
    """
    return getattr(error, "refused_login", False)


def is_failed_login(error: Exception) -> bool:
    """Return whether a request failed on the login it had to send first,
    refusals aside: every request left would send another."""
    return getattr(error, "failed_login", False)


def is_error_answer(error: Exception) -> bool:
    """Return whether qBittorrent answered a request with an HTTP error, as
    opposed to giving no answer, which a status of a gateway says."""
    status = getattr(error, "http_status_code", None)
    return (
        isinstance(error, qbittorrentapi.HTTPError)
        and status not in _GATEWAY_STATUSES
    )


def is_connection_lost(error: Exception) -> bool:
    """Return whether a request got no answer from qBittorrent at all."""
    return isinstance(
        error, qbittorrentapi.APIConnectionError
    ) and not is_error_answer(error)


def ends_the_reading(error: Exception) -> bool:
    """Return whether the reads left would fail the same way: no answer from
    qBittorrent, a refused or failed login, or a refused API key.

    A password session owes a new login after a 403, so that one does not end
    them unless that login is refused or fails.
    """
    if (
        is_refused_login(error)
        or is_failed_login(error)
        or is_connection_lost(error)
    ):
        return True
    answer = getattr(error, "response", None)
    return (
        is_request_refused(error)
        and getattr(answer, "credential_names", None) == API_KEY_VARIABLE
    )


def is_missing_torrent(error: Exception) -> bool:
    """Return whether qBittorrent answered that it holds no such torrent."""
    return isinstance(error, qbittorrentapi.NotFound404Error)


def failure_motif(error: Exception) -> str:
    """Why a read failed, in a few words, from the type of the error."""
    # Both of the library's are connection errors too: asked first.
    if isinstance(error, (QbitAuthenticationError, qbittorrentapi.LoginFailed)):
        return "login refused"
    if is_request_refused(error):
        return "access refused"
    # A sign-in which got none is marked by `_connection_failure`.
    if getattr(error, "unanswered", False) or (
        is_connection_lost(error)
        and not isinstance(error, _RedirectRefused)
        and not _certificate_refused(error)
    ):
        return "no answer"
    return "could not be read"


def is_unreadable_answer(error: BaseException) -> bool:
    """Return whether an answer arrived that the library could not read.

    It raises a bare `APIError` then, or `InvalidVersion` for a version,
    whose text quotes the answer: never show it.
    """
    return type(error) is qbittorrentapi.APIError or isinstance(
        error, InvalidVersion
    )


def _changed_nothing(error: BaseException) -> bool:
    """Whether what failed is no change, or one that was never made: a read,
    a login, a value that cannot be sent, a redirect, no connection."""
    from urllib3.exceptions import NewConnectionError

    if isinstance(error, _RedirectRefused):
        return True
    # The library raises its own error from the one a request failed with.
    raised = error.__cause__ or error.__context__
    if any(getattr(e, "changed_nothing", False) for e in (error, raised)):
        return True
    if isinstance(raised, UnicodeEncodeError | requests.ConnectTimeout):
        return True
    gave_up = next(iter(getattr(raised, "args", ())), None)
    return isinstance(getattr(gave_up, "reason", None), NewConnectionError)


def went_unanswered(error: BaseException) -> bool:
    """Return whether a failed change may still be carried out."""
    seen: set[int] = set()
    link: BaseException | None = error
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if getattr(link, "may_be_made", False):
            return True
        if _changed_nothing(link):
            return False
        if isinstance(link, requests.HTTPError):
            # A proxy gave up waiting; any other status is an answer.
            status = getattr(link.response, "status_code", None)
            return status in _GATEWAY_STATUSES
        # A refused login sends nothing.
        if type(link).__name__ == "LoginFailed" or (
            isinstance(link, Exception) and is_refused_login(link)
        ):
            return False
        if isinstance(
            link, requests.RequestException | TimeoutError | ConnectionError
        ) or is_unreadable_answer(link):
            return True
        link = link.__cause__ or link.__context__
    return False


def failed_change_text(error: Exception) -> str:
    """`failure_text` of a change, which says so when it may be made."""
    said = failure_text(error)
    if not went_unanswered(error):
        return said
    return (
        f"{said.rstrip('.')}. The change may still have been made: check "
        "before a retry."
    )


def failed_change(text: str, *, unanswered: bool) -> RuntimeError:
    """What to raise of a change whose own error, which can quote a key, is
    left out. `unanswered` is what `went_unanswered` says of that error."""
    error = RuntimeError(text)
    vars(error)["may_be_made"] = unanswered
    return error


@dataclass(frozen=True)
class RecoverableFailure:
    """One recognized, recoverable failure -- never a real programming defect.

    `code` matches the `StatusAlert`/unavailable-snapshot vocabulary
    (`authentication_failed`, `configuration_invalid`,
    `qbittorrent_unavailable`).
    """

    code: str
    message: str


def classify_recoverable_qbit_failure(
    error: Exception,
) -> RecoverableFailure | None:
    """Classify an exception as a recoverable connection/auth failure.

    Returns `None` when `error` is not `QbitAuthenticationError`,
    `QbitConnectionError`, a refused request, an unreadable answer, or a
    bare `OSError` (which covers `qbittorrentapi.APIConnectionError` and
    its subclasses).
    Callers must let a `None` result propagate as an internal error
    rather than silently degrading it to "unavailable".
    """
    if isinstance(error, QbitAuthenticationError):
        return RecoverableFailure("authentication_failed", failure_text(error))
    if is_request_refused(error):
        # The library's text is the server's to word; ours names the variables.
        answer = getattr(error, "response", None)
        names = getattr(answer, "credential_names", ANY_CREDENTIALS)
        said = f"qBittorrent refused the request. Check {names}."
        if isinstance(error, qbittorrentapi.HTTP401Error):
            said = f"{said} {_HOST_CHECK}"
        return RecoverableFailure("authentication_failed", said)
    if isinstance(error, _InvalidAddress):
        return RecoverableFailure("configuration_invalid", failure_text(error))
    if isinstance(error, QbitConnectionError | OSError) or (
        is_unreadable_answer(error)
    ):
        return RecoverableFailure(
            "qbittorrent_unavailable", failure_text(error)
        )
    return None
