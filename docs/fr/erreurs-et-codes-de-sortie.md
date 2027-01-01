---
title: "Codes de sortie et messages d'erreur, pour les scripts"
description: "Ce que veut dire chaque code de sortie de qbit-ops, ce qui part sur stderr et la sortie structurée à lire depuis un script ou une tâche planifiée."
lang: fr
translation: ERRORS_AND_EXIT_CODES/
---
<!-- translates: docs/ERRORS_AND_EXIT_CODES.md 14c65f7b7667 -->

# Erreurs et codes de sortie

```bash
qbit-ops status --quiet
echo $?    # 0 sain, 1 avertissement, 2 critique, 3 injoignable, 4 mal réglé
```

## 🔢 Les codes

| Code | Signification |
|---:|---|
| 0 | ✅ réussite, ou vous avez refusé une confirmation |
| 1 | ⚠️ avertissement, ou commande en échec |
| 2 | ⛔ critique, ou aucune correspondance, selon la commande |
| 3 | 📡 données indisponibles, pour les commandes de santé |
| 4 | 🚫 usage ou configuration invalide |
| 70 | 💥 erreur interne de qbit-ops |
| 130 | 🛑 arrêt avec Ctrl-C (`status --watch`, qui ne rapporte pas la santé, sort avec le code `0`) |

## 🩺 Les commandes de santé

| Commande | `0` | `1` | `2` | `3` | `4` |
|---|---|---|---|---|---|
| `status` | sain | avertissement | critique | injoignable, identifiants refusés ou réponse illisible | configuration ou option |
| `doctor` | tout est passé | un avertissement | un contrôle en échec, configuration et connexion comprises | | |
| `trackers status` | sain | avertissement, lecture partielle ou commande en échec | critique | aucune liste de trackers n'a pu être lue | filtre ou option refusés, ou configuration |
| `explain` | info | avertissement, inconnu ou commande en échec | critique | rien à expliquer | configuration |

Face à un problème de connexion, d'identification ou de configuration,
`status --format bar`, `waybar` et `xbar` sortent toujours avec le code `0` :
ils affichent `offline` sur stdout et rien sur stderr.

Un torrent terminé que personne ne demande n'est pas un problème : `status`
le compte parmi les torrents bloqués et sort avec le code `0`, et
`explain torrent` aussi. Un téléchargement bloqué est un avertissement pour les
deux, et un téléchargement forcé qui ne reçoit rien aussi.

`explain torrent` lit aussi les trackers, ce que `status` ne fait pas. Il sort
avec le code `1` quand tous ceux qui sont activés :

- disent que le torrent n'est pas enregistré, alors qu'il est en partage, en
  téléchargement, bloqué ou en train de récupérer ses métadonnées ;
- échouent alors que le torrent est en partage : plus aucun tracker ne lui
  envoie de pairs.

Un torrent arrêté, en file d'attente, en vérification, en déplacement ou en
erreur garde le code de son état.

## 🚫 Refusé avant tout changement

| Ce que vous avez tapé ou défini | Code |
|---|---:|
| Une ligne de commande qui ne s'analyse pas : option inconnue, valeur manquante, `--limit abc`, `--format` inconnu | `4` |
| Une durée, une taille ou une vitesse trop grande | `4` |
| Une valeur de `--tracker`, `--source` ou `--target` qui ne nomme aucun hôte | `4` |
| Un filtre de texte vide ou fait d'espaces, comme `--category ''` | `4` |
| Un `--instance` qui ne nomme aucune instance, ou qui en nomme plusieurs pour une commande qui n'en lit qu'une | `4` |
| `connection rename`, `default` ou `remove` refusé | `4` |
| `tui` sans terminal : un tube, une tâche cron, `docker run` sans `-it` | `4` |
| Une erreur de configuration | `4` |
| `qbit-ops-mcp` avec un autre argument que `--allow-changes` | `4` |
| Une valeur que la commande vérifie elle-même : `--state zzz`, `--sort zzz`, un format qu'elle ne propose pas | `1` |
| La même chose, pour `status` et `trackers status` | `4` |
| `--no-tracker` avec `--unregistered` | `1` |
| `trackers replace-passkey` avec un modèle `{passkey}` qu'il ne sait pas lire | `1` |
| `init --instance` pour une instance déjà réglée, sans `--force` | `1` |

