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

![Three torrents with the old key are previewed, then applied: the same three now have the new key. Their other trackers are untouched.](../assets/passkey-flow.svg)

## 🧭 Before you start

- qbit-ops [installed](../INSTALL.md) and connected (`qbit-ops init`).
- Your old passkey and your new one, from your account page on the tracker.
- `undo` does not restore a passkey: for a large library, read
  [Before a risky change](before-a-risky-change.md).

No URL to type: qbit-ops finds the old key wherever it sits in your tracker
URLs, at the end, in the middle or in a parameter. The old key is also in
qBittorrent, in the Trackers tab of any of those torrents.

## 👀 Preview

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../assets/cli-passkey.webp" aria-label="Terminal recording: both passkeys typed at hidden prompts, a preview of 10 torrents to change, then the same command applied and confirmed.">
  <source src="../assets/cli-passkey.mp4" type="video/mp4">
  <a href="../assets/cli-passkey.mp4">Recording: a passkey replaced on 10 torrents, previewed then applied.</a>
</video>

```bash
qbit-ops trackers replace-passkey
```

It asks for both keys at hidden prompts, then says what would change:

```text
                      Tracker URL forms
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┓
┃ Form                                           ┃ Torrents ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━┩
│ https://tracker.example/announce/<key>         │ 298      │
│ https://tracker.example/announce?passkey=<key> │ 14       │
└────────────────────────────────────────────────┴──────────┘
               Summary
scanned            2418
matched            2418
matched source     312
already up to date 0
would modify       312
would replace URLs 312
status             PREVIEW (dry-run)
```

Nothing has changed yet. `matched source` is the number of torrents that
hold the old key, and the keys are never shown. Add `--verbose` to see the
names, or a filter such as `--category sonarr` to start with a few.

## ✅ Apply

The same command, with `--no-dry-run`:

```bash
qbit-ops trackers replace-passkey --no-dry-run
```

It asks for both keys again, shows the same summary, and waits for your `y`.

## 🩺 Check

Ask those torrents to announce now, then read the health of the tracker a
minute later:

```bash
qbit-ops torrents reannounce --tracker tracker.example --no-dry-run
qbit-ops trackers status --tracker tracker.example
```

Write the port too if the announce URL has one: `tracker.example:6969`.

A typo in the new key? Run the command again, with the mistyped key as the
old one: copy it from the Trackers tab of one of those torrents. Refused
because one key holds the other? Give the
[URL shape](#-one-url-shape-only) instead.

## 🎯 One URL shape only

To change one address and nothing else, or when you no longer have the old
key, give the shape of the announce URL, with `{passkey}` typed as it is
where the key sits:

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}"
```

It asks for the new key only:

```text
               Summary
scanned            2418
matched            2418
matched source     298
already up to date 0
would modify       298
would replace URLs 298
not covered        14
status             PREVIEW (dry-run)
```

`not covered` counts the torrents with a URL on the same host that this
shape does not change: run without `--tracker` to replace the old key in
all of them.

## 📜 From a script

Pipe the old key, then the new one, from a password manager for example:

```bash
{ pass show tracker/old-passkey | head -n 1
  pass show tracker/new-passkey | head -n 1; } |
  qbit-ops trackers replace-passkey --passkey-stdin --no-dry-run --yes
```

`--yes` is required here: the keys already use the standard input, so there
is no way left to answer the confirmation. No option takes a key itself,
which would leave it in your shell history. With `--tracker`, pipe the new
key alone.

## 🧯 When it says `NO_MATCH`

No tracker URL holds the old key: compare it with the one in qBittorrent,
upper and lower case included. With `--tracker`, no URL has that shape:
`http` or `https`, the port and the path must be the same.
`qbit-ops trackers list` shows the hosts your library uses.

The tracker changed its address as well?
[Follow a tracker that moved](tracker-moved.md).
