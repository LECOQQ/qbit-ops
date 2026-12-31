---
title: "Plusieurs qBittorrent dans une seule TUI avec qbit-ops"
description: "qbit-ops tui montre un qBittorrent ou tous ensemble : une seedbox, un serveur à la maison et un NAS sur la même page."
lang: fr
translation: tui/instances/
---
<!-- translates: docs/tui/instances.md 378950df9a00 -->

# Plusieurs instances

![Le menu des instances : All Together, puis chaque instance avec ses débits d'envoi et de réception.](../../assets/tui-instances.webp)

Appuyez sur `o` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

Chaque instance, avec ce qu'elle envoie et reçoit en ce moment. **All Together** les additionne : un globe, une liste de torrents, un historique.

## 🎯 Ce que vous pouvez faire

Passez d'une instance à l'autre, ou voyez-les toutes à la fois. Dans All Together, un changement va à l'instance qui porte chaque torrent. Avec une seule à l'écran parmi plusieurs, la fenêtre d'un changement la nomme sur son bord. Les limites de vitesse se basculent une instance à la fois.

Appuyez encore sur `o` pour ajouter une instance, la modifier, sauvegarder ses torrents ou les restaurer. Avec une seule instance, `o` ouvre cette fenêtre tout de suite.

Vous pouvez aussi démarrer sur une instance : `qbit-ops tui --instance seedbox`. Voyez [Plusieurs instances](../commandes.md#plusieurs-instances) pour les réglages.

## ⌨️ Touches

Dans le menu :

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` | Se déplacer |
| `enter` | Montrer cette instance |
| `o` | Gérer les instances |
| `esc` | Fermer |

Quand vous les gérez :

| Touche | Ce qu'elle fait |
|---|---|
| `enter` | Montrer cette instance |
| `+` | Ajouter une instance |
| `e` | Modifier |
| `b` | Sauvegarder ses torrents |
| `r` | Les restaurer |
| `space` | Limites de vitesse alternatives |
| `esc` | Fermer |
