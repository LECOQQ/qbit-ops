---
title: "Remplacer l'URL d'un tracker sur tous ses torrents qBittorrent"
description: "Votre tracker a déménagé : remplacez son ancienne URL d'annonce sur tous vos torrents d'un coup, ajoutez la nouvelle à côté, ou retirez un tracker mort, avec un aperçu d'abord."
lang: fr
translation: recipes/tracker-moved/
---

# Remplacer l'URL d'un tracker sur tous ses torrents

Un tracker change de domaine, ou ferme, et chaque torrent s'annonce encore à
l'ancienne adresse, tant que son URL n'est pas modifiée. Une seule commande
les corrige tous.

qBittorrent seul ne le fait pas sans risque. Son interface web modifie un
torrent à la fois. Son application de bureau sait modifier une sélection,
mais elle efface les trackers que ces torrents n'ont pas tous en commun (vu en
5.3.1). qbit-ops change l'adresse que vous nommez, et ne touche pas au reste.

Choisissez la ligne qui correspond, puis prévisualisez et appliquez.

| L'ancienne adresse | Commande |
|---|---|
| a disparu, une nouvelle la remplace | [`trackers replace`](#-remplacer-lancienne-adresse) |
| répond encore, une seconde est disponible | [`trackers add-if-present`](#-ajouter-la-nouvelle-à-côté) |
| est morte, rien ne la remplace | [`trackers remove`](#-retirer-un-tracker-mort) |

![Avant, un torrent a deux trackers&nbsp;: «&nbsp;vieux&nbsp;» et «&nbsp;autre&nbsp;». replace retire «&nbsp;vieux&nbsp;» et ajoute «&nbsp;neuf&nbsp;». add-if-present ajoute «&nbsp;neuf&nbsp;» et garde «&nbsp;vieux&nbsp;». remove retire «&nbsp;vieux&nbsp;». «&nbsp;autre&nbsp;» reste dans les trois cas.](../../assets/tracker-actions.fr.svg)

Il vous faut qbit-ops [installé](../installer.md) et connecté
(`qbit-ops init`). Pour voir les torrents concernés :

```bash
qbit-ops torrents list --tracker old.example
```

Il y en a des centaines ?
[Avant un changement risqué](avant-un-changement-risque.md) montre comment
enregistrer l'état actuel, essayer sur quelques-uns et revenir en arrière.

## 🔁 Remplacer l'ancienne adresse

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../../assets/cli-tracker.webp" aria-label="Enregistrement d'un terminal montrant l'aperçu d'une adresse de tracker remplacée sur 3 torrents, puis la même commande appliquée et confirmée.">
  <source src="../../assets/cli-tracker.mp4" type="video/mp4">
  <a href="../../assets/cli-tracker.mp4">Enregistrement d'une adresse de tracker remplacée sur 3 torrents, en aperçu puis appliquée.</a>
</video>

```bash
qbit-ops trackers replace \
  --source old.example \
  --target "https://new.example/announce/{passkey}"
```

- `--source` est l'ancien hôte tel que `qbit-ops trackers list` l'affiche,
  avec son port si l'adresse en a un : `old.example:6969`.
- `--target` est la nouvelle URL d'annonce, entière. Sur un tracker privé,
  écrivez `{passkey}` à la place de votre clé : la commande la demande sans
  l'afficher, vous ne la tapez jamais dans la ligne. Sur un tracker public,
  donnez l'URL telle quelle. Si qbit-ops voit qu'une clé allait être perdue,
  l'aperçu et la confirmation disent sur combien de torrents.

C'est un aperçu :

```text
scanned            2418
matched            2418
matched source     312
already had target 4
would modify       312
would replace URLs 308
would remove URLs  4
status             PREVIEW (dry-run)
```

Un torrent qui a déjà la nouvelle adresse ne la reçoit pas deux fois :
l'ancienne lui est seulement retirée. Quand les nombres vous conviennent,
relancez la même commande avec `--no-dry-run`, et confirmez.

## ➕ Ajouter la nouvelle à côté

```bash
qbit-ops trackers add-if-present \
  --source old.example \
  --target "https://new.example/announce/{passkey}"
```

Seuls les torrents qui ont l'ancienne adresse reçoivent la nouvelle, et ils
gardent les deux. Appliquez avec `--no-dry-run`. Quand l'ancienne adresse
ne répond plus, retirez-la.

## 🧹 Retirer un tracker mort

Enregistrez d'abord l'état actuel. Le fichier contient vos passkeys :
gardez-le comme un mot de passe.

```bash
qbit-ops backup export --output before.json
qbit-ops trackers remove --tracker old.example
```

La seconde commande est un aperçu. Un torrent privé dont c'est le seul
tracker ne peut plus s'annoncer nulle part une fois celui-ci retiré.
Appliquez avec `--no-dry-run`. Si vous changez d'avis,
`qbit-ops backup restore before.json` prévisualise le retour des trackers
manquants.

## 🩺 Vérifier

```bash
qbit-ops torrents reannounce --tracker new.example --no-dry-run
qbit-ops trackers status --tracker new.example
```

La première ligne demande à ces torrents de s'annoncer maintenant ; lisez
la seconde une minute plus tard.

## 🧯 Si la commande refuse

- **« distinct identities matched by this source »** : l'ancien hôte
  apparaît avec plusieurs URL, souvent une ancienne passkey à côté de
  l'actuelle. Choisissez-en une avec `--source-index`, ou réduisez la
  sélection avec un filtre comme `--category sonarr`.
- **« requires confirmation »**, dans un script : ajoutez `--yes`. Une
  `{passkey}` se lit alors sur l'entrée standard avec `--passkey-stdin`,
  comme dans [Changer sa passkey](changer-sa-passkey.md#-depuis-un-script).

Même adresse, nouvelle clé ? [Changer sa passkey](changer-sa-passkey.md)
suffit.
