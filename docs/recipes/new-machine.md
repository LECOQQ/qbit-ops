---
title: "Move qBittorrent to another machine or to Docker"
description: "Bring your torrents to a machine where the folders have other names, with their categories, tags and trackers, and without downloading anything again."
translation: fr/recettes/changer-de-machine/
---

# Move to another machine

From a PC to a server, or from Windows to Docker, the folders change names,
and qBittorrent looks for its files in the wrong place. This brings the
torrents over with their categories, tags and trackers, and downloads
nothing again.

Same system and same folders on both sides? Copy
[qBittorrent's own two folders](https://github.com/qbittorrent/qBittorrent/wiki/Frequently-Asked-Questions#where-does-qbittorrent-save-its-settings)
instead: your ratio and dates come along too. They do not with this recipe,
although your account on a private tracker keeps its own count.

![From the old machine, copy old.json, the BT_backup folder and your files. On the new one, import the torrents stopped, restore categories, tags and trackers from old.json, then start them so qBittorrent checks the files. Each of these three commands previews first.](../assets/new-machine-flow.svg)

## 📤 On the old machine

```bash
qbit-ops backup export --output old.json
```

This file holds your passkeys, and the feed addresses of your RSS
auto-download rules: keep it like a password. A warning tells you if the
rules could not be read: they are then not in the file. Then stop
qBittorrent, and copy to the new machine:

- `old.json`;
- your downloaded files, in the folders you want from now on;
- the `BT_backup` folder, where qBittorrent keeps every `.torrent`:

| System | `BT_backup` is in |
|---|---|
| Windows | `%LOCALAPPDATA%\qBittorrent` |
| Linux | `~/.local/share/qBittorrent` |
| macOS | `~/Library/Application Support/qBittorrent` |
| Docker | the volume mounted on `/config` |

No `.torrent` file in there? qBittorrent keeps them in a database (advanced
setting *Resume data storage type*), and this recipe does not apply.

## 📁 Sort the torrents by folder

An import puts all its torrents in one save path. This makes one folder of
`.torrent` files per old save path. It needs `jq`:

```bash
jq -r '.torrents[] | [.hash, (.save_path | gsub("[/\\\\:]+"; "_"))] | @tsv' old.json |
  while IFS=$'\t' read -r hash folder; do
    mkdir -p "sorted/$folder"
    cp "BT_backup/$hash.torrent" "sorted/$folder/"
  done
ls sorted
```

## 📥 Import them, stopped

Connect qbit-ops to the new qBittorrent (`qbit-ops init`). Then, for each
folder of `sorted`, say where its files are now, as the new qBittorrent
sees them:

```bash
qbit-ops torrents import "sorted/C_Users_me_Movies" --save-path /data/movies
```

This is a preview. Apply it with `--no-dry-run`: the torrents arrive
stopped, and nothing is downloaded.

## 🔖 Put categories, tags and trackers back

```bash
qbit-ops backup restore old.json
```

Do not skip this step: the files in `BT_backup` do not hold the trackers.

The same command adds your
[RSS auto-download rules](../reference/backup-and-restore.md#-restore): those
whose name is free, without overwriting any. Your feeds do not come back:
add them again in qBittorrent.

**Before you apply, turn RSS auto-downloading off** in qBittorrent. With it
on, an enabled rule may start downloading as soon as it is written. Turn it
back on once your torrents are checked.

Then apply with `--no-dry-run`.

## 🚀 Start one, then the others

```bash
qbit-ops torrents start --hash c9a7dc3e1c29 --no-dry-run
qbit-ops torrents inspect --hash c9a7dc3e1c29
```

qBittorrent checks the files first. Once `progress` is back at 100 %, the
save path is right:

```bash
qbit-ops torrents start --all --no-dry-run
qbit-ops torrents list --incomplete
```

A torrent that was finished and shows up in that last list was imported
with the wrong save path. Pause it before it downloads everything again,
delete it **without** `--with-data`, then [import](#-import-them-stopped)
its folder again and [put the rest back](#-put-categories-tags-and-trackers-back).
