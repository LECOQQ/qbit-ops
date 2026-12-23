---
title: "Agir en masse sur les torrents et les trackers de qBittorrent"
description: "Une CLI et une TUI pour qBittorrent qui montrent ce qu'un changement groupé va toucher avant de l'appliquer : passkeys, trackers, catégories, suppressions."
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
| savoir pourquoi des torrents sont bloqués | [`trackers status`](recettes/torrents-bloques.md) |
| libérer de la place, sans toucher à ce qui doit encore seeder | [`torrents delete`](recettes/liberer-de-la-place.md) avec `--seeded-for` |
| changer de machine, ou passer à Docker | [`torrents import`](recettes/changer-de-machine.md) |
| renommer une catégorie, taguer par tracker | [`torrents category set`](recettes/categories-et-tags.md) |
| ralentir une catégorie ou un tracker | [`torrents throttle`](recettes/limiter-la-vitesse.md) |
| remettre catégories, tags et trackers | [`backup restore`](../COMMANDS.md#-restoring-from-a-backup-export) |
| laisser un agent regarder, sans rien changer | [le serveur MCP](../MCP.md) |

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
- [MCP server](../MCP.md) : en lecture seule, pour un agent.
- [Le code et les issues](https://github.com/LECOQQ/qbit-ops) sur GitHub.
