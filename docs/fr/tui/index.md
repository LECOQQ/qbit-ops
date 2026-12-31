---
title: "La TUI de qbit-ops : votre qBittorrent dans un terminal"
description: "qbit-ops tui montre vos pairs sur un globe, vos torrents, trackers, disques et votre historique, et montre un changement à vos torrents avant de l'appliquer."
lang: fr
translation: tui/
---
<!-- translates: docs/tui/index.md 77883dcf54d9 -->

# La TUI

Installez l'extra `tui` ([Installer](../installer.md)), puis lancez `qbit-ops tui`. Voici une visite de quelques minutes. Il faut un terminal d'au moins 80 colonnes sur 24 lignes.

## 🔌 Se connecter

![L'écran de première connexion, qui demande l'adresse de qBittorrent.](../../assets/tui-first-connection.webp)

La première fois, elle demande l'adresse de qBittorrent, puis un utilisateur et un mot de passe, ou une clé d'API. « Connect » les essaie avant de rien enregistrer. Voyez [Connexion](../reference/connexion.md#dans-la-tui).

## 🌍 Tout va bien ?

![Page Overview : un globe des pairs connectés, les débits et ce qui demande de l'attention.](../../assets/tui-overview.webp)

L'Overview s'ouvre d'abord : vos débits, vos pairs sur un globe et ce qui réclame votre attention. Allez sur une alerte et appuyez sur `enter` pour voir ce qu'il y a derrière. Voyez [Overview](vue-d-ensemble.md).

## 📋 Quel torrent fait quoi ?

![Page Torrents : la liste avec avancement, état, courbes de débit et ratio.](../../assets/tui-torrents.webp)

Appuyez sur `2`. Cherchez avec `/`, filtrez avec `f`, sélectionnez avec `space`, puis agissez avec `a`. Une fenêtre montre ce qui va changer avant que rien ne change. Voyez [Torrents](torrents.md).

## 📡 Quel tracker réclame votre attention ?

![Page Trackers : la santé de chaque tracker et les torrents qui en dépendent.](../../assets/tui-trackers.webp)

Appuyez sur `3`. Un tracker en difficulté dit pourquoi : il ne répond pas, ou il ne connaît plus certains torrents. `enter` montre ses torrents. Voyez [Trackers](trackers.md).

## 💾 Qu'est-ce qui remplit le disque ?

![Page Space : une carte du disque où chaque case est un torrent, à la taille qu'il occupe.](../../assets/tui-space.webp)

Appuyez sur `4`. Plus la case est grande, plus le torrent est gros. Allez sur l'une d'elles pour lire ce que sa suppression libérerait. Voyez [Space](espace.md).

## 🗓️ Que s'est-il passé ?

![Page History : un an d'envoi jour par jour et la liste de ce qui s'est passé.](../../assets/tui-history.webp)

Appuyez sur `5`. Une marque par jour pour ce que vous avez envoyé, sur un an. En dessous : ce qui est arrivé, ce qui est parti, quel tracker a lâché et ce que vous avez changé. Voyez [History](historique.md).

## 🌐 Plus d'un qBittorrent

![Overview de toutes les instances réunies.](../../assets/tui-all-together.webp)

Appuyez sur `o` pour passer d'un qBittorrent à l'autre, ou pour les voir tous ensemble. Voyez [Plusieurs instances](instances.md).

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `1` à `5` | Ouvre un onglet |
| `o` | Choisir une instance |
| `+` | Ajouter des torrents |
| `u` | Annuler le dernier changement |
| `i` | Statistiques |
| `,` | Réglages |
| `t` | Thème : l'un des [sept](../themes.md) |
| `?` | [Toutes les touches](clavier.md) |
| `q` | Quitter |

## 🪟 En arrière-plan

Tant que son terminal n'a pas le focus, la TUI dessine une image par seconde et continue de lire. Dans tmux, ajoutez `set -g focus-events on` à `~/.tmux.conf` pour qu'elle le sache.
