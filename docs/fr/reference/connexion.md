---
title: "Connecter qbit-ops à qBittorrent, réglages et priorités"
description: "Réglez la connexion avec qbit-ops init ou des variables d'environnement, voyez quelle source l'emporte et ce qu'écrit init dans le fichier de réglages."
lang: fr
translation: reference/connect/
---
<!-- translates: docs/reference/connect.md 8690df072fcd -->

# Connexion

```bash
qbit-ops init      # demande, teste, écrit le fichier de réglages
qbit-ops status    # lit votre bibliothèque
```

`init` demande l'hôte, puis une clé d'API (qBittorrent 5.2 ou plus récent).
Laissez la clé vide pour donner un utilisateur et un mot de passe.
`qbit-ops doctor` vérifie le résultat.

## 🧭 D'où viennent les réglages

La première source l'emporte :

| Ordre | Source |
| --- | --- |
| 1 | les variables que votre shell exporte |
| 2 | le `.env` du dossier courant, pour les seuls réglages de connexion |
| 3 | `~/.config/qbit-ops/.env`, ou `$XDG_CONFIG_HOME/qbit-ops/.env` |

- `QBIT_OPS_ENV_FILE`, défini dans le shell, remplace 2 et 3 par le fichier que
  vous désignez.
- Entre les deux fichiers, `QBIT_HOST`, `QBIT_USER`, `QBIT_PASSWORD` et
  `QBIT_API_KEY` viennent d'un seul : le premier qui définit l'une de ces
  variables. Le `.env` d'un dossier ne peut pas changer l'hôte seul et recevoir
  votre mot de passe.
- Ce que votre shell exporte l'emporte variable par variable : un
  `QBIT_PASSWORD` exporté va avec l'hôte et l'utilisateur du fichier de
  l'utilisateur. Dès que le shell exporte l'une des quatre, le `.env` du dossier
  courant n'en donne aucune.
- `XDG_CONFIG_HOME` compte quand il contient un chemin absolu, après
  développement d'un éventuel `~` initial.

