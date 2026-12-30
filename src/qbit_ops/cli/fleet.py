"""One command over several instances: how they are read, and how one plan
for all of them is confirmed and applied."""

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import unquote, urlsplit

import typer

from qbit_core.config import QbitConfig
from qbit_core.errors import ErrorCategory
from qbit_core.features.shared_files import FreedEstimate, UnknownFreed
from qbit_core.shared.execution import (
    ExecutionDecision,
    ExecutionPolicy,
    MutationStatus,
)
from qbit_core.shared.search import SearchMode, SearchResults, search_snapshots
from qbit_core.shared.selection import Selection
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.instance_option import SEVERAL_INSTANCES
from qbit_ops.config import (
    ConfigError,
    load_qbit_config,
    named_instance,
    reading_instance,
    selected_instances,
)

# Faults of the command line or the files: no instance would answer them.
_FOR_EVERY_INSTANCE = (
    ErrorCategory.INVALID_INPUT,
    ErrorCategory.CONFIGURATION,
)


@dataclass
class Step:
    """What one instance is to receive, planned and not yet applied."""

    matched: int
    targets: int  # how many torrents would change
    policy: ExecutionPolicy
    refusal: str  # said when nothing may be asked
    incomplete: Callable[[], bool] | None
    show: Callable[[MutationStatus], None]
    details: Callable[[bool], None] | None
    then: Callable[[bool], None] | None
    question: str | None
    apply: Callable[[], None] | None = None  # `None`: nothing to change
    instance: str = ""
    applied: bool = False
    # For the one question over several instances: how it starts, and what
    # the change cannot take back.
    question_start: str = "Apply to"
    lasting: str = ""


@dataclass
class _Batch:
    steps: list[Step] = field(default_factory=list)
    payloads: list[dict[str, Any]] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    instance: str = ""
    # What was asked once, a passkey included.
    answers: dict[str, Any] = field(default_factory=dict, repr=False)
    stopped: bool = False  # no instance can be planned any more


_batch: _Batch | None = None
# What one command over several instances keeps from one to the next.
_held: dict[str, Any] | None = None


@contextmanager
def _holding() -> Iterator[None]:
    global _held
    previous, _held = _held, {}
    try:
        yield
    finally:
        _held = previous


def held(name: str, make: Callable[[], Any]) -> Any:
    """What `make` returns, made once for all the instances of the command."""
    if _held is None:
        return make()
    if name not in _held:
        _held[name] = make()
    return _held[name]


def once[Answer](question: str, ask: Callable[[], Answer]) -> Answer:
    """What `ask` returns, asked a single time for all the instances: standard
    input and a prompt cannot be read again for the next one."""
    if _batch is None:
        return ask()
    if question not in _batch.answers:
        try:
            _batch.answers[question] = ask()
        except typer.Exit:
            _batch.stopped = True
            raise
    return _batch.answers[question]


def planning() -> bool:
    """Whether a mutation is planned now, to be applied with the others."""
    return _batch is not None


def add(step: Step) -> None:
    assert _batch is not None
    step.instance = _batch.instance
    _batch.steps.append(step)


def named(payload: dict[str, Any]) -> dict[str, Any]:
    """`payload` naming its instance, once the configuration lists some."""
    name = named_instance()
    return payload if name is None else {"instance": name, **payload}


def emit_json(payload: dict[str, Any]) -> None:
    """Print the JSON of a mutation, or keep it for the one document."""
    if _batch is None:
        rendering.print_json_output(named(payload))
    else:
        _batch.payloads.append(named(payload))


def _refuse_unreadable(names: tuple[str, ...]) -> dict[str, QbitConfig]:
    """A configuration fault of any instance is found before anything is
    sent to one. Returns each configuration."""
    configs = {}
    for name in names:
        with reading_instance(name), error_boundary.about_instance(name):
            try:
                configs[name] = load_qbit_config(apply_settings=False)
            except ConfigError as error:
                error_boundary.fail_configuration(error)
    return configs


