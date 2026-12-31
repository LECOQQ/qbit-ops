---
title: "Limiter la vitesse d'une catégorie ou d'un tracker dans qBittorrent"
description: "Ralentissez une catégorie, un tracker ou un tag plutôt que tout le client : posez une limite sur chaque torrent concerné, et levez-la plus tard."
lang: fr
translation: recipes/limit-speed/
---

# Limiter la vitesse d'une catégorie ou d'un tracker

qBittorrent a une limite pour tout le client, et une sur chaque torrent.
Ceci règle la seconde sur tous les torrents d'un groupe :

```bash
qbit-ops torrents throttle --category films --up 500KB
```

C'est un aperçu : `matched` est le nombre de torrents, et `upload limit` la
nouvelle vitesse en octets par seconde. Appliquez-le avec `--no-dry-run`.

- **La limite vaut par torrent**, pas pour le groupe : dix torrents à
  `500KB` peuvent encore envoyer 5 Mo par seconde ensemble.
- `--up` (envoi) et `--down` (réception) sont indépendants. Celui que vous
  n'écrivez pas ne change pas.
- Écrivez toujours l'unité : `500KB`, `2MB`, `1MiB`.

## 🎯 D'autres groupes

```bash
qbit-ops torrents throttle --tracker tracker.example --down 2MB
qbit-ops torrents throttle --tag fond --up 200KB --down 1MB
```

Écrivez aussi le port du tracker si son adresse en a un.

## 🔓 Lever la limite

```bash
qbit-ops torrents throttle --category films --up unlimited
```

Un torrent qui avait déjà sa propre limite ne la retrouve pas : qbit-ops ne
la garde pas en mémoire.

## ⏰ Pour les prochains torrents

La limite vaut pour les torrents présents. Pour la garder sur les nouveaux,
lancez la commande régulièrement, par exemple chaque nuit avec `cron`, qui a
besoin du chemin complet de `qbit-ops` (`command -v qbit-ops`) :

```text
0 3 * * * /path/to/qbit-ops torrents throttle --category films --up 500KB --no-dry-run
```
