---
title: "qBittorrent torrent filters: combine them on the command line"
description: "Every qbit-ops filter on one page: category, tag, state, age, size, ratio, tracker and more, combined and previewed before anything changes."
translation: fr/filtres/
---

# Filters

- The same filter twice means **or**: `--tag iso --tag keep`.
- Two different filters mean **and**: `--category linux --ratio-min 2`.
- `--exclude-` has the last word: an excluded torrent stays out.

The first rule is for the filters that take a name, a path, a state or a
verdict. `--tag-all` asks for every tag you repeat. A comma separates tags too:
`--tag iso,keep`. `--name-regex`, the `-min` and `-max` filters and the durations
take one value, and `--private` and `--public` are one switch: given twice, the
last one wins.

## 🪜 One filter at a time

On a library of 12 torrents:

```bash
qbit-ops torrents list                                        # 12 torrents
qbit-ops torrents list --category linux                       # 7
qbit-ops torrents list --category linux --inactive-for 90d    # 5
qbit-ops torrents list --category linux --inactive-for 90d \
  --ratio-min 2                                               # 3
qbit-ops torrents list --category linux --inactive-for 90d \
  --ratio-min 2 --exclude-tag keep                            # 2
```

![Twelve torrents in all. --category linux keeps 7 of them. Adding --inactive-for 90d leaves 5, then --ratio-min 2 leaves 3, and --exclude-tag keep leaves 2.](assets/filters-flow.svg)

Then give the same filters to the command that acts:

```bash
qbit-ops torrents delete --category linux --inactive-for 90d \
  --ratio-min 2 --exclude-tag keep                            # preview: 2
```

This preview keeps the files: `--with-data` deletes them too. Nothing is
written until you add `--no-dry-run`, which selects again: your library may
have changed since the preview.

## 🧰 Every filter

### Name and place

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--category` | `linux` | in this category, `uncategorized` for none; ignores case |
| `--exclude-category` | `tv` | outside this category |
| `--tag` | `iso` | with any of these tags; ignores case |
| `--tag-all` | `iso` | with every tag you repeat |
| `--exclude-tag` | `keep` | without this tag |
| `--save-path` | `/downloads/linux` | saved there or below; case-sensitive |
| `--exclude-save-path` | `/downloads/tv` | saved anywhere else |
| `--name-contains` | `debian` | whose name contains this text; ignores case |
| `--exclude-name` | `beta` | whose name does not contain it; ignores case |
| `--name-regex` | `"(?i)^debian"` | whose name matches; case-sensitive unless `(?i)` |

### State

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--state` | `seeding` | `downloading`, `seeding`, `checking`, `stalled`, `errored`, `stopped` or `unknown`; a stalled or stopped torrent is neither `seeding` nor `downloading`, but the Seeding view of the [TUI](tui/torrents.md) shows a finished stalled one |
| `--exclude-state` | `stopped` | not in this group; `seeding` or `downloading` here also excludes the stopped ones of that direction |
| `--completed` | | whose download is finished |
| `--incomplete` | | whose download is not finished |
| `--active` | | not stopped, even at 0 B/s |
| `--inactive` | | stopped |
| `--stalled` | | stalled, or forced and receiving nothing |
| `--errored` | | in error, or with missing files |

