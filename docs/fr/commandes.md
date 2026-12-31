---
title: "qBittorrent en ligne de commande, toutes les commandes"
description: "Lister, chercher, taguer, brider, importer et supprimer des torrents qBittorrent depuis un terminal : chaque commande, l'aperçu et les formats de sortie."
lang: fr
translation: COMMANDS/
---
<!-- translates: docs/COMMANDS.md d2296b861b45 -->

# Commandes

```bash
qbit-ops torrents list --state stalled                  # regarder
qbit-ops torrents pause --state stalled                 # aperçu d'un changement
qbit-ops torrents pause --state stalled --no-dry-run    # l'appliquer
```

`qbit-ops --help`, ou `--help` après n'importe quelle commande, donne toutes les
options.

## 🗂️ Vue d'ensemble

```text
qbit-ops
├── init
├── status [--watch]
├── doctor
├── version
├── report
├── history
│   ├── record
│   ├── schedule
│   └── unschedule
├── tui
├── undo
├── connection
│   ├── check
│   ├── list
│   ├── rename
│   ├── remove
│   └── default
├── backup
│   ├── export
│   ├── diff
│   └── restore
├── torrents
│   ├── list
│   ├── stats
│   ├── categories
│   ├── inspect
│   ├── search
│   ├── pause
│   ├── resume
│   ├── start
│   ├── reannounce
│   ├── delete
│   ├── throttle
│   ├── import
│   ├── add
│   ├── category
│   │   ├── set
│   │   └── clear
│   └── tag
│       ├── add
│       └── remove
├── trackers
│   ├── list
│   ├── status
│   ├── inspect
│   ├── export
│   ├── add-if-present
│   ├── remove
│   ├── replace
│   └── replace-passkey
├── peers
└── explain
    ├── torrent
    └── tracker
```

