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

The same filters, with the names:

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --with-data --verbose
```

`--with-data` deletes the files as well. Without it, the torrents leave
qBittorrent, the files stay, and no space is freed.

Spare some of them with a tag:

```bash
qbit-ops torrents tag add keep --name-contains "my favourite" --no-dry-run
```

then add `--exclude-tag keep` to the preview, and check that they left the
list.

## 🛑 Check two things first

- **Cross-seeding.** When two torrents share the same files, deleting one
  with its data breaks the other. qbit-ops does not warn you yet: spare
  those torrents with `--exclude-tag` or `--exclude-category`.
- **Hard links.** If Sonarr or Radarr linked the files into your library,
  the space comes back only once the copy in the library is gone too.

## ✅ Apply

The filters of your last preview, the tag to spare included:

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag keep \
  --with-data --no-dry-run
```

It asks for a confirmation, then lists what it deleted. There is no undo.
In a script, `--yes` answers for you: keep it for filters you have already
previewed.
