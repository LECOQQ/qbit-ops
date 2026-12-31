---
title: "Trackers et passkeys, les lister, les modifier, en changer"
description: "Voyez ce que porte chaque tracker et lequel a un problème, ajoutez, retirez ou remplacez un tracker en masse, et changez de passkey."
lang: fr
translation: reference/trackers-and-passkeys/
---
<!-- translates: docs/reference/trackers-and-passkeys.md 344a25447d5a -->

# Trackers et passkeys

```bash
qbit-ops trackers list                             # ce que porte chaque tracker
qbit-ops trackers status                           # lesquels ont un problème
qbit-ops trackers replace-passkey                  # demande les deux clés, aperçu
qbit-ops trackers replace-passkey --no-dry-run     # puis applique
```

Un changement de tracker reste un simple aperçu tant que vous n'ajoutez pas
`--no-dry-run`, puis il demande votre confirmation. Les
[filtres](../filtres.md) restreignent les torrents qu'il examine. **Sans filtre
ni `--hashes-from`, il touche tous les torrents qui ont le tracker ou la clé
que vous nommez.**

## 🛰️ Ce que porte chaque tracker

`trackers list` ne fait que lire. Il accepte les [filtres](../filtres.md), et
aussi `--tracker-health`.

```bash
qbit-ops trackers list --category sonarr
qbit-ops trackers list --sort ratio --desc         # le meilleur ratio en tête
qbit-ops trackers list --verbose --format json
```

| Colonne | Signification |
| --- | --- |
| `Tracker` | `host[:port]`, jamais une URL d'annonce ; une partie qui ressemble à une clé s'affiche `<key>`, mais reste entière en `json`, `jsonl` et `csv` |
| `Torrents`, `Size` | Les torrents qui s'y annoncent, et leur taille |
| `Uploaded` | Ce qu'ils ont envoyé |
| `Buffer` | Envoyé moins téléchargé, négatif quand vous avez téléchargé davantage |
| `Ratio` | Total envoyé divisé par total téléchargé |
| `Excl` (`--verbose`) | Les torrents sans autre tracker : ce que vous perdez en quittant ce tracker |
| `--verbose` ajoute aussi | Les URL d'annonce vues (`Endpoints`), le total téléchargé et la durée de partage |

`--sort` accepte `tracker`, `torrents`, `size`, `uploaded`, `ratio` ou
`buffer` ; sans lui, le tracker qui a le plus de torrents vient en tête.
`json`, `jsonl` et `csv` contiennent toutes les colonnes et refusent `--sort`.

- Un torrent présent sur trois trackers compte dans chacun : la somme des
  colonnes dépasse donc votre bibliothèque. Un tracker désactivé compte quand
  même dans `Excl`.
- Un total envoyé ou téléchargé auquel un seul torrent ne fournit pas de
  valeur est `unknown`, tout comme le ratio et le buffer. Une taille qui manque
  compte pour 0.
- La santé des trackers ne change jamais le code de sortie de cette commande.

## 🩺 Quel tracker a un problème

`trackers status` montre la santé de chaque tracker, et c'est elle qui décide
du [code de sortie](../erreurs-et-codes-de-sortie.md) de la commande. En
`json`, chaque tracker donne aussi ses torrents par état, ses torrents non
enregistrés (`Unreg` dans le tableau), ses vitesses actuelles et `answering` :
`false` quand aucune annonce n'a reçu de réponse.

Sur un serveur plus ancien (API Web antérieure à la 2.11.4), un rapport lit
500 torrents au plus : il affiche alors un avertissement et ne dit jamais
`healthy`, et l'absence d'un tracker n'est pas prouvée. `trackers status` sort
alors avec le code `1`, `2` pour un tracker critique ou `3` quand aucun des 500
n'a pu être lu ; `explain tracker` sort avec le code `3` pour un tracker qu'il
n'a pas rencontré.

## 🏷️ Ajouter, retirer ou remplacer un tracker

```bash
qbit-ops trackers add-if-present --source old.example \
  --target 'https://new.example/announce/{passkey}'
qbit-ops trackers replace --source old.example \
  --target 'https://new.example/announce/{passkey}'
qbit-ops trackers remove --tracker old.example
```

| Commande | Ce qu'elle fait | Désigne l'ancien tracker avec |
| --- | --- | --- |
| `add-if-present` | Ajoute la cible là où se trouve la source | `--source` |
| `replace` | Met la cible à la place de la source | `--source` |
| `remove` | Retire un tracker de tous les torrents qui l'ont | `--tracker` |

- Désignez l'ancien tracker par `host[:port]`, ou par une URL avec `{passkey}`
  quand un même hôte sert plusieurs chemins d'annonce. Vous ne donnez jamais
  sa passkey.
- `--target` est l'URL complète, écrite telle quelle. Là où elle contient un
  secret, écrivez `{passkey}` : une invite masquée le demande, ou
  `--passkey-stdin` le lit.
- Quand `--source` correspond à plusieurs URL, par exemple une clé périmée à
  côté de l'actuelle, `add-if-present` et `replace` refusent et les énumèrent
  sans les secrets : choisissez-en une avec `--source-index`. `remove` les
  retire toutes.
- `replace` avertit quand des torrents perdraient la clé de leur ancienne
  adresse. Une clé courte ou inhabituelle peut lui échapper : l'absence
  d'avertissement ne prouve rien.

DHT, PeX et LSD ne correspondent jamais.

## 🔑 Changer de passkey

```bash
qbit-ops trackers replace-passkey                  # invites masquées, aperçu
{ head -n 1 old-key; head -n 1 new-key; } |
  qbit-ops trackers replace-passkey --passkey-stdin
```

La commande remplace votre ancienne passkey par la nouvelle dans toutes les URL
de tracker qui la contiennent, quel que soit l'hôte.

| Règle | Détail |
| --- | --- |
| Les clés ne sont jamais des arguments | Une invite masquée, ou `--passkey-stdin` |
| Sur l'entrée standard | L'ancienne clé à la ligne 1, la nouvelle à la ligne 2 ; une seule ligne, la nouvelle clé, avec `--tracker` |
| Appliquer depuis l'entrée standard | Ajoutez `--yes` : la confirmation ne peut pas la lire aussi |
| Une passkey | Un seul mot fait de lettres, de chiffres, de `-`, `_`, `~`, de 10 caractères ou plus ; la nouvelle ne doit pas contenir l'ancienne |
| `--tracker` | Une seule forme d'URL, par exemple `https://tracker.example/announce/{passkey}` : remplace la clé qui s'y trouve, quelle qu'elle soit ; `not covered` compte les torrents de cet hôte qu'elle laisse de côté |

L'aperçu liste chaque forme d'URL et le nombre de torrents qui l'utilisent, vos
clés étant affichées comme `<key>`. Il montre toujours l'hôte : **un autre
secret placé dans un sous-domaine y apparaîtrait.**

- L'ancienne clé n'est remplacée que là où elle figure seule, avec sa casse
  exacte. Écrite autrement, elle reste en place, et le résumé la compte dans
  `old key written otherwise`.
- Après un échec ou Ctrl-C (code de sortie `130`), relancez la même commande
  avec les mêmes clés pour terminer.
