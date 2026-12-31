"""Connection settings qbit_core needs to build a qBittorrent client.

No `.env`/environment discovery here -- that stays a `qbit_ops` concern.
The variable *names* live here anyway, so the reader and the writer of
the user env file cannot disagree about what they are called.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from qbit_core.errors import InvalidInputError

__all__ = [
    "ANY_CREDENTIALS",
    "API_KEY_VARIABLE",
    "CONNECTION_VARIABLES",
    "HOST_VARIABLE",
    "PASSWORD_COMMAND_VARIABLE",
    "PASSWORD_VARIABLE",
    "QbitConfig",
    "USER_VARIABLE",
    "certificate_check_off_by",
    "credential_names",
    "normalize_value",
    "validate_api_key",
]

HOST_VARIABLE = "QBIT_HOST"
USER_VARIABLE = "QBIT_USER"
PASSWORD_VARIABLE = "QBIT_PASSWORD"
API_KEY_VARIABLE = "QBIT_API_KEY"
# A command that prints the password, for the reader of the settings to run.
PASSWORD_COMMAND_VARIABLE = "QBIT_PASSWORD_COMMAND"
CONNECTION_VARIABLES: tuple[str, str, str, str] = (
    HOST_VARIABLE,
    USER_VARIABLE,
    PASSWORD_VARIABLE,
    API_KEY_VARIABLE,
)


def normalize_value(value: str) -> str:
    """Return a connection value as every reader of the settings takes it."""
    return value.strip()


@dataclass(frozen=True)
class QbitConfig:
    """Store qBittorrent connection settings.

    A non-empty `api_key` is the credential and `username` and `password`
    are not used; `repr` shows neither secret, nor the host, which may
    carry credentials. `network` holds the proxy and certificate variables
    of this connection alone, `None` for one that is not set; without it,
    they are those of the process.
    """

    host: str = field(repr=False)
    username: str = ""
    password: str = field(default="", repr=False)
    api_key: str = field(default="", repr=False)
    network: Mapping[str, str | None] | None = field(
        default=None, repr=False, compare=False
    )


ANY_CREDENTIALS = (
    f"{API_KEY_VARIABLE} (or {USER_VARIABLE} and {PASSWORD_VARIABLE})"
)
"""Both ways to authenticate, for a text that has no configuration to ask."""


def credential_names(config: QbitConfig | None) -> str:
    """Name the variables `config` authenticates with, as a phrase."""
    if config is None:
        return ANY_CREDENTIALS
    if config.api_key:
        return API_KEY_VARIABLE
    return f"{USER_VARIABLE} and {PASSWORD_VARIABLE}"


# The first that is set counts, as for `qbittorrentapi`.
_CERTIFICATE_SWITCHES = (
    "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
)


def certificate_check_off_by(
    settings: Mapping[str, str | None],
) -> str | None:
    """Name the variable of `settings` that turns the certificate check off,
    `None` while certificates are checked: by default, and against a bundle
    whatever that variable says, as `requests` does."""
    for name in _CERTIFICATE_SWITCHES:
        value = settings.get(name)
        if value is None:
            continue
        said = value.strip().casefold()
        if said in ("", "0", "false", "no", "off"):
            return None
        if said not in ("1", "true", "yes", "on"):
            raise InvalidInputError(
                f"{name} must be 1, true, yes or on to turn the certificate "
                "check off, or 0, false, no, off or empty to keep it."
            )
        bundles = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
        return None if any(map(settings.get, bundles)) else name
    return None


def _is_latin_1(value: str) -> bool:
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def validate_api_key(api_key: str) -> str:
    """Return `api_key`, or raise when it cannot travel in an HTTP header.

    A line break, a control character or a character outside Latin-1 is
    refused before anything is sent. The message never quotes the key.
    """
    if not api_key.isprintable() or not _is_latin_1(api_key):
        raise InvalidInputError(
            f"{API_KEY_VARIABLE} holds a line break, a control character or "
            "a character that cannot be sent in an HTTP header. Copy the "
            "key again from the qBittorrent WebUI."
        )
    return api_key
