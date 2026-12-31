---
title: "Piloter plusieurs qBittorrent depuis la même ligne de commande"
description: "Décrivez plusieurs qBittorrent dans un seul fichier, choisissez-en un avec --instance, ou lancez la même commande sur tous."
lang: fr
translation: reference/several-instances/
---
<!-- translates: docs/reference/several-instances.md e0a5ce6a1b6f -->

# Plusieurs instances

```bash
qbit-ops init --instance seedbox               # en ajouter une
qbit-ops torrents list --instance seedbox      # la lire
qbit-ops torrents list --instance all          # les lire toutes
```

## 🧾 Le fichier de réglages

Un seul fichier, [celui de l'utilisateur ou `QBIT_OPS_ENV_FILE`](connexion.md),
donne la liste des noms. Chaque nom a ses propres réglages, sous le nom en
majuscules où `-` devient `_` :

```text
QBIT_INSTANCES=default,seedbox
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD=...
QBIT_SEEDBOX_HOST=https://seedbox.example:8080
QBIT_SEEDBOX_API_KEY=...
```

- `HOST`, `USER`, `PASSWORD`, `API_KEY` et `PASSWORD_COMMAND` appartiennent à
  une seule instance et ne sont jamais pris à une autre. `default` lit
  `QBIT_HOST` et ses voisins, sauf si un réglage `QBIT_DEFAULT_` existe.
- Tout autre réglage, comme un proxy ou un certificat, vaut pour toutes.
- [La règle de l'hôte](connexion.md#-un-fichier-appartient-à-son-hôte) vaut pour
  chacune : un `QBIT_SEEDBOX_HOST` exporté pour un autre hôte écarte le fichier
  entier.
- Un `.env` du dossier courant ne donne pas de liste d'instances et ne définit
  pas de réglages préfixés.

## 👉 Quelle instance lit une commande

| Sans `--instance` | Avec `--instance` |
| --- | --- |
| `QBIT_DEFAULT_INSTANCE`, sinon le premier nom de la liste | celle que vous nommez |

- Un nom inconnu arrête la commande, qui liste les noms. Rien n'est envoyé.
- Sans `--instance`, si votre shell exporte sans préfixe l'un des cinq réglages
  ci-dessus alors que l'instance par défaut ne le lit pas, la commande sort avec
  le code `4` : retirez-le du shell ou passez `--instance`.
- `qbit-ops tui` s'ouvre sur l'instance que ce tableau nomme, et `o` passe à une
  autre, ou à toutes. Le serveur MCP et la complétion lisent l'instance par
  défaut.

## 🛠️ Modifier la liste

| Commande | Effet |
| --- | --- |
| `connection list` | affiche les noms, l'instance par défaut et les hôtes |
| `init --instance NAME` | en ajoute une ; `--force` la remplace |
| `connection rename OLD NEW` | en renomme une |
| `connection default NAME` | choisit celle par défaut |
| `connection remove NAME` | en retire une ; celle par défaut part en dernier |

`rename`, `default` et `remove` ne donnent qu'un aperçu tant que vous n'ajoutez
pas `--no-dry-run`, et n'écrivent rien quand ils ne peuvent pas le faire sans
risque : le message dit pourquoi. `connection list` et `doctor` nomment les
réglages qui ne sont pas utilisés.

## 🧩 Plusieurs à la fois

`--instance all`, ou `--instance home,seedbox`, lance une commande sur chaque
instance, l'une après l'autre.

```bash
qbit-ops torrents pause --category linux --instance home,seedbox   # aperçu
```

| Genre | Commandes |
| --- | --- |
| Lecture | `torrents list`, `search`, `categories`, `stats`, `status`, `trackers list`, `trackers status`, `report`, `peers`, `history record`, `history schedule` |
| Changement | tous les changements de `torrents` sauf `add` et `import`, et les quatre changements de `trackers` |

Toute autre commande refuse cette option, tout comme `status --watch`, les
formats de barre d'état, `--format lines`, `--hashes-from` et un `--hash`
répété.

Quand vous lisez :

- `torrents list` et `search` donnent une seule liste, avec une colonne pour
  l'instance.
- Les autres commandes donnent un rapport par instance : en JSON, sous
  `instances`.
- Une instance qui ne répond pas est nommée, et le code de sortie
  [n'est pas `0`](../erreurs-et-codes-de-sortie.md#-plusieurs-instances).

Quand vous changez quelque chose :

- L'aperçu couvre toutes les instances. Vous confirmez une seule fois, puis
  `--no-dry-run` applique exactement ce plan.
- Une instance qui n'a pas répondu à l'aperçu ne reçoit rien.
- Ce qu'une seule instance refuse, comme un préfixe de hash ambigu ou une
  catégorie qu'elle n'a pas, ne retient que cette instance.
- Un échec sur une instance n'arrête pas les suivantes. La commande finit en
  nommant celles où le changement a été appliqué. Rien n'est retenté.
- Une erreur de configuration sur une instance, quelle qu'elle soit, arrête tout
  avant le moindre changement.
- Deux noms à la même adresse sont refusés s'ils ont la même identification ou
  la même clé d'API, ou si l'un utilise une clé et l'autre une identification.
  `localhost` et `127.0.0.1` ne sont pas reconnus comme la même machine : n'en
  donnez qu'un.

[L'annulation](annuler.md) garde l'instance de chaque changement.
