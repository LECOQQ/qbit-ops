---
title: "Select qBittorrent torrents from the command line: filters and search"
description: "Pick the torrents a qbit-ops command acts on, with filters, a hash or a list of hashes, and search a torrent by name."
---

# Selecting torrents

The commands that act on torrents share the same filters. Try them with
`torrents list`, then give the same options to the command that acts.

```bash
# 1. look at what matches
qbit-ops torrents list --category linux --seeded-for 90d --exclude-tag keep

# 2. preview the change: nothing is written
qbit-ops torrents pause --category linux --seeded-for 90d --exclude-tag keep

# 3. apply it
qbit-ops torrents pause --category linux --seeded-for 90d --exclude-tag keep --no-dry-run
```

- Repeating one filter means **or**.
- Different filters mean **and**.
- Exclusions are applied last.

So `--category a --category b --stalled --exclude-tag keep` reads as
*(a or b), and stalled, except anything tagged keep*.

## 🧰 Filters

### Name, category, tags and folder

| Option | Keeps torrents |
| --- | --- |
| `--category NAME` | in this category, `uncategorized` for none; ignores case |
| `--tag NAME` | with **any** of these tags; ignores case |
| `--tag-all NAME` | with **every** one of these tags |
| `--save-path PATH` | saved at this path or below it; case-sensitive |
| `--name-contains TEXT` | whose name contains this text; ignores case |
| `--name-regex PATTERN` | whose name matches, anywhere in it; case-sensitive, `(?i)` to ignore case |

### State

| Option | Keeps torrents |
| --- | --- |
| `--state GROUP` | in `downloading`, `seeding`, `checking`, `stalled`, `errored`, `stopped` or `unknown` |
| `--completed`, `--incomplete` | whose download is finished, or not |
| `--active`, `--inactive` | not stopped, or stopped |
| `--stalled`, `--errored` | in that state group |
| `--private`, `--public` | that are private, or public (qBittorrent 5.0+) |

`seeding` and `downloading` leave stopped torrents out: ask for them with
`stopped`. `--active` is about run state, not traffic: a stalled seed at
0 B/s is active.

### Size, ratio, seeders and age

Each range includes its bounds.

| Option | Value | Measures |
| --- | --- | --- |
| `--size-min`, `--size-max` | `500MB`, `1.5TiB` | size |
| `--ratio-min`, `--ratio-max` | `1`, `2.5` | share ratio |
| `--seeds-min`, `--seeds-max` | `3` | seeders the trackers last reported |
| `--progress-min`, `--progress-max` | `95%`, `0.95` | download progress |
| `--uploaded-min`, `--uploaded-max` | `10GiB` | bytes uploaded |
| `--wasted-min` | `1GiB` | data downloaded then thrown away (qBittorrent 5.2+) |
| `--seeded-for` | `30d` | seeding time, at least |
| `--older-than`, `--newer-than` | `90d`, `12h` | time since the torrent was added |
| `--inactive-for`, `--active-within` | `90d`, `24h` | time since it last moved data |
| `--completed-before`, `--completed-within` | `90d`, `7d` | time since the download finished |

The last three rows read three different clocks. A torrent added two years
ago and still seeding is old, but not inactive. A torrent that never moved
data is inactive since the day you added it. A torrent that never finished
matches no completion bound.

```bash
qbit-ops torrents list --size-min 20GiB --older-than 180d   # big and old
qbit-ops torrents list --seeds-max 3 --sort seeds           # few others seed them
qbit-ops torrents list --incomplete --progress-min 99%      # almost done
```

### Trackers

| Option | Keeps torrents |
| --- | --- |
| `--tracker HOST` | that announce to this tracker, matched on `host[:port]` |
| `--tracker-health VERDICT` | whose own trackers add up to `healthy`, `warning`, `critical`, `disabled` or `unknown` |
| `--no-tracker` | with no tracker configured (DHT, PeX and LSD are not trackers) |
| `--unregistered` | that every enabled tracker refuses as not registered |

`--tracker-health` judges the torrent, not a tracker. A torrent with three
trackers and one dead is `warning`: it still seeds.
`qbit-ops explain torrent --hash HASH` gives the same verdict, with its
evidence.

`--unregistered` needs a refusal that qbit-ops knows. A refused passkey, a
tracker that is down or a message it does not know is a failure, not
"unregistered". One tracker that works, or is not contacted yet, keeps the
torrent out.

With `--tracker`, `--unregistered` judges only the tracker you name. The
torrent may still work on another one, and `torrents delete` removes it all
the same. Leave `--tracker` out to select only what no tracker registers.

```bash
qbit-ops torrents list --unregistered
qbit-ops torrents delete --unregistered                      # preview
```

### Exclusions

Each of these can be repeated: `--exclude-category`, `--exclude-tag`,
`--exclude-state`, `--exclude-save-path`, `--exclude-name` and
`--exclude-tracker`. `--exclude-state seeding` (or `downloading`) also
excludes the stopped torrents of that direction.

