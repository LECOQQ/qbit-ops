---
title: "Renommer une catégorie ou taguer par tracker dans qBittorrent"
description: "qBittorrent ne sait pas renommer une catégorie ou un tag. Passez tous les torrents au nouveau nom d'un coup, ou taguez par tracker ou par nom."
lang: fr
translation: recipes/categories-and-tags/
---

# Ranger ses torrents par catégorie et par tag

Chaque commande de cette page est un aperçu. Lisez ses nombres, puis
relancez-la avec `--no-dry-run`.

## 🧭 Avant de changer une catégorie

- **Les fichiers peuvent bouger.** Un torrent en *gestion automatique* suit
  sa catégorie : qBittorrent déplace ses fichiers dans le dossier de la
  nouvelle. L'aperçu dit combien de torrents bougent, et vers où. Ce mode
  est éteint, sauf si vous l'avez activé dans les options ou sur le torrent
  lui-même.
- **Sonarr et Radarr** retrouvent leurs téléchargements par la catégorie.
  Changez-la aussi dans leurs réglages de client, sinon ils les perdent.

## 📁 Renommer une catégorie

qBittorrent n'a pas de bouton pour ça. Donnez la nouvelle catégorie à tous
les torrents de l'ancienne :

```bash
qbit-ops torrents category set movies --category films --create
```

`--create` crée la catégorie si elle n'existe pas encore. L'ancienne reste
dans qBittorrent, vide : supprimez-la là-bas.

## 🔖 Renommer un tag

Ajoutez le nouveau, puis retirez l'ancien :

```bash
qbit-ops torrents tag add keep --tag to-keep
qbit-ops torrents tag remove to-keep --tag to-keep
```

Appliquez la première commande avant la seconde : après elle, plus rien ne
distingue ces torrents.

## 📡 Taguer par tracker

```bash
qbit-ops trackers list
qbit-ops torrents tag add mon-tracker --tracker tracker.example
```

Écrivez le tracker comme la première commande l'affiche, avec son port s'il
en a un. Toutes les commandes acceptent ensuite ce tag : `--tag mon-tracker`
pour choisir, `--exclude-tag mon-tracker` pour épargner.

## 🔤 Taguer par nom

```bash
qbit-ops torrents tag add remux --name-contains remux
qbit-ops torrents tag add 4k --name-regex '(?i)2160p|\b4k\b'
```

Ces tags valent pour les torrents présents. Relancez la commande pour ceux
que vous ajoutez plus tard : un torrent qui a déjà le tag est laissé tel
quel.
