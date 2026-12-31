---
title: "Supprimer des torrents et libérer de la place sur le disque"
description: "Supprimez des torrents avec ou sans leurs fichiers, gardez les fichiers qu'un autre torrent utilise et voyez la place qu'une suppression libère."
lang: fr
translation: reference/deleting-and-space/
---
<!-- translates: docs/reference/deleting-and-space.md 447aca750e5d -->

# Suppression et espace

```bash
qbit-ops torrents list --sort freed --desc --limit 20   # ce qui libère le plus
qbit-ops torrents delete --category radarr-old --with-data              # aperçu
qbit-ops torrents delete --category radarr-old --with-data --no-dry-run
```

L'aperçu nomme les torrents et finit par la place libérée, par exemple
`Frees 412.0 GiB of 1.1 TiB selected.`

## 💾 Vos fichiers restent, sauf si vous le demandez

| Option | Effet |
| --- | --- |
| aucune | Aperçu seulement : rien n'est supprimé |
| `--no-dry-run` | Retire les torrents de qBittorrent, **garde les fichiers** |
| `--with-data` | Supprime aussi les fichiers du disque |
| `--delete-shared-files` | Supprime aussi les fichiers qu'un autre torrent utilise |
| `--yes` | Saute la confirmation ; un script en a besoin |

Une suppression ne peut pas être annulée. La confirmation dit si les données
sont gardées ou supprimées, et les dix premiers torrents sont nommés avant et
après (`--verbose` donne le tableau entier, avec les hashes). `delete` exige
un [filtre](../filtres.md), `--hash`, `--hashes-from` ou `--all`.
**Avec `--tracker`, `--unregistered` juge
[ce tracker seul](../filtres.md#torrents-non-enregistrés).**

## 🔗 Les fichiers partagés sont gardés

Avec `--with-data`, un torrent dont les fichiers servent aussi à un autre
torrent qui reste, comme un cross-seed, est retiré mais ses fichiers restent.
L'aperçu nomme ces torrents. `--delete-shared-files` supprime les fichiers
malgré tout, et `--yes` ne l'implique jamais. Quand tous les torrents qui
partagent les fichiers sont sélectionnés, les fichiers sont supprimés.

Dès que qbit-ops ne peut pas être sûr, il garde les fichiers :

- un torrent en cours de déplacement, sans état ou sans chemin, ou dont la liste
  des fichiers ne peut pas être lue ou n'est pas fiable (un `..` ou un nom
  absolu dedans) ;
- un seul torrent hors de votre sélection et sans chemin fiable fait garder les
  fichiers de **tous** les torrents sélectionnés : attendez, ou retirez-le
  d'abord s'il n'a pas encore de fichiers ;
- un torrent sans dossier racine, au-delà de 50 listes de fichiers par aperçu ou
  par application, compte comme s'il utilisait tout son dossier de
  téléchargement.

Les chemins sont comparés sans tenir compte de la casse ni de la façon dont ils
sont écrits, et deux chemins dont l'un contient l'autre comptent aussi. La
bibliothèque est relue avant la suppression, et cette relecture ne peut que
garder davantage. Les torrents qui gardent leurs fichiers sont retirés en
premier : si la suppression échoue ensuite, l'erreur dit ce qui a été retiré, et
si le reste a été refusé ou n'est pas confirmé faute de réponse (en `json` :
`status` `incomplete`, `removed_hashes`, `unconfirmed_hashes` ; un torrent de
`hashes` qui n'est dans aucune des deux a été refusé). Listez de nouveau vos
torrents avant de réessayer.

