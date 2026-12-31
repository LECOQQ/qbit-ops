---
title: "Annuler un changement fait sur vos torrents"
description: "Remettez ce qu'un changement a modifié, grâce au journal que tient qbit-ops : ce qui s'annule, ce qui ne s'annule pas et où le journal est rangé."
lang: fr
translation: reference/undo/
---
<!-- translates: docs/reference/undo.md b8e48619a804 -->

# Annuler

```bash
qbit-ops undo --list              # les changements notés, le plus récent en tête
qbit-ops undo                     # aperçu de ce que le dernier fera revenir
qbit-ops undo --no-dry-run        # le remettre, après une confirmation
qbit-ops undo 3f9c1a2b            # aperçu d'un changement par son identifiant
```

![Quatre étapes à la suite : filtrer, aperçu, appliquer, undo. Rien ne change pendant les deux premières. undo remet la catégorie, les tags, les limites et la pause. Il ne peut pas remettre une suppression, un ajout ni une nouvelle passkey.](../../assets/change-flow.fr.svg)

Un changement reste un simple aperçu tant que vous n'ajoutez pas
`--no-dry-run`, et un changement plus risqué demande alors votre confirmation.

Tout changement d'un torrent appliqué par la CLI, la TUI ou le serveur MCP est
noté. Ceux faits avec un autre client ne le sont pas, une réannonce et les
limites de vitesse alternatives non plus.

## ↩️ Ce qui revient

| Revient | Ne revient pas |
| --- | --- |
| La mise en pause, le démarrage, le démarrage forcé | Une suppression |
| La catégorie et les tags | Les torrents ajoutés ou importés |
| Les limites de vitesse par torrent | Un changement de passkey |
| Les trackers ajoutés, retirés ou remplacés, restaurations comprises | Une annulation |

Les catégories et les règles de téléchargement qu'une restauration crée
restent en place, tout comme une catégorie créée par `category set --create`.
Remettre une catégorie peut déplacer des fichiers.

Une URL de tracker n'est notée que si c'est une simple adresse d'annonce
(`https://host/announce`, `udp://host:port`). **Toute autre URL peut contenir
une passkey : elle n'est pas écrite, et `undo` ne la remet pas.** L'aperçu le
dit.

## 🧷 Comment undo décide

- Sans identifiant, `undo` prend le dernier changement de cette instance qui
  n'est pas encore annulé. Si celui-là ne peut pas l'être, il dit pourquoi et
  s'arrête.
- Une valeur modifiée depuis n'est pas touchée, et elle est nommée.
- Après la confirmation, `undo` relit : si quoi que ce soit diffère de
  l'aperçu, il ne remet rien.
- Un changement qui n'est pas allé au bout (interrompu, ou resté sans réponse
  de qBittorrent) n'a peut-être pas été fait. `undo` vous prévient avant de
  l'annuler.
- Quand une annulation échoue en route, relancez-la pour la terminer. Un
  changement ne s'annule qu'une fois.
- Après un changement de l'adresse de l'instance, `user@` compris, `undo`
  refuse ses changements antérieurs. [La même adresse écrite
  autrement](connexion.md#-un-fichier-appartient-à-son-hôte) reste la même
  instance.
- [Codes de sortie](../erreurs-et-codes-de-sortie.md#-les-autres-commandes).

## 🗂️ Le journal des changements

Un fichier par changement, lisible par vous seul, dans
`$XDG_STATE_HOME/qbit-ops/changes/` (`~/.local/state` par défaut) : les 200
derniers changements, 16 Mio au plus.

Il contient des noms de torrents, des catégories, des tags, des limites et des
adresses de tracker sans clé, mais aucun mot de passe ni aucune adresse
d'instance. Un nom de torrent qui contient une adresse d'annonce, ou une clé
précédée de son nom comme `passkey:`, devient `<redacted>` ; une clé seule
n'est pas reconnue. Un très gros changement peut perdre des noms ou ne pas être
noté : la confirmation vous prévient. Quand le journal ne peut pas être écrit,
vous en êtes averti, et le changement s'applique quand même.
