---
title: "Choisir des torrents par hash ou par liste, chercher et trier"
description: "Agissez sur un torrent, une liste de hashes ou tout, retrouvez un torrent par son nom et triez ce qu'affiche torrents list."
lang: fr
translation: reference/lists-and-search/
---
<!-- translates: docs/reference/lists-and-search.md a69afe9355cb -->

# Listes et recherche

Les [filtres](../filtres.md) décrivent des torrents. Vous pouvez aussi les
désigner.

## 👉 Un torrent, ou tous

| Option | Sélectionne |
| --- | --- |
| `--hash HASH` | un torrent : son hash entier, ou un préfixe qu'un seul torrent possède ; répétez l'option pour en prendre plusieurs |
| `--all` | tous les torrents ; vous devez taper l'option |
| `--hashes-from FILE` | les torrents listés dans un fichier, `-` pour l'entrée standard |

Aucune des trois ne se combine avec un filtre, ni avec les deux autres. Un
changement `torrents` refuse de s'exécuter sans filtre ni l'une d'elles, sauf
`add` et `import`. **Un
changement `trackers`, lui, ne refuse pas : sans rien de tout cela, il touche
tous les torrents qui ont le tracker ou la clé que vous nommez.** Toutes les
commandes n'ont pas les trois : voyez leur `--help`.

```bash
qbit-ops torrents pause --hash 3f2a1b
qbit-ops torrents pause --hash 3f2a1b --hash 9c04de
qbit-ops torrents reannounce --all
```

Avec plusieurs `--hash`, un seul hash faux arrête l'exécution avant tout
changement, et le message le nomme. `torrents inspect` et `explain torrent`
lisent un seul torrent, et refusent donc un second hash.

## 📋 Une liste de hashes avec `--hashes-from`

Choisissez les torrents à la main, avec
[fzf](https://github.com/junegunn/fzf) ou tout filtre de lignes.

```bash
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -                      # aperçu
qbit-ops torrents list --category linux --format lines > picked.txt
qbit-ops torrents pause --hashes-from picked.txt --no-dry-run    # appliquer un fichier
```

`--format lines` affiche un torrent par ligne : le hash entier, puis l'état,
l'avancement, la taille et le nom. Un retour à la ligne ou un caractère de
contrôle dans un nom est montré, jamais écrit tel quel : un nom ne peut donc
pas ajouter de hash à votre liste.

`--hashes-from` fonctionne avec tous les changements `torrents` sauf `add` et
`import`, et avec les quatre changements `trackers`.

- Seul le premier mot de chaque ligne compte : un hash ou un préfixe unique.
  Les lignes vides et les lignes répétées sont ignorées.
- Une liste vide est une erreur. Elle ne veut jamais dire « tous les
  torrents ».
- Une seule mauvaise ligne arrête l'exécution avant tout changement. Le message
  donne son numéro de ligne.
- Depuis l'entrée standard, `--no-dry-run` exige aussi `--yes`.
  `--passkey-stdin` ne peut pas s'utiliser en même temps, et
  `trackers replace-passkey` ne lit la liste que depuis un fichier.

| Code de sortie | La liste |
| --- | --- |
| `1` | ne contient aucun hash, contient un préfixe qui correspond à plusieurs torrents ou une ligne qui n'est pas un hash, ou accompagne un autre sélecteur |
| `2` | nomme un torrent qui n'existe pas |
| `4` | ne peut pas être lue : fichier absent, pas en UTF-8, plus de 16 Mio, ou rien reçu par le tube |

## 🔎 Trouver un torrent par son nom

`torrents search` pardonne la casse, les accents, la ponctuation, l'ordre des
mots et les fautes de frappe. Il ne fait qu'afficher des résultats : copiez
un hash et passez-le à la commande qui agit.

```bash
qbit-ops torrents search "linux lts wtih the pre"    # trouve le hash
qbit-ops torrents pause --hash 3f2a1b                # agit dessus
```

| `--mode` | Trouve aussi |
| --- | --- |
| `exact` | le nom entier, ponctuation mise à part |
| `contains` | une partie du nom |
| `tokens` | les mots dans n'importe quel ordre, ou leurs débuts |
| `fuzzy` (par défaut) | les fautes de frappe |

Il affiche 20 résultats (`--limit`) et accepte les [filtres](../filtres.md),
sauf ceux qui lisent les trackers.

En `json`, `summary.matched` compte toutes les correspondances,
`summary.returned` celles qui sont listées, et `summary.truncated` signale que
`--limit` a coupé la liste.

- Une recherche d'au moins 8 caractères hexadécimaux correspond aussi au début
  d'un hash.
- Il ne connaît aucun synonyme : `Part II` n'est pas `Part 2`.

## 🔃 Trier et limiter la liste

```bash
qbit-ops torrents list --sort size --desc --limit 20   # les 20 plus gros
qbit-ops torrents list --sort added_on                 # les plus anciens en tête
```

`--sort` accepte `name` (par défaut), `state`, `progress`, `down`, `up`,
`ratio`, `seeds`, `wasted`, `category`, `size`, `added_on`, `seeding_time` ou
`freed`. `--desc` inverse l'ordre. Le tri passe avant `--limit` et ne change
jamais la sélection. Les torrents sans valeur pour le champ trié viennent en
dernier. Le tableau montre toujours le champ de tri.

`--sort freed` ajoute une colonne `Frees` : la place que
`torrents delete --with-data` libérerait pour chaque torrent pris seul. La
colonne ne lit pas les liens durs :
[`--not-hardlinked`](../filtres.md#liens-durs) écarte les torrents liés
ailleurs. Voyez [Suppression et espace](suppression-et-espace.md).

**Sans rapport de tracker, la colonne `Seeds` compte les seeders vus parmi les
pairs, souvent `0` : cela ne dit pas qu'un torrent est rare.**

`--sort` ne fonctionne qu'avec le tableau. Avec `--format json`, `jsonl`, `csv`
ou `lines`, triez de votre côté.
