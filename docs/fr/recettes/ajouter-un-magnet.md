---
title: "Ajouter un lien magnet à qBittorrent depuis le terminal"
description: "Ajoutez un lien magnet à qBittorrent en ligne de commande : voyez son nom, sa catégorie et le dossier des données, puis appliquez."
lang: fr
translation: recipes/add-magnet/
---

# Ajouter un lien magnet depuis le terminal

Vous avez copié un lien magnet. `torrents add` dit ce qu'il ajouterait, et
où, avant de l'ajouter.

## 👀 L'aperçu

Gardez les apostrophes : un lien magnet contient des `&`, que le shell
interpréterait.

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' --category linux
```

Rien n'est ajouté. Le nom vient du lien lui-même, quand il en porte un, et
l'aperçu signale un torrent déjà présent.

## ✅ L'application

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' --category linux --no-dry-run
```

La commande attend votre `y` ; dans un script, ajoutez `--yes`. Le torrent
démarre tout de suite : ajoutez `--stopped` pour le démarrer plus tard.

Un lien `http` et un fichier `.torrent` s'ajoutent de la même façon. Toutes
les options sont dans [Adding and importing](../../reference/adding-and-importing.md),
en anglais.
