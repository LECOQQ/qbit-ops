# 🗃️ Roadmap Archive

Completed `qbit-ops` milestones.

---

## v0.7.2 and v0.7.1 -- patch releases

Released: 2026-12-07 and 2026-10-30

### Shipped

- Credentials kept out of the connection error
- No fallback to plain HTTP for an https host
- Spreadsheet formulas neutralised in CSV output
- A security policy, a pull request template and issue forms

[Release notes →](https://github.com/LECOQQ/qbit-ops/releases/tag/v0.7.2)

---

## v0.7.0 -- 🤝 Playing with Others

Released: 2026-10-27

> Let other programs, and other instances, use `qbit_core`.

### Shipped

- `qbit_core` as a versioned library: `__version__`, a declared public surface, `docs/LIBRARY.md`
- Transfer controls: read and change global speed limits and the alternative mode
- Named instances
- A request timeout for library consumers

[Release notes →](https://github.com/LECOQQ/qbit-ops/releases/tag/v0.7.0)

---

## v0.6.0 -- 🚪 Come On In

Released: 2026-09-04

> Easy to arrive at, and cheaper to keep running.

### Shipped

- One-line install on a machine with no Python at all
- Shell completion for closed sets, and for your own categories, tags and tracker hosts, from a cache filled by ordinary use
- `--sort` on `torrents list` and `trackers list`
- Reconfiguring a running TUI, without restarting it
- A rate graph that keeps sampling while you work elsewhere
- Fewer API calls per refresh

[Release notes →](https://github.com/LECOQQ/qbit-ops/releases/tag/v0.6.0)

---

## v0.5.0 -- 📚 Know Your Library -- Part 2

Released: 2026-08-24

> Find anything. Understand what is happening.

### Shipped

- Deterministic search
- Shared filters and search across CLI and TUI
- Trackers inventory
- Library statistics
- Per-tracker statistics
- Tracker health inventory and per-torrent tracker verdicts
- Stall, error and inactivity filters, composable across CLI and TUI
- Health that answers "must I act"
- Bulk category and tag management
- Bulk rate limiting, per torrent or library-wide
- Composable filtering across mutating operations
- Machine-readable results for every mutation
- JSONL output
- Experimental MCP server, read-only and bounded
- Guided connection setup, from the CLI or the TUI
- Duration-range filters on the TUI

[Release notes →](https://github.com/LECOQQ/qbit-ops/releases/tag/v0.5.0)

---

## v0.4.0 -- 📚 Know Your Library -- Part 1

Released: 2026-08-13

> Know your library. Then act on exactly what you mean.

### Shipped

- Composable torrent selection model
- Selection shared across listing and bulk mutations
- Completion-date and inactivity filtering
- Tracker inclusion/exclusion predicates
- `.torrent` import from file, directory and ZIP
- Additive backup metadata restore
- Guarded torrent deletion
- Instance/version diagnostics
- PyPI distribution via Trusted Publishing

[Release notes →](https://github.com/LECOQQ/qbit-ops/releases/tag/v0.4.0)
