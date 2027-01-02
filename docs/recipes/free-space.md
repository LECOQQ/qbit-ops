---
title: "Free disk space in qBittorrent without a hit and run"
description: "Delete the torrents that have seeded long enough, by seeding time, ratio and tracker, and see exactly which ones before anything is removed."
translation: fr/recettes/liberer-de-la-place/
---

# Free space without a hit and run

A private tracker asks you to seed for some time, or up to some ratio. This
deletes what has done its part, and spares the rest.

## 📊 See what it would free

```bash
qbit-ops torrents stats --tracker tracker.example --seeded-for 14d --ratio-min 1
```

Filters add up: here, 14 days of seeding **and** a ratio of at least 1.
Your tracker accepts one or the other? Run the recipe once with each. Write
its port too if its address has one.

## 👀 Preview the deletion

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../assets/cli-space.webp" aria-label="Terminal recording: a preview of 3 finished torrents to delete with their files, 11.7 GiB to free, then the deletion applied and confirmed.">
  <source src="../assets/cli-space.mp4" type="video/mp4">
  <a href="../assets/cli-space.mp4">Recording: 3 finished torrents and their files, previewed then deleted.</a>
</video>

The recording selects the finished torrents of one category; the commands
below select by tracker, seeding time and ratio.

The same filters, with the names:

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --with-data --verbose
```

`--with-data` deletes the files as well. Without it, the torrents leave
qBittorrent, the files stay, and no space is freed. With it, the preview
ends with what you get back, here with one cross-seeded torrent:

```text
Files kept on disk for 1 torrent(s):
  ubuntu-24.04.3-desktop-amd64.iso: these files are also used by 1 torrent(s) outside the selection:
ubuntu-24.04.3-desktop-amd64.iso
Those torrents are still removed; only their files stay. Use --delete-shared-files to delete their
files anyway.
Not freed: 4.0 GiB in torrents that keep their files.
Frees 4.0 GiB of 8.0 GiB selected.
Hardlinks are not detected: a file linked elsewhere frees no space.
```

Spare some of them with a tag:

```bash
qbit-ops torrents tag add keep --name-contains "my favourite" --no-dry-run
```

then add `--exclude-tag keep` to the preview, and check that they left the
list.

## 🛑 Check two things first

- **Cross-seeding.** Files that a torrent you keep also uses stay on disk,
  and the preview names it. The selected torrent is still removed: to keep
  seeding it too, spare it with `--exclude-tag`. `--delete-shared-files`
  deletes the files anyway, and breaks the other torrent. qbit-ops sees
  neither symlinks nor one folder mounted twice, and can then delete a file
  still in use: spare those torrents with `--exclude-tag`.
- **Hard links.** If Sonarr or Radarr linked the files into your library,
  the space comes back only once the copy in the library is gone too.

![Torrents A and B are deleted, torrent C is kept. The file that only A uses is erased. The file that B and C share stays: C still needs it.](../assets/shared-files.svg)

Deleting a torrent with its files (`--with-data`) frees the space only once
nothing else links to them.

![Two cases side by side. Hardlinked: the torrent and the library both point to one file, so deleting frees nothing. Not hardlinked: only the torrent points to its file, so deleting frees it all.](../assets/hardlinks.svg)

**Or leave the linked ones out.** `--not-hardlinked` takes only the torrents
whose files have no hardlink outside your torrents. It reads the files, so it
must reach them: see
[Where the files are](../reference/deleting-and-space.md#-where-the-files-are). A torrent it cannot
read is left out, and the command says how many.

```bash
qbit-ops torrents delete --not-hardlinked --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag keep --with-data
```

## ✅ Apply

The filters of your last preview, the tag to spare included:

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag keep \
  --with-data --no-dry-run
```

It asks for a confirmation, then lists what it deleted. There is no undo: see
[what comes back and what does not](before-a-risky-change.md#-know-what-comes-back).
In a script, `--yes` answers for you: keep it for filters you have already
previewed.

## 🌱 Or choose by the swarm

Keep what few others seed, and drop what many do. Look at the rare ones
first:

```bash
qbit-ops torrents list --tracker tracker.example --seeds-max 3 --sort seeds
```

Then add `--seeds-min` to the deletion, so that it only takes torrents with
20 seeders or more:

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag keep \
  --seeds-min 20 --with-data
```

This previews. Add `--no-dry-run` to apply.

The count is what the trackers last reported, not a live one, and a high
count today does not promise that the others will keep seeding. A torrent
with no tracker report matches neither option, so these two commands never
take it.
