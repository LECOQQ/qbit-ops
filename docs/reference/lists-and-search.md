---
title: "qbit-ops: pick torrents by hash or list, search by name and sort"
description: "Act on one torrent, a list of hashes or everything, find a torrent by name, and sort what torrents list shows."
translation: fr/reference/listes-et-recherche/
---

# Lists and search

[Filters](../FILTERS.md) describe torrents. You can also name them.

## 👉 One torrent, or everything

| Option | Selects |
| --- | --- |
| `--hash HASH` | one torrent: its full hash, or a prefix that only one torrent has; repeat it for several |
| `--all` | every torrent; you must type it |
| `--hashes-from FILE` | the torrents listed in a file, `-` for standard input |

None of the three combines with a filter, or with the others. A `torrents`
change refuses to run without a filter or one of them, except `add` and
`import`. **A `trackers` change does not: with none, it covers every torrent
that has the tracker or key you name.** Not every command has all three: see its
`--help`.

```bash
qbit-ops torrents pause --hash 3f2a1b
qbit-ops torrents pause --hash 3f2a1b --hash 9c04de
qbit-ops torrents reannounce --all
```

With several `--hash`, one wrong hash stops the run before any change, and the
message names it. `torrents inspect` and `explain torrent` read one torrent, so
they refuse a second one.

## 📋 A list of hashes: `--hashes-from`

Pick torrents by hand, with [fzf](https://github.com/junegunn/fzf) or any line
filter.

```bash
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -                      # preview
qbit-ops torrents list --category linux --format lines > picked.txt
qbit-ops torrents pause --hashes-from picked.txt --no-dry-run    # apply a file
```

`--format lines` prints one torrent per line: the full hash, then the state,
progress, size and name. A line break or a control character in a name is
shown, never written as such, so a name cannot add a hash to your list.

`--hashes-from` works with every `torrents` change but `add` and `import`, and
with the four `trackers` changes.

- Only the first word of each line counts: a hash or a unique prefix. Blank
  lines and repeated lines are ignored.
- An empty list is an error. It never means "every torrent".
- One bad line stops the run before any change. The message gives its line
  number.
- From standard input, `--no-dry-run` also needs `--yes`. `--passkey-stdin`
  cannot be used with it, and `trackers replace-passkey` reads the list from a
  file only.

| Exit code | The list |
| --- | --- |
| `1` | holds no hash, a line that is not a hash or a prefix that matches several torrents, or comes with another selector |
| `2` | names a torrent that does not exist |
| `4` | cannot be read: missing file, not UTF-8, over 16 MiB, or nothing piped |

## 🔎 Finding a torrent by name

`torrents search` forgives case, accents, punctuation, word order and typos.
It only shows results: copy a hash to act on it.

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

It shows 20 results (`--limit`) and takes the [filters](../FILTERS.md) but
those that read trackers.

In `json`, `summary.matched` counts every match, `summary.returned` those
listed, and `summary.truncated` says that `--limit` cut the list.

- A query of at least 8 hexadecimal characters also matches the start of a
  hash.
- It knows no synonyms: `Part II` is not `Part 2`.

## 🔃 Sorting and limiting the list

```bash
qbit-ops torrents list --sort size --desc --limit 20   # the 20 largest
qbit-ops torrents list --sort added_on                 # oldest first
```

`--sort` takes `name` (the default), `state`, `progress`, `down`, `up`,
`ratio`, `seeds`, `wasted`, `category`, `size`, `added_on`, `seeding_time` or
`freed`. `--desc` reverses it. Sorting comes before `--limit`, and never
changes what is selected. Torrents with no value for the sorted field come
last. The table always shows the field you sort by.

`--sort freed` adds a `Frees` column: what `torrents delete --with-data` would
free for each torrent alone. The column does not read hardlinks:
[`--not-hardlinked`](../FILTERS.md#hardlinks) leaves out the torrents
hardlinked elsewhere. See [Deleting and space](deleting-and-space.md).

**Without a tracker report, the `Seeds` column counts the seeders seen among
peers, often `0`: it does not say a torrent is rare.**

`--sort` works with the table only: sort `json`, `jsonl`, `csv` or `lines`
yourself.