### Time

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--older-than` | `180d` | added longer ago |
| `--newer-than` | `7d` | added more recently |
| `--completed-before` | `90d` | that finished longer ago |
| `--completed-within` | `7d` | that finished more recently |
| `--inactive-for` | `90d` | that moved no data for that long |
| `--active-within` | `24h` | that moved data within that time |
| `--seeded-for` | `30d` | that seeded at least that long |

### Numbers

Each bound includes its own value.

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--size-min` | `20GiB` | this size or bigger |
| `--size-max` | `500MB` | this size or smaller |
| `--ratio-min` | `2` | with at least this share ratio |
| `--ratio-max` | `1` | with at most this share ratio |
| `--progress-min` | `95%` | downloaded at least this much |
| `--progress-max` | `0.5` | downloaded at most this much |
| `--uploaded-min` | `10GiB` | that uploaded at least this |
| `--uploaded-max` | `1GiB` | that uploaded at most this |
| `--seeds-min` | `3` | with at least this many [seeders](#seeders) |
| `--seeds-max` | `3` | with at most this many [seeders](#seeders) |
| `--wasted-min` | `1GiB` | with this much [wasted data](#wasted-data) |

### Tracker

`--tracker`, `--exclude-tracker`, `--tracker-health`, `--unregistered` and the
seeder bounds read the trackers of each torrent left. On an older qBittorrent
that is one request per torrent: narrow with a category or a state first.

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--tracker` | `tracker.example` | that announce to this `host[:port]` |
| `--exclude-tracker` | `tracker.example` | that do not announce to it |
| `--no-tracker` | | with no tracker; DHT, PeX and LSD are not trackers |
| `--tracker-health` | `critical` | with this [verdict](#tracker-health): `healthy`, `warning`, `critical`, `disabled` or `unknown` |
| `--unregistered` | | [refused by their trackers](#unregistered-torrents) as not registered |
| `--private` | | that are private (qBittorrent 5.0+) |
| `--public` | | that are public (qBittorrent 5.0+) |

### Files

| Filter | Example | Keeps torrents |
| --- | --- | --- |
| `--not-hardlinked` | | with no [hardlink](#hardlinks) outside your torrents; reads the files where the command runs |

## 📏 Units

| Kind | Write | Refused |
| --- | --- | --- |
| Size | `1024` (bytes), `KiB` to `PiB` (×1024), `KB` to `PB` (×1000) | `500M`, which could be either |
| Duration | `s`, `m`, `h`, `d`, `w`, or several as printed: `"47d 7h"` | months, years, `1d12h`, `25h 1m` |
| Percent | `95%`, or a fraction from `0` to `1` | a bare `95` |

## ❓ Unknown never matches

- A torrent with no value for a filter is left out. With no tracker, it has
  no seeder count and no health: `--seeds-max` never selects it as rare.
- A torrent that never finished matches neither `--completed`,
  `--completed-before` nor `--completed-within`. One that never moved data is
  inactive since you added it.
- `--exclude-tracker` keeps a torrent with no tracker: it does not announce
  there.
- On an older qBittorrent, `--private`, `--public` and `--wasted-min` match
  nothing.

## 🧭 Commands that take the filters

| Commands | Filters |
| --- | --- |
| `torrents list`, `stats`, `pause`, `resume`, `start`, `reannounce`, `delete`, `throttle`, `category set`, `category clear`, `tag add`, `tag remove`, and `peers` | all of them |
| `torrents inspect` | all but `--tracker-health` |
| `torrents search` | refuses `--tracker`, `--exclude-tracker`, `--tracker-health`, `--unregistered`, `--seeds-min` and `--seeds-max` |
| `trackers list` | no `--exclude-tracker` or `--no-tracker`; `--tracker` takes one value |
| `trackers status` | as `trackers list`, and no `--tracker-health` |
| `trackers add-if-present`, `remove`, `replace`, `replace-passkey` | no tracker filter: `--tracker` or `--source` names the tracker you change; no `--not-hardlinked` either |

One hash, a list, everything or a search by name:
[Lists and search](reference/lists-and-search.md).

## 🔬 In detail

### Seeders

- The count is what the trackers last reported, not a live count.
- With no report, a torrent matches neither `--seeds-min` nor `--seeds-max`,
  nor `seeds:` in the search of the TUI.
- `torrents list --seeds-max 3 --sort seeds` shows what few others seed.

### Wasted data

- Data qBittorrent downloaded then threw away: failed or repeated pieces.
- qBittorrent lists it from 5.2. Without it, `--wasted-min` matches nothing
  and the command says so.
- A lot of it can point to a disk, memory, share or peer problem.

### Unregistered torrents

- Every enabled tracker refuses it with a message that means "not registered".
- A tracker that is down, a refused passkey, an unknown message or a tracker
  not contacted yet keeps it out.
- With `--tracker`, only that tracker is judged: the torrent may work on
  another one, and `delete` removes it all the same. Leave `--tracker` out to
  select only what no tracker registers.

### Tracker health

- It judges the torrent: one dead tracker out of three gives `warning`.
- A torrent with no tracker has no verdict, not even `unknown`.
- `qbit-ops explain torrent --hash HASH` shows the evidence.

### Hardlinks

```bash
qbit-ops torrents list --not-hardlinked --inactive-for 90d
```

- qbit-ops reads names, sizes and link counts
  ([where the files are](reference/deleting-and-space.md#-where-the-files-are))
  and judges each torrent against the whole library: a link between two torrents
  is not outside.
- A file under a tenth of the torrent's largest one, a subtitle or a sample,
  does not count.
- A torrent with only some of its files linked does not match, and neither does
  one that cannot be read. The command says on standard error how many could not
  be read, and when the reading stopped at its 30 seconds.
- When no file is found on this machine, it stops with exit code `4` and names
  `QBIT_PATH_MAP`.
- Across several instances, as on the Space page, the files of all of them are
  read together, each with its own path map: a torrent of one instance holding a
  link is inside for the others. An instance that does not answer is named and
  its files are not read.
- `--instance NAME` judges that instance alone, and a command without
  `--instance` judges the default one alone: a link held by a torrent of another
  instance is then outside.
- With `delete --with-data`, the
  [space freed counts the links](reference/deleting-and-space.md#-with---not-hardlinked).
