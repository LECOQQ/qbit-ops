---
title: "Find out why qBittorrent torrents are stalled"
description: "Stalled is not always a fault: tell a dead tracker from a network problem, missing files or a torrent nobody seeds, across the whole library."
translation: fr/recettes/torrents-bloques/
---

# Find out why torrents are stalled

<video controls muted playsinline preload="metadata" width="1280" height="700" style="max-width:100%;height:auto" poster="../../assets/cli-stalled.png" aria-label="Terminal recording: the list of 3 stalled, unfinished torrents, then one of them explained: its only tracker answers Host not found.">
  <source src="../assets/cli-stalled.mp4" type="video/mp4">
  <a href="../assets/cli-stalled.mp4">Recording: the stalled torrents listed, then one of them explained.</a>
</video>

`stalled` means that qBittorrent has nobody to exchange data with right
now. On a finished torrent, that is normal: nobody is asking for it. The
ones to look at are not finished:

```bash
qbit-ops torrents list --stalled --incomplete
```

## 📡 Look at the trackers

```bash
qbit-ops trackers status
```

| It shows | Likely cause |
|---|---|
| one tracker `critical` | it is down, it moved, or it refuses you: [read its answer](#-read-what-the-tracker-answers) |
| one tracker `warning` | it works for some torrents and not for others: read its answer on one that fails |
| every tracker `critical` | the network of the machine that runs qBittorrent: VPN, DNS, container |
| all of them `healthy` | nobody online has the part you miss: wait, or look for another release |

## 💬 Read what the tracker answers

Take one of those torrents. The first characters of its hash are enough:

```bash
qbit-ops torrents inspect --hash c9a7dc3e1c29
```

`qbit-ops explain torrent --hash c9a7dc3e1c29` sums it up in one sentence.

In the Trackers table, `msg=` is the tracker's own answer. Each tracker has
its wording, but it comes down to this:

| The answer | What to do |
|---|---|
| `Host not found`, a timeout | the tracker is down, or it moved: [follow it](tracker-moved.md) |
| a passkey or an account refused | [change your passkey](change-passkey.md) |
| an unregistered torrent | [the tracker removed it](#-torrents-the-tracker-removed) |

## 🗑️ Torrents the tracker removed

A tracker that removed a release answers that it is not registered. List
those torrents across the whole library, then preview their removal:

```bash
qbit-ops torrents list --unregistered
qbit-ops torrents delete --unregistered --dry-run
```

A torrent is in only when every one of its trackers says so. Apply with
`--no-dry-run` instead of `--dry-run`; the files stay, unless you add
[`--with-data`](free-space.md). Get the current release first if you want it.

With `--tracker tracker.example`, only that tracker is judged: a torrent may
still work on another one, and `delete` removes it all the same. Leave
`--tracker` out to remove only what no tracker registers.

## 📣 Ask again

Once the cause is gone, ask for peers now rather than at the next announce:

```bash
qbit-ops torrents reannounce --stalled --incomplete
```

This is a preview. Apply it with `--no-dry-run`.

## 🧯 When the files are missing

A torrent in the `missingFiles` state is not stalled: qBittorrent no longer
finds its data, because a disk is not mounted or the files were moved.

```bash
qbit-ops torrents list --errored
```

`torrents inspect` gives the save path it looks in. Put the files back
there, then start those torrents: qBittorrent checks the data, and seeds
again.

```bash
qbit-ops torrents start --errored
```

This is a preview. Apply it with `--no-dry-run`. A torrent whose files are
still missing stays in that state, and downloads nothing.
