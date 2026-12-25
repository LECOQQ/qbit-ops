---
title: "CLI et TUI pour changer trackers et passkeys en masse dans qBittorrent"
description: "Un outil de terminal pour votre seedbox ou votre serveur : changez passkeys, trackers et catégories sur tous vos torrents qBittorrent, avec un aperçu d'abord."
lang: fr
template: home.html
translation: .
---

# Modifier des centaines de torrents sans en casser un&nbsp;seul

qbit-ops est une CLI et une TUI pour les bibliothèques qBittorrent trop
grandes pour être gérées à la main. Chaque changement groupé commence par
un aperçu : vous voyez ce qu'il toucherait, puis vous appliquez exactement
cette sélection.

```bash
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}"
```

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

Rien n'a encore changé. La même commande avec `--no-dry-run` l'applique.

## Que voulez-vous faire ?

| Vous voulez | Commencez par |
|---|---|
| changer votre passkey sur tous vos torrents | [`trackers replace-passkey`](recettes/changer-sa-passkey.md) |
| suivre un tracker qui a déménagé | [`trackers replace`](recettes/tracker-demenage.md) |
| savoir pourquoi des torrents sont bloqués | [`trackers status`, `explain torrent`](recettes/torrents-bloques.md) |
| libérer de la place, sans toucher à ce qui doit encore seeder ni aux fichiers en cross-seed | [`torrents delete`](recettes/liberer-de-la-place.md) avec `--seeded-for` |
| garder les torrents rares, retirer les très partagés | [`torrents delete --seeds-min`](recettes/liberer-de-la-place.md#-ou-choisir-selon-lessaim) |
| changer de machine, ou passer à Docker | [`torrents import`](recettes/changer-de-machine.md) |
| renommer une catégorie, taguer par tracker | [`torrents category set`](recettes/categories-et-tags.md) |
| ralentir une catégorie ou un tracker | [`torrents throttle`](recettes/limiter-la-vitesse.md) |
| remettre catégories, tags et trackers | [`backup restore`](../COMMANDS.md#-restoring-from-a-backup-export) |
| laisser un agent regarder, et ne rien changer sans votre accord | [le serveur MCP](../MCP.md) |
| interroger vos torrents depuis un client IA | [brancher un agent](recettes/brancher-un-agent.md) |
| retirer les torrents qu'un tracker a supprimés | [`torrents delete --unregistered`](recettes/torrents-bloques.md#-les-torrents-retirés-par-le-tracker) |
| ajouter un lien magnet depuis le terminal | [`torrents add`](recettes/ajouter-un-magnet.md) |
| mettre en pause ou relancer depuis un lanceur | [Raycast, Alfred, rofi, PowerToys Run](recettes/lanceurs.md) |
| voir l'état dans la barre de menus de macOS | [xbar ou SwiftBar](recettes/lanceurs.md#-la-barre-de-menus-de-macos-avec-xbar-ou-swiftbar) |

## Installer

Il vous faut une instance qBittorrent avec la Web UI activée.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew, TUI incluse
uv tool install "qbit-ops[tui]"            # partout avec Python 3.12+
```

Connectez-le ensuite, et regardez sans rien changer :

```bash
qbit-ops init
qbit-ops tui
```

Docker, pipx, Windows et le script d'installation sont dans la page
[Install](../INSTALL.md), en anglais.

![La TUI : le graphe des débits, les trackers et la session d'un coup d'œil](../assets/overview.webp)

## Aller plus loin

La documentation de référence est en anglais :

- [Commands](../COMMANDS.md) : chaque commande, filtre et format de sortie.
- [Errors and exit codes](../ERRORS_AND_EXIT_CODES.md), pour les scripts.
- [qBittorrent compatibility](../COMPATIBILITY.md) : les versions testées.
- [MCP server](../MCP.md) : pour un agent, en lecture seule par défaut.
- [Le code et les issues](https://github.com/LECOQQ/qbit-ops) sur GitHub.
