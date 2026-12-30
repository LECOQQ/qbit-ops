---
title: "Passer qBittorrent sur une autre machine ou dans Docker"
description: "Emmenez vos torrents sur une machine où les dossiers ont d'autres noms, avec catégories, tags et trackers, sans rien retélécharger."
lang: fr
translation: recipes/new-machine/
---

# Changer de machine

D'un PC à un serveur, ou de Windows à Docker, les dossiers changent de nom
et qBittorrent cherche ses fichiers au mauvais endroit. Cette recette
emmène les torrents avec leurs catégories, leurs tags et leurs trackers, et
ne retélécharge rien.

Même système et mêmes dossiers des deux côtés ? Copiez plutôt
[les deux dossiers de qBittorrent](https://github.com/qbittorrent/qBittorrent/wiki/Frequently-Asked-Questions#where-does-qbittorrent-save-its-settings) :
le ratio et les dates suivent aussi. Ce n'est pas le cas ici, même si votre
compte sur un tracker privé garde ses propres chiffres.

![De l'ancienne machine, copiez old.json, le dossier BT_backup et vos fichiers. Sur la nouvelle, importez les torrents à l'arrêt, remettez catégories, tags et trackers depuis old.json, puis lancez-les pour que qBittorrent vérifie les fichiers. Chacune de ces trois commandes montre d'abord un aperçu.](../../assets/new-machine-flow.fr.svg)

## 📤 Sur l'ancienne machine

```bash
qbit-ops backup export --output old.json
```

Ce fichier contient vos passkeys, et les adresses de flux de vos règles de
téléchargement automatique RSS : gardez-le comme un mot de passe.
Des règles illisibles sont signalées par un avertissement, et ne sont alors
pas dans le fichier.
Arrêtez ensuite qBittorrent, et copiez sur la nouvelle machine :

- `old.json` ;
- vos fichiers téléchargés, dans les dossiers que vous voulez désormais ;
- le dossier `BT_backup`, où qBittorrent garde chaque `.torrent` :

| Système | `BT_backup` est dans |
|---|---|
| Windows | `%LOCALAPPDATA%\qBittorrent` |
| Linux | `~/.local/share/qBittorrent` |
| macOS | `~/Library/Application Support/qBittorrent` |
| Docker | le volume monté sur `/config` |

Aucun fichier `.torrent` dedans ? qBittorrent les garde dans une base de
données (réglage avancé *Resume data storage type*), et cette recette ne
s'applique pas.

## 📁 Trier les torrents par dossier

Un import met tous ses torrents dans un seul dossier de destination. Ceci
range les `.torrent` selon leur ancien dossier. Il faut `jq` :

```bash
jq -r '.torrents[] | [.hash, (.save_path | gsub("[/\\\\:]+"; "_"))] | @tsv' old.json |
  while IFS=$'\t' read -r hash folder; do
    mkdir -p "sorted/$folder"
    cp "BT_backup/$hash.torrent" "sorted/$folder/"
  done
ls sorted
```

## 📥 Les importer, à l'arrêt

Connectez qbit-ops au nouveau qBittorrent (`qbit-ops init`). Puis, pour
chaque dossier de `sorted`, dites où sont maintenant ses fichiers, tels que
le nouveau qBittorrent les voit :

```bash
qbit-ops torrents import "sorted/C_Users_moi_Films" --save-path /data/films
```

C'est un aperçu. Appliquez-le avec `--no-dry-run` : les torrents arrivent à
l'arrêt, et rien ne se télécharge.

## 🔖 Remettre catégories, tags et trackers

```bash
qbit-ops backup restore old.json
```

Ne sautez pas cette étape : les fichiers de `BT_backup` ne contiennent pas
les trackers.

La même commande ajoute vos
[règles de téléchargement automatique RSS](../../reference/backup-and-restore.md#-restore),
du moins celles dont le nom est libre, sans en écraser aucune. Vos flux,
eux, ne reviennent pas. Ajoutez-les de nouveau dans qBittorrent.

**Avant d'appliquer, coupez le téléchargement automatique RSS** dans
qBittorrent. S'il est actif, une règle activée peut lancer des
téléchargements dès son écriture. Réactivez-le une fois vos torrents
vérifiés.

Appliquez ensuite avec `--no-dry-run`.

## 🚀 En lancer un, puis les autres

```bash
qbit-ops torrents start --hash c9a7dc3e1c29 --no-dry-run
qbit-ops torrents inspect --hash c9a7dc3e1c29
```

qBittorrent vérifie d'abord les fichiers. Quand `progress` revient à 100 %,
le dossier est le bon :

```bash
qbit-ops torrents start --all --no-dry-run
qbit-ops torrents list --incomplete
```

Un torrent qui était terminé et qui apparaît dans cette dernière liste a
été importé avec le mauvais dossier. Mettez-le en pause avant qu'il ne
retélécharge tout, supprimez-le **sans** `--with-data`, puis
[réimportez](#-les-importer-à-larrêt) son dossier et
[remettez le reste](#-remettre-catégories-tags-et-trackers).