| Commandes | Elles | Guide |
| --- | --- | --- |
| `init`, `connection` | règlent et vérifient la connexion | [Connexion](reference/connexion.md) |
| `status`, `doctor`, `version` | disent si tout va bien | [État](reference/etat-et-rapports.md) |
| `torrents stats`, `report`, `peers` | comptent ce que vous gardez, avez envoyé et échangez | [État et rapports](reference/etat-et-rapports.md#-les-statistiques-de-la-bibliothèque) |
| `history record`, `schedule`, `unschedule` | remplissent ce que montre `report`, une fois ou avec cron | [État et rapports](reference/etat-et-rapports.md#quand-la-tui-est-fermée) |
| `torrents list`, `inspect`, `search`, `categories` | trouvent des torrents | [Listes et recherche](reference/listes-et-recherche.md) |
| `torrents pause`, `resume`, `start`, `reannounce` | changent ce que font les torrents | [Filtres](filtres.md) |
| `torrents delete` | retirent des torrents et libèrent de la place | [Suppression](reference/suppression-et-espace.md) |
| `torrents category`, `tag`, `throttle` | les rangent et les limitent | [Catégories, tags et limites](reference/categories-tags-et-limites.md) |
| `torrents add`, `import` | ajoutent des torrents | [Ajout et import](reference/ajout-et-import.md) |
| `trackers` | listent et modifient les trackers, changent de passkey | [Trackers et passkeys](reference/trackers-et-passkeys.md) |
| `explain torrent`, `explain tracker` | disent pourquoi, preuves à l'appui ; en lecture seule | `--help` |
| `backup` | exportent, comparent et restaurent | [Sauvegarde et restauration](reference/sauvegarde-et-restauration.md) |
| `undo` | annulent un changement | [Annuler](reference/annuler.md) |
| `tui` | l'interface en terminal | [Connexion](reference/connexion.md#dans-la-tui) |

## 🔌 Se connecter

```bash
qbit-ops init      # demande, teste et écrit ~/.config/qbit-ops/.env
qbit-ops doctor    # vérifie ce qui est réglé
```

[Connexion](reference/connexion.md) détaille les réglages et dit quelle source
l'emporte.

### Plusieurs instances

`--instance NAME` choisit un qBittorrent, `all` ou `a,b` plusieurs : voyez
[Plusieurs instances](reference/plusieurs-instances.md).

## 🎯 Choisir des torrents

| Sélecteur | Prend |
| --- | --- |
| [Filtres](filtres.md) | les torrents qui correspondent |
| `--hash HASH` | un torrent ; répétez l'option pour en prendre plusieurs |
| `--hashes-from FILE` | une liste de hashes |
| `--all` | tous les torrents |

Un changement `torrents` en exige un, sauf `add` et `import`. **Un changement
`trackers` sans sélecteur porte sur tous les torrents qui ont le tracker ou la
clé que vous nommez**, et `backup restore` sur tous les torrents de l'export qui
sont ici.

### Une liste de hashes avec `--hashes-from`

```bash
qbit-ops torrents list --state stalled --format lines > picked.txt
qbit-ops torrents pause --hashes-from picked.txt
```

Ses règles et ses codes de sortie sont dans
[Listes et recherche](reference/listes-et-recherche.md#-une-liste-de-hashes-avec---hashes-from).

## ⚠️ Prévisualiser, puis appliquer

Tout changement reste un simple aperçu tant que vous n'ajoutez pas
`--no-dry-run`. Ce que vous confirmez est ce qui s'exécute : la commande ne
refait pas la recherche. Une exception :
[`delete --with-data --not-hardlinked`](reference/suppression-et-espace.md#-avec---not-hardlinked)
relit les fichiers, et n'envoie rien si la réponse a changé.

| Risque | Changements | Avec `--no-dry-run` |
| --- | --- | --- |
| faible | pause, relance, démarrage, réannonce, catégorie, tag, limite de vitesse | s'applique aussitôt |
| moyen | ajout, import, restauration, ajout d'un tracker, annulation | demande votre confirmation |
| élevé | suppression, retrait ou remplacement d'un tracker, changement de passkey | demande votre confirmation |

`--yes` répond à la confirmation, ce qu'il faut dans un script, et n'applique
jamais rien à lui seul. `init` est à part : il écrit le fichier de réglages de
qbit-ops. `history schedule` et `unschedule` montrent un aperçu, puis demandent,
avant de toucher à votre crontab.

## 📤 La sortie

Les commandes de lecture affichent en `table`, `json`, `jsonl` ou `csv`. Les
formats destinés aux machines ne mettent que des données sur stdout (la sortie
standard), sans couleurs.

En `csv`, une cellule qui ressemble à une formule de tableur commence par `'` :
un nom de torrent hostile reste ainsi du texte. Dans un terminal, les
caractères de contrôle sont échappés ; un tube ou un fichier les reçoit tels
quels.

```bash
qbit-ops torrents list --format json
qbit-ops torrents list --format csv > torrents.csv
```

### Formats pris en charge

| Formats | Commandes |
| --- | --- |
| table, json, jsonl, csv | `status`, `connection check`, `connection list`, `doctor`, `report`, `peers`, `torrents list`, `torrents stats`, `torrents categories`, `torrents search`, `trackers list`, `trackers status`, `trackers inspect` |
| table, json, jsonl | `version`, `torrents inspect`, `trackers export`, `backup export`, `backup diff`, `explain torrent`, `explain tracker` |
| table, json | `torrents import`, `torrents add`, `torrents pause`, `torrents resume`, `torrents start`, `torrents reannounce`, `torrents delete`, `torrents category set`, `torrents category clear`, `torrents tag add`, `torrents tag remove`, `torrents throttle`, `backup restore`, `undo` |

`status` propose aussi `bar`, `waybar` et `xbar`
([barre d'état](reference/etat-et-rapports.md#-une-ligne-pour-votre-barre-détat)).
`torrents list` propose aussi `lines`, pour `--hashes-from`.

## 📦 Restaurer depuis un `backup export`

```bash
qbit-ops backup export --output export.json
qbit-ops backup restore export.json
```

**Le fichier contient vos passkeys : gardez-le comme un mot de passe.** Une
restauration ajoute aussi vos règles RSS, et une règle activée
[peut lancer des téléchargements](reference/sauvegarde-et-restauration.md#rss-peut-telecharger).
