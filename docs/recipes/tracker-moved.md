---
title: "Replace a tracker URL on every qBittorrent torrent"
description: "Your tracker moved: replace its old announce URL on every torrent at once, add the new one beside it, or remove a dead tracker, with a preview first."
translation: fr/recettes/tracker-demenage/
---

# Replace a tracker URL on every torrent

A tracker changes its domain, or closes, and each torrent keeps announcing to
the old address until its URL is edited. This edits them all in one command.

qBittorrent alone does not do it safely. Its web interface edits one torrent
at a time. Its desktop app can edit a selection, but it erases the trackers
that those torrents do not all share (seen in 5.3.1). qbit-ops changes the
address you name, and leaves the others alone.

Pick the line that matches, then preview and apply.

| The old address | Command |
|---|---|
| is gone, a new one replaces it | [`trackers replace`](#-replace-the-old-address) |
| still answers, a second one is available | [`trackers add-if-present`](#-add-the-new-one-beside-it) |
| is dead, nothing replaces it | [`trackers remove`](#-remove-a-dead-tracker) |

![Before, a torrent has the tracker old and another tracker, other. replace takes old away and adds new. add-if-present adds new and old stays. remove takes old away. other stays in all three.](../assets/tracker-actions.svg)

You need qbit-ops [installed](../INSTALL.md) and connected
(`qbit-ops init`). To see which torrents are concerned:

```bash
qbit-ops torrents list --tracker old.example
```

Hundreds of them? [Before a risky change](before-a-risky-change.md) shows how to
save the current state, try on a few and go back.

## 🔁 Replace the old address

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../assets/cli-tracker.webp" aria-label="Terminal recording: a preview of a tracker address replaced on 3 torrents, then the same command applied and confirmed.">
  <source src="../assets/cli-tracker.mp4" type="video/mp4">
  <a href="../assets/cli-tracker.mp4">Recording: a tracker address replaced on 3 torrents, previewed then applied.</a>
</video>

```bash
qbit-ops trackers replace \
  --source old.example \
  --target "https://new.example/announce/{passkey}"
```

- `--source` is the old host as `qbit-ops trackers list` prints it, with
  its port if the address has one: `old.example:6969`.
- `--target` is the whole new announce URL. On a private tracker, write
  `{passkey}` where your key goes: a hidden prompt asks for it, you never
  type it in the command. On a public one, give the URL as it is. If qbit-ops
  sees a key being lost, the preview and the confirmation say on how many
  torrents.

This is a preview:

```text
scanned            2418
matched            2418
matched source     312
already had target 4
would modify       312
would replace URLs 308
would remove URLs  4
status             PREVIEW (dry-run)
```

A torrent that already has the new address does not get it twice: the old
one is only removed from it. When the numbers look right, run the same
command with `--no-dry-run`, and confirm.

## ➕ Add the new one beside it

```bash
qbit-ops trackers add-if-present \
  --source old.example \
  --target "https://new.example/announce/{passkey}"
```

Only the torrents that have the old address get the new one, and they keep
both. Apply with `--no-dry-run`. Once the old address stops answering,
remove it.

## 🧹 Remove a dead tracker

Save the current state first. The file holds your passkeys: keep it like a
password.

```bash
qbit-ops backup export --output before.json
qbit-ops trackers remove --tracker old.example
```

The second command is a preview. A private torrent whose only tracker is
this one can no longer announce anywhere once it is gone. Apply with
`--no-dry-run`. If you change your mind,
`qbit-ops backup restore before.json` previews putting the missing
trackers back.

## 🩺 Check

```bash
qbit-ops torrents reannounce --tracker new.example --no-dry-run
qbit-ops trackers status --tracker new.example
```

The first line asks those torrents to announce now; read the second one a
minute later.

## 🧯 When it refuses

- **"distinct identities matched by this source"**: the old host appears
  with several URLs, often an old passkey next to the current one. Pick
  one with `--source-index`, or narrow with a filter such as
  `--category sonarr`.
- **"requires confirmation"**, in a script: add `--yes`. A `{passkey}` is
  then read from the standard input with `--passkey-stdin`, as in
  [Change your passkey](change-passkey.md#-from-a-script).

Same address, new key? [Change your passkey](change-passkey.md) is enough.