| Réglage | Pour |
| --- | --- |
| `QBIT_HOST` | l'adresse de la Web UI |
| `QBIT_API_KEY` | une clé d'API, utilisée à la place d'un utilisateur et d'un mot de passe |
| `QBIT_USER`, `QBIT_PASSWORD` | l'identification |
| `QBIT_PASSWORD_COMMAND` | [un mot de passe tiré d'une commande](#-un-mot-de-passe-tiré-dune-commande) |
| `QBIT_PATH_MAP` | [où sont les fichiers](suppression-et-espace.md#-où-sont-les-fichiers) |
| `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` | un proxy |
| `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` | votre autorité de certification |
| `QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE` | `1`, `true`, `yes` ou `on` désactive la vérification du certificat ; `0`, `false`, `no`, `off` ou rien la garde |

- qbit-ops reste en HTTPS dès que votre serveur l'y a envoyé. Si HTTPS échoue
  ensuite, écrivez l'adresse en `https://` dans `QBIT_HOST`.
- Un réglage de proxy ou de certificat modifié pendant que la TUI tourne compte
  dès la prochaine connexion à une instance.

Plus d'un qBittorrent : voyez [Plusieurs instances](plusieurs-instances.md).

## 🔑 Un mot de passe tiré d'une commande

La commande de `QBIT_PASSWORD_COMMAND` affiche le mot de passe : aucun fichier
n'a alors à le garder. Définissez la variable dans le shell ou dans le fichier
de l'utilisateur :

```ini
QBIT_HOST=http://localhost:8080
QBIT_USER=admin
QBIT_PASSWORD_COMMAND=secret-tool lookup service qbittorrent
```

| Règle | Détail |
| --- | --- |
| Ordre | le `QBIT_PASSWORD` du shell, puis la commande, puis le `QBIT_PASSWORD` d'un fichier |
| Dossier courant | un `.env` de ce dossier qui définit `QBIT_PASSWORD_COMMAND` est refusé, et rien ne s'exécute |
| Clé d'API | la commande n'est pas lancée |
| Définie dans le shell | la commande compte comme un mot de passe : le `.env` du dossier courant ne donne aucun réglage de connexion, et la clé d'API d'un fichier est écartée |
| Instance | la commande ne sert jamais pour [un autre hôte](#-un-fichier-appartient-à-son-hôte) |
| Sans shell | la commande est un programme et ses arguments : les guillemets regroupent des mots ; ni tube, ni `~`, ni `$HOME` |
| Programme | un chemin absolu ou un nom présent dans le `PATH`, lancé depuis votre dossier personnel |
| Sortie | le mot de passe seul, en UTF-8, en 30 secondes et 64 KiB au plus |
| Entrée | fermée : le programme ne peut pas vous demander de mot de passe maître |
| Exécutions | la commande s'exécute une fois par processus et par instance : une barre d'état la relance à chaque rafraîchissement |

- Un `QBIT_PASSWORD_COMMAND` exporté vide désactive la commande d'un fichier.
- Un échec nomme le programme, jamais ses arguments ni ce qu'il a affiché.
- Une commande encore en cours quand qbit-ops se termine est tuée, après Ctrl-C
  aussi. Elle survit quand `SIGHUP` arrête qbit-ops, ou `SIGTERM` sauf dans le
  serveur MCP. Ce qu'elle a lancé n'est pas tué : dans un script, terminez par
  `exec`.
- `qbit-ops init` ne demande pas de mot de passe quand la commande le donne, et
  le formulaire de la TUI accepte un champ vide. Aucun des deux ne l'écrit. Pour
  un autre hôte, tapez le mot de passe : la commande du fichier est retirée.
  Retirez d'abord celle que votre shell exporte : elle répond pour tout hôte.

Sous Windows, une barre oblique inverse reste telle quelle. Mettez entre
guillemets un chemin qui contient des espaces, et entourez d'apostrophes la
valeur entière :
`QBIT_PASSWORD_COMMAND='"C:\Program Files\Vault\vault.exe" read qbit'`. Un
programme sans lettre de lecteur n'est pas utilisé, et un fichier `.cmd` ou
`.bat` n'est pas lancé avec `& | < > ^ % ! "` dans son chemin ou ses arguments.
Cela n'a pas été essayé sur une machine Windows.

## 🔒 Un fichier appartient à son hôte

Quand votre shell exporte un `QBIT_HOST` et qu'un fichier en nomme un autre,
rien de ce fichier ne sert : ni l'identification, ni la clé, ni les réglages de
proxy ou de certificat. qbit-ops nomme sur stderr (la sortie d'erreur) les
réglages qu'il a écartés, jamais une valeur.

- Le schéma et le port comptent : `http://127.0.0.1:8080` et
  `https://127.0.0.1:8080` ne sont pas la même instance.
- Les majuscules du nom, un `/` final, le port par défaut (80, ou 443 en
  `https`) et un `http://` absent n'y changent rien.
- Un fichier dont la ligne `QBIT_HOST` est vide ou illisible est écarté aussi.
- Un fichier qui ne nomme aucun hôte est utilisé.
- Pour garder un proxy ou un certificat du fichier, exportez-le aussi, ou donnez
  à l'autre instance son propre fichier avec `QBIT_OPS_ENV_FILE` et retirez
  `QBIT_HOST` du shell.

## 💾 Ce qu'écrit `init`

Le fichier n'est lisible que par vous (`0600`), sauf
[sous Windows](../installer.md#-sous-windows). Il contient votre mot de passe ou
votre clé d'API en clair.

- Un fichier existant arrête la commande. `init --force` remplace ses lignes de
  connexion.
- Les autres lignes (proxy, certificat, commentaires) restent quand le fichier
  nomme la même instance ou n'en nomme aucune. Elles sont retirées quand il en
  nomme une autre, ou quand son `QBIT_HOST` est vide ou illisible.
  L'enregistrement dit combien sont parties.
- Une ligne illisible est retirée, sauf dans un fichier désigné par
  `QBIT_OPS_ENV_FILE`, qu'`init --force` laisse tel quel.
- Un test raté est signalé, et vous pouvez quand même enregistrer.
- `init` nomme le `.env` ou la variable exportée qui l'emporterait sur le
  fichier.
- Quand votre shell exporte un `QBIT_HOST` pour une autre instance que celle que
  vous tapez, rien n'est testé ni écrit : retirez-le du shell.
- Il lui faut un terminal. Un script exporte plutôt `QBIT_HOST`, `QBIT_USER` et
  `QBIT_PASSWORD` ; il n'y a pas d'option `--password`.

<a id="dans-la-tui"></a>

## 🖥️ Dans la TUI

Pas encore configuré, `qbit-ops tui` demande l'adresse, puis un utilisateur et
un mot de passe, ou une clé d'API. « Connect » les essaie, écrit le même fichier
qu'`init` et ouvre votre bibliothèque. Rien n'est écrit avant qu'un essai
réussisse. La fenêtre signale une identification
erronée ou une adresse bannie. Quand rien ne répond, « Save Anyway » garde les réglages pour plus
tard.

Ensuite, appuyez sur `o` pour atteindre vos instances (encore `o` quand vous en
avez plusieurs), puis `e` pour en modifier une ou `+` pour en ajouter une. Le
changement vaut aussitôt. Un mot de passe ou une clé enregistrés ne s'affichent
jamais : laissez le champ vide pour les garder, pour la même adresse et le même
utilisateur.

Pendant que la TUI tourne, une ligne en bas dit ce qui ne va pas :

- **Login refused** : une identification erronée, ou une adresse bannie. Cette
  identification n'est pas réessayée.
- **No answer from qBittorrent** : elle est réessayée.
- **Session ended** : la TUI s'identifie de nouveau, une fois.
- **Not configured** : vos réglages sont inutilisables. Corrigez le fichier : il
  est relu jusqu'à ce qu'il convienne, et la TUI se connecte sans redémarrer.
  Une commande de mot de passe qui a échoué est relancée quand vous enregistrez
  la connexion.
- **Internal error** : le rafraîchissement s'arrête et plus rien n'est envoyé. Redémarrez qbit-ops.
  La ligne donne le type de l'erreur.

Quand l'identification est refusée ou un réglage invalide, l'écran nomme les
touches à presser.
