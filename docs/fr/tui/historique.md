---
title: "Un an de trafic qBittorrent dans la TUI de qbit-ops"
description: "La page History de qbit-ops tui dessine ce que vous envoyez chaque jour, liste arrivées, départs et pannes de trackers, et annule un changement."
lang: fr
translation: tui/history/
---
<!-- translates: docs/tui/history.md 91557584915d -->

# History

![La page History : un calendrier de ce qui a été envoyé chaque jour, puis les événements des derniers jours.](../../assets/tui-history.webp)

Appuyez sur `5` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- Un an, une marque par jour : plus la marque est pleine, plus vous avez envoyé. Un jour que personne n'a mesuré se lit comme inconnu.
- Les totaux : envoyé, reçu, meilleur jour.
- Les événements, le plus récent d'abord : torrents arrivés ou partis, trackers qui ne répondent plus, changements que vous avez faits.
- En dessous, le jour ou l'événement sous le curseur.

L'historique grandit tant que la TUI est ouverte. **Keep History** dans les réglages (`,`) fixe sa durée.

## 🎯 Ce que vous pouvez faire

Voyez quand quelque chose a cassé, et quels torrents cela a touchés. Ouvrez un torrent ou un tracker depuis son événement. Annulez un changement que vous avez fait, quand il peut l'être.

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` | Se déplacer dans les événements |
| `←` `→` | Jour précédent ou suivant |
| `tab` / `shift+tab` | Vue suivante ou précédente |
| `enter` | Montrer le torrent, ou le tracker |
| `u` | Annuler ce changement |
| `esc` | Aujourd'hui |
| `?` | Toutes les touches |
