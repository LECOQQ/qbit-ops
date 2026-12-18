# 🗺️ Roadmap

`qbit-ops` aims at becoming a safe operations toolkit for qBittorrent power users, seedboxes and large torrent libraries.

> [!NOTE]
> This roadmap describes direction, not commitments. Features may move between releases as `qbit-ops` evolves.

> [!NOTE]
> A line describes a capability, never an implementation owed. When a
> capability turns out to already exist, the line is corrected against
> the code rather than a feature built to satisfy its wording.
> Enriching `doctor` and `explain`, and migrating a tracker URL, are not
> planned: `trackers replace`, `replace-passkey`, `add-if-present` and
> `remove` already serve the latter, and the former were found served
> elsewhere.

## 🔭 Later

### 🏭 Operate at Scale

> Select precisely. Operate on thousands of torrents safely.

- A canonical name for "no longer seeding"
- A trackers page in the TUI, read-only, with copyable commands
- Saved selectors
- Batch-aware reannounce and recheck
- State snapshots before bulk mutations (so far only speed limits, via `qbit_core.features.transfer`; torrent mutations are not covered)

### v0.8.0 - 🐉 Move Without Fear

> Move freely across disks, servers or qBittorrent instances without losing anything.

- Export migration state
- Migration validation and helpers
- Mass moving and renaming
- Recheck planner
- Path validation
- Orphan detection
- Storage-aware operations
- Duplicate-content detection

### v0.9.0 - 🛡️ Guardrails

> Making explicit what must never happen.

- Protected torrents
- Retention policies
- Tracker-specific protections
- Ratio, seed-time and absolute-upload constraints
- Potential HnR detection
- Warnings and hard stops before unsafe mutation
- Cleanup planner
- Policy-aware delete, move and pause
- Stale configuration and torrents detection

### v0.10.0 - ⚙️ Automation Toolkit

> Becoming a scriptable operational substrate.

- Machine-readable selectors
- Automation-friendly commands
- Reporting
- Config-driven operations
- Plan export/import

### v1.0.0 - 🦖 Safe qBittorrent Operations

> Stabilize. Harden. Evolve.

## 🗃️ Shipped

Completed milestones are archived in [docs/ROADMAP_ARCHIVE.md](docs/ROADMAP_ARCHIVE.md).
