---
title: "Avant un changement risqué dans qBittorrent : sauver, essayer, comparer"
description: "Avant de modifier des centaines de torrents qBittorrent d'un coup : savoir ce qui s'annule, enregistrer l'état actuel, essayer sur quelques-uns, comparer et revenir en arrière."
lang: fr
translation: recipes/before-a-risky-change/
---

# Avant un changement risqué

Vous allez changer des centaines de torrents ? Suivez cette page dans l'ordre.
Elle prend quelques minutes, et montre à la fin ce qui a changé, torrent par
torrent.

Il vous faut qbit-ops [installé](../installer.md) et connecté
(`qbit-ops init`).

## 🔙 Savoir ce qui revient

| Vous changez | Pour revenir en arrière |
|---|---|
| La pause, la catégorie, les tags, les limites de vitesse | `qbit-ops undo` |
| Une adresse de tracker sans clé | `qbit-ops undo` |
| Une adresse de tracker qui peut contenir une clé | l'export ci-dessous |
| Une passkey | la même commande, avec la bonne clé |
| Une suppression | rien : ni `undo` ni l'export ne ramènent un torrent |

[Ce que `undo` remet, en détail](../reference/annuler.md).

## 💾 Enregistrer l'état actuel

```bash
qbit-ops backup export --output before.json
```

Le fichier contient les trackers, la catégorie et les tags de chaque torrent,
et vos règles RSS. Il ne contient ni les pauses, ni les limites de vitesse, ni
vos fichiers. **Il contient vos passkeys : gardez-le comme un mot de passe.**

## 👀 Regarder avant d'appliquer

L'exemple remplace un tracker ; les étapes sont les mêmes pour un autre
changement.

```bash
qbit-ops torrents list --tracker old.example
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}"
```

La première ligne liste les torrents concernés. La seconde est un aperçu :
lisez `matched source`, les torrents qui ont l'ancienne adresse, et
`would modify`, ceux qui vont changer. Un nombre vous surprend ? Arrêtez-vous
là, et réduisez la sélection avec un [filtre](../filtres.md).

## 🧪 Essayer sur quelques-uns

Choisissez une petite catégorie, et n'appliquez qu'à elle :

```bash
qbit-ops trackers replace --source old.example \
  --target "https://new.example/announce/{passkey}" \
  --category linux --no-dry-run
qbit-ops torrents reannounce --tracker new.example --no-dry-run
qbit-ops trackers status --tracker new.example
```

Lancez la dernière ligne une minute après les autres : elle dit si la nouvelle
adresse répond. Si oui, relancez la première commande sans `--category`.

## 🔀 Comparer

```bash
qbit-ops backup export --output after.json
qbit-ops backup diff before.json after.json
```

Le résumé, sans ses lignes sur les fichiers et les règles RSS :

```text
added torrents        0
removed torrents      0
changed torrents      312
category changes      0
tag changes           0
tracker usage added   1
tracker usage removed 1
tracker usage changed 0
```

La liste des torrents changés suit, avec les trackers que chacun a gagnés et
perdus. Rien d'autre ne doit s'y trouver. Après une nouvelle passkey, le même
hôte est des deux côtés : les clés restent masquées. Les pauses et les limites
de vitesse ne sont pas comparées.

## 🧯 Revenir en arrière

```bash
qbit-ops undo
```

C'est un aperçu, et `--no-dry-run` applique. Chaque appel défait un seul
changement, le plus récent : ici, un pour le reste des torrents, puis un pour la
catégorie de l'essai.

Si la commande dit qu'une adresse peut contenir une passkey, servez-vous de
l'export, dans cet ordre :

```bash
qbit-ops trackers remove --tracker new.example
qbit-ops backup restore before.json
```

Les deux commencent aussi par un aperçu. La première ligne retire la nouvelle
adresse de tous les torrents, même de ceux qui l'avaient déjà ; la seconde remet
chaque tracker que le fichier connaît. Lancez-les l'une juste après l'autre :
entre les deux, des torrents n'ont plus de tracker. Un torrent ajouté après
l'export n'est pas dans le fichier : rendez-lui son tracker à la main.

Exportez et comparez une dernière fois : `exports are identical` veut dire que
vous êtes revenu au point de départ.

C'est fini ? Supprimez les deux fichiers : ils contiennent vos passkeys.
