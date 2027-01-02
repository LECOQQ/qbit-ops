<!-- translates: README.md e875803be82e -->
<p align="center">
  <img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/qbit-ops-logo.png" alt="Logo de qbit-ops" width="200">
</p>

<h1 align="center">qbit-ops</h1>

<p align="center">
  <a href="https://pypi.org/project/qbit-ops/"><img src="https://img.shields.io/pypi/v/qbit-ops.svg" alt="Version sur PyPI"></a>
  <a href="https://pepy.tech/projects/qbit-ops"><img src="https://img.shields.io/pepy/dt/qbit-ops?label=downloads" alt="Téléchargements sur PyPI"></a>
  <a href="https://github.com/LECOQQ/homebrew-qbit-ops"><img src="https://img.shields.io/badge/Homebrew-brew%20install-FBB040?logo=homebrew&logoColor=white" alt="Dépôt Homebrew"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/pkgs/container/qbit-ops"><img src="https://img.shields.io/badge/ghcr.io-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white" alt="Image Docker"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml"><img src="https://github.com/LECOQQ/qbit-ops/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="Licence MIT"></a>
</p>

<p align="center"><a href="https://github.com/LECOQQ/qbit-ops/blob/main/README.md">English</a> · <strong>Français</strong></p>

🧯 **Une petite CLI et une TUI pour qBittorrent, pour ne jamais atomiser sa
seedbox par accident.**

La boîte à outils du power user pour les galères de 3 h du matin : un tracker a
déménagé, une passkey a fuité, un disque est plein. Choisissez les torrents,
voyez ce qui va changer, appliquez. Rien à héberger.

On préférerait ne pas en avoir besoin. Mais quand ça casse, ou que des centaines
de torrents doivent changer d'un coup, c'est l'extincteur qu'on attrape.

![La page Overview de la TUI : un globe tourne, les pays de vos pairs éclairés par ce que vous envoyez et recevez](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-globe-anim.webp)

Un outil, deux entrées : une **TUI** pour regarder vivre votre bibliothèque, et
une **ligne de commande** pour l'automatiser. Les deux filtrent de la même
façon, et montrent exactement ce qu'un changement à vos torrents va toucher
avant qu'il ne touche à quoi que ce soit.

| 🖥️ **Regarder en direct** | ⌨️ **Automatiser** |
| --- | --- |
| Votre trafic sur un globe, vos disques en mosaïque, une année de seed, et toutes les actions dans un seul menu. | Chaque changement à vos torrents en commande, une sortie JSON, des codes de sortie stables : prêt pour cron, fzf et votre barre d'état. |
| `qbit-ops tui` | `qbit-ops --help` |

