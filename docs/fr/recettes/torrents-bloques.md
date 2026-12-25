---
title: "Comprendre pourquoi des torrents qBittorrent sont bloqués"
description: "« Bloqué » n'est pas toujours une panne : distinguez un tracker mort, un souci de réseau, des fichiers disparus ou un torrent que personne ne partage."
lang: fr
translation: recipes/stalled-torrents/
---

# Comprendre pourquoi des torrents sont bloqués

<video controls muted playsinline preload="metadata" width="1280" height="700" style="max-width:100%;height:auto" poster="../../../assets/cli-stalled.png" aria-label="Enregistrement d'un terminal : la liste de 3 torrents bloqués et inachevés, puis l'un d'eux expliqué : son seul tracker répond Host not found.">
  <source src="../../assets/cli-stalled.mp4" type="video/mp4">
  <a href="../../assets/cli-stalled.mp4">Enregistrement : les torrents bloqués listés, puis l'un d'eux expliqué.</a>
</video>

« Bloqué » (`stalled`) veut dire que qBittorrent n'a personne avec qui
échanger en ce moment. Sur un torrent terminé, c'est normal : personne ne
le demande. Ceux à regarder ne sont pas finis :

```bash
qbit-ops torrents list --stalled --incomplete
```

## 📡 Regarder les trackers

```bash
qbit-ops trackers status
```

| Vous voyez | Cause probable |
|---|---|
| un seul tracker `critical` | il est en panne, il a déménagé, ou il vous refuse : [lisez sa réponse](#-lire-ce-que-répond-le-tracker) |
| un seul tracker `warning` | il marche pour certains torrents et pas pour d'autres : lisez sa réponse sur un de ceux qui échouent |
| tous les trackers `critical` | le réseau de la machine qui fait tourner qBittorrent : VPN, DNS, conteneur |
| tous `healthy` | personne en ligne n'a la partie qui vous manque : attendez, ou cherchez une autre version |

## 💬 Lire ce que répond le tracker

Prenez un de ces torrents. Les premiers caractères de son hash suffisent :

```bash
qbit-ops torrents inspect --hash c9a7dc3e1c29
```

`qbit-ops explain torrent --hash c9a7dc3e1c29` le résume en une phrase.

Dans le tableau des trackers, `msg=` est la réponse du tracker lui-même.
Chacun a sa formule, mais cela revient à ceci :

| La réponse | Que faire |
|---|---|
| `Host not found`, un délai dépassé | le tracker est en panne, ou il a déménagé : [suivez-le](tracker-demenage.md) |
| une passkey ou un compte refusé | [changez votre passkey](changer-sa-passkey.md) |
| un torrent non enregistré (`unregistered`) | [le tracker l'a retiré](#-les-torrents-retirés-par-le-tracker) |

## 🗑️ Les torrents retirés par le tracker

Un tracker qui a retiré un contenu répond qu'il n'est pas enregistré. Listez
ces torrents dans toute la bibliothèque, puis prévisualisez leur
suppression :

```bash
qbit-ops torrents list --unregistered
qbit-ops torrents delete --unregistered --dry-run
```

Un torrent n'y entre que si tous ses trackers le disent. Appliquez avec
`--no-dry-run` à la place de `--dry-run` ; les fichiers restent, sauf si vous
ajoutez [`--with-data`](liberer-de-la-place.md). Prenez d'abord la version
actuelle si vous la voulez.

Avec `--tracker tracker.example`, seul ce tracker est jugé : un torrent peut
encore fonctionner sur un autre, et `delete` le retire quand même. Sans
`--tracker`, seuls partent les torrents qu'aucun tracker n'enregistre.

## 📣 Redemander

Une fois la cause réglée, demandez des pairs maintenant plutôt qu'à la
prochaine annonce :

```bash
qbit-ops torrents reannounce --stalled --incomplete
```

C'est un aperçu. Appliquez-le avec `--no-dry-run`.

## 🧯 Si les fichiers ont disparu

Un torrent dans l'état `missingFiles` n'est pas bloqué : qBittorrent ne
trouve plus ses données, parce qu'un disque n'est pas monté ou que les
fichiers ont été déplacés.

```bash
qbit-ops torrents list --errored
```

`torrents inspect` donne le dossier où il les cherche. Remettez-y les
fichiers, puis relancez ces torrents : qBittorrent vérifie les données et
reprend le partage.

```bash
qbit-ops torrents start --errored
```

C'est un aperçu. Appliquez-le avec `--no-dry-run`. Un torrent dont les
fichiers manquent encore reste dans cet état, et ne télécharge rien.