`--hashes-from` et un `--hash` répété arrêtent aussi la commande avant tout
changement : voyez [leurs codes](reference/listes-et-recherche.md#-une-liste-de-hashes-avec---hashes-from).

## 📌 Les autres commandes

| Commande | Code |
|---|---|
| `undo` | `2` : rien à annuler, aucun changement avec cet identifiant, ou aucune valeur notée |
| `undo` | `1` : le changement ne peut pas être annulé ou lu, appartient à une autre instance, ne correspond plus à l'aperçu, ou `--list` est accompagné d'un identifiant ou de `--no-dry-run` |
| `undo` | `0` : déjà annulé, ou plus rien à remettre |
| `backup diff` | `0` identiques, `2` différents (catégories, tags et règles RSS compris), `4` pas de droit de lecture |
| `backup diff`, `backup restore` | `1` : le fichier est absent ou n'est pas un export valide |
| `report` | `0` quand rien n'est enregistré ; `1` : l'historique est endommagé, illisible ou vient d'une version plus récente |
| `history record` | `1` : qBittorrent n'a pas répondu (la panne est enregistrée), **Keep History** est sur `off`, ou l'historique est inutilisable |
| `history schedule` | `1` : cron n'est pas là, la ligne a échoué lancée comme cron la lance, ou votre crontab n'a pas pu être lue ou écrite |
| `history unschedule` | `0` quand il n'y a aucune ligne à retirer |
| `backup export --output` | `1`, avant toute requête : la destination ne peut pas être écrite |

Une commande dont le lecteur s'arrête avant la fin (`| head`) sort avec le
code `1`, sans message.

## 🧮 Plusieurs instances

Un défaut de configuration ou une mauvaise valeur d'une seule des instances
nommées donne le code `4` ou `1`, comme pour une instance seule, avant tout
changement où que ce soit. Il en va de même quand une instance est nommée sous
[deux noms](reference/plusieurs-instances.md#-plusieurs-à-la-fois).

| Commande | Code |
|---|---|
| Une lecture | `1` quand une instance n'a pas répondu ; les autres sont affichées |
| `status` | le code le plus élevé parmi les instances : une seule injoignable donne `3` |
| `trackers status` | le code de santé le plus élevé, et au moins `1` quand une instance n'a pas été lue |
| Un changement | `0` appliqué ou refusé, `1` quand une instance n'a pas répondu à l'aperçu ou que le changement n'y a pas été entièrement appliqué, `2` quand rien n'a correspondu nulle part |

Un changement sort aussi avec le code `1` quand il ne peut pas demander votre
confirmation et que `--yes` manque. Une instance en échec à l'aperçu ne reçoit
rien ; les autres reçoivent quand même leur plan.

## 📤 La sortie structurée

| Exécution | stdout | stderr | Code |
|---|---|---|---|
| Réussite, en `json`, `jsonl` ou `csv` | les données seules, sans couleurs | vide | `0` |
| Erreur fatale | vide | un message court, sans secrets | différent de `0` |

- Les URL d'annonce sont masquées ; l'hôte du tracker est affiché.
- `torrents delete --with-data` peut échouer après avoir supprimé une partie
  des torrents. Son JSON est quand même affiché, avec `status` à `incomplete`.
- `doctor` met les échecs de configuration et de connexion dans son rapport,
  sur stdout.

## ⚙️ Les erreurs de configuration

Un message `Configuration error:` nomme le fichier en cause, mais jamais ce
qu'a affiché une
[commande de mot de passe](reference/connexion.md#-un-mot-de-passe-tiré-dune-commande).

- `status --watch` sort avec le code `4` quand la configuration devient
  invalide pendant qu'il tourne.
- `tui` ne démarre pas. Une exception : la TUI ouvre son formulaire de
  connexion quand des réglages manquent ou que les identifiants d'un fichier
  ont été laissés de côté.

## 🕳️ Une réponse illisible

Une page de proxy à la place d'une liste, ou un texte à la place d'une
version, est une lecture en échec, jamais une bibliothèque vide. La commande
sort avec le code `1` ; `status` sort avec le code `3` ; `doctor` met le
contrôle en échec et sort avec le code `2`.

- Des règles RSS illisibles : `backup export` sort avec le code `0`, les note
  comme inconnues et avertit sur stderr. `backup restore` d'un fichier qui
  contient des règles sort alors avec le code `1`, avant tout changement.

## 🔐 Des identifiants refusés

Des identifiants refusés ne sont pas réessayés, pour que votre adresse ne soit
pas bannie. Une commande tente une seule identification, le serveur MCP une
par processus (redémarrez-le après la correction), `status --watch` une par
surveillance, et la TUI une seule jusqu'à ce que vous régliez de nouveau la
connexion. Quand une session a expiré, qbit-ops s'identifie de nouveau et refait
la requête, même celle d'un changement. Une lecture restée sans réponse est
réessayée une fois. **Un changement resté sans réponse ne l'est pas** : il a
peut-être été fait quand même, et l'erreur le dit. Vérifiez avant de relancer la
commande.

| Cause | Que faire |
|---|---|
| Identifiants erronés | corrigez `QBIT_USER` et `QBIT_PASSWORD` |
| Adresse bannie (`403`) | corrigez-les, puis attendez (une heure par défaut) ou redémarrez qBittorrent. Une nouvelle tentative ne lève pas le bannissement. Le `403` d'un proxy se lit de la même façon |

Avec une clé d'API, il n'y a pas d'identification, donc pas de bannissement.
Une clé refusée (`401` ou `403`, ou un qBittorrent antérieur à la 5.2) est une
erreur d'authentification. Après un refus, relancez `status --watch` à la
main. qbit-ops n'affiche jamais la clé.

## 🔒 Ce qui ne change pas avant la 2.0

Les commandes, les options, les champs JSON et les codes de sortie gardent leur
sens jusqu'à la 2.0 de qbit-ops. Une version mineure peut en ajouter : ignorez
un champ que vous ne connaissez pas.

Deux choses peuvent changer à chaque version : ce qui est écrit pour être lu
(les tableaux, les messages, la TUI) et [le serveur MCP](mcp.md), encore
expérimental.
