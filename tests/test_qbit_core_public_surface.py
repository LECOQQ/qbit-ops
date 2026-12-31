"""Verify `qbit_core`'s declared public surface stays truthful.

`__all__` in a `qbit_core` submodule is the explicit contract: what
`qbit_ops` and the external, Waitarr-representative consumer (see
`tests/test_qbit_core_isolated_wheel.py`) are allowed to depend on.
Before this, "public" meant only "no leading underscore" -- an ambient
default nobody had to declare, so nothing could ever drift from it.

Two things are checked against real source:

- every name a declared `__all__` lists actually exists on the module
  (catches a typo or a stale entry after a rename);
- every name `qbit_ops` or the Waitarr wheel test actually imports from
  a module that declares `__all__` is covered by it (catches a new,
  undeclared dependency creeping into the surface).

A third one compares every `__all__` with `_FROZEN_SURFACE`: a name
nothing in this repository imports would otherwise leave unseen.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from collections import defaultdict
from pathlib import Path

import qbit_core
import qbit_ops
from tests.support import production_python_files

CORE_PACKAGE_DIR = Path(qbit_core.__file__).parent
APP_PACKAGE_DIR = Path(qbit_ops.__file__).parent
WHEEL_TEST_FILE = Path(__file__).parent / "test_qbit_core_isolated_wheel.py"

# Every public name, per module. A new name is one more word here; a name
# leaves only in a release that announces it (docs/LIBRARY.md).
_FROZEN_SURFACE: dict[str, str] = {
    "qbit_core": """
        InvalidInputError QbitAuthenticationError QbitBannedError QbitConfig
        QbitConnectionError QbitCoreError __version__ create_qbit_client
    """,
    "qbit_core.config": """
        ANY_CREDENTIALS API_KEY_VARIABLE CONNECTION_VARIABLES HOST_VARIABLE
        PASSWORD_COMMAND_VARIABLE PASSWORD_VARIABLE QbitConfig USER_VARIABLE
        certificate_check_off_by credential_names normalize_value
        validate_api_key
    """,
    "qbit_core.errors": """
        AppError ErrorCategory InvalidInputError QbitAuthenticationError
        QbitBannedError QbitConnectionError RefusalCode require_non_blank
    """,
    "qbit_core.features.backup": """
        BackupExportError BackupRestorePlan BackupRestoreResult
        apply_backup_restore count_rss_rules diff_backup_exports
        export_destination_problem export_instance_state
        has_backup_diff load_export_file plan_backup_restore
        redact_backup_diff write_export_file
    """,
    "qbit_core.features.connection_setup": """
        ConnectionAttempt DEFAULT_HOST DEFAULT_USERNAME ENV_FILE_MODE
        EnvFileExistsError MaskingKind MaskingSource build_connection_config
        detect_masking_sources read_env_file_to_replace render_env_file
        render_env_line try_connection write_connection_env_file
    """,
    "qbit_core.features.category_moves": """
        CategoryMoves MoveDoubt UncertainMove describe_category_moves
        describe_category_moves_in_one judge_category_moves
        category_destinations
    """,
    "qbit_core.features.doctor": """
        CheckStatus ConnectionOutcome DoctorCheck DoctorReport
        collect_doctor_report doctor_exit_code doctor_report_to_csv_rows
        doctor_report_to_json_dict with_ignored_lines
    """,
    "qbit_core.features.explain": """
        Evidence ExplanationFinding ExplanationReport ExplanationSeverity
        build_torrent_explanation explain_torrent explain_tracker
        explanation_exit_code explanation_report_to_dict
        format_evidence_value NextAction NextStep explain_torrent_by_hash
        read_queue_preferences shown_report
    """,
    "qbit_core.features.hardlinks": """
        BIG_FILE_SHARE REREAD_TIME_LIMIT_SECONDS SCAN_TIME_LIMIT_SECONDS
        HardlinkScan LinkLibrary LinkState PathMap TorrentKey TorrentLinks
        UnknownLinks add_path_pair holds_known_torrent parse_path_map
        qbittorrent_folders reread_links scan_hardlinks without_path_pair
    """,
    "qbit_core.features.link_filter": """
        NoFileFoundError NotHardlinked Together is_not_hardlinked
    """,
    "qbit_core.features.shared_files": """
        DeleteFilesReport FreedEstimate MAX_FILE_LIST_READS MAX_USED_BY
        SharedFiles SharedReason TorrentRef UnknownFreed estimate_freed_bytes
        judge_delete_files bytes_on_disk bytes_selected judgement_basis
        judge_delete_files_lent FileLists estimate_freed_bytes_lent
    """,
    "qbit_core.features.space": """
        FREE_SPACE_SECONDS MAX_FREE_SPACE_READS DiskFreeSpace
        SpaceDisk SpaceFolder SpaceRest SpaceTorrent SpaceUsage
        build_space_usage disk_path free_space_by_disk free_space_of
        read_free_space read_free_space_lent split_smallest unread_paths
    """,
    "qbit_core.features.history": """
        Bucket Counter HistoryDay HistoryEvent HistoryGrouping HistoryReport
        HistoryRow Label LibraryReading MIDNIGHT_SLACK_SECONDS
        RecordedHistory RecorderState Silence Step TorrentReading Transfer
        add_amount advance history_report_to_csv history_report_to_dict
        kept_host library_reading local_day record report_history
    """,
    "qbit_core.features.peers": """
        CountryTraffic PeerTraffic TorrentTraffic merge_peer_traffic
        read_torrent_traffic torrents_worth_reading MAX_PEER_LOOKUPS
        PeerBreakdown PeerGroup PeerGrouping collect_peer_breakdown
        peer_breakdown_to_dict ConnectedPeer
    """,
    "qbit_core.features.stats": """
        LibraryStats TorrentStatsReport aggregate_library_stats
        collect_torrent_stats stats_report_to_csv_rows stats_report_to_dict
        validate_stats_request
    """,
    "qbit_core.features.status": """
        Health InstanceStats ServerStateCache StatusSnapshot TransferRates
        build_status_snapshot_from_data build_unavailable_snapshot
        collect_instance_stats collect_instance_stats_delta
        collect_status_snapshot redact_host shown_host snapshot_to_csv_rows
        snapshot_to_json_dict status_exit_code watch_status
        LIBRARY_REREAD_SECONDS LibraryCache collect_library_delta
        collect_watched_status read_server_versions read_transfer_rates
        StatusGlance UnreadableStatusError read_status_glance
        EngineLoad read_engine_load QueueSettings read_queue_settings
    """,
    "qbit_core.features.torrent_import": """
        AddOutcome AddSource TorrentAddPlan TorrentImportError
        TorrentImportPlan TorrentImportResult apply_torrent_add
        apply_torrent_import is_absolute_path parse_add_source parse_add_sources
        plan_torrent_add plan_torrent_import
        NOT_SENT_MESSAGE TorrentImportRead classify_torrent_import
        read_torrent_import
    """,
    "qbit_core.features.torrents": """
        BulkHashActionResult BulkTorrentActionPlan BulkTorrentChange
        CategoryNotFoundError HashActionOutcome HashActionStatus
        NO_RATE_LIMIT_MESSAGE
        NO_TAG_NAME_MESSAGE TRACKER_HEALTH_FILTER_VALUES TorrentBulkAction
        PartialDeleteError LinksChangedError
        apply_bulk_torrent_action build_bulk_action_plan_from_snapshot
        build_torrent_filter compute_torrent_tracker_health
        find_torrent get_peer_discovery_details
        get_safe_tracker_details inspect_filtered_torrents inspect_torrent
        known_tags list_category_usage list_torrent_snapshots
        pause_torrents_by_hash plan_bulk_torrent_action
        resolve_category_availability resume_torrents_by_hash search_torrents
        select_torrents select_torrents_from_items known_categories
        read_torrent_items read_torrent_trackers read_categories
        with_category_moves
    """,
    "qbit_core.features.tracker_status": """
        LentTrackerReads MAX_TRACKER_LOOKUPS
        TRACKER_STATUS_CSV_FIELDNAMES TrackerAggregate TrackerSortField
        TrackerStatusReport collect_tracker_status parse_tracker_sort_field
        sort_tracker_aggregates tracker_status_exit_code
        tracker_status_report_to_csv_rows tracker_status_report_to_dict
    """,
    "qbit_core.features.trackers": """
        AmbiguousSourceError PASSKEY_MIN_LENGTH PASSKEY_PLACEHOLDER
        PasskeyReplacementChange PasskeyReplacementPlan PasskeyUrlForm
        SafeTrackerIdentity TrackerAdditionChange TrackerAdditionPlan
        TrackerHealth TrackerMatchMode TrackerRemovalChange
        TrackerRemovalPlan TrackerReplacementChange TrackerReplacementPlan
        apply_tracker_addition apply_tracker_passkey_replacement
        apply_tracker_removal apply_tracker_replacement check_passkey_pair
        check_passkey_template compared_and_shown_host
        compute_tracker_aggregate_health describe_tracker_url
        export_tracker_state fill_passkey_template has_tracker_host
        inspect_tracker is_link_or_credential
        make_control_characters_visible normalize_tracker_host
        plan_passkey_rotation plan_tracker_addition
        plan_tracker_passkey_replacement plan_tracker_removal
        plan_tracker_replacement redact_tracker_identity
        sanitize_tracker_text shown_name tracker_host_or_none
        tracker_message_sanitizer without_keys
    """,
    "qbit_core.features.transfer": """
        SpeedLimits TransferInfo TransferSettings read_transfer_info
        read_transfer_settings set_alternative_limits set_alternative_mode
        set_global_limits RestoreOutcome TransferChanges
        TransferRestoreResult restore_transfer_settings
    """,
    "qbit_core.features.undo": """
        VALUE_KINDS ChangeRecord LeftUnchanged RecordedTorrent UndoPlan
        ValueChange apply_undo describe_change describe_undo foretold_notes
        irreversible_reason is_recordable_text is_recordable_tracker
        keep_applied plan_undo forget_uncreated shown_name with_outcome
    """,
    "qbit_core.features.unregistered": """
        KNOWN_UNREGISTERED_MESSAGES UnregisteredMessage are_unregistered
        is_unregistered_message
    """,
    "qbit_core.features.version": """
        VersionReport collect_version_report version_report_to_json_dict
    """,
    "qbit_core.instances": """
        DEFAULT_INSTANCE_NAME INSTANCES_VARIABLE QbitInstance
        instances_from_environment validate_instance_name
        DEFAULT_INSTANCE_VARIABLE InstanceVariables declared_instances
        default_instance instance_variables is_instance_variable
    """,
    "qbit_core.qbit.client": """
        RecoverableFailure classify_recoverable_qbit_failure
        create_qbit_client failure_motif failure_text is_qbit_error
        is_refused_login
        is_request_refused is_unreadable_answer UNREADABLE_ANSWER_MESSAGE
        UNENCODABLE_VALUE_MESSAGE send_once is_error_answer went_unanswered
        unauthorized_cause
    """,
    "qbit_core.qbit.address": """
        AT_SIGN split_host
    """,
    "qbit_core.qbit.fields": """
        get_active_tracker_urls get_field_as_int get_field_as_string
        get_field_as_tag_list get_optional_int get_transfer_rates
    """,
    "qbit_core.qbit.protocols": """
        QbitClient QbitTransferReader QbitTransferSettingsMutator
        QbitTransferSettingsReader QbitTorrentContentReader
    """,
    "qbit_core.shared.execution": """
        ExecutionDecision ExecutionPolicy MUTATION_RISK MutationOperation
        MutationStatus
    """,
    "qbit_core.shared.inspection": """
        Inspection has_seed_report select_and_inspect
    """,
    "qbit_core.shared.parsers": """
        format_byte_rate format_bytes format_exact_duration format_percentage
        parse_duration
        parse_duration_window parse_percentage parse_rate parse_ratio
        parse_seed_count parse_size UNLIMITED_RATE
    """,
    "qbit_core.shared.private_file": """
        private_mode_note write_private_text close_to_others
    """,
    "qbit_core.shared.query": """
        EXCLUDABLE KEYS STATES UNREGISTERED Query Token parse_query
        quoted split_values tokens unquoted written
    """,
    "qbit_core.shared.search": """
        SearchHit SearchMode SearchResults search_snapshots
    """,
    "qbit_core.shared.selection": """
        AmbiguousTorrentHashError Range ResolvedTorrent STATE_FILTER_VALUES
        Selection SelectionRequest TorrentFilter describe_torrent_filter
        format_category_label normalize_tokens torrent_filter_to_dict
        normalize_tags
        validate_selection_request SelectorRanges parse_selector_ranges
        HashListError ListedHash UnknownListedHashError parse_hash_list
    """,
    "qbit_core.shared.sorting": """
        SortDirection SortField SortOrder TorrentSortField
        parse_torrent_sort_field sort_torrent_snapshots
    """,
    "qbit_core.shared.torrent_states": """
        TorrentSnapshot TorrentVerdict build_torrent_snapshot
        classify_torrent_state describe_torrent_state_label is_stopped_state
        judge_torrent lacks_a_seed
    """,
}


def _qbit_core_module_names() -> list[str]:
    names = [qbit_core.__name__]
    for module_info in pkgutil.walk_packages(
        qbit_core.__path__, prefix=f"{qbit_core.__name__}."
    ):
        names.append(module_info.name)
    return sorted(names)


def _imports_from_qbit_core(source: str) -> dict[str, set[str]]:
    """Map each `qbit_core*` module imported-from to the names taken."""
    found: dict[str, set[str]] = defaultdict(set)
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (
                node.module == "qbit_core"
                or node.module.startswith("qbit_core.")
            )
        ):
            found[node.module].update(alias.name for alias in node.names)
    return found


def _qbit_ops_consumption() -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for path in production_python_files(APP_PACKAGE_DIR):
        for module, names in _imports_from_qbit_core(
            path.read_text(encoding="utf-8")
        ).items():
            found[module] |= names
    return found


def _waitarr_wheel_consumption() -> dict[str, set[str]]:
    """The embedded smoke script `test_qbit_core_isolated_wheel.py` runs
    against a `qbit_core`-only wheel -- the one external, Waitarr-facing
    contract this repo already exercises for real."""
    tree = ast.parse(WHEEL_TEST_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "_CONSUMER_SMOKE_SCRIPT"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    return _imports_from_qbit_core(node.value.value)
    raise AssertionError(
        f"{WHEEL_TEST_FILE} no longer defines _CONSUMER_SMOKE_SCRIPT as a "
        "plain string constant -- update this gate's extraction."
    )


def test_every_declared_all_entry_exists_on_its_module() -> None:
    for module_name in _qbit_core_module_names():
        module = importlib.import_module(module_name)
        declared = getattr(module, "__all__", None)
        if declared is None:
            continue
        missing = [name for name in declared if not hasattr(module, name)]
        assert not missing, f"{module_name}.__all__ names missing: {missing}"


def test_the_declared_surface_matches_the_frozen_snapshot() -> None:
    declared = {
        f"{module_name}.{name}"
        for module_name in _qbit_core_module_names()
        for name in getattr(importlib.import_module(module_name), "__all__", ())
    }
    frozen = {
        f"{module_name}.{name}"
        for module_name, names in _FROZEN_SURFACE.items()
        for name in names.split()
    }

    removed, added = sorted(frozen - declared), sorted(declared - frozen)
    assert not removed and not added, (
        f"public names removed from qbit_core: {removed}; "
        f"new ones to record in _FROZEN_SURFACE: {added}"
    )


def test_qbit_ops_and_waitarr_only_use_the_declared_surface() -> None:
    consumption: dict[str, set[str]] = defaultdict(set)
    for module, names in _qbit_ops_consumption().items():
        consumption[module] |= names
    for module, names in _waitarr_wheel_consumption().items():
        consumption[module] |= names

    violations: dict[str, set[str]] = {}
    for module_name, used_names in consumption.items():
        module = importlib.import_module(module_name)
        declared = getattr(module, "__all__", None)
        if declared is None:
            # No declared surface yet for this module -- not this
            # gate's job to force one into existence; see the
            # completeness check below for that.
            continue
        undeclared = used_names - set(declared)
        if undeclared:
            violations[module_name] = undeclared

    assert not violations, (
        "qbit_ops or the Waitarr wheel test import names not covered by "
        f"the module's declared __all__: {violations}"
    )


def test_the_library_doc_lists_status_and_explain_as_public() -> None:
    doc = Path(__file__).parent.parent / "docs" / "LIBRARY.md"
    listed = set(
        re.findall(
            r"^\| `(qbit_core[\w.]*)` \|",
            doc.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    )

    assert {"qbit_core.features.status", "qbit_core.features.explain"} <= listed
    assert listed <= set(_FROZEN_SURFACE)


def test_every_consumed_module_declares_a_surface() -> None:
    """A module `qbit_ops` or the Waitarr wheel test actually imports
    from must declare `__all__` -- otherwise a real dependency exists
    with no explicit contract behind it, exactly the gap this file
    closes."""
    consumption: dict[str, set[str]] = defaultdict(set)
    for module, names in _qbit_ops_consumption().items():
        consumption[module] |= names
    for module, names in _waitarr_wheel_consumption().items():
        consumption[module] |= names

    undeclared_modules = []
    for module_name in consumption:
        module = importlib.import_module(module_name)
        if getattr(module, "__all__", None) is None:
            undeclared_modules.append(module_name)

    assert not undeclared_modules, (
        "modules with a real cross-package consumer but no declared "
        f"__all__: {sorted(undeclared_modules)}"
    )
