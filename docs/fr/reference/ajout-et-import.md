---
title: "Ajouter des magnets et importer des fichiers .torrent"
description: "Ajoutez des liens magnet, des URL et des fichiers .torrent, ou importez un dossier ou un zip de .torrent, avec un aperçu de ce qui sera ajouté."
lang: fr
translation: reference/adding-and-importing/
---
<!-- translates: docs/reference/adding-and-importing.md 4f32dabad06c -->

# Ajout et import

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...'              # aperçu
qbit-ops torrents add ubuntu.torrent --category linux --no-dry-run
qbit-ops torrents import archive.zip --category movies --no-dry-run
```

Les deux commandes ne font qu'un aperçu tant que vous n'ajoutez pas
`--no-dry-run`, puis demandent votre confirmation ; un script ajoute `--yes`.
Un magnet ou un fichier déjà dans qBittorrent n'est pas renvoyé ; une URL ne
peut pas être comparée avant que qBittorrent ne la télécharge.

| | `torrents add` | `torrents import` |
| --- | --- | --- |
| Prend | des magnets, des URL `http(s)`, des fichiers `.torrent` | un fichier `.torrent`, un dossier ou un `.zip` |
| Les ajoute | démarrés (`--stopped` pour les ajouter arrêtés) | en pause (`--start` pour les démarrer) |
| Dossiers | | `--recursive` parcourt les sous-dossiers |

Les deux acceptent `--category`, `--tag` et `--save-path`, un chemin complet sur
la machine de qBittorrent.

## ➕ Ajouter des magnets, des URL et des fichiers

Un magnet ou une URL est transmis à qBittorrent tel quel : qbit-ops ne le
télécharge jamais. Écrivez `magnet:?`, `urn:btih:` et `urn:btmh:` en
minuscules.

- Les sources sont vérifiées d'abord : avec une seule source ou option
  incorrecte, rien n'est ajouté.
- `--save-path` désactive la gestion automatique des torrents
  (*Automatic Torrent Management*) pour ces torrents.
- Le résultat dit `added`, `sent` (une URL pas encore téléchargée), `pending`
  ou `failed`.
- L'aperçu désigne un magnet par son nom et son hash, et une URL par son hôte.
  Un sous-domaine est masqué à partir de 12 caractères qui mêlent lettres et
  chiffres, ou de 24 d'une seule sorte : **une clé plus courte s'affiche.** Des
  mots et des nombres courts reliés par `-`, comme `torrent-archive-2024`,
  s'affichent aussi. Ce que vous tapez reste dans l'historique de votre shell.

## 📥 Importer des fichiers `.torrent`

- Le dossier ou l'archive est d'abord vérifié : un `.zip` est lu sans être
  extrait, et refusé en entier s'il est chiffré, s'il contient un lien ou un
  chemin qui sort de l'archive, ou s'il est trop gros. Un mauvais `.torrent` à
  l'intérieur ne fait qu'écarter ce fichier. Les autres formats d'archive ne
  sont pas lus.
- Les URL d'annonce, qui peuvent contenir une passkey, ne sont jamais
  affichées.
- Quand les torrents ne sont pas tous importés, le résumé dit `INCOMPLETE`.
  Avant l'API Web 2.14, un lot refusé en partie ne peut pas être détecté.

## ⚠️ Vérifier après un échec

Un torrent signalé comme `failed` ou non importé est peut-être quand même
arrivé dans qBittorrent, après une connexion coupée ou une erreur du serveur :
vérifiez avec `torrents list`. Les deux commandes sortent avec un code différent
de zéro quand une source est invalide, même en aperçu, ou qu'un torrent est
refusé ou reste en attente. `add` sort avec le code `2` quand toutes les
sources sont déjà là.
