<!-- translates: README.md 766e78f733f9 -->
<p align="center">
  <img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-logo.png" alt="Logo de qbit-ops" width="200">
</p>

<h1 align="center">qbit-ops</h1>

<p align="center">
  <a href="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml"><img src="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-3.12-blue.svg" alt="Python"></a>
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/v/qbit-ops.svg" alt="PyPI version"></a>
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/dm/qbit-ops.svg" alt="PyPI downloads"></a>
  <a href="https://pepy.tech/projects/qbit-ops"><img src="https://img.shields.io/pepy/dt/qbit-ops?label=downloads%20total" alt="PyPI total downloads"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops"><img src="https://img.shields.io/badge/Homebrew-brew%20install-FBB040?logo=homebrew&logoColor=white" alt="Homebrew tap"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/LECOQQ/homebrew-qbit-ops/ci.yml?label=tap&logo=homebrew&logoColor=white" alt="Tap CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/pkgs/container/qbit-ops"><img src="https://img.shields.io/badge/ghcr.io-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white" alt="Container image"></a>
</p>

<p align="center"><a href="https://github.com/LECOQQ/qbit-ops/blob/main/README.md">English</a> · <strong>Français</strong></p>

🧯 **Une petite CLI et une TUI pour qBittorrent, pour ne jamais atomiser sa
seedbox par accident.**

Inspectez, diagnostiquez et automatisez qBittorrent à une échelle qui dépasse la gestion à la main, et voyez exactement ce qu'un changement va toucher avant qu'il ne touche à quoi que ce soit.

