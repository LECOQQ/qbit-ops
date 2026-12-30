---
title: "Delete torrents and free disk space"
description: "Delete torrents with or without their files, keep files that another torrent uses, and see how much disk space a delete frees."
translation: fr/reference/suppression-et-espace/
---

# Deleting and space

```bash
qbit-ops torrents list --sort freed --desc --limit 20   # what frees the most
qbit-ops torrents delete --category radarr-old --with-data              # preview
qbit-ops torrents delete --category radarr-old --with-data --no-dry-run
```

The preview names the torrents and ends with the space freed, such as
`Frees 412.0 GiB of 1.1 TiB selected.`

## 💾 Your files stay unless you ask

| Option | Effect |
| --- | --- |
| none | Previews only: nothing is deleted |
| `--no-dry-run` | Removes the torrents from qBittorrent, **keeps the files** |
| `--with-data` | Also deletes the files from disk |
| `--delete-shared-files` | Also deletes files that another torrent uses |
| `--yes` | Skips the question; a script needs it |

A delete cannot be undone. The question says whether data is kept or
deleted, and the first ten torrents are named before and after it
(`--verbose` gives the whole table, with hashes). `delete` needs a
[filter](../FILTERS.md), `--hash`, `--hashes-from` or `--all`.
**`--unregistered` with `--tracker` judges
[that tracker alone](../FILTERS.md#unregistered-torrents).**

## 🔗 Shared files are kept

With `--with-data`, a torrent whose files another torrent that stays also
uses, such as a cross-seed, is removed but its files stay. The preview names
those torrents. `--delete-shared-files` deletes the files anyway, and `--yes`
never implies it. When every torrent that shares the files is selected, the
files go.

What qbit-ops cannot be sure about, it keeps:

- a torrent that is being moved, has no state or no path, or whose file list
  cannot be read or trusted (a `..` or an absolute name in it);
- one torrent outside your selection with no reliable path keeps the files of
  **every** selected torrent: wait, or remove it first if it has no files yet;
- a torrent without a root folder, past 50 file lists per preview or apply,
  counts as using its whole download folder.

Paths are compared ignoring case and the way they are written, and one inside
another counts. The library is read again before deleting and can only keep
more. Torrents that keep their files are removed first: if the delete then
fails, the error says what was removed and what is unconfirmed (in `json`:
`status` `incomplete`, `removed_hashes`, `unconfirmed_hashes`). List your
torrents again before you retry.

**Hardlinks, symlinks and two mount points of one folder are not detected.**
Once a torrent is removed, qbit-ops can no longer delete the files it kept.

## 📏 How much space you get back

The preview and `--sort freed` count what `--with-data` would delete:

| You see | It means |
| --- | --- |
| `0 B` | Another torrent uses the files |
| `at least …`, `≥` | It may free more: deselected files, partly shared files, a size not reported |
| `unknown`, `an unknown amount` | It cannot be told: a torrent being moved or checked, missing files, an unreadable file list |

- Files shared by several selected torrents count once, and an unfinished
  torrent frees only what is on disk. The line `Not freed:` explains the gap.
- A trash setting in qBittorrent frees nothing until you empty it.
- `--format json` carries the same figures in bytes: `freed_bytes` is `null`
  when unknown.
