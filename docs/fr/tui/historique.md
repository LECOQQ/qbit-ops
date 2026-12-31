---
title: "Un an de trafic qBittorrent dans la TUI de qbit-ops"
description: "La page History de qbit-ops tui dessine ce que vous envoyez chaque jour, liste arrivées, départs et pannes de trackers, et annule un changement."
lang: fr
translation: tui/history/
---
<!-- translates: docs/tui/history.md 117395bd35a4 -->

# History

![La page History : un calendrier de ce qui a été envoyé chaque jour, puis les événements des derniers jours.](../../assets/tui-history.webp)

Appuyez sur `5` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- Un an, une marque par jour : plus la marque est pleine, plus vous avez envoyé. Un jour que personne n'a mesuré se lit comme inconnu, et un jour mesuré en partie le dit.
- Les totaux : envoyé, reçu, meilleur jour.
- Les événements, le plus récent d'abord : torrents arrivés ou partis, trackers qui ne répondent plus, changements que vous avez faits.
- En dessous, le jour ou l'événement sous le curseur.

**Keep History** dans les réglages (`,`) fixe la durée de l'historique.

## 🌙 Quand la TUI est fermée

L'historique grandit tant que la TUI est ouverte. Sous Linux et macOS, cron peut remplir les autres jours, avec un relevé toutes les 15 minutes :

```bash
qbit-ops history schedule                 # montre la ligne pour votre crontab
qbit-ops history schedule --no-dry-run    # l'ajoute
```

Lancez-la sur la machine où vous ouvrez la TUI : l'historique reste là où les relevés sont faits. `qbit-ops history unschedule --no-dry-run` retire la ligne, et [la référence](../reference/etat-et-rapports.md#quand-la-tui-est-fermée) couvre Docker et les autres planificateurs.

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