> ✨ Présenté dans [Self-Host Weekly](https://selfh.st/weekly/2026-08-07/) par selfh.st,
> et référencé sur [Up For Grabs](https://up-for-grabs.net/#/filters?tags=qbittorrent).

![Démo de la TUI de qbit-ops](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-demo.gif)

<p align="center"><em>Un transfert en direct, un filtre, et une pause
groupée montrée avant d'être appliquée, puis abandonnée. Rien n'a bougé.</em></p>

- 🧪 **Un aperçu avant tout changement.** Chaque action groupée commence
  par une simulation, et la sélection prévisualisée est exactement celle
  que `--no-dry-run` applique.
- 🧹 **De la place, en gardant ce qui est partagé.** Supprimez par ratio,
  nombre de seeds ou abandon par le tracker ; les fichiers qu'un torrent
  conservé utilise aussi restent sur le disque.
- 🩺 **Trouvez ce qui coince.** L'état des trackers sur toute la
  bibliothèque, les torrents bloqués, et `explain` pour dire pourquoi un
  torrent ou un tracker est dans cet état.
- 🔀 **Survivez à un tracker qui a déménagé ou disparu.** Changez une
  passkey qui a fuité, suivez une nouvelle adresse, ajoutez un tracker de
  secours, retirez un tracker mort, sur toute la bibliothèque d'un coup.
- 🖥️ **Une TUI quand vous préférez regarder.** Une vue d'ensemble en
  direct, une recherche qui tolère les fautes de frappe et l'ordre des
  mots, et des filtres préparés en brouillon avant d'être appliqués.
- 🤖 **Scriptez-le, ou laissez un agent préparer.** Une sortie JSON pour les
  scripts, et un serveur MCP expérimental : en lecture seule par défaut, et
  il demande votre accord avant tout changement.

Les [recettes et la documentation de référence](https://lecoqq.github.io/qbit-ops/fr/)
sont en français sur le site ; cette page couvre l'essentiel pour démarrer.

![Enregistrement d'un terminal : une passkey remplacée sur 10 torrents, en aperçu puis appliquée](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/cli-passkey.gif)

<p align="center"><em>Une passkey qui a fuité, remplacée en ligne de commande :
les deux clés à des invites cachées, un aperçu, puis le changement
confirmé.</em></p>

## 🚀 Démarrer

Il vous faut une instance qBittorrent avec la Web UI activée.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew, TUI included
uv tool install "qbit-ops[tui]"            # anywhere with Python 3.12+
```

Ou :

- **pipx** : `pipx install "qbit-ops[tui]"`
- **Docker** (amd64 et arm64), rien à installer sur l'hôte :
  `docker run --rm -it -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD ghcr.io/lecoqq/qbit-ops:latest status`
- **Ni Python ni uv pour l'instant** : le script d'installation apporte
  [uv](https://docs.astral.sh/uv/), qui apporte son propre Python :

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.9.0/scripts/install.sh | sh # x-release-please-version
```

L'extension MCP, l'empreinte du script, la provenance de l'image,
Compose, la complétion du shell, la mise à jour et la désinstallation sont
dans [Installer](https://lecoqq.github.io/qbit-ops/fr/installer/).

### 🔌 Connexion

```bash
qbit-ops init
```

La commande demande l'hôte, l'utilisateur et le mot de passe, **les teste
avant de les écrire**, et les enregistre dans `~/.config/qbit-ops/.env`
avec le mode `0600` (pas
[sous Windows](https://lecoqq.github.io/qbit-ops/fr/installer/#-sous-windows)).
`qbit-ops tui` ouvre le même formulaire tant que rien n'est configuré, et
`ctrl+o` le rouvre ensuite pour viser une autre instance sans
redémarrer.

Sans terminal, dans un script ou un conteneur, définissez plutôt les
trois variables, sans passer par `init` :

```bash
QBIT_HOST=http://192.168.1.10:8080
QBIT_USER=admin
QBIT_PASSWORD=…
```

Avec qBittorrent 5.2 ou plus (Web API 2.14.1), une clé d'API remplace
l'utilisateur et le mot de passe : créez-en une dans les options de la Web UI,
puis définissez `QBIT_HOST` et `QBIT_API_KEY`, rien d'autre. `init` et le
formulaire de la TUI la proposent aussi, et `doctor` dit quelle méthode sert.
Une clé lue dans un fichier ne l'emporte jamais sur un utilisateur, un mot de
passe ou une commande de mot de passe fournis par le shell. Si les deux sont
définis, la clé gagne et `doctor` dit que l'autre est ignoré. Un qBittorrent
plus ancien refuse la clé et le message renvoie à `QBIT_USER` et
`QBIT_PASSWORD`.

Pour piloter plusieurs instances qBittorrent, ajoutez chacune avec
`qbit-ops init --instance seedbox`, puis donnez `--instance seedbox` à une
commande ; `qbit-ops connection list` les nomme, et `--instance all` ou
`--instance home,seedbox` lance sur plusieurs à la fois les commandes qui
l'acceptent
([plusieurs instances](https://lecoqq.github.io/qbit-ops/fr/commandes/#plusieurs-instances)).

Un fichier entier peut aussi être échangé : `QBIT_OPS_ENV_FILE=~/.config/qbit-ops/seedbox.env`
passe avant un `.env` local au projet, qui passe avant le fichier de
l'utilisateur. `QBIT_OPS_ENV_FILE` ne compte que s'il vient du shell. Dès que
le shell exporte une `QBIT_HOST`, `QBIT_USER`, `QBIT_PASSWORD`,
`QBIT_PASSWORD_COMMAND` ou `QBIT_API_KEY` non blanche, aucune variable de
connexion n'est lue dans le `.env` local au projet, et qbit-ops le dit sur
stderr quand le `.env` du dossier courant en contient : toutes les exporter, ou
passer par `QBIT_OPS_ENV_FILE`. Un `.env`
local au projet dont les variables de connexion sont toutes vides
(`QBIT_PASSWORD=`) ne fournit aucune variable de connexion, donc le fichier de
l'utilisateur s'applique en entier ; son réglage d'affichage reste utilisé.
`qbit-ops doctor` nomme le fichier qui a fourni une valeur, et aucun quand le
shell les a toutes fournies.

Les identifiants d'un fichier appartiennent à l'hôte que ce fichier nomme.
Quand le shell exporte une `QBIT_HOST` qui désigne une autre instance, ni le
fichier de l'utilisateur ni `QBIT_OPS_ENV_FILE` ne la complètent : exporter
l'utilisateur et le mot de passe, ou la clé d'API, avec l'hôte. La casse du nom
d'hôte, une barre finale et des identifiants dans l'adresse ne font pas une
autre instance. Le schéma et le port, eux, comptent tels qu'ils sont écrits :
`127.0.0.1:8080` et `http://127.0.0.1:8080` ne sont pas la même. Un
fichier sans hôte prend celui que le shell donne. Une ligne d'hôte vide, ou
illisible, ne fait pas un fichier sans hôte : quand le shell en exporte un, ce
fichier est laissé de côté.

Ensuite :

```bash
qbit-ops status
qbit-ops doctor
qbit-ops tui
```

## 🧹 Récupérer de la place

**Libérez du disque sans toucher à ce qui compte.**

```bash
qbit-ops torrents delete --ratio-min 2 --seeded-for 90d --exclude-tag keep \
  --with-data
```

```text
Not freed: 4.0 GiB in torrents that keep their files.
Frees 4.0 GiB of 8.0 GiB selected.
Hardlinks are not detected: a file linked elsewhere frees no space.
```

Rien n'est supprimé tant que vous n'ajoutez pas `--no-dry-run`. Les fichiers
qu'un torrent conservé utilise aussi restent sur le disque, et l'aperçu dit
lesquels, et combien d'espace la suppression doit libérer. Les liens durs,
les liens symboliques et un dossier monté deux fois ne sont pas détectés :
[à vérifier d'abord](https://lecoqq.github.io/qbit-ops/fr/recettes/liberer-de-la-place/#-vérifier-deux-choses-dabord).
`--not-hardlinked` écarte les torrents liés ailleurs.

**Choisissez des torrents dans une liste, ici avec `fzf`.**

```bash
qbit-ops torrents list --format lines | fzf --multi > choix.txt
qbit-ops torrents pause --hashes-from choix.txt                 # aperçu
qbit-ops torrents pause --hashes-from choix.txt --no-dry-run    # application
```

Pour les torrents qu'aucun tracker n'enregistre plus,
`qbit-ops torrents delete --unregistered` montre l'aperçu de leur suppression.

## ➕ Ajouter la suite

**Ajoutez un lien magnet, une URL ou un fichier `.torrent`, en voyant
d'abord où il atterrira.**

```bash
qbit-ops torrents add 'magnet:?xt=urn:btih:...' ./debian.torrent --category linux
```

Les trackers à problème, les torrents bloqués et la recherche ont leurs
exemples dans le [README anglais](https://github.com/LECOQQ/qbit-ops/blob/main/README.md#-greatest-hits).

## 🛡️ Sûr par défaut

- 🧪 **La simulation d'abord.** Rien ne change sans un `--no-dry-run` explicite.
- 🎯 **Ciblage par hash.** Une modification ne devine jamais à partir d'un nom de torrent approximatif.
- 🧊 **Plans figés.** La sélection prévisualisée est celle qui est appliquée.
- 🚫 **Jamais « tout » par défaut.** Une action groupée exige un hash, `--all` ou un filtre explicite.
- ❔ **L'inconnu ne correspond jamais.** Une valeur que qBittorrent n'a pas remontée n'élargit jamais une sélection.
- 🔒 **Des sorties masquées.** Les URL d'annonce des trackers restent masquées dans la sortie normale ; l'hôte du tracker s'affiche.
- ✅ **Des résultats honnêtes.** qbit-ops rapporte ce qui a été soumis ou observé, pas ce qu'il ne peut pas prouver.
- ↩️ **Annulation.** `qbit-ops undo` remet ce qu'un changement de la CLI, de la TUI ou du serveur MCP a modifié. Une suppression ne s'annule pas, et son aperçu le dit.

## 🧭 En quoi `qbit-ops` est-il différent ?

| | [qbit-ops](https://github.com/LECOQQ/qbit-ops) | [qbittorrent-cli](https://github.com/ludviglundgren/qbittorrent-cli) | [qbit_manage](https://github.com/StuffAnThings/qbit_manage) | [qbittools](https://gitlab.com/AlexKM/qbittools) |
| --- | --- | --- | --- | --- |
| Modèle | Boîte à outils d'exploitation sûre | CLI qBittorrent généraliste | Règles et gestion en arrière-plan | Utilitaires par tâche |
| Interface | CLI + TUI | CLI | Configuration + planificateur + Web UI | CLI |
| Ciblage | Sélecteurs combinables | Propre à chaque commande ou torrent | Propre à chaque règle ou workflow | Propre à chaque commande |
| Exécution | SELECT → INSPECT → PLAN → APPLY | Opérations directes sur qBittorrent | Application des règles configurées | Commandes spécialisées |
| Sécurité | Simulation d'abord, application explicite | Selon la commande | Automatisation par règles | Selon la commande |
| Automatisation | JSON structuré + codes de sortie stables | CLI / scripts | Workflows planifiés | CLI / scripts |
| Idéal pour | Opérations groupées sûres, inspection et scripts | Piloter qBittorrent depuis un terminal | Gestion continue de la bibliothèque | Tâches de maintenance spécialisées |

> `qbit-ops` n'est volontairement ni un démon ni un moteur de règles en arrière-plan : sélectionner précisément, inspecter la portée, prévisualiser le plan, puis l'appliquer.

## 🖥️ TUI

L'interface Textual, optionnelle, offre une vue d'ensemble, la navigation
dans les torrents, des filtres, des détails, des explications, et des
actions groupées à faible risque, toujours prévisualisées.

```bash
qbit-ops tui
```

Les filtres suivent la même grammaire que la CLI, mais en brouillon : rien
ne bouge avant Apply, et le pied de page compte ce qui attend, ce qui est
invalide et ce qui a vraiment été appliqué.

| Vue d'ensemble | Torrents |
|---|---|
| ![Vue d'ensemble](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/overview.webp) | ![Tableau des torrents](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/torrents.webp) |

`?` ou `F1` dans la TUI affiche les raccourcis disponibles ; `/` ou `,` ouvre la recherche.

## 🤖 Avec un agent (expérimental)

<p align="center"><img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/mcp-flow.fr.svg" alt="Le client IA parle à qbit-ops-mcp sur votre machine, qui appelle l'API Web de qBittorrent." width="420"></p>

Pas à pas : [Brancher un agent](https://lecoqq.github.io/qbit-ops/fr/recettes/brancher-un-agent/).

## 📚 Documentation

| Document | Contenu |
| --- | --- |
| [Recettes](https://lecoqq.github.io/qbit-ops/fr/) | Une page par besoin : une nouvelle passkey, un tracker qui a déménagé, un disque plein. |
| [Installer](https://lecoqq.github.io/qbit-ops/fr/installer/) | Toutes les façons d'installer, de vérifier et de mettre à jour. |
| [Commandes](https://lecoqq.github.io/qbit-ops/fr/commandes/) | Vue d'ensemble des commandes. |
| [Erreurs et codes de sortie](https://lecoqq.github.io/qbit-ops/fr/erreurs-et-codes-de-sortie/) | Les codes de sortie, et ce qui part sur stdout ou sur stderr. |
| [Compatibilité avec qBittorrent](https://lecoqq.github.io/qbit-ops/COMPATIBILITY/), en anglais | Versions de qBittorrent testées. |
| [Serveur MCP](https://lecoqq.github.io/qbit-ops/fr/mcp/) | Le serveur MCP expérimental. |
| [CONTRIBUTING.md](https://github.com/LECOQQ/qbit-ops/blob/main/CONTRIBUTING.md) | Contribuer, y compris avec un agent. |

🙋 Une première contribution ? Les issues étiquetées [`good first issue`](https://github.com/LECOQQ/qbit-ops/labels/good%20first%20issue) sont le bon point de départ ; qbit-ops est aussi référencé sur [Up For Grabs](https://up-for-grabs.net/).

⭐ Si qbit-ops vous a été utile, une étoile aiderait d'autres personnes à le trouver.

## 📄 Licence

MIT, voir [LICENSE](https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE).
