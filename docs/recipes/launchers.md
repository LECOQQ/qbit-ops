---
title: "Control qBittorrent from Raycast, Alfred, rofi or PowerToys Run"
description: "One short script per launcher: read the status, search your torrents, pause or start a pick, with a preview before anything changes."
translation: fr/recettes/lanceurs/
---

# Control qBittorrent from your launcher

One script per launcher. Each one shows the preview, and changes nothing
until you say so.

## 🧭 Before you start

Install qbit-ops and connect it with `qbit-ops init`, on the machine where
the launcher runs. A launcher may not read your shell profile, so do not
rely on variables exported there. No script below holds a password or a key.

## 🐧 rofi, on Linux

Save this as `qbit-rofi` in a folder of your `PATH`, make it executable, and
bind `qbit-rofi pause` and `qbit-rofi start` to keys.

```sh
#!/bin/sh
# qbit-rofi [pause|start]: pick torrents, read the preview, then apply.
action=${1:-pause}
list=$(qbit-ops torrents list --format lines) || {
  rofi -e "No torrent listed: list them in a terminal to see why."
  exit 1
}
picked=$(printf '%s\n' "$list" |
  rofi -dmenu -i -multi-select -no-custom -p "$action" \
    -mesg "$(qbit-ops status --format bar)") || exit 0
preview=$(printf '%s\n' "$picked" |
  qbit-ops torrents "$action" --hashes-from - --verbose) || exit 1
shown=$(printf '%s\n' "$preview" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g')
answer=$(printf 'Cancel\nApply\n' |
  rofi -dmenu -i -no-custom -p "$action" -mesg "$shown") || exit 0
[ "$answer" = Apply ] || exit 0
rofi -e "$(printf '%s\n' "$picked" |
  qbit-ops torrents "$action" --hashes-from - --no-dry-run --yes)"
```

