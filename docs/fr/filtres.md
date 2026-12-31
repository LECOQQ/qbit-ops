---
title: "Filtrer les torrents qBittorrent en ligne de commande"
description: "Tous les filtres de qbit-ops sur une page : catégorie, tag, état, âge, taille, ratio, tracker et plus, combinés et prévisualisés avant tout changement."
lang: fr
translation: FILTERS/
---
<!-- translates: docs/FILTERS.md 83cbdd9940d6 -->

# Filtres

- Le même filtre donné deux fois veut dire **ou** : `--tag iso --tag keep`.
- Deux filtres différents veulent dire **et** :
  `--category linux --ratio-min 2`.
- `--exclude-` a le dernier mot : un torrent exclu reste dehors.

La première règle vaut pour les filtres qui prennent un nom, un chemin, un état
ou un verdict. `--tag-all` exige tous les tags que vous répétez. La virgule
sépare aussi les tags : `--tag iso,keep`. `--name-regex`, les filtres `-min` et
`-max` et les durées ne prennent qu'une valeur, et `--private` et `--public` ne
forment qu'un interrupteur : donnés deux fois, c'est le dernier qui l'emporte.

## 🪜 Un filtre à la fois

Sur une bibliothèque de 12 torrents :

```bash
qbit-ops torrents list                                        # 12 torrents
qbit-ops torrents list --category linux                       # 7
qbit-ops torrents list --category linux --inactive-for 90d    # 5
qbit-ops torrents list --category linux --inactive-for 90d \
  --ratio-min 2                                               # 3
qbit-ops torrents list --category linux --inactive-for 90d \
  --ratio-min 2 --exclude-tag keep                            # 2
```

![Douze torrents en tout. --category linux en garde 7. En ajoutant --inactive-for 90d il en reste 5, puis --ratio-min 2 en laisse 3, et --exclude-tag keep en laisse 2.](../assets/filters-flow.fr.svg)

Donnez ensuite les mêmes filtres à la commande qui agit :

```bash
qbit-ops torrents delete --category linux --inactive-for 90d \
  --ratio-min 2 --exclude-tag keep                            # aperçu : 2
```

Cet aperçu garde les fichiers : `--with-data` les supprime
aussi. Rien n'est écrit tant que vous n'ajoutez pas `--no-dry-run`, qui refait
la sélection : votre bibliothèque a pu changer depuis l'aperçu.

## 🧰 Tous les filtres

### Nom et emplacement

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--category` | `linux` | de cette catégorie, `uncategorized` pour aucune ; ignore la casse |
| `--exclude-category` | `tv` | hors de cette catégorie |
| `--tag` | `iso` | qui portent au moins un de ces tags ; ignore la casse |
| `--tag-all` | `iso` | qui portent tous les tags que vous répétez |
| `--exclude-tag` | `keep` | sans ce tag |
| `--save-path` | `/downloads/linux` | enregistrés là ou plus bas ; sensible à la casse |
| `--exclude-save-path` | `/downloads/tv` | enregistrés n'importe où ailleurs |
| `--name-contains` | `debian` | dont le nom contient ce texte ; ignore la casse |
| `--exclude-name` | `beta` | dont le nom ne le contient pas ; ignore la casse |
| `--name-regex` | `"(?i)^debian"` | dont le nom correspond ; sensible à la casse sauf avec `(?i)` |

### État

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--state` | `seeding` | `downloading`, `seeding`, `checking`, `stalled`, `errored`, `stopped` ou `unknown` ; un torrent bloqué ou arrêté n'est ni `seeding` ni `downloading`, mais la vue Seeding du [TUI](tui/torrents.md) montre un torrent terminé et bloqué |
| `--exclude-state` | `stopped` | hors de ce groupe ; `seeding` ou `downloading` excluent ici aussi les torrents arrêtés dans le même sens (envoi ou téléchargement) |
| `--completed` | | dont le téléchargement est terminé |
| `--incomplete` | | dont le téléchargement n'est pas terminé |
| `--active` | | non arrêtés, même à 0 B/s |
| `--inactive` | | arrêtés |
| `--stalled` | | bloqués, ou forcés et qui ne reçoivent rien |
| `--errored` | | en erreur, ou avec des fichiers manquants |