## 📏 Units

| Kind | Write | Refused |
| --- | --- | --- |
| Size | `1024` (bytes), `KiB` to `PiB` (×1024), `KB` to `PB` (×1000) | `500M`, which could be either |
| Duration | `s`, `m`, `h`, `d`, `w`, or several as printed: `"47d 7h"` | months, years, `1d12h`, `25h 1m` |
| Percent | `95%`, or a fraction from `0` to `1` | a bare `95` |

## 👉 One torrent, a list, or everything

| Option | Selects |
| --- | --- |
| `--hash HASH` | one torrent: its full hash, or a prefix that only one torrent has |
| `--all` | every torrent; you must type it |
| `--hashes-from FILE` | the torrents listed in a file, `-` for standard input |

None of the three combines with a filter, or with the others. A command
that changes something refuses to run without a filter or one of them. Not
every command has all three: see its `--help`.

```bash
qbit-ops torrents pause --hash 3f2a1b
qbit-ops torrents reannounce --all
```

## 📋 A list of hashes: `--hashes-from`

Pick torrents by hand, with [fzf](https://github.com/junegunn/fzf) or any
tool that filters lines.

```bash
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -                      # preview
qbit-ops torrents list --category linux --format lines > picked.txt
qbit-ops torrents pause --hashes-from picked.txt --no-dry-run    # apply a file
```

`--format lines` prints one torrent per line: the full hash, then the state,
progress, size and name.

`--hashes-from` works with `torrents pause`, `resume`, `start`,
`reannounce`, `delete`, `throttle`, `category set`, `category clear`,
`tag add` and `tag remove`, and with `trackers add-if-present`, `remove`,
`replace` and `replace-passkey`.

- Only the first word of each line counts: a hash or a unique prefix. Blank
  lines and repeated lines are ignored.
- An empty list is an error. It never means "every torrent".
- One bad line stops the run before any change. The message gives its line
  number.
- From standard input, `--no-dry-run` also needs `--yes`.
  `--passkey-stdin` cannot be used with it, and `trackers replace-passkey`
  reads the list from a file only.

| Exit code | The list |
| --- | --- |
| `1` | has a line that is not a hash, or a prefix that matches several torrents |
| `2` | names a torrent that does not exist |
| `4` | cannot be read: missing file, not UTF-8, over 16 MiB, or nothing piped |

## 🔎 Finding a torrent by name

`torrents search` forgives case, accents, punctuation, word order and typos.
It only shows results: copy a hash and pass it to the command that acts.

```bash
qbit-ops torrents search "linux lts wtih the pre"    # finds the hash
qbit-ops torrents pause --hash 3f2a1b                # acts on it
```

| `--mode` | Also matches |
| --- | --- |
| `exact` | the whole name, punctuation aside |
| `contains` | a part of the name |
| `tokens` | the words in any order, or their beginnings |
| `fuzzy` (default) | typos |

```bash
qbit-ops torrents search debian --mode contains --limit 5
qbit-ops torrents search debian --category linux --format json
qbit-ops torrents search ubunto --verbose            # similarity of the typos
```

- `search` shows 20 results by default, `--limit` changes it.
- It takes the filters above, except those that read trackers:
  `--tracker`, `--exclude-tracker`, `--tracker-health`, `--unregistered`,
  `--seeds-min` and `--seeds-max`.
- A query of at least 8 hexadecimal characters also matches the start of a
  hash.
- It knows no synonyms: `Part II` is not `Part 2`, `1x02` is not `S01E02`.

## 🔃 Sorting and limiting the list

```bash
qbit-ops torrents list --sort size --desc --limit 20   # the 20 largest
qbit-ops torrents list --sort added_on                 # oldest first
```

`--sort` takes `name` (the default), `state`, `progress`, `down`, `up`,
`ratio`, `seeds`, `wasted`, `category`, `size`, `added_on`, `seeding_time`
or `freed`. `--desc` reverses it. Sorting comes before `--limit`, and never
changes what is selected. Torrents with no value for the sorted field come
last.

`--sort freed` adds a `Frees` column: what
`torrents delete --with-data` would free for each torrent alone. See
[Deleting torrents](../COMMANDS.md#-deleting-torrents).

`--sort` works with the table only. With `--format json`, `jsonl`, `csv` or
`lines`, sort on your side.

## 🚧 Limits

- A missing value matches no filter. A torrent with no tracker has no seeder
  count and no tracker health: `--seeds-max` never selects it as rare.
- The tracker filters and the seeder bounds read the trackers of each
  remaining torrent. On an older qBittorrent that is one request per torrent:
  add a category or a state to narrow first.
- `trackers add-if-present`, `remove`, `replace` and `replace-passkey` take
  no tracker filter: there, `--tracker` or `--source` names the tracker you
  change.
- With `trackers list` and `trackers status`, `--tracker` takes one value and
  narrows the report. They have no `--exclude-tracker` and no `--no-tracker`.
- `torrents inspect` and `trackers status` have no `--tracker-health`.
