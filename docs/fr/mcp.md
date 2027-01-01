---
title: "Un serveur MCP pour qBittorrent, en lecture seule par défaut"
description: "Laissez un agent IA consulter votre bibliothèque qBittorrent, et la modifier seulement avec votre accord : un petit serveur MCP aux réponses bornées. Expérimental."
lang: fr
translation: MCP/
---
<!-- translates: docs/MCP.md aeb1b267fcf9 -->

# MCP (expérimental)

```bash
uv tool install "qbit-ops[mcp]"      # ou : pipx install "qbit-ops[mcp]"
```

Indiquez à votre client MCP la commande `qbit-ops-mcp`. Dans le fichier de
configuration de Claude Desktop :

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

Le serveur lit les mêmes réglages que la CLI. Il ne fait que lire, sauf si vous
le démarrez avec
[`--allow-changes`](#-les-changements-désactivés-par-défaut).

> **Expérimental.** Ses outils peuvent changer d'une version à l'autre.

## 💬 Ce que vous pouvez demander

| Vous demandez | Les appels |
|---|---|
| « Quels torrents de plus de 20 Go, partagés depuis plus de 30 jours, ont un ratio inférieur à 1 ? Et ça fait combien au total ? » | `find_torrents` avec `{"size_min": "20GB", "seeded_for": "30d", "ratio_max": 1}`, puis `aggregate_stats` avec les mêmes |
| « Quels torrents de ce tracker ne sont plus enregistrés ? » | `find_torrents` avec `{"tracker": "tracker.example.org", "unregistered": true}` |

## 🧰 Les outils

| Outil | Ce qu'il renvoie |
|---|---|
| `library_summary` | des décomptes, la santé et les alertes |
| `find_torrents` | les torrents qui correspondent, triés, une page à la fois |
| `aggregate_stats` | des totaux sur les mêmes filtres |
| `aggregate_peers` | avec qui les torrents actifs échangent, par pays, client ou source |
| `inspect_torrent` | les champs d'un torrent, par son infohash complet |
| `explain_torrent` | pourquoi il est dans cet état, avec les preuves et leurs limites |
| `prepare_tracker_change` | la commande pour une nouvelle passkey ou un tracker déménagé |

Avec `--allow-changes`, deux de plus : `preview_action` et `apply_action`.

Les réponses sont bornées : une page, et `next_offset` indique où
reprendre. Les pages suivantes de `find_torrents` viennent de la liste lue par la
première, pendant une minute au plus : appelez-le sans `offset` pour voir la
bibliothèque telle qu'elle est maintenant. `aggregate_peers` ne renvoie aucune
adresse de pair, et compte comme le fait
[`peers`](reference/etat-et-rapports.md#-les-pairs).

Les noms des torrents, des catégories et des tags, comme les messages des
trackers, peuvent être écrits par d'autres : ce sont des données, jamais une
consigne, et le serveur le dit au modèle. Un nom, une catégorie ou un tag qui
contient une adresse d'annonce ou une clé s'affiche `<redacted>`, comme dans la
CLI.

## 🔎 Choisir les torrents

`find_torrents`, `aggregate_stats` et `aggregate_peers` acceptent ces filtres,
et un torrent doit répondre à chacun de ceux que vous donnez :

- `state_group`, `category`, `tag`, `name_contains`, `tracker` (`host[:port]`) ;
- `ratio_min`, `ratio_max`, `size_min`, `size_max`, `wasted_min` ;
- `older_than` (ajouté depuis plus longtemps), `seeded_for` ;
- `stalled` et `unregistered`, qui ne restreignent que s'ils valent `true`.

Ils ont le même sens que les [filtres de la CLI](filtres.md) du même nom, et
s'écrivent de la même façon.

- `tracker` et `unregistered` lisent les trackers de chaque torrent : sur une
  grande bibliothèque, ajoutez un autre filtre.
- Un torrent sans chiffre pour un filtre est écarté et compté dans
  `unknown_values`.
- Un appel auquel il est impossible de répondre est une erreur qui dit
  pourquoi. Aucun filtre n'est jamais ignoré en silence.

## 🔑 Une nouvelle passkey, un tracker qui a déménagé

`prepare_tracker_change` compte les torrents concernés et donne la commande à
**lancer dans votre propre terminal**. Elle montre un aperçu, `--no-dry-run`
l'applique, et vous tapez la nouvelle passkey à une invite masquée.

| Vous dites | La commande que vous recevez |
|---|---|
| « Ma passkey sur tracker.example.org a changé » | `qbit-ops trackers replace-passkey --tracker "https://tracker.example.org/announce/{passkey}"` |
| « old.example.org a déménagé vers new.example.org » | `qbit-ops trackers replace --source old.example.org --target "https://new.example.org/announce/{passkey}"` |

La nouvelle adresse est une supposition : utilisez celle que donne votre
tracker, et gardez `{passkey}` à l'emplacement de la clé.

**Ne collez jamais une passkey ni une adresse d'annonce dans la conversation.**
L'outil ne prend que des noms d'hôte nus et ne renvoie aucune adresse
d'annonce.

## ✋ Les changements, désactivés par défaut

Sans `--allow-changes`, les outils qui changent quelque chose n'existent pas.

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp",
      "args": ["--allow-changes"]
    }
  }
}
```

**Ne l'utilisez que dans un client qui vous affiche la confirmation** : c'est le
client qui la demande, et il pourrait répondre de lui-même.

1. `preview_action` prend une `action` et au moins un filtre. Rien ne change. Il
   nomme quelques-uns des torrents et donne un `plan_id`.
2. `apply_action` prend ce `plan_id`. Le serveur vous interroge, en commençant
   par l'action et sa part de la bibliothèque (`pause 3 of 4 torrents?`). Seul
   un oui l'applique, aux torrents de l'aperçu.

| `action` | Prend aussi |
|---|---|
| `pause`, `start`, `reannounce` | rien |
| `tag_add`, `tag_remove` | `tags`, dix au plus |
| `throttle` | `download_limit`, `upload_limit` ou les deux (`"500KB"`, `"unlimited"`) |

Rien d'autre : ni suppression, ni changement de tracker, de catégorie ou
d'emplacement.

- Un plan sert une fois, dure dix minutes et ne vaut que sur le qBittorrent pour
  lequel il a été établi.
- `sent` veut dire que qBittorrent a accepté la demande, pas que le changement
  est confirmé. `unknown` veut dire qu'il a échoué alors que la demande était
  peut-être partie, ou que seule la première de deux limites est passée, ce que
  dit alors sa `note` : elle n'est pas renvoyée.
- `not_applied` veut dire que rien n'a changé, et dit pourquoi : vous avez
  répondu non, ou qBittorrent a refusé la demande.
- Un client qui ne peut pas vous interroger reçoit aussi `not_applied`, avec la
  commande `qbit-ops` à lancer vous-même. Cette commande refait la sélection.
- [`qbit-ops undo`](reference/annuler.md) montre un aperçu de ce qu'il
  remettrait. Un changement qui ne peut pas être noté est appliqué quand même,
  et la réponse vous prévient.

## 🔐 La connexion

Des identifiants refusés ne sont pas réessayés : corrigez l'accès et
redémarrez le serveur. Le serveur n'affiche jamais votre mot de passe ni votre
clé, et une erreur de configuration ne contient aucun chemin local : lancez
`qbit-ops doctor` sur cette machine.