> ✨ Présenté dans [Self-Host Weekly](https://selfh.st/weekly/2026-08-07/) par selfh.st,
> référencé sur [Up For Grabs](https://up-for-grabs.net/#/filters?tags=qbittorrent)
> et sur le [wiki de qBittorrent](https://github.com/qbittorrent/qBittorrent/wiki/List-of-unofficial-WebAPI-clients).

## 🚀 Démarrer

Il vous faut un qBittorrent avec la Web UI activée.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew
uv tool install "qbit-ops[tui]"            # partout avec Python 3.12+
```

Ni Python ni uv pour l'instant ? Le script d'installation apporte les deux :

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v1.0.1/scripts/install.sh | sh # x-release-please-version
```

Ensuite :

```bash
qbit-ops init      # demande l'adresse et les identifiants, et les teste
qbit-ops tui       # faites le tour
qbit-ops status    # ou restez en ligne de commande
```

Docker, pipx et Windows sont dans
[Installer](https://lecoqq.github.io/qbit-ops/fr/installer/).

## 🎸 Les classiques

Les petits drames d'une grande bibliothèque, et comment chacun peut finir. Une
commande qui changerait quelque chose ne montre qu'un aperçu, tant que vous
n'ajoutez pas `--no-dry-run`.

**🔑 La passkey était sur la capture d'écran.** Elle est aussi dans quatre cents
torrents. Vous tapez les deux clés à l'abri des regards, et elles changent
toutes d'un coup.

```bash
qbit-ops trackers replace-passkey
```

![Enregistrement d'un terminal : une passkey remplacée sur 10 torrents, en aperçu puis appliquée](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/cli-passkey-anim.webp)

**🚚 Votre tracker a déménagé.** Trois cents torrents ne sont pas au courant.

```bash
qbit-ops trackers replace --source "old.example" \
  --target "https://new.example/announce/{passkey}"
```

**🧹 Le disque est plein.** Et le plus gros dossier sert aussi à un torrent que
vous vouliez garder. Ses fichiers restent, et l'aperçu estime la place
récupérée. Ajoutez `--not-hardlinked` pour écarter ce qui est lié ailleurs.

```bash
qbit-ops torrents delete --ratio-min 2 --seeded-for 90d --exclude-tag keep --with-data
```

**🩺 « Stalled », dit qBittorrent.** Merci. Très utile.

```bash
qbit-ops explain torrent --hash 3f2a1b
```

**↩️ C'était la mauvaise catégorie.** Hier, sur deux cents torrents.

```bash
qbit-ops undo
```

Une page par besoin, pas à pas, dans les
[recettes](https://lecoqq.github.io/qbit-ops/fr/).

## 🛡️ Sûr par défaut

- 🧪 **Un aperçu d'abord.** Rien ne change sans votre accord, et ce que vous
  confirmez est **exactement** ce qui s'applique.
- 🚫 **Jamais « tout » en silence.** Une action groupée exige une sélection,
  `--all` ou votre accord.
- ❔ **L'inconnu ne correspond jamais.** Une valeur que qBittorrent n'a pas
  donnée n'élargit jamais une sélection.
- ↩️ **Retour en arrière.** `undo` remet ce qu'un changement a modifié, sauf une
  suppression, un torrent ajouté, une nouvelle passkey, ou un changement de
  tracker dont l'adresse peut en contenir une.
- 🔒 **Aucun secret à l'écran.** Passkeys et mots de passe restent masqués dans
  la sortie normale.

Ce n'est ni un démon ni un moteur de règles : vous choisissez, vous regardez,
vous appliquez.
[Pourquoi, en anglais](https://github.com/LECOQQ/qbit-ops/blob/main/PHILOSOPHY.md).

## 🖥️ La TUI

| Torrents | Trackers |
| --- | --- |
| [![La page Torrents : une liste avec taille, état et débit, et le torrent sous le curseur](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-torrents.webp)](https://lecoqq.github.io/qbit-ops/fr/tui/) | [![La page Trackers : le tracker qui ne répond pas, et combien de torrents en dépendent](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-trackers.webp)](https://lecoqq.github.io/qbit-ops/fr/tui/) |
| Une recherche qui propose un nom en cas de faute de frappe, des filtres qui s'additionnent, et toutes les actions dans un seul menu. | Celui qui vous lâche, et tout ce qui en dépend. |

| Space | History |
| --- | --- |
| [![La page Space : seuls les torrents que rien d'autre n'utilise sont éclairés, avec la place que rendrait leur suppression](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-space-light-up.webp)](https://lecoqq.github.io/qbit-ops/fr/tui/) | [![La page History : un calendrier de ce qui a été envoyé chaque jour, et les derniers changements en dessous](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-history.webp)](https://lecoqq.github.io/qbit-ops/fr/tui/) |
| Vos disques en mosaïque. Éclairez ce que rien d'autre n'utilise, sélectionnez-le, et voyez la place que sa suppression rendrait. | Une année de seed, jour après jour. |

Plusieurs qBittorrent ? Passez de l'un à l'autre avec `o`, ou regardez-les tous
ensemble. [Faites le tour](https://lecoqq.github.io/qbit-ops/fr/tui/).

**Sept thèmes**, une touche : `t`. Midnight, Dusk, Aurora, Catppuccin, Ember,
Graphite, et Paper pour le plein jour.

[![La page Overview partagée entre les sept thèmes](https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/tui-themes.webp)](https://lecoqq.github.io/qbit-ops/fr/themes/)

## ⌨️ La ligne de commande

Chaque changement que la TUI fait à vos torrents, une commande le fait aussi,
avec du JSON pour vos scripts et des
[codes de sortie](https://lecoqq.github.io/qbit-ops/fr/erreurs-et-codes-de-sortie/)
fiables.

```bash
# chaque nuit, depuis cron : marquer ce qu'aucun tracker ne connaît plus
qbit-ops torrents tag add gone --unregistered --no-dry-run

# choisir à la main avec fzf, puis voir ce que donnerait le changement
qbit-ops torrents list --format lines | fzf --multi \
  | qbit-ops torrents pause --hashes-from -

# ce que rien n'utilise plus : aucun lien dur ailleurs, calme depuis 90 jours
qbit-ops torrents list --not-hardlinked --inactive-for 90d

# une année de seed, une ligne par jour, pour vos propres graphiques
qbit-ops report --calendar --format csv > seed.csv

# dans votre barre : waybar, tmux, SwiftBar
qbit-ops status --format waybar
```

Voir [toutes les commandes](https://lecoqq.github.io/qbit-ops/fr/commandes/).

## 🎯 Des filtres qui s'additionnent

Dites exactement de quels torrents il s'agit, regardez la liste, puis donnez
les mêmes mots au changement. Il y en a plus de quarante.

```bash
qbit-ops torrents list   --category films --category series --ratio-min 2 --exclude-tag keep
qbit-ops torrents delete --category films --category series --ratio-min 2 --exclude-tag keep
```

Le même filtre deux fois veut dire **ou**, deux filtres différents veulent dire
**et**, et `--exclude-…` a toujours le dernier mot.

| Choisir par | Avec |
| --- | --- |
| Nom et emplacement | `--name-contains` `--category` `--tag` `--save-path` |
| État | `--state` `--stalled` `--errored` `--incomplete` |
| Durée | `--older-than` `--seeded-for` `--inactive-for` `--completed-within` |
| Chiffres | `--size-min` `--ratio-min` `--seeds-max` `--uploaded-min` |
| Tracker | `--tracker` `--tracker-health` `--unregistered` `--private` |
| Disque | `--not-hardlinked` |

[Tous les filtres, avec des exemples](https://lecoqq.github.io/qbit-ops/fr/filtres/).

## 🤖 Ou laissez un agent préparer

Un serveur MCP expérimental laisse un client IA regarder, en lecture seule par
défaut. Avec `--allow-changes`, il peut préparer une pause, un tag ou une limite
de vitesse, et l'applique quand vous dites oui. Ni suppression, ni tracker.

<p align="center"><img src="https://raw.githubusercontent.com/LECOQQ/qbit-ops/main/docs/assets/mcp-flow.fr.svg" alt="Le client IA parle à qbit-ops-mcp sur votre machine, qui appelle l'API Web de qBittorrent." width="420"></p>

[Brancher un agent](https://lecoqq.github.io/qbit-ops/fr/recettes/brancher-un-agent/).

## 🧭 En quoi est-il différent ?

| | Son point fort |
| --- | --- |
| **qbit-ops** | Des changements groupés prudents et un diagnostic, en direct dans une TUI ou dans vos scripts |
| [qui](https://github.com/autobrr/qui) | Une application web pour qBittorrent, avec cross-seed et automatisations |
| [qbittorrent-cli](https://github.com/ludviglundgren/qbittorrent-cli) | Piloter qBittorrent en général depuis un terminal |
| [qbit_manage](https://github.com/StuffAnThings/qbit_manage) | Des règles qui tournent à heure fixe |
| [qbittools](https://gitlab.com/AlexKM/qbittools) | Des commandes de maintenance, une par tâche |

## 📚 Plus loin

[Recettes](https://lecoqq.github.io/qbit-ops/fr/) ·
[Versions de qBittorrent testées, en anglais](https://lecoqq.github.io/qbit-ops/COMPATIBILITY/) ·
[S'en servir comme bibliothèque Python, en anglais](https://github.com/LECOQQ/qbit-ops/blob/main/docs/LIBRARY.md) ·
[Contribuer, en anglais](https://github.com/LECOQQ/qbit-ops/blob/main/CONTRIBUTING.md) ·
[Premières issues](https://github.com/LECOQQ/qbit-ops/labels/good%20first%20issue) ·
[Discussions](https://github.com/LECOQQ/qbit-ops/discussions)

⭐ Si qbit-ops vous a sauvé une soirée, une étoile aide d'autres personnes à le
trouver.

MIT, voir [LICENSE](https://github.com/LECOQQ/qbit-ops/blob/main/LICENSE).
