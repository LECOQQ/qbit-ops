---
title: "Vérifier chaque tracker qBittorrent dans la TUI de qbit-ops"
description: "La page Trackers de qbit-ops tui montre quels trackers répondent, ce que chacun porte, et remplace ou retire un tracker sur tous ses torrents."
lang: fr
translation: tui/trackers/
---
<!-- translates: docs/tui/trackers.md 583b8339dec4 -->

# Trackers

![La page Trackers : une ligne par tracker avec son état, ses torrents, son débit, l'envoi, la réception et le ratio, et le détail de celui choisi.](../../assets/tui-trackers.webp)

Appuyez sur `3` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- Une ligne par tracker : son état, ses torrents, ce que vous avez envoyé et reçu, et votre ratio chez lui.
- Les trackers qui réclament votre attention disent pourquoi : pas de réponse, ou des torrents qu'ils ne connaissent plus.
- En dessous, le tracker sous le curseur : son message, combien de torrents ne vivent que là, sa taille et son débit dans le temps.

## 🎯 Ce que vous pouvez faire

Ouvrez d'une touche les torrents derrière une alerte. Depuis les actions, réannoncez, remplacez l'adresse, ajoutez un second tracker, changez votre passkey ou retirez le tracker. La réannonce part aussitôt, car elle ne change rien. Les autres actions montrent d'abord ce qui va changer. Un changement de passkey ne s'annule pas, ni un changement de tracker dont l'adresse peut en contenir une.

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` | Se déplacer |
| `←` `→` | Trier par la colonne suivante |
| `tab` / `shift+tab` | Vue suivante ou précédente |
| `enter` | Montrer ses torrents |
| `r` | Faire ce que l'alerte propose |
| `a` | Actions |
| `esc` | Tous les trackers |
| `?` | Toutes les touches |
