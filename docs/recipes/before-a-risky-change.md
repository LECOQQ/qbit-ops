---
title: "Before a risky change in qBittorrent: save, try, compare"
description: "Before you edit hundreds of qBittorrent torrents at once: know what can be undone, save the current state, try on a few, compare, and go back."
translation: fr/recettes/avant-un-changement-risque/
---

# Before a risky change

About to change hundreds of torrents? Follow this page in order. It takes a
few minutes, and shows at the end what has changed, torrent by torrent.

You need qbit-ops [installed](../INSTALL.md) and connected
(`qbit-ops init`).

## 🔙 Know what comes back

| You change | To go back |
|---|---|
| Pause, category, tags, speed limits | `qbit-ops undo` |
| A tracker address without a key | `qbit-ops undo` |
| A tracker address that may hold a key | the export below |
| A passkey | the same command again, with the right key |
| A deletion | nothing: neither `undo` nor the export brings a torrent back |

[What `undo` restores, in detail](../reference/undo.md).

## 💾 Save the current state

```bash
qbit-ops backup export --output before.json
```

The file holds the trackers, the category and the tags of every torrent, and
your RSS rules. It holds no pause, no speed limit and no file of yours. **It
holds your passkeys: keep it like a password.**

## 👀 Look before you apply

The example replaces a tracker; the steps are the same for another change.

```bash
qbit-ops torrents list --tracker old.example
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}"
```

The first line lists the torrents concerned. The second is a preview: read
`matched source`, the torrents that have the old address, and `would modify`,
those that will change. A number surprises you? Stop here, and narrow it with a
[filter](../FILTERS.md).

## 🧪 Try on a few

Pick a small category, and apply to that one only:

```bash
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}" \
  --category linux --no-dry-run
qbit-ops torrents reannounce --tracker new.example --no-dry-run
qbit-ops trackers status --tracker new.example
```

Run the last line a minute after the others: it says whether the new address
answers. If it does, run the first command again without `--category`.

## 🔀 Compare

```bash
qbit-ops backup export --output after.json
qbit-ops backup diff before.json after.json
```

The summary, without its lines about the files and the RSS rules:

```text
added torrents        0
removed torrents      0
changed torrents      312
category changes      0
tag changes           0
tracker usage added   1
tracker usage removed 1
tracker usage changed 0
```

The list of changed torrents follows, with the trackers each one gained and
lost. Nothing else should be there. After a new passkey, the same host is on
both sides: the keys stay hidden. Pauses and speed limits are not compared.

## 🧯 Go back

```bash
qbit-ops undo
```

It previews, and `--no-dry-run` applies. Each run takes back one change, the
latest: here, one for the rest of the torrents, then one for the category you
tried on.

If it says that an address may hold a passkey, use the export, in this order:

```bash
qbit-ops trackers remove --tracker new.example
qbit-ops backup restore before.json
```

Both preview first too. The first line takes the new address off every torrent,
even those that had it before; the second puts back every tracker that the file
knows. Run them one right after the other: in between, some torrents have no
tracker. A torrent added after the export is not in the file, so give it its
tracker back by hand.

Then export and compare once more: `exports are identical` means you are back
where you started.

Done? Delete both files: they hold your passkeys.