### Dates et durées

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--older-than` | `180d` | ajoutés depuis plus longtemps |
| `--newer-than` | `7d` | ajoutés plus récemment |
| `--completed-before` | `90d` | terminés depuis plus longtemps |
| `--completed-within` | `7d` | terminés plus récemment |
| `--inactive-for` | `90d` | qui n'ont échangé aucune donnée pendant cette durée |
| `--active-within` | `24h` | qui ont échangé des données dans ce délai |
| `--seeded-for` | `30d` | partagés au moins aussi longtemps |

### Nombres

Chaque borne inclut sa propre valeur.

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--size-min` | `20GiB` | de cette taille ou plus gros |
| `--size-max` | `500MB` | de cette taille ou plus petits |
| `--ratio-min` | `2` | avec au moins ce ratio de partage |
| `--ratio-max` | `1` | avec au plus ce ratio de partage |
| `--progress-min` | `95%` | téléchargés au moins à ce point |
| `--progress-max` | `0.5` | téléchargés au plus à ce point |
| `--uploaded-min` | `10GiB` | qui ont envoyé au moins cela |
| `--uploaded-max` | `1GiB` | qui ont envoyé au plus cela |
| `--seeds-min` | `3` | avec au moins ce nombre de [seeders](#seeders) |
| `--seeds-max` | `3` | avec au plus ce nombre de [seeders](#seeders) |
| `--wasted-min` | `1GiB` | avec au moins autant de [données gaspillées](#données-gaspillées) |

### Tracker

`--tracker`, `--exclude-tracker`, `--tracker-health`, `--unregistered` et les
bornes de seeders lisent les trackers de chaque torrent restant. Sur un
qBittorrent plus ancien, cela fait une requête par torrent : restreignez
d'abord par une catégorie ou un état.

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--tracker` | `tracker.example` | qui s'annoncent à ce `host[:port]` |
| `--exclude-tracker` | `tracker.example` | qui ne s'y annoncent pas |
| `--no-tracker` | | sans tracker ; DHT, PeX et LSD ne sont pas des trackers |
| `--tracker-health` | `critical` | avec ce [verdict](#santé-des-trackers) : `healthy`, `warning`, `critical`, `disabled` ou `unknown` |
| `--unregistered` | | [refusés par leurs trackers](#torrents-non-enregistrés) comme non enregistrés |
| `--private` | | privés (qBittorrent 5.0+) |
| `--public` | | publics (qBittorrent 5.0+) |

### Fichiers

| Filtre | Exemple | Garde les torrents |
| --- | --- | --- |
| `--not-hardlinked` | | sans [lien dur](#liens-durs) hors de vos torrents ; lit les fichiers là où la commande tourne |

## 📏 Les unités

| Type | À écrire | Refusé |
| --- | --- | --- |
| Taille | `1024` (octets), `KiB` à `PiB` (×1024), `KB` à `PB` (×1000) | `500M`, qui pourrait être l'un ou l'autre |
| Durée | `s`, `m`, `h`, `d`, `w`, ou plusieurs comme elles s'affichent : `"47d 7h"` | les mois, les années, `1d12h`, `25h 1m` |
| Pourcentage | `95%`, ou une fraction de `0` à `1` | un `95` seul |

## ❓ L'inconnu ne correspond jamais

- Un torrent sans valeur pour un filtre est écarté. Sans tracker, il n'a ni
  nombre de seeders ni santé : `--seeds-max` ne le sélectionne jamais comme
  rare.
- Un torrent jamais terminé ne correspond ni à `--completed`, ni à
  `--completed-before`, ni à `--completed-within`. Un torrent qui n'a jamais
  échangé de données est inactif depuis que vous l'avez ajouté.
- `--exclude-tracker` garde un torrent sans tracker : il ne s'annonce pas là.
- Sur un qBittorrent plus ancien, `--private`, `--public` et `--wasted-min` ne
  correspondent à rien.

## 🧭 Les commandes qui acceptent les filtres

| Commandes | Filtres |
| --- | --- |
| `torrents list`, `stats`, `pause`, `resume`, `start`, `reannounce`, `delete`, `throttle`, `category set`, `category clear`, `tag add`, `tag remove`, et `peers` | tous |
| `torrents inspect` | tous sauf `--tracker-health` |
| `torrents search` | refuse `--tracker`, `--exclude-tracker`, `--tracker-health`, `--unregistered`, `--seeds-min` et `--seeds-max` |
| `trackers list` | ni `--exclude-tracker` ni `--no-tracker` ; `--tracker` prend une seule valeur |
| `trackers status` | comme `trackers list`, et pas de `--tracker-health` |
| `trackers add-if-present`, `remove`, `replace`, `replace-passkey` | aucun filtre de tracker : `--tracker` ou `--source` désigne le tracker que vous modifiez ; pas de `--not-hardlinked` |

Un hash, une liste, tous les torrents ou une recherche par nom : voyez
[Listes et recherche](reference/listes-et-recherche.md).

## 🔬 Dans le détail

### Seeders

- Ce nombre est le dernier que les trackers ont annoncé, et non un compte en
  direct.
- Sans nombre annoncé, un torrent ne correspond ni à `--seeds-min` ni à
  `--seeds-max`, ni à `seeds:` dans la recherche du TUI.
- `torrents list --seeds-max 3 --sort seeds` montre ce que peu d'autres
  partagent.

### Données gaspillées

- Des données que qBittorrent a téléchargées puis jetées : des pièces en échec
  ou reçues en double.
- qBittorrent les indique à partir de la version 5.2. Sans elles,
  `--wasted-min` ne correspond à rien, et la commande le dit.
- Quand il y en a beaucoup, le problème peut venir du disque, de la mémoire,
  d'un partage réseau ou des pairs.

### Torrents non enregistrés

- Tous les trackers activés le refusent avec un message qui veut dire
  « non enregistré ».
- Un tracker en panne, une passkey refusée, un message inconnu ou un tracker pas
  encore contacté suffit à l'écarter.
- Avec `--tracker`, seul ce tracker est jugé : le torrent peut fonctionner sur
  un autre, et `delete` le retire quand même. Pour ne sélectionner que les
  torrents qu'aucun tracker n'enregistre, omettez `--tracker`.

### Santé des trackers

- Le verdict porte sur le torrent : un tracker mort sur trois donne `warning`.
- Un torrent sans tracker n'a aucun verdict, pas même `unknown`.
- `qbit-ops explain torrent --hash HASH` montre sur quoi il repose.

### Liens durs

```bash
qbit-ops torrents list --not-hardlinked --inactive-for 90d
```

- qbit-ops lit les noms, les tailles et le nombre de liens
  ([où sont les fichiers](reference/suppression-et-espace.md#-où-sont-les-fichiers))
  et juge chaque torrent par rapport à toute la bibliothèque : un lien entre deux
  torrents n'est pas un lien extérieur.
- Un fichier de moins d'un dixième du plus gros fichier du torrent, un
  sous-titre ou un échantillon, ne compte pas.
- Un torrent dont une partie des fichiers seulement est liée ne correspond pas,
  pas plus qu'un torrent qui ne peut pas être lu. La commande dit sur la sortie
  d'erreur combien n'ont pas pu être lus, et quand la lecture s'est arrêtée à
  ses 30 secondes.
- Quand aucun fichier n'est trouvé sur cette machine, elle s'arrête avec le code
  de sortie `4` et nomme `QBIT_PATH_MAP`.
- Avec plusieurs instances, comme sur la page Space, les fichiers de toutes sont
  lus ensemble, chacune avec son propre réglage de chemins : un lien qu'un
  torrent d'une instance détient est à l'intérieur pour les autres. Une instance
  qui ne répond pas est nommée et ses fichiers ne sont pas lus.
- `--instance NAME` juge cette instance seule, et une commande sans `--instance`
  juge seulement celle par défaut : un lien détenu par un torrent d'une autre
  instance est alors extérieur.
- Avec `delete --with-data`,
  [la place libérée compte les liens](reference/suppression-et-espace.md#-avec---not-hardlinked).
