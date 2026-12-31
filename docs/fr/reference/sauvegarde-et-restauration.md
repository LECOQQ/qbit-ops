---
title: "Sauvegarder, comparer et restaurer les réglages de vos torrents"
description: "Exportez catégories, tags, trackers et règles RSS, comparez deux exports et restaurez-les sur les torrents déjà dans qBittorrent."
lang: fr
translation: reference/backup-and-restore/
---
<!-- translates: docs/reference/backup-and-restore.md 53a7b62fabd4 -->

# Sauvegarde et restauration

```bash
qbit-ops backup export --output export.json
qbit-ops backup diff export.json later.json
qbit-ops backup restore export.json                    # aperçu
qbit-ops backup restore export.json --no-dry-run
```

**Un export contient vos URL de tracker et les adresses de vos flux RSS,
passkeys comprises : gardez-le comme un mot de passe.** Il ne contient aucun
fichier torrent ni aucune donnée.

## 💾 Exporter

`--output FILE` écrit du JSON (`--format jsonl` fonctionne aussi) dans un
fichier que vous seul pouvez lire (pas
[sous Windows](../installer.md#-sous-windows)). La commande remplace un fichier
existant en une seule étape, et n'affiche que des nombres et le chemin.
Rediriger `backup export --format json` fonctionne aussi, mais le fichier
reçoit alors vos permissions par défaut.

## 📦 Restaurer

La restauration ne fait qu'ajouter, sur des torrents déjà présents, retrouvés
par leur hash. Pour ajouter des torrents,
[importez-les](ajout-et-import.md) d'abord.

| Quoi | Ce que fait la restauration |
| --- | --- |
| Catégorie | La renseigne seulement là où le torrent n'en a pas |
| Tags et trackers | Ajoute ceux qui manquent, n'en retire aucun |
| Règles de téléchargement automatique RSS | Ajoute une règle dont le nom est libre, sans jamais en réécrire une |
| Un torrent absent ici | Le signale comme `unmatched` |

- Une valeur que l'export n'a pas notée ne change rien.
- L'aperçu nomme les hôtes vers lesquels les trackers ajoutés annoncent, et sur
  combien de torrents.
- Un simple aperçu tant que vous n'ajoutez pas `--no-dry-run` ; un script
  ajoute `--yes`. Une action en échec fait passer le résumé à `INCOMPLETE`, et
  chaque échec est listé.

<a id="rss-peut-telecharger"></a>

## ⚠️ Les règles RSS peuvent lancer des téléchargements

Quand le téléchargement automatique RSS est actif, une règle activée peut
lancer des téléchargements dès son écriture. Les flux, les catégories et les
dossiers qu'une règle cite ne sont pas vérifiés, et les flux ne sont pas
restaurés : ajoutez-les dans qBittorrent.

Une règle de même nom mais aux réglages différents est nommée dans un
avertissement et laissée de côté.

## 🔀 Comparer deux exports

`backup diff BASELINE TARGET` travaille hors ligne.

| Comparé | Non comparé |
| --- | --- |
| Les torrents que contient chaque fichier (par hash) | Les noms des torrents |
| Les trackers, la catégorie et les tags des torrents présents dans les deux | Les catégories inutilisées |
| Le nombre de torrents par tracker, les règles RSS par nom | |

- Une valeur qu'un fichier n'a pas notée est **inconnue** : le résultat ne peut
  donc pas dire que les fichiers sont identiques (`summary.identical` vaut
  `null`).
- Les [codes de sortie](../erreurs-et-codes-de-sortie.md#-les-autres-commandes)
  disent si les fichiers diffèrent.
- Les trackers s'affichent sous la forme `host[:port]`. Une adresse avec un
  schéma, à l'intérieur d'un nom, est masquée ; une clé seule n'est pas
  reconnue. `--reveal-sensitive` montre tout, passkeys comprises.
