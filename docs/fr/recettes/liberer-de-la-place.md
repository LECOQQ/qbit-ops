---
title: "Libérer de la place dans qBittorrent sans hit and run"
description: "Supprimez les torrents partagés assez longtemps, par durée, ratio et tracker, en voyant lesquels avant que rien ne soit retiré."
lang: fr
translation: recipes/free-space/
---

# Libérer de la place sans hit and run

Un tracker privé demande de partager pendant un certain temps, ou jusqu'à
un certain ratio. Cette recette supprime ce qui a fait sa part, et épargne
le reste.

## 📊 Voir ce que ça libérerait

```bash
qbit-ops torrents stats --tracker tracker.example --seeded-for 14d --ratio-min 1
```

Les filtres s'ajoutent : ici, 14 jours de partage **et** un ratio d'au
moins 1. Votre tracker accepte l'un ou l'autre ? Suivez la recette une fois
avec chacun. Écrivez aussi son port si son adresse en a un.

## 👀 Prévisualiser la suppression

Les mêmes filtres, avec les noms :

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --with-data --verbose
```

`--with-data` supprime aussi les fichiers. Sans lui, les torrents quittent
qBittorrent, les fichiers restent, et aucune place n'est libérée.

Épargnez-en avec un tag :

```bash
qbit-ops torrents tag add garder --name-contains "mon préféré" --no-dry-run
```

puis ajoutez `--exclude-tag garder` à l'aperçu, et vérifiez qu'ils ont
quitté la liste.

## 🛑 Vérifier deux choses d'abord

- **Le cross-seed.** Quand deux torrents partagent les mêmes fichiers,
  supprimer l'un avec ses données casse l'autre. qbit-ops ne prévient pas
  encore : épargnez ces torrents avec `--exclude-tag` ou
  `--exclude-category`.
- **Les liens durs.** Si Sonarr ou Radarr a lié les fichiers dans votre
  médiathèque, la place ne revient qu'une fois la copie de la médiathèque
  supprimée elle aussi.

## ✅ Appliquer

Les filtres de votre dernier aperçu, avec le tag à épargner :

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag garder \
  --with-data --no-dry-run
```

La commande demande une confirmation, puis liste ce qu'elle a supprimé. Il
n'y a pas de retour en arrière. Dans un script, `--yes` répond pour vous :
gardez-le pour des filtres déjà prévisualisés.
