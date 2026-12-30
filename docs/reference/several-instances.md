---
title: "Manage several qBittorrent instances from one command line"
description: "Describe several qBittorrent instances in one file, pick one with --instance, or run one command over all of them."
---

# Several instances

```bash
qbit-ops init --instance seedbox               # add one
qbit-ops torrents list --instance seedbox      # read it
qbit-ops torrents list --instance all          # read every one
```

## 🧾 The settings file

One file, [the user file or `QBIT_OPS_ENV_FILE`](connect.md), lists the names.
Each name has its own settings, under the name in capitals with `-` as `_`:

```text
QBIT_INSTANCES=default,seedbox
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD=...
QBIT_SEEDBOX_HOST=https://seedbox.example:8080
QBIT_SEEDBOX_API_KEY=...
```

- `HOST`, `USER`, `PASSWORD`, `API_KEY` and `PASSWORD_COMMAND` belong to one
  instance, never taken from another. `default` reads `QBIT_HOST` and its
  neighbours, unless a `QBIT_DEFAULT_` setting exists.
- Every other setting, such as a proxy or a certificate, applies to all.
- [The host rule](connect.md#-a-file-belongs-to-its-host) holds for each:
  an exported `QBIT_SEEDBOX_HOST` for another host leaves the whole file out.
- A `.env` in the current folder neither lists instances nor sets prefixed
  settings.

## 👉 Which instance a command reads

| Without `--instance` | With `--instance` |
| --- | --- |
| `QBIT_DEFAULT_INSTANCE`, else the first name listed | the one you name |

- An unknown name exits `4` and lists the names. Nothing is sent.
- Without `--instance`, a shell that exports one of the five settings above
  without a prefix, while the default instance does not read it, exits `4`:
  unset it or pass `--instance`.
- The TUI keeps the instance it started with. The MCP server and completion
  read the default one.

## 🛠️ Changing the list

| Command | Does |
| --- | --- |
| `connection list` | shows names, the default and hosts |
| `init --instance NAME` | adds one; `--force` replaces it |
| `connection rename OLD NEW` | renames one |
| `connection default NAME` | chooses the default |
| `connection remove NAME` | removes one; the default goes last |

`rename`, `default` and `remove` preview until you add `--no-dry-run`. Nothing
is written when a line of the file cannot be read, when your shell exports
`QBIT_INSTANCES` or `QBIT_DEFAULT_INSTANCE`, or when another line depends on a
setting that would move. `connection list` and `doctor` name the settings your
files set that are not used.

## 🧩 Several at once

`--instance all`, or `--instance home,seedbox`, runs one command over each
instance in turn. A torrent is then an instance and a hash.

```bash
qbit-ops torrents pause --category linux --instance home,seedbox   # preview
```

| Kind | Commands |
| --- | --- |
| Read | `torrents list`, `search`, `categories`, `stats`, `status`, `trackers list`, `trackers status`, `report`, `peers` |
| Change | `torrents pause`, `resume`, `start`, `reannounce`, `delete`, `category set`, `category clear`, `tag add`, `tag remove`, `throttle`, `trackers add-if-present`, `remove`, `replace`, `replace-passkey` |

Every other command refuses it, as do `status --watch`, the status bar formats,
`--format lines` and `--hashes-from`.

When you read:

- `torrents list` and `search` give one list, with an instance column (an
  `instance` field in JSON and CSV).
- The other commands give one report per instance. In JSON they read
  `{"instances": [{"instance", "read", "report"}]}`; JSONL gives one such line
  each, and CSV adds an `instance` column.
- An instance that does not answer is named, and the exit code is
  [not `0`](../ERRORS_AND_EXIT_CODES.md#-several-instances).

When you change something:

- The preview covers every instance. You confirm once, then `--no-dry-run`
  applies exactly that plan.
- An instance that did not answer at the preview receives nothing.
- What one instance alone refuses, such as an ambiguous hash prefix or a
  category it does not have, holds back that instance only.
- A failure on one instance does not stop the next ones. The command ends by
  naming where it applied. Nothing is retried.
- A configuration error on any instance stops everything before a change.
- Two names with the same address and login are refused. `localhost` and
  `127.0.0.1` are not seen as the same machine: give only one.

[Undo](undo.md) keeps the instance of each change.
