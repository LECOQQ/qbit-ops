---
title: "Piloter qBittorrent depuis Raycast, Alfred, rofi ou PowerToys Run"
description: "Un court script par lanceur : lisez l'état, cherchez vos torrents, mettez-les en pause ou relancez-les, avec un aperçu avant tout changement."
lang: fr
translation: recipes/launchers/
---

# Piloter qBittorrent depuis votre lanceur

Un script par lanceur. Chacun montre l'aperçu, et ne change rien sans votre
accord.

## 🧭 Avant de commencer

Installez qbit-ops et connectez-le avec `qbit-ops init`, sur la machine qui
fait tourner le lanceur. Un lanceur ne lit pas forcément le profil de votre
shell : ne comptez pas sur des variables qui y sont exportées. Aucun script
ci-dessous ne contient de mot de passe ni de clé. Leurs messages sont en
anglais, comme ceux de qbit-ops.

## 🐧 rofi, sous Linux

Enregistrez ceci sous le nom `qbit-rofi` dans un dossier de votre `PATH`,
rendez-le exécutable, et associez `qbit-rofi pause` et `qbit-rofi start` à
des raccourcis clavier.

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

Tapez pour filtrer, marquez plusieurs torrents avec Maj+Entrée, validez avec
Entrée. L'écran suivant est l'aperçu : seul `Apply` change quelque chose.
Voir le
[mode dmenu de rofi](https://github.com/davatorium/rofi/blob/next/doc/rofi-dmenu.5.markdown).

## 🚀 Raycast, sous macOS

Enregistrez ceci sous le nom `qbit-ops.sh` dans un dossier à part, rendez-le
exécutable, puis ajoutez ce dossier comme « Script Directory » dans les
réglages Extensions de Raycast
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

`Pause` et `Start` prennent tous les torrents dont le nom contient le texte :
lisez la liste dans la boîte de dialogue avant de choisir `Apply`.

## 🎩 Alfred, sous macOS

Un workflow de deux objets, à créer avec le Powerpack d'Alfred. Réglez-les
tous deux sur `/bin/bash` et « with input as argv » ; le premier demande
aussi `jq`.

Un « Script Filter », avec un mot-clé comme `qb` et un argument obligatoire.
Il écrit le
[JSON qu'Alfred lit](https://www.alfredapp.com/help/workflows/inputs/script-filter/json/) :

```sh
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
qbit-ops torrents search --format json -- "$1" |
  jq --arg status "$(qbit-ops status --format bar)" '{items: ([.matches[] | {
    title: .name,
    subtitle: "\(.state), \(.progress * 100 | floor)%",
    arg: "\(if .state | test("^(paused|stopped)") then "start" else "pause" end) \(.hash) \(.name)"
  }] + [{title: $status, valid: false}])}'
```

Un « Run Script », relié à la suite :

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

Tapez `qb ubuntu` et choisissez un torrent : un torrent arrêté propose de le
relancer, un autre de le mettre en pause. La dernière ligne de la liste donne
l'état.

## 🍎 La barre de menus de macOS, avec xbar ou SwiftBar

[xbar](https://github.com/matryer/xbar) et
[SwiftBar](https://github.com/swiftbar/SwiftBar) lancent un script et
affichent sa première ligne dans la barre de menus. Celui-ci ne fait que
lire.

```sh
#!/bin/sh
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec qbit-ops status --format xbar
```

Enregistrez-le sous le nom `qbit-ops.1m.sh` dans le dossier des plugins, et
rendez-le exécutable. Le `1m` du nom le relance toutes les minutes, chez
[xbar](https://github.com/matryer/xbar-plugins/blob/main/CONTRIBUTING.md)
comme chez SwiftBar. Le dossier de xbar est
`~/Library/Application Support/xbar/plugins`, et SwiftBar vous demande d'en
choisir un.

La barre montre les débits, les torrents actifs et les erreurs, comme ici.

```text
↓ 2.0 MiB/s ↑ 340.0 KiB/s, active 3, errors 0
```

Elle passe au rouge quand un torrent est en erreur, ou quand qBittorrent ne
répond pas. Son menu propose `Open qbit-ops`, qui demande que `qbit-ops`
soit dans le `PATH` que voit l'application. Lancez d'abord `qbit-ops status`
dans un terminal. Avec un mauvais mot de passe, la barre affiche seulement
`offline`, chaque rafraîchissement se reconnecte, et qBittorrent finit par
bannir votre adresse.

## 🪟 PowerToys Run, sous Windows

PowerToys Run lance un script par son
[module Shell](https://learn.microsoft.com/en-us/windows/powertoys/run).
Enregistrez ceci sous le nom `qbit-pick.ps1` :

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

Puis tapez ceci dans PowerToys Run, avec votre propre chemin :

```text
> powershell -NoExit -File C:\Users\you\qbit-pick.ps1 pause
```

La fenêtre liste vos torrents : filtrez, sélectionnez-en plusieurs avec
Ctrl+clic, puis validez avec OK. Si Windows refuse d'exécuter le script,
voyez ses
[stratégies d'exécution](https://learn.microsoft.com/fr-fr/powershell/module/microsoft.powershell.core/about/about_execution_policies).

## 🚧 Ce qui n'a pas été essayé

Aucun des quatre lanceurs n'a été lancé pour cette page, pas plus que xbar
ou SwiftBar. Les scripts shell ont tourné contre un serveur de test, avec des
doublures pour rofi et la boîte de dialogue de macOS. Le script PowerShell
n'a pas été exécuté du tout. Lisez bien l'aperçu la première fois.
