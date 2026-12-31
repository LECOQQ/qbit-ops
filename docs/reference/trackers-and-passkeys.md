---
title: "Trackers and passkeys: list, change, rotate"
description: "See what each tracker carries and which one is in trouble, add, remove or replace a tracker on many torrents, and rotate a private tracker passkey."
translation: fr/reference/trackers-et-passkeys/
---

# Trackers and passkeys

```bash
qbit-ops trackers list                             # what each tracker carries
qbit-ops trackers status                           # which ones are in trouble
qbit-ops trackers replace-passkey                  # asks both keys, previews
qbit-ops trackers replace-passkey --no-dry-run     # then applies
```

A change to a tracker is a preview until `--no-dry-run`, then asks you to
confirm. [Filters](../FILTERS.md) narrow which torrents it looks at. **With no
filter or `--hashes-from`, it covers every torrent that has the tracker or key
you name.**

## 🛰️ What each tracker carries

`trackers list` only reads. It takes the [filters](../FILTERS.md), plus
`--tracker-health`.

```bash
qbit-ops trackers list --category sonarr
qbit-ops trackers list --sort ratio --desc         # highest ratio first
qbit-ops trackers list --verbose --format json
```

| Column | Meaning |
| --- | --- |
| `Tracker` | `host[:port]`, never an announce URL; a part that looks like a key reads `<key>`, but stays whole in `json`, `jsonl` and `csv` |
| `Torrents`, `Size` | The torrents that announce to it, and their size |
| `Uploaded` | What they uploaded |
| `Buffer` | Uploaded minus downloaded, negative when you downloaded more |
| `Ratio` | Total uploaded divided by total downloaded |
| `Excl` (`--verbose`) | Torrents with no other tracker: what you lose by leaving it |
| `--verbose` also | Announce URLs seen (`Endpoints`), totals downloaded and seeded |

`--sort` takes `tracker`, `torrents`, `size`, `uploaded`, `ratio` or
`buffer`; without it, the tracker with the most torrents comes first.
`json`, `jsonl` and `csv` carry every column and refuse `--sort`.

- A torrent on three trackers counts in each, so the columns add up to
  more than your library. A disabled tracker still counts in `Excl`.
- A total sent or received that one torrent lacks is `unknown`, and so are
  the ratio and the buffer. A size it lacks counts as 0.
- Tracker health never changes the exit code of this command.

## 🩺 Which tracker is in trouble

`trackers status` shows each tracker's health, which decides the
[exit code](../ERRORS_AND_EXIT_CODES.md). In `json`, each tracker also has its
torrents by state, its unregistered torrents (`Unreg` in the table), its
current rates, and `answering`: `false` when no announce got a reply.

On an older server (Web API before 2.11.4), a report reads 500 torrents at
most: it then warns and never says `healthy`, and a missing tracker is not
proven absent. `trackers status` then exits `1`, `2` for a critical tracker or
`3` when none of the 500 could be read; `explain tracker` exits `3` for a
tracker it did not meet.

## 🏷️ Add, remove or replace a tracker

```bash
qbit-ops trackers add-if-present --source old.example \
  --target 'https://new.example/announce/{passkey}'
qbit-ops trackers replace --source old.example \
  --target 'https://new.example/announce/{passkey}'
qbit-ops trackers remove --tracker old.example
```

| Command | What it does | Names the old tracker with |
| --- | --- | --- |
| `add-if-present` | Adds the target where the source is | `--source` |
| `replace` | Puts the target in place of the source | `--source` |
| `remove` | Takes a tracker off every torrent that has it | `--tracker` |

- Name the old tracker by `host[:port]`, or by a URL with `{passkey}`
  when one host serves several announce paths. You never give its
  passkey.
- `--target` is the full URL, written as is. Where it holds a secret, write
  `{passkey}`: a hidden prompt asks for it, or `--passkey-stdin` reads it.
- When `--source` matches several URLs, such as a stale key beside the
  current one, `add-if-present` and `replace` refuse and list them without
  secrets: pick one with `--source-index`. `remove` takes them all.
- `replace` warns when torrents would lose the key of their old address. It
  can miss a short or unusual key: no warning proves nothing.

DHT, PeX and LSD are never matched.

## 🔑 Rotate a passkey

```bash
qbit-ops trackers replace-passkey                  # hidden prompts, preview
{ head -n 1 old-key; head -n 1 new-key; } |
  qbit-ops trackers replace-passkey --passkey-stdin
```

It replaces your old passkey with the new one in every tracker URL that
holds it, on any host.

| Rule | Detail |
| --- | --- |
| Keys are never arguments | A hidden prompt, or `--passkey-stdin` |
| On standard input | Old key on line 1, new key on line 2; one line, the new key, with `--tracker` |
| Applying from standard input | Add `--yes`: the confirmation cannot read it too |
| A passkey | One word of letters, digits, `-`, `_`, `~`, 10 characters or more; the new one must not contain the old |
| `--tracker` | One URL shape only, such as `https://tracker.example/announce/{passkey}`: replaces whatever key sits there; `not covered` counts the torrents on that host it leaves |

The preview lists each URL form and how many torrents use it, with your
keys shown as `<key>`. It always shows the host: **another secret held in a
subdomain would appear in it.**

- The old key is replaced only where it stands alone, with its exact case.
  Written otherwise, it stays, and the summary counts it as
  `old key written otherwise`.
- After a failure or Ctrl-C (exit `130`), run the same command with the same
  keys to finish.
