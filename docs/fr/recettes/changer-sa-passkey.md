---
title: "Changer sa passkey sur tous ses torrents qBittorrent"
description: "Votre passkey a fuité, ou le tracker l'a réinitialisée : remplacez-la d'un coup dans l'URL d'annonce de chaque torrent, avec un aperçu d'abord."
lang: fr
translation: recipes/change-passkey/
---

# Changer sa passkey sur tous ses torrents

Un tracker privé met votre passkey dans l'URL d'annonce de chaque torrent.
Quand il la réinitialise, tous ces torrents s'annoncent encore avec
l'ancienne, tant que leur URL n'est pas modifiée. Une seule commande les
corrige tous.

qBittorrent seul ne le fait pas sans risque. Son interface web modifie un
torrent à la fois. Son application de bureau sait modifier une sélection,
mais elle n'affiche que les trackers communs à tous ces torrents, puis
remplace la liste entière de chacun par celle-là : les autres sont effacés
sans un mot (vu en 5.3.1). qbit-ops change l'URL que vous nommez, et ne
touche pas au reste.

![Trois torrents à l'ancienne clé passent par un aperçu, puis par l'application&nbsp;: les trois mêmes ont maintenant la nouvelle clé. Leurs autres trackers ne bougent pas.](../../assets/passkey-flow.fr.svg)

## 🧭 Avant de commencer

- qbit-ops [installé](../installer.md) et connecté (`qbit-ops init`).
- Votre ancienne passkey et la nouvelle, sur la page de votre compte du
  tracker.
- `undo` ne remet pas une passkey : pour une grande bibliothèque, lisez
  [Avant un changement risqué](avant-un-changement-risque.md).

Aucune URL à taper : qbit-ops retrouve l'ancienne clé où qu'elle soit dans
vos URL de tracker, à la fin, au milieu ou en paramètre. L'ancienne se lit
aussi dans qBittorrent, dans l'onglet Trackers d'un de ces torrents.

## 👀 L'aperçu

<video controls muted playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto;border-radius:8px" poster="../../assets/cli-passkey.webp" aria-label="Enregistrement d'un terminal montrant les deux passkeys tapées à des invites cachées, l'aperçu de 10 torrents à modifier, puis la même commande appliquée et confirmée.">
  <source src="../../assets/cli-passkey.mp4" type="video/mp4">
  <a href="../../assets/cli-passkey.mp4">Enregistrement d'une passkey remplacée sur 10 torrents, en aperçu puis appliquée.</a>
</video>

```bash
qbit-ops trackers replace-passkey
```

La commande demande les deux clés sans les afficher, puis dit ce qui
changerait :

```text
                      Tracker URL forms
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┓
┃ Form                                           ┃ Torrents ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━┩
│ https://tracker.example/announce/<key>         │ 298      │
│ https://tracker.example/announce?passkey=<key> │ 14       │
└────────────────────────────────────────────────┴──────────┘
               Summary
scanned            2418
matched            2418
matched source     312
already up to date 0
would modify       312
would replace URLs 312
status             PREVIEW (dry-run)
```

Rien n'a encore changé. `matched source` compte les torrents qui ont
l'ancienne clé, et les clés ne s'affichent jamais. Ajoutez `--verbose` pour
voir les noms, ou un filtre comme `--category sonarr` pour commencer par
quelques-uns.

## ✅ L'application

La même commande, avec `--no-dry-run` :

```bash
qbit-ops trackers replace-passkey --no-dry-run
```

Elle redemande les deux clés, montre le même résumé, et attend votre `y`.

## 🩺 La vérification

Demandez à ces torrents de s'annoncer maintenant, puis lisez l'état du
tracker une minute plus tard :

```bash
qbit-ops torrents reannounce --tracker tracker.example --no-dry-run
qbit-ops trackers status --tracker tracker.example
```

Écrivez aussi le port si l'URL d'annonce en a un : `tracker.example:6969`.

Une faute de frappe dans la nouvelle clé ? Relancez la commande en donnant
la clé mal tapée comme ancienne. Vous la recopiez depuis l'onglet Trackers
d'un de ces torrents. Refusé parce qu'une clé contient l'autre ?
Donnez plutôt la [forme de l'URL](#-une-seule-forme-durl).

## 🎯 Une seule forme d'URL

Pour changer une adresse et rien d'autre, ou si vous n'avez plus l'ancienne
clé, donnez la forme de l'URL d'annonce, en écrivant `{passkey}` tel quel à
la place de la clé :

```bash
qbit-ops trackers replace-passkey \
  --tracker "https://tracker.example/announce/{passkey}"
```

La commande ne demande alors que la nouvelle clé :

```text
               Summary
scanned            2418
matched            2418
matched source     298
already up to date 0
would modify       298
would replace URLs 298
not covered        14
status             PREVIEW (dry-run)
```

`not covered` compte les torrents qui ont une URL sur le même hôte que cette
forme ne change pas : lancez la commande sans `--tracker` pour remplacer
l'ancienne clé dans toutes.

## 📜 Depuis un script

Envoyez l'ancienne clé puis la nouvelle par un tube, depuis un gestionnaire
de mots de passe par exemple :

```bash
{ pass show tracker/old-passkey | head -n 1
  pass show tracker/new-passkey | head -n 1; } |
  qbit-ops trackers replace-passkey --passkey-stdin --no-dry-run --yes
```

`--yes` est obligatoire ici : les clés occupent déjà l'entrée standard, il ne
reste aucun moyen de répondre à la confirmation. Aucune option ne prend une
clé elle-même, qui resterait dans l'historique du shell. Avec `--tracker`,
envoyez la nouvelle clé seule.

## 🧯 Si la réponse est `NO_MATCH`

Aucune URL de tracker ne contient l'ancienne clé : comparez-la avec celle de
qBittorrent, majuscules comprises. Avec `--tracker`, aucune URL n'a cette
forme : `http` ou `https`, le port et le chemin doivent être les mêmes.
`qbit-ops trackers list` montre les hôtes de votre bibliothèque.

Le tracker a aussi changé d'adresse ?
[Suivre un tracker qui a déménagé](tracker-demenage.md).