**Les liens symboliques et deux points de montage d'un même dossier ne sont pas
détectés.** Les liens durs ne sont lus que par
[`--not-hardlinked`](#-avec---not-hardlinked) et par `qbit-ops tui`
([où sont les fichiers](#-où-sont-les-fichiers)). Une fois un torrent retiré,
qbit-ops ne peut plus supprimer les fichiers qu'il a gardés.

## 📏 La place que vous récupérez

L'aperçu et `--sort freed` comptent ce que `--with-data` supprimerait :

| Vous voyez | Cela veut dire |
| --- | --- |
| `0 B` | Un autre torrent utilise les fichiers |
| `at least …`, `≥` | La place libérée peut être plus grande : fichiers désélectionnés, fichiers partagés en partie, taille non communiquée |
| `unknown`, `an unknown amount` | Impossible à dire : torrent en cours de déplacement ou de vérification, fichiers manquants, liste des fichiers illisible |

- Les fichiers partagés par plusieurs torrents sélectionnés comptent une fois,
  et un torrent inachevé ne libère que ce qui est sur le disque. La ligne
  `Not freed:` explique l'écart.
- Si qBittorrent met les fichiers à la corbeille, rien n'est libéré tant que
  vous ne l'avez pas vidée.
- `--format json` porte les mêmes chiffres en octets : `freed_bytes` vaut `null`
  quand la place libérée est inconnue.

## 🪢 Avec `--not-hardlinked`

[`--not-hardlinked`](../filtres.md#liens-durs) garde les torrents sans lien dur
hors de vos torrents. Avec `--with-data`, la place libérée compte alors les
liens :

- `held by hardlinks`, sous `Not freed:`, désigne un fichier qu'un lien hors de
  la sélection garde.
- Un fichier que plusieurs torrents sélectionnés lient compte une fois, sur sa
  propre ligne `Shared between them: …`.
- La ligne qui dit que les liens durs ne sont pas détectés disparaît, sauf quand
  les liens ne peuvent pas prouver le chiffre.
- `--format json` ajoute `hardlinked_bytes` quand il n'est pas nul.

Après votre réponse, la bibliothèque et les liens sont relus. Un torrent devenu
lié, ou qui ne peut plus être lu, sort de la sélection et est nommé. Les liens
des torrents dont les fichiers sont supprimés sont ensuite lus une dernière
fois, juste avant l'envoi de la requête. Si les torrents, ce qui est gardé ou ce
qui est libéré a changé, rien n'est envoyé : le nouvel aperçu est affiché et la
question reposée. Avec `--yes`, `--format json` ou plusieurs instances, la
commande s'arrête plutôt avec le code de sortie `1`.

Quand l'aperçu ne pouvait pas prouver le chiffre, et disait que les liens durs
ne sont pas détectés, cette dernière lecture n'a rien à comparer. La lecture
d'avant écarte encore un torrent trouvé lié, mais un lien créé après elle
n'arrête pas la suppression.

Avec plusieurs instances, les liens sont lus avant que la première ne reçoive
quoi que ce soit, et la dernière lecture a lieu avant chaque requête. L'instance
suivante compte sur ce qu'une précédente a supprimé, et seulement une fois que
qBittorrent a accepté la requête : après un refus, un arrêt ou une requête
restée sans réponse, elle n'envoie rien si son chiffre en dépendait. Elle peut
aussi s'arrêter après une suppression réussie, quand un fichier que la
précédente a supprimé a un autre lien qui reste. Relancez la commande pour voir
ce qui reste.

Un torrent encore en téléchargement change la place libérée d'une lecture à
l'autre : ajoutez `--completed` à un lancement sans personne pour répondre.

## 📂 Où sont les fichiers

Pour dire quels torrents ont des données sans aucun autre lien, qbit-ops lit
leurs fichiers sur cette machine : noms, tailles et nombre de liens. Il n'ouvre
aucun fichier et n'y écrit rien. Le chemin que qBittorrent indique est essayé
en premier : il n'y a donc rien à régler quand les deux voient les fichiers au
même endroit. Dans un conteneur, montez le dossier de téléchargement au chemin
de qBittorrent, en lecture seule.

Sinon, `QBIT_PATH_MAP` dit où se trouve ici un dossier de qBittorrent, les deux
chemins étant absolus :

```text
QBIT_PATH_MAP=/downloads=/path/on/host
```

![qBittorrent, dans Docker, appelle un dossier /downloads. qbit-ops, sur l'hôte, appelle ce même dossier /srv/media. QBIT_PATH_MAP=/downloads=/srv/media relie les deux noms.](../../assets/path-map.fr.svg)

Des virgules séparent plusieurs paires, et le plus long dossier de qBittorrent
qui contient un chemin l'emporte. Une instance nommée lit la sienne,
`QBIT_SEEDBOX_PATH_MAP` par exemple. Le réglage ne peut pas contenir un chemin
avec une virgule ou un signe égal. Définissez-le dans le shell ou dans le
fichier de l'utilisateur : un `.env` du dossier courant ne le peut pas.