def _place(host: str) -> tuple[object, ...]:
    """Where `host` leads and the user it names, the same however it is
    written. Compared, never shown: it may hold a password."""
    text = host.strip()
    try:
        parts = urlsplit(text if "://" in text else f"http://{text}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return (host,)
    user = unquote(parts.username or "")
    return (parts.scheme, parts.hostname, port, parts.path.rstrip("/"), user)


def _refuse_twins(configs: dict[str, QbitConfig]) -> None:
    """Two names of one instance would send it the same change twice."""
    # By place: whether a key is used there, and which name used each
    # credential first.
    seen: dict[tuple[object, ...], tuple[bool, dict[str, str]]] = {}
    for name, config in configs.items():
        keyed = bool(config.api_key)
        place_keyed, names = seen.setdefault(_place(config.host), (keyed, {}))
        if keyed == place_keyed:
            first = names.setdefault(config.api_key or config.username, name)
        else:
            # A login and a key at one place may be one account.
            first = next(iter(names.values()))
        if first != name:
            error_boundary.fail_configuration(
                ConfigError(
                    f"{first} and {name} are at one address and may be one "
                    "instance: give --instance only one of them."
                )
            )


@contextmanager
def _one_of_several(name: str) -> Iterator[None]:
    with reading_instance(name), error_boundary.about_instance(name):
        yield


def gather[Answer](
    collect: Callable[[], Answer],
) -> tuple[list[tuple[str, Answer]], list[str]]:
    """What `collect` reads on each instance, one after the other, and the
    instances that did not answer, each named with its error."""
    names = selected_instances()
    _refuse_unreadable(names)
    answers: list[tuple[str, Answer]] = []
    failed: list[str] = []
    with _holding():
        for name in names:
            with _one_of_several(name):
                error_boundary.last_app_error = None
                try:
                    with error_boundary.qbit_error_boundary():
                        answers.append((name, collect()))
                except typer.Exit:
                    if _for_every_instance():
                        raise
                    failed.append(name)
    return answers, failed


def _for_every_instance() -> bool:
    error = error_boundary.last_app_error
    return (
        error is not None
        and error.category in _FOR_EVERY_INSTANCE
        # A configuration error, but of this instance's paths only.
        and error.code != error_boundary.NO_FILE_FOUND
    )


def report_each[Answer](
    output_format: rendering.OutputFormat,
    collect: Callable[[], Answer],
    show: Callable[[Answer], None],
    *,
    quiet: bool = False,
) -> ExitCode:
    """Read, then show: once, or under each instance's name when several.

    Returns `ERROR` when an instance was not read, and exits when none was.
    """
    if not selected_instances():
        show(collect())
        return ExitCode.SUCCESS
    answers, failed = gather(collect)
    if not answers:
        raise typer.Exit(code=ExitCode.ERROR)
    sections = (
        nullcontext(_say_nothing)
        if quiet
        else rendering.instance_sections(output_format, failed)
    )
    with sections as start:
        for name, answer in answers:
            start(name)
            with _one_of_several(name):
                show(answer)
    return ExitCode.ERROR if failed else ExitCode.SUCCESS


def _say_nothing(_: str) -> None:
    pass


def answered(failed: list[str]) -> list[dict[str, Any]]:
    """For a machine format: every instance, and whether it was read."""
    return [
        {"instance": name, "read": name not in failed}
        for name in selected_instances()
    ]


type Listed = tuple[Selection, dict[str, int] | None, FreedEstimate | None]


def _keyed_snapshot(snapshot: TorrentSnapshot, name: str) -> TorrentSnapshot:
    return replace(snapshot, hash=rendering.at_instance(snapshot.hash, name))


def merged_selections(answers: list[tuple[str, Listed]]) -> Listed:
    """One list out of the lists of several instances, each torrent keyed by
    its instance and hash so that sorting and limiting go over them all."""
    matched: list[TorrentSnapshot] = []
    counts: dict[str, int] | None = None
    freed: dict[str, int | None] | None = None
    at_least: set[str] = set()
    because: dict[str, UnknownFreed] = {}
    for name, (selection, tracked, estimate) in answers:
        matched += (_keyed_snapshot(one, name) for one in selection.matched)
        if tracked is not None:
            counts = {} if counts is None else counts
            counts |= {
                rendering.at_instance(key, name): count
                for key, count in tracked.items()
            }
        if estimate is not None:
            freed = {} if freed is None else freed
            freed |= {
                rendering.at_instance(key, name): size
                for key, size in estimate.freed.items()
            }
            at_least |= {
                rendering.at_instance(key, name) for key in estimate.at_least
            }
            because |= {
                rendering.at_instance(key, name): cause
                for key, cause in estimate.unknown_because.items()
            }
    selection = replace(
        answers[0][1][0],
        scanned=sum(read[0].scanned for _, read in answers),
        matched=tuple(matched),
    )
    estimate = (
        None
        if freed is None
        else FreedEstimate(freed, frozenset(at_least), because)
    )
    return selection, counts, estimate


def merged_search(
    answers: list[tuple[str, SearchResults]],
    query: str,
    *,
    mode: SearchMode,
    limit: int,
) -> SearchResults:
    """The hits of several instances, ranked together."""
    corpus = [
        _keyed_snapshot(hit.torrent, name)
        for name, results in answers
        for hit in results.hits
    ]
    ranked = search_snapshots(
        corpus,
        query,
        mode=mode,
        hash_min_length=8,
        limit=limit,
        scanned=sum(results.scanned for _, results in answers),
    )
    return replace(
        ranked,
        wasted_unreported=any(one.wasted_unreported for _, one in answers),
    )


def reads_several[Command: Callable[..., Any]](command: Command) -> Command:
    """Declare a command that gathers from several instances itself."""
    setattr(command, SEVERAL_INSTANCES, True)
    return command


def changes_several[Command: Callable[..., Any]](command: Command) -> Command:
    """Declare a mutation that runs over several instances: `command` plans
    each one through `run_mutation`, then one plan is confirmed and applied.
    """

    @functools.wraps(command)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        names = selected_instances()
        if not names:
            command(*args, **kwargs)
            return
        _run_batch(names, functools.partial(command, *args, **kwargs), kwargs)

    setattr(wrapper, SEVERAL_INSTANCES, True)
    return wrapper  # type: ignore[return-value]


def _run_batch(
    names: tuple[str, ...],
    plan_one: Callable[[], None],
    arguments: dict[str, Any],
) -> None:
    global _batch
    if arguments.get("hashes_from") is not None:
        error_boundary.fail(
            "--hashes-from lists the torrents of one instance: give "
            "--instance NAME.",
            ErrorCategory.INVALID_INPUT,
            exit_code=ExitCode.INVALID_USAGE,
        )
    _refuse_twins(_refuse_unreadable(names))
    machine_readable = (
        arguments.get("output_format") == rendering.OutputFormat.json
    )
    batch = _batch = _Batch()
    try:
        with _holding():
            with rendering.change_of_several(names) as start:
                for name in names:
                    start(name)
                    batch.instance = name
                    _plan(batch, name, plan_one)
            _apply(batch, names, machine_readable)
    finally:
        _batch = None
    if machine_readable:
        told = {payload["instance"] for payload in batch.payloads}
        rendering.print_json_output(
            {
                "instances": batch.payloads
                + [
                    {"instance": name, "failed": True}
                    for name in batch.failed
                    if name not in told
                ]
            }
        )
    if batch.failed:
        raise typer.Exit(code=ExitCode.ERROR)
    if all(step.matched == 0 for step in batch.steps):
        raise typer.Exit(code=ExitCode.NO_MATCH)


def _plan(batch: _Batch, name: str, plan_one: Callable[[], None]) -> None:
    with _one_of_several(name):
        error_boundary.last_app_error = None
        try:
            plan_one()
        except typer.Exit as stop:
            if stop.exit_code == ExitCode.NO_MATCH:
                return
            if batch.stopped or _for_every_instance():
                raise
            # It receives nothing, even if it answers before the apply.
            batch.failed.append(name)


def _apply(
    batch: _Batch, names: tuple[str, ...], machine_readable: bool
) -> None:
    ready = [step for step in batch.steps if step.apply is not None]
    decision = ready[0].policy.decide() if ready else None
    if decision is ExecutionDecision.REFUSE_NON_INTERACTIVE:
        error_boundary.fail(ready[0].refusal)
    if decision is ExecutionDecision.APPLY_WITH_PROMPT:
        _confirm(ready, batch.failed, machine_readable)
    with rendering.change_of_several(names) as start:
        if decision not in (None, ExecutionDecision.PREVIEW_ONLY):
            _apply_each(batch, ready, start)
        for step in batch.steps:
            # A failed instance is not told as previewed: it is named failed.
            if step.then is None or step.instance in batch.failed:
                continue
            start(step.instance)
            with _one_of_several(step.instance):
                try:
                    step.then(step.applied)
                except typer.Exit as stop:
                    if stop.exit_code != ExitCode.NO_MATCH:
                        _mark_failed(batch, step.instance)


def _confirm(
    ready: list[Step], left_out: list[str], machine_readable: bool
) -> None:
    for step in ready:
        if step.question is not None:
            rendering.print_before_question(f"{step.instance}: {step.question}")
    counts = ", ".join(
        f"{step.instance} ({step.targets} "
        f"torrent{'' if step.targets == 1 else 's'})"
        for step in ready
    )
    question = [f"{ready[0].question_start} {counts}?", ready[0].lasting]
    if left_out:
        question.append(f"Nothing is sent to {', '.join(left_out)}.")
    if not rendering.confirm(" ".join(filter(None, question))):
        if not machine_readable:
            rendering.print_cancelled()
        # An instance left out is a failure, whatever the answer.
        exit_code = ExitCode.ERROR if left_out else ExitCode.SUCCESS
        raise typer.Exit(code=exit_code)


def _mark_failed(batch: _Batch, name: str) -> None:
    if name not in batch.failed:
        batch.failed.append(name)


def _apply_each(
    batch: _Batch, ready: list[Step], start: Callable[[str], None]
) -> None:
    """Apply each plan in turn. A failure is named and the next instance
    still receives its own plan; an interruption stops there."""
    done: list[str] = []
    for position, step in enumerate(ready):
        assert step.apply is not None
        start(step.instance)
        with _one_of_several(step.instance):
            try:
                with error_boundary.qbit_error_boundary():
                    # Its own TLS and proxy settings, as they were planned.
                    load_qbit_config()
                    step.apply()
            except typer.Exit:
                _mark_failed(batch, step.instance)
                continue
            except BaseException:
                _say_where(done, ready[position:])
                raise
            step.applied = True
            done.append(step.instance)
            status = MutationStatus.APPLIED
            if step.incomplete is not None and step.incomplete():
                status = MutationStatus.INCOMPLETE
                _mark_failed(batch, step.instance)
            step.show(status)
            if step.details is not None:
                step.details(True)
    if batch.failed:
        rendering.print_error(
            f"Applied on: {', '.join(done) or 'no instance'}. Not applied, or "
            f"not entirely: {', '.join(batch.failed)}. Nothing is retried: "
            "preview one with --instance NAME to see what is left."
        )


def _say_where(done: list[str], left: list[Step]) -> None:
    rest = ", ".join(step.instance for step in left[1:])
    rendering.print_error(
        f"Applied on: {', '.join(done) or 'no instance'}. Interrupted on "
        f"{left[0].instance}, where some changes may have been made."
        + (f" Not started: {rest}." if rest else "")
    )
