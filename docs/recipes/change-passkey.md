---
title: "Change your passkey on every qBittorrent torrent"
description: "Your passkey leaked, or the tracker reset it: replace it in the announce URL of every torrent at once, with a preview first."
translation: fr/recettes/changer-sa-passkey/
---

# Change your passkey on every torrent

A private tracker puts your passkey in the announce URL of each torrent.
Once it is reset, every one of those torrents still announces with the old
key, until its URL is edited. This edits them all in one command.

qBittorrent alone does not do it safely. Its web interface edits one
torrent at a time. Its desktop app can edit a selection, but it shows only
the trackers that all of those torrents share, then replaces each
torrent's whole list with that: the others are erased without a word (seen
in 5.3.1). qbit-ops changes the URL you name, and leaves the rest alone.

## 🧭 Before you start

- qbit-ops [installed](../INSTALL.md) and connected (`qbit-ops init`).
- Your new passkey, from your account page on the tracker.
- The shape of the announce URL. In qBittorrent, open the Trackers tab of
  one torrent, and write `{passkey}` where your key is:

| Your key is | You type |
|---|---|
| at the end | `https://tracker.example/announce/{passkey}` |
| in the middle | `https://tracker.example/{passkey}/announce` |
| a parameter | `https://tracker.example/announce?passkey={passkey}` |

`{passkey}` is typed as it is, never replaced by your key.

## 👀 Preview

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}"
```

It asks for the new passkey at a hidden prompt, then says what would
change:

```text
scanned            2418
matched            2418
matched source     312
already up to date 0
would modify       312
would replace URLs 312
status             PREVIEW (dry-run)
```

Nothing has changed yet. `matched source` is the number of torrents on
that tracker, whichever key they hold today. Add `--verbose` to see their
names, or a filter such as `--category sonarr` to start with a few.

## ✅ Apply

The same command, with `--no-dry-run`:

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}" \
  --no-dry-run
```

It asks for the passkey again, shows the same summary, and waits for your
`y`.

## 🩺 Check

Ask those torrents to announce now, then read the health of the tracker a
minute later:

```bash
qbit-ops torrents reannounce --tracker tracker.example --no-dry-run
qbit-ops trackers status --tracker tracker.example
```

Write the port too if the announce URL has one: `tracker.example:6969`.

A typo in the key? [Apply](#-apply) again with the right one: the command
finds the torrents by the shape of the URL, not by the key.

## 📜 From a script

Pipe the key in, from a password manager for example:

```bash
pass show tracker/passkey | head -n 1 | qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}" \
  --passkey-stdin --no-dry-run --yes
```

`--yes` is required here: the key already uses the standard input, so
there is no way left to answer the confirmation. No option takes the key
itself, which would leave it in your shell history. Up to version 0.8.0,
`--passkey-stdin` is spelled `--new-passkey-stdin` on this command.

## 🧯 When it says `NO_MATCH`

No torrent has a URL of that shape. Compare it with the one in qBittorrent:
`http` or `https`, the port and the path must be the same.
`qbit-ops trackers list` shows the hosts your library uses.

The tracker changed its address as well?
[Follow a tracker that moved](tracker-moved.md).
