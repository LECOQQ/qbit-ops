---
title: "Vos pairs qBittorrent sur un globe, dans la TUI"
description: "L'Overview de qbit-ops tui montre ce que vous envoyez et recevez, où sont vos pairs et ce qui réclame votre attention."
lang: fr
translation: tui/overview/
---
<!-- translates: docs/tui/overview.md c8f896ba48ef -->

# Overview

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="../../assets/tui-globe-poster.webp" aria-label="La page Overview : un globe des pairs qui tourne, les débits d'envoi et de réception à gauche, ce qui réclame votre attention à droite.">
  <source src="../../assets/tui-globe.mp4" type="video/mp4">
  <a href="../../assets/tui-globe.mp4">Enregistrement : la page Overview et son globe.</a>
</video>

Appuyez sur `1` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- À gauche : vos débits d'envoi et de réception, puis les pays de vos pairs.
- Au milieu : le globe. Les pays allumés sont ceux avec qui vous échangez.
- **Needs you**, le pire d'abord : torrents en échec, trackers en panne, torrents en partage dont tous les trackers échouent, téléchargements bloqués, torrents non enregistrés et la place qu'ils libéreraient, torrents dans un état inconnu ici. Aussi un qBittorrent hors ligne, ou que personne ne peut joindre.
- **Arriving** : les prochains téléchargements à finir. **Sending**, à côté : les torrents qui envoient le plus, chacun avec sa part de votre envoi. Il s'affiche de lui-même quand rien n'arrive.
- **Library** : ce que vous partagez, envoyé et reçu, et votre ratio.
- **Disks** : la place libre de chaque disque, nommé par le dossier que ses torrents partagent.

## 🎯 Ce que vous pouvez faire

Vérifiez d'un coup d'œil que tout va bien. Allez sur une alerte et ouvrez-la : vous arrivez sur les torrents ou le tracker derrière elle. Une alerte sur la connexion ouvre Statistics. Choisissez un pays pour voir ce qui y circule, les clients de ses pairs et, s'il reste de la place, les trackers des torrents que vous échangez avec lui. Ralentissez tout avec les limites de vitesse alternatives de qBittorrent : `space` les bascule aussitôt. `i` ouvre Statistics, avec vos tags les plus utilisés.

![La fenêtre Statistics&nbsp;: bibliothèque, trafic, catégories, tags et réglages de l'instance.](../../assets/tui-statistics.webp)

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` | Choisir un pays, ou une ligne à droite |
| `←` `→` | Tourner le globe, ou passer d'Arriving à Sending une fois dessus |
| `tab` / `shift+tab` | Section suivante ou précédente |
| `enter` | Ouvrir la ligne, ou lister les pairs du pays |
| `esc` | Revenir au trafic |
| `space` | Activer ou couper les limites alternatives |
| `?` | Toutes les touches |
