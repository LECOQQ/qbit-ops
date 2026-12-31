"""Own CLI-facing input validation and parameter normalization.

Rejects an unsupported `--format` or a blank `--hash`/`--tracker`/etc.
before any qBittorrent API call. Deliberately narrow -- this is not a
second domain validation layer;
domain rules (torrent filter combinations, tracker template shape,
mutation planning) stay in their own modules (`qbit_core.features.torrents`,
`qbit_core.features.trackers`, ...).
"""

import os
import sys
from collections.abc import Callable
from typing import BinaryIO, NoReturn

import typer

from qbit_core.errors import ErrorCategory, InvalidInputError, require_non_blank
from qbit_core.features.torrent_import import is_absolute_path
from qbit_core.features.torrents import (
    NO_RATE_LIMIT_MESSAGE,
    NO_TAG_NAME_MESSAGE,
)
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    check_passkey_template,
    describe_tracker_url,
    is_link_or_credential,
    make_control_characters_visible,
    normalize_tracker_host,
)
from qbit_core.shared.parsers import parse_rate
from qbit_core.shared.selection import (
    HashListError,
    ListedHash,
    normalize_tags,
    parse_hash_list,
)
from qbit_core.shared.sorting import SortDirection
from qbit_ops.cli import rendering
from qbit_ops.cli.error_boundary import fail
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.rendering import ListFormat, OutputFormat, StatusFormat
from qbit_ops.cli.wording import cli_message, link_as_name

# Every read-only command uses the same `qbit_ops.cli.rendering.OutputFormat`
# enum and the same `--format` option, but not every command can
# meaningfully render every format (see docs/COMMANDS.md "Format Support
# Matrix"). This table is the single source of truth: both
# `validate_format_support` and the CLI test suite read it, so the
# implementation, its validation, and its tests cannot
# drift apart.
FORMAT_SUPPORT: dict[
    str, frozenset[OutputFormat | ListFormat | StatusFormat]
] = {
    "status": frozenset(StatusFormat),
    "connection_check": frozenset(OutputFormat),
    "connection_list": frozenset(OutputFormat),
    "doctor": frozenset(OutputFormat),
    "version": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "report": frozenset(OutputFormat),
    "torrents_list": frozenset(ListFormat),
    "torrents_stats": frozenset(OutputFormat),
    "peers": frozenset(OutputFormat),
    "torrents_categories": frozenset(OutputFormat),
    "torrents_inspect": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "torrents_import": frozenset({OutputFormat.table, OutputFormat.json}),
    # Bulk actions: table or json, never jsonl/csv -- a mutation
    # produces one result, not a stream of rows.
    "torrents_pause": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_resume": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_start": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_reannounce": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_delete": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_category_set": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_category_clear": frozenset(
        {OutputFormat.table, OutputFormat.json}
    ),
    "torrents_tag_add": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_tag_remove": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_throttle": frozenset({OutputFormat.table, OutputFormat.json}),
    "torrents_search": frozenset(OutputFormat),
    "backup_restore": frozenset({OutputFormat.table, OutputFormat.json}),
    "trackers_list": frozenset(OutputFormat),
    "trackers_status": frozenset(OutputFormat),
    "trackers_inspect": frozenset(OutputFormat),
    "trackers_export": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "backup_export": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "backup_diff": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "explain_torrent": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
    "explain_tracker": frozenset(
        {OutputFormat.table, OutputFormat.json, OutputFormat.jsonl}
    ),
}


def format_metavar(command: str) -> str:
    """The `--format` values `command` accepts, as its help lists them."""
    supported = FORMAT_SUPPORT[command]
    return f"<{'|'.join(f for f in OutputFormat if f in supported)}>"


def validate_format_support(
    command_id: str,
    output_format: OutputFormat | ListFormat,
) -> None:
    """Reject a format a command cannot meaningfully render.

    Called before any qBittorrent API call, so an unsupported format
    fails fast without a network round-trip. `table` and `json` are
    supported by every command; `jsonl` and `csv` are only offered where
    they have a stable, non-artificial representation (see
    `FORMAT_SUPPORT` above).
    """
    supported = FORMAT_SUPPORT[command_id]
    if output_format in supported:
        return

    supported_names = ", ".join(sorted(fmt.value for fmt in supported))
    fail(
        f"--format {output_format.value} is not supported here "
        f"(no stable representation). Supported formats: {supported_names}."
    )


def validate_hash_option(
    value: str | None, *, option_name: str = "--hash"
) -> str | None:
    """Reject a blank/whitespace-only `--hash` before any API call.

    Returns `None` unchanged so callers can keep treating "not
    provided" and "validated, non-blank value" as the only two cases.
    """
    if value is None:
        return None
    try:
        return require_non_blank(value, field_name=option_name)
    except InvalidInputError as error:
        fail(str(error), ErrorCategory.INVALID_INPUT)


