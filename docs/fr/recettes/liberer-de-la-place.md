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

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../../assets/cli-space.webp" aria-label="Enregistrement d'un terminal montrant l'aperçu de 3 torrents terminés à supprimer avec leurs fichiers, 11,7 Gio à libérer, puis la suppression appliquée et confirmée.">
  <source src="../../assets/cli-space.mp4" type="video/mp4">
  <a href="../../assets/cli-space.mp4">Enregistrement de 3 torrents terminés et de leurs fichiers, en aperçu puis supprimés.</a>
</video>

L'enregistrement sélectionne les torrents terminés d'une catégorie, alors que les
commandes ci-dessous sélectionnent par tracker, durée de partage et ratio.

Les mêmes filtres, avec les noms :

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --with-data --verbose
```

`--with-data` supprime aussi les fichiers. Sans lui, les torrents quittent
qBittorrent, les fichiers restent, et aucune place n'est libérée. Avec lui,
l'aperçu finit par ce que vous récupérez, ici avec un torrent en cross-seed :

```text
Files kept on disk for 1 torrent(s):
  ubuntu-24.04.3-desktop-amd64.iso: these files are also used by 1 torrent(s) outside the selection:
ubuntu-24.04.3-desktop-amd64.iso
Those torrents are still removed; only their files stay. Use --delete-shared-files to delete their
files anyway.
Not freed: 4.0 GiB in torrents that keep their files.
Frees 4.0 GiB of 8.0 GiB selected.
Hardlinks are not detected: a file linked elsewhere frees no space.
```

Épargnez-en avec un tag :

```bash
qbit-ops torrents tag add garder --name-contains "mon préféré" --no-dry-run
```

puis ajoutez `--exclude-tag garder` à l'aperçu, et vérifiez qu'ils ont
quitté la liste.

## 🛑 Vérifier deux choses d'abord

- **Le cross-seed.** Les fichiers qu'un torrent conservé utilise aussi
  restent sur le disque, et l'aperçu le signale. Le torrent sélectionné est
  quand même retiré : pour continuer à le partager aussi, épargnez-le avec
  `--exclude-tag`. `--delete-shared-files` supprime les fichiers malgré tout,
  et casse l'autre torrent. qbit-ops ne voit ni les liens symboliques ni un
  même dossier monté deux fois, et peut alors supprimer un fichier encore
  utilisé. Épargnez ces torrents avec `--exclude-tag`.
- **Les liens durs.** Si Sonarr ou Radarr a lié les fichiers dans votre
  médiathèque, la place ne revient qu'une fois la copie de la médiathèque
  supprimée elle aussi.

![Les torrents A et B sont supprimés, le torrent C est gardé. Le fichier que seul A utilise est effacé. Celui que B et C partagent reste&nbsp;: C en a encore besoin.](../../assets/shared-files.fr.svg)

Supprimer un torrent avec ses fichiers (`--with-data`) ne libère la place que
lorsque plus rien d'autre n'a de lien vers eux.

![Deux cas côte à côte. Avec lien dur&nbsp;: le torrent et les médias désignent le même fichier, supprimer ne libère donc rien. Sans lien dur&nbsp;: seul le torrent désigne son fichier, supprimer libère donc tout.](../../assets/hardlinks.fr.svg)

**Ou laisser de côté ceux qui sont liés.** `--not-hardlinked` ne prend que les
torrents dont les fichiers n'ont aucun lien dur hors de vos torrents. La
commande lit les fichiers, elle doit donc y avoir accès : voir
[où sont les fichiers](../reference/suppression-et-espace.md#-où-sont-les-fichiers).
Un torrent qu'elle ne peut pas lire est laissé de côté, et la commande en donne
le nombre.

```bash
qbit-ops torrents delete --not-hardlinked --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag garder --with-data
```

## ✅ Appliquer

Les filtres de votre dernier aperçu, avec le tag à épargner :

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag garder \
  --with-data --no-dry-run
```

La commande demande une confirmation, puis liste ce qu'elle a supprimé. Il
n'y a pas de retour en arrière : voyez
[ce qui revient et ce qui ne revient pas](avant-un-changement-risque.md#-savoir-ce-qui-revient).
Dans un script, `--yes` répond pour vous : gardez-le pour des filtres déjà
prévisualisés.

## 🌱 Ou choisir selon l'essaim

Gardez ce que peu d'autres partagent, et retirez ce que beaucoup partagent.
Regardez d'abord les rares.

```bash
qbit-ops torrents list --tracker tracker.example --seeds-max 3 --sort seeds
```

Ajoutez ensuite `--seeds-min` à la suppression, pour qu'elle ne prenne que
des torrents à 20 seeders ou plus.

```bash
qbit-ops torrents delete --tracker tracker.example \
  --seeded-for 14d --ratio-min 1 --exclude-tag garder \
  --seeds-min 20 --with-data
```

C'est un aperçu. Ajoutez `--no-dry-run` pour appliquer.

Ce nombre est le dernier que les trackers ont annoncé, et non un compte en
direct. Un nombre élevé aujourd'hui ne promet pas que les autres continueront
à partager. Un torrent dont aucun tracker n'a donné de nombre ne répond à
aucune des deux options. Ces deux commandes ne le prennent donc jamais.
