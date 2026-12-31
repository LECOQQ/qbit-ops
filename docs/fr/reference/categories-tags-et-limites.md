---
title: "Changer catégories, tags et limites de vitesse en masse"
description: "Changez d'un coup la catégorie, les tags ou les limites de vitesse de nombreux torrents, et voyez quels fichiers un changement de catégorie déplacerait."
lang: fr
translation: reference/categories-tags-limits/
---
<!-- translates: docs/reference/categories-tags-limits.md 84acd349afda -->

# Catégories, tags et limites

```bash
qbit-ops torrents category set movies --category radarr-old    # aperçu
qbit-ops torrents category set movies --category radarr-old --no-dry-run
qbit-ops torrents tag add cross-seed --category sonarr
qbit-ops torrents throttle --all --down 500KB                  # limiter le téléchargement
```

Risque faible : un simple aperçu tant que vous n'ajoutez pas `--no-dry-run`,
puis le changement s'applique sans confirmation. Toutes ces commandes acceptent
les [filtres](../filtres.md), `--hash` ou `--all`, et ignorent un torrent qui a
déjà la valeur.

## 🏷️ Catégories et tags

| Commande | Effet |
| --- | --- |
| `torrents category set NAME` | Donne la catégorie, qui doit exister ; `--create` la crée |
| `torrents category clear` | Retire la catégorie |
| `torrents tag add NAME...` | Ajoute des tags, et en crée un au besoin : une faute de frappe fait un nouveau tag |
| `torrents tag remove NAME...` | Retire des tags |

La virgule sépare les tags, comme dans qBittorrent : `keep,linux` en fait deux.

Un lien est refusé comme nouvelle catégorie ou nouveau tag, et dans les filtres
qui en nomment un. `torrents tag remove` accepte n'importe quel tag, même un
lien, pour réparer une erreur.

## 📁 Un changement de catégorie peut déplacer des fichiers

Avec la gestion automatique des torrents (*Automatic Torrent Management*), un
torrent suit le dossier de sa catégorie. L'aperçu dit combien de torrents se
déplacent, et vers où. Les torrents en mode manuel ne bougent jamais.

- La destination est le dossier de destination de la catégorie, ou à défaut un
  dossier à son nom sous le dossier de destination par défaut.
- `may move` couvre ce qui ne peut pas être prouvé, comme un torrent inachevé ou
  un dossier qu'on ne peut pas déterminer.
- Quand qBittorrent est réglé pour passer les torrents en mode manuel à un
  changement de catégorie, l'aperçu le dit. Avant qBittorrent 5.1, des fichiers
  peuvent quand même se déplacer.

## 🚦 Limites de vitesse

```bash
qbit-ops torrents throttle --category cross-seed --up 1MB/s --no-dry-run
qbit-ops torrents throttle --all --down unlimited --up unlimited --no-dry-run
```

- `--down` et `--up` prennent une vitesse avec son unité, comme `500KB` ou
  `1MiB/s`, ou `unlimited`. `0` est refusé.
- Chaque sens est indépendant : `--down` laisse la limite d'envoi telle quelle.
- `unlimited` retire une limite. Il n'en remet pas une ancienne : un torrent qui
  avait sa propre limite la perd donc sous une limite posée sur toute la
  bibliothèque. [L'annulation](annuler.md) peut la remettre.