def one_hash_option(values: list[str] | None) -> str | None:
    """The `--hash` of a command that reads one torrent."""
    if values is not None and len(values) > 1:
        fail(
            "This command reads one torrent: give --hash once.",
            ErrorCategory.INVALID_INPUT,
        )
    return validate_hash_option(values[0]) if values else None


MAX_HASH_LIST_BYTES = 16 * 1024 * 1024


def read_hash_list(
    source: str | None,
    *,
    dry_run: bool,
    assume_yes: bool,
    stdin_taken_by: str | None = None,
) -> tuple[ListedHash, ...] | None:
    """Read the `--hashes-from` list, or `None` when the option is absent.

    Every refusal comes before any API call. Standard input that carries
    the list can neither confirm nor serve `stdin_taken_by`.
    """
    if source is None:
        return None
    from_stdin = _is_standard_input(source)
    if from_stdin:
        if stdin_taken_by is not None:
            fail(
                "--hashes-from cannot read standard input here: "
                f"{stdin_taken_by}. Give it a file.",
                ErrorCategory.INVALID_INPUT,
            )
        if not dry_run and not assume_yes:
            fail(
                "--hashes-from on standard input with --no-dry-run also "
                "needs --yes: standard input cannot confirm too.",
                ErrorCategory.INVALID_INPUT,
            )
        if sys.stdin is None or rendering.input_is_a_terminal():
            _fail_unreadable_list(
                "Standard input is a terminal or closed: pipe the list into "
                "it, or give --hashes-from a file."
            )
    try:
        if from_stdin:
            data = _read_to_the_end(sys.stdin.buffer)
        else:
            with open(source, "rb") as stream:
                data = stream.read(MAX_HASH_LIST_BYTES + 1)
    except OSError as error:
        _fail_unreadable_list(
            f"Cannot read the list of hashes: {error.strerror}."
        )
    if len(data) > MAX_HASH_LIST_BYTES:
        _fail_unreadable_list("The list of hashes is larger than 16 MiB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        _fail_unreadable_list("The list of hashes is not UTF-8 text.")
    try:
        return parse_hash_list(text)
    except HashListError as error:
        fail(str(error), ErrorCategory.INVALID_INPUT)


def _read_to_the_end(stream: BinaryIO) -> bytes:
    """Read until the end of input, or one byte past the size limit.

    A non-blocking pipe hands out what it has, then `None`: applying that
    part would pass a cut list off as the whole one.
    """
    data = bytearray()
    while len(data) <= MAX_HASH_LIST_BYTES:
        chunk = stream.read(MAX_HASH_LIST_BYTES + 1 - len(data))
        if chunk is None:
            _fail_unreadable_list(
                "Cannot read the list of hashes: standard input is "
                "non-blocking and had nothing ready."
            )
        if not chunk:
            break
        data += chunk
    return bytes(data)


def _is_standard_input(source: str) -> bool:
    """Report whether `source` is standard input, however it is spelled."""
    if source == "-":
        return True
    try:
        return os.path.samestat(os.stat(source), os.fstat(0))
    except OSError:
        return False


def _fail_unreadable_list(message: str) -> NoReturn:
    fail(
        message,
        ErrorCategory.INVALID_INPUT,
        exit_code=ExitCode.INVALID_USAGE,
    )


def _checked_tracker_value(value: str, *, may_be_template: bool) -> str:
    """Return `value` stripped, or refuse it as a usage error.

    No refusal quotes the value: it may hold a passkey.
    """
    stripped = value.strip()
    if stripped == "":
        raise typer.BadParameter("must not be empty or whitespace-only.")
    try:
        if may_be_template and PASSKEY_PLACEHOLDER in stripped:
            check_passkey_template(stripped)
        else:
            normalize_tracker_host(stripped)
    except InvalidInputError as error:
        message = str(error)
        raise typer.BadParameter(
            make_control_characters_visible(message)
        ) from None
    return stripped


def check_tracker_host(value: str | None) -> str | None:
    """Option callback: one tracker, read for its host and port."""
    if value is None:
        return None
    return _checked_tracker_value(value, may_be_template=False)


def check_inspected_tracker(value: str | None) -> str | None:
    """Option callback for `trackers inspect`, which also takes the marker
    of a peer discovery mechanism (`** [DHT] **`).
    """
    # A host reads in lowercase: these three identities are markers only.
    if value is not None and describe_tracker_url(value).identity in (
        "DHT",
        "PeX",
        "LSD",
    ):
        return value.strip()
    return check_tracker_host(value)


def check_tracker_hosts(values: list[str]) -> list[str]:
    """Option callback: a repeatable tracker filter."""
    return [
        _checked_tracker_value(value, may_be_template=False) for value in values
    ]


def check_tracker_source(value: str | None) -> str | None:
    """Option callback: a tracker a mutation rewrites or writes, which may
    also be a `{passkey}` template.
    """
    if value is None:
        return None
    return _checked_tracker_value(value, may_be_template=True)


def check_passkey_tracker(value: str | None) -> str | None:
    """Option callback for `replace-passkey`: the command judges a
    template itself, anything else is read as a host.
    """
    if value is not None and PASSKEY_PLACEHOLDER in value:
        return value
    return check_tracker_host(value)


def validate_category_name(value: str) -> str:
    """Reject a blank category name, or a link, before any API call."""
    try:
        name = require_non_blank(value, field_name="category")
    except InvalidInputError as error:
        fail(str(error), ErrorCategory.INVALID_INPUT)
    if is_link_or_credential(name):
        fail(link_as_name("A category"), ErrorCategory.INVALID_INPUT)
    return name


def validate_tag_names(values: list[str]) -> tuple[str, ...]:
    """Apply the shared tag normalization to one or more `tag add`/
    `tag remove` names, rejecting an empty result before any API call.
    """
    normalized = normalize_tags(values)
    if not normalized:
        fail(NO_TAG_NAME_MESSAGE, ErrorCategory.INVALID_INPUT)
    return normalized


def validate_new_tag_names(values: list[str]) -> tuple[str, ...]:
    """`validate_tag_names`, refusing a link too. `tag remove` takes one, to
    clean up after a mistake."""
    names = validate_tag_names(values)
    if any(map(is_link_or_credential, names)):
        fail(link_as_name("A tag"), ErrorCategory.INVALID_INPUT)
    return names


def _refuse_links(
    save_path: str | None, category: str | None, tags: list[str]
) -> None:
    """Refuse a link given to an option, unquoted: these values are printed
    back, and a link can hold a passkey."""
    values = {
        "--save-path": [save_path or ""],
        "--category": [category or ""],
        "--tag": normalize_tags(tags),
    }
    for option, given in values.items():
        if any(map(is_link_or_credential, given)):
            fail(
                f"{link_as_name(option)} 'torrents add' takes a link as a "
                "source."
            )


def validate_added_with(
    save_path: str | None, category: str | None, tags: list[str]
) -> tuple[str | None, tuple[str, ...]]:
    """Refuse what qBittorrent would not apply to an added torrent, before
    any API call. Return the category and the tags to send.
    """
    _refuse_links(save_path, category, tags)
    if category is not None:
        category = validate_category_name(category)
        # qBittorrent would drop such a name and add without a category.
        if "\\" in category or not all(category.split("/")):
            fail(
                "--category must not hold a backslash, start or end with a "
                "slash, or hold two slashes in a row."
            )
    # qBittorrent would put a relative path under its default folder.
    if save_path is not None and not is_absolute_path(save_path):
        fail("--save-path must be an absolute path on the qBittorrent server.")
    return category, validate_tag_names(tags) if tags else ()


def validate_rate_limits(
    download: str | None, upload: str | None
) -> tuple[int | None, int | None]:
    """Parse `--down`/`--up` into bytes per second, requiring at least one.

    `throttle` with neither option names no change at all, so it is
    refused before any qBittorrent call rather than applied as an
    expensive no-op. An option left out stays `None`: that direction is
    not touched, which is never the same as setting it to unlimited.
    """
    if download is None and upload is None:
        fail(
            f"{NO_RATE_LIMIT_MESSAGE} Options: --down, --up.",
            ErrorCategory.INVALID_INPUT,
        )
    try:
        return (
            None if download is None else parse_rate(download),
            None if upload is None else parse_rate(upload),
        )
    except OverflowError as error:
        fail(
            str(error),
            ErrorCategory.INVALID_INPUT,
            exit_code=ExitCode.INVALID_USAGE,
        )
    except InvalidInputError as error:
        fail(str(error), ErrorCategory.INVALID_INPUT)


def validate_sort_option[SortFieldT](
    sort: str | None,
    desc: bool,
    output_format: OutputFormat | ListFormat,
    *,
    parse_field: Callable[[str], SortFieldT],
) -> tuple[SortFieldT, SortDirection] | None:
    """Validate a `--sort`/`--desc` pair before any qBittorrent call.

    Returns `None` when `--sort` is absent -- the caller renders its
    existing default order unchanged. `--desc` alone is refused: there
    is no sort to reverse. `--sort` combined with a machine format is
    refused too: sorting is a rendering concern, and a machine format
    always renders the selection's own order, so the two flags together would
    silently mean two different things depending on `--format`.
    """
    if sort is None:
        if desc:
            fail("--desc requires --sort.", ErrorCategory.INVALID_INPUT)
        return None
    if output_format != OutputFormat.table:
        fail(
            f"--sort is not supported with --format {output_format.value}: "
            "sorting is a rendering concern, and machine formats always "
            "render the selection's own order. Sort at the caller instead.",
            ErrorCategory.INVALID_INPUT,
        )
    try:
        field = parse_field(sort)
    except ValueError as error:
        fail(cli_message(error))
    direction = SortDirection.DESCENDING if desc else SortDirection.ASCENDING
    return field, direction
