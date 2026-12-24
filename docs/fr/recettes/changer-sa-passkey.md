---
title: "Changer sa passkey sur tous ses torrents qBittorrent"
description: "Votre passkey a fuité, ou le tracker l'a réinitialisée : remplacez-la d'un coup dans l'URL d'annonce de chaque torrent, avec un aperçu d'abord."
lang: fr
translation: recipes/change-passkey/
---

# Changer sa passkey sur tous ses torrents

Un tracker privé met votre passkey dans l'URL d'annonce de chaque torrent.
Une fois réinitialisée, tous ces torrents s'annoncent encore avec
l'ancienne, tant que leur URL n'est pas modifiée. Une seule commande les
corrige tous.

qBittorrent seul ne le fait pas sans risque. Son interface web modifie un
torrent à la fois. Son application de bureau sait modifier une sélection,
mais elle n'affiche que les trackers communs à tous ces torrents, puis
remplace la liste entière de chacun par celle-là : les autres sont effacés
sans un mot (vu en 5.3.1). qbit-ops change l'URL que vous nommez, et ne
touche pas au reste.

## 🧭 Avant de commencer

- qbit-ops [installé](../../INSTALL.md) et connecté (`qbit-ops init`).
- Votre nouvelle passkey, sur la page de votre compte du tracker.
- La forme de l'URL d'annonce. Dans qBittorrent, ouvrez l'onglet Trackers
  d'un torrent, et écrivez `{passkey}` à la place de votre clé :

| Votre clé est | Vous tapez |
|---|---|
| à la fin | `https://tracker.example/announce/{passkey}` |
| au milieu | `https://tracker.example/{passkey}/announce` |
| en paramètre | `https://tracker.example/announce?passkey={passkey}` |

`{passkey}` se tape tel quel, sans jamais le remplacer par votre clé.

## 👀 L'aperçu

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}"
```

La commande demande la nouvelle passkey sans l'afficher, puis dit ce qui
changerait :

```text
scanned            2418
matched            2418
matched source     312
already up to date 0
would modify       312
would replace URLs 312
status             PREVIEW (dry-run)
```

Rien n'a encore changé. `matched source` compte les torrents de ce tracker,
quelle que soit leur clé actuelle. Ajoutez `--verbose` pour voir leurs
noms, ou un filtre comme `--category sonarr` pour commencer par
quelques-uns.

## ✅ L'application

La même commande, avec `--no-dry-run` :

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}" \
  --no-dry-run
```

Elle redemande la passkey, montre le même résumé, et attend votre `y`.

## 🩺 La vérification

Demandez à ces torrents de s'annoncer maintenant, puis lisez l'état du
tracker une minute plus tard :

```bash
qbit-ops torrents reannounce --tracker tracker.example --no-dry-run
qbit-ops trackers status --tracker tracker.example
```

Écrivez aussi le port si l'URL d'annonce en a un : `tracker.example:6969`.

Une faute de frappe dans la clé ? Refaites
[l'application](#-lapplication) avec la bonne : la commande retrouve les
torrents à la forme de l'URL, pas à la clé.

## 📜 Depuis un script

Envoyez la clé par un tube, depuis un gestionnaire de mots de passe par
exemple :

```bash
pass show tracker/passkey | head -n 1 | qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}" \
  --passkey-stdin --no-dry-run --yes
```

`--yes` est obligatoire ici : la clé occupe déjà l'entrée standard, il ne
reste aucun moyen de répondre à la confirmation. Aucune option ne prend la
clé elle-même, qui resterait dans l'historique du shell. Jusqu'à la version
0.8.0, `--passkey-stdin` s'écrit `--new-passkey-stdin` sur cette commande.

## 🧯 Si la réponse est `NO_MATCH`

Aucun torrent n'a d'URL de cette forme. Comparez-la avec celle de
qBittorrent : `http` ou `https`, le port et le chemin doivent être les
mêmes. `qbit-ops trackers list` montre les hôtes de votre bibliothèque.

Le tracker a aussi changé d'adresse ?
[Suivre un tracker qui a déménagé](tracker-demenage.md).
