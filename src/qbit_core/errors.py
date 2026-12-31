"""Shared error categories and structured domain exceptions.

`ErrorCategory` is a semantic label, not a numeric exit code: several
categories can share a command's exit code, and the same category can
map to different codes across commands. See docs/ERRORS_AND_EXIT_CODES.md.
"""

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "AppError",
    "ErrorCategory",
    "InvalidInputError",
    "QbitAuthenticationError",
    "QbitBannedError",
    "QbitConnectionError",
    "RefusalCode",
    "require_non_blank",
]


class ErrorCategory(StrEnum):
    """Classify why a command failed, independent of rendering or exit code."""

    INVALID_INPUT = "invalid_input"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"
    UNAVAILABLE = "unavailable"
    AUTHENTICATION = "authentication"
    CONFIGURATION = "configuration"
    CANCELLED = "cancelled"
    DOMAIN_FAILURE = "domain_failure"
    INTERNAL = "internal"


@dataclass(frozen=True)
class AppError:
    """Represent one handled failure.

    `code` is a short stable machine identifier, distinct from the
    process exit code. `target` is a safe identity (a hash prefix, a
    normalized tracker host) -- never a raw tracker URL or credential.
    """

    category: ErrorCategory
    code: str
    message: str
    remediation: str | None = None
    target: str | None = None


class QbitCoreError(Exception):
    """Base class of the shared domain exceptions.

    Some feature exceptions derive from a builtin only.
    """


class RefusalCode(StrEnum):
    """Name a refusal that a surface may word in its own terms.

    The comment on each member lists the `details` it comes with.
    """

    EXCLUSIVE_CRITERIA = "exclusive_criteria"  # first, second
    UNKNOWN_STATE = "unknown_state"  # value, excluded, supported
    UNKNOWN_TRACKER_HEALTH = "unknown_tracker_health"  # value, supported
    BLANK_TRACKER = "blank_tracker"  # excluded
    BLANK_TEXT = "blank_text"  # criterion
    LINK_AS_NAME = "link_as_name"  # criterion
    UNKNOWN_SORT_FIELD = "unknown_sort_field"  # value, supported
    IMPOSSIBLE_RANGE = "impossible_range"  # criterion, minimum, maximum
    EMPTY_TIME_WINDOW = "empty_time_window"  # criterion
    REQUIRED_AND_EXCLUDED = "required_and_excluded"  # criterion, value
    NO_TRACKER_WITH_TRACKER = "no_tracker_with_tracker"
    NO_TRACKER_WITH_EXCLUSION = "no_tracker_with_exclusion"
    NO_TRACKER_WITH_HEALTH = "no_tracker_with_health"
    NO_TRACKER_WITH_UNREGISTERED = "no_tracker_with_unregistered"
    INVALID_NAME_PATTERN = "invalid_name_pattern"  # reason
    HASH_NOT_ALONE = "hash_not_alone"
    HASH_LIST_NOT_ALONE = "hash_list_not_alone"
    ALL_NOT_ALONE = "all_not_alone"
    NO_SELECTOR = "no_selector"
    SEARCH_NEEDS_NO_TRACKER = "search_needs_no_tracker"  # fields
    REPORT_CANNOT_EXCLUDE = "report_cannot_exclude"
    AMBIGUOUS_SOURCE = "ambiguous_source"  # listing
    SOURCE_INDEX_OUT_OF_RANGE = "source_index_out_of_range"  # index, count


class InvalidInputError(QbitCoreError, ValueError):
    """Report a locally-invalid request, raised before any API call.

    `str(error)` uses terms no surface owns. A surface with words of its
    own for a refusal reads `code` and `details` instead.
    """

    def __init__(
        self,
        message: str,
        *,
        code: RefusalCode | None = None,
        **details: object,
    ) -> None:
        """Keep the neutral message, its code and its data."""
        super().__init__(message)
        self.code = code
        self.details = details


class QbitConnectionError(QbitCoreError, RuntimeError):
    """Report that qBittorrent could not be reached."""


class QbitAuthenticationError(QbitCoreError, RuntimeError):
    """Report that qBittorrent rejected the configured credentials."""


class QbitBannedError(QbitAuthenticationError):
    """Report that qBittorrent refused the login: the IP address is banned."""


def require_non_blank(value: str, *, field_name: str) -> str:
    """Return `value` stripped, raising `InvalidInputError` if blank."""
    normalized = value.strip()
    if normalized == "":
        raise InvalidInputError(
            f"{field_name} must not be empty or whitespace-only."
        )
    return normalized