Type to filter, mark several torrents with Shift+Enter, confirm with Enter.
The next screen is the preview: only `Apply` changes anything. See
[rofi's dmenu mode](https://github.com/davatorium/rofi/blob/next/doc/rofi-dmenu.5.markdown).

## 🚀 Raycast, on macOS

Save this as `qbit-ops.sh` in a folder of its own, make it executable, then
add that folder as a Script Directory in the Extensions settings of Raycast
([Script Commands](https://github.com/raycast/script-commands)).

```sh
#!/bin/sh
# @raycast.schemaVersion 1
# @raycast.title qbit-ops
# @raycast.mode fullOutput
# @raycast.argument1 { "type": "dropdown", "placeholder": "action", "data": [{"title": "Status", "value": "status"}, {"title": "Search", "value": "search"}, {"title": "Pause", "value": "pause"}, {"title": "Start", "value": "start"}] }
# @raycast.argument2 { "type": "text", "placeholder": "name", "optional": true }
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
action=$1
name=$2

case $action in
status) exec qbit-ops status --format bar ;;
search) exec qbit-ops torrents search -- "$name" ;;
esac

[ -n "$name" ] || { echo "Type part of a name."; exit 1; }
# The action refuses a blank name and a list does not: let it judge first.
judged=$(qbit-ops torrents "$action" --name-contains "$name") ||
  { printf '%s\n' "$judged"; exit 1; }
picked=$(qbit-ops torrents list --name-contains "$name" --format lines) || exit 1
preview=$(printf '%s\n' "$picked" |
  qbit-ops torrents "$action" --hashes-from -) || exit 1
printf '%s\n' "$preview" "$picked"
osascript -e 'on run argv' \
  -e 'display dialog (item 1 of argv) buttons {"Cancel", "Apply"} cancel button "Cancel"' \
  -e 'end run' "$(printf '%s\n' "$preview" "$picked")" >/dev/null 2>&1 || exit 0
printf '%s\n' "$picked" |
  qbit-ops torrents "$action" --hashes-from - --no-dry-run --yes
```

Pause and start take every torrent whose name contains the text: read the
list in the dialog before you choose `Apply`.

## 🎩 Alfred, on macOS

A workflow (it needs the Powerpack) with two objects, both in `/bin/bash`
and "with input as argv". The first also needs `jq`.

A Script Filter, with a keyword such as `qb` and an argument required. It
prints the [JSON that Alfred reads](https://www.alfredapp.com/help/workflows/inputs/script-filter/json/):

```sh
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
qbit-ops torrents search --format json -- "$1" |
  jq --arg status "$(qbit-ops status --format bar)" '{items: ([.matches[] | {
    title: .name,
    subtitle: "\(.state), \(.progress * 100 | floor)%",
    arg: "\(if .state | test("^(paused|stopped)") then "start" else "pause" end) \(.hash) \(.name)"
  }] + [{title: $status, valid: false}])}'
```

A Run Script, linked after it:

```sh
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
read -r action hash name <<EOF
$1
EOF
preview=$(qbit-ops torrents "$action" --hash "$hash") || exit 1
osascript -e 'on run argv' \
  -e 'display dialog (item 1 of argv) buttons {"Cancel", "Apply"} cancel button "Cancel"' \
  -e 'end run' "$(printf '%s\n' "$name" "$preview")" >/dev/null 2>&1 || exit 0
qbit-ops torrents "$action" --hash "$hash" --no-dry-run --yes
```

Type `qb ubuntu` and choose a torrent: a stopped one offers to start, any
other to pause. The last line of the list is the status.

## 🍎 The macOS menu bar, with xbar or SwiftBar

[xbar](https://github.com/matryer/xbar) and
[SwiftBar](https://github.com/swiftbar/SwiftBar) run a script and put its
first line in the menu bar. This one only reads.

```sh
#!/bin/sh
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec qbit-ops status --format xbar
```

Save it as `qbit-ops.1m.sh` in the plugin folder and make it executable. The
`1m` in the name runs it every minute, as both
[xbar](https://github.com/matryer/xbar-plugins/blob/main/CONTRIBUTING.md)
and SwiftBar read it. The folder of xbar is
`~/Library/Application Support/xbar/plugins`; SwiftBar asks you to choose
one.

The bar shows the rates, the active torrents and the errors:

```text
↓ 2.0 MiB/s ↑ 340.0 KiB/s, active 3, errors 0
```

It turns red on an errored torrent, or when qBittorrent gives no answer. The
menu under it offers `Open qbit-ops`, which needs `qbit-ops` on the `PATH`
the menu bar app sees. Run `qbit-ops status` in a terminal first: with a
wrong password the bar only shows `offline`, every refresh signs in again,
and qBittorrent ends up banning your address.

## 🪟 PowerToys Run, on Windows

PowerToys Run starts a script through its
[Shell plugin](https://learn.microsoft.com/en-us/windows/powertoys/run).
Save this as `qbit-pick.ps1`:

```powershell
param([ValidateSet("pause", "start")] [string] $Action = "pause")
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

qbit-ops status --format bar
$picked = qbit-ops torrents list --format lines |
    Out-GridView -Title "Torrents to $Action" -PassThru
if (-not $picked) { return }
$picked | qbit-ops torrents $Action --hashes-from - --verbose
if ($LASTEXITCODE -ne 0) { return }
if ((Read-Host "Apply? (y/N)") -eq "y") {
    $picked | qbit-ops torrents $Action --hashes-from - --no-dry-run --yes
}
```

Then type this in PowerToys Run, with your own path:

```text
> powershell -NoExit -File C:\Users\you\qbit-pick.ps1 pause
```

The window lists your torrents: filter, select several with Ctrl+click, and
press OK. If Windows refuses to run the script, see its
[execution policies](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies).

## 🚧 What was not tried

None of the four launchers was run for this page, and neither was xbar or
SwiftBar. The shell scripts ran against a test server, with stand-ins for
rofi and the macOS dialog. The PowerShell script was not run at all. Check
the preview the first time.
