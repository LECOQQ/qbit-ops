---
title: "État, statistiques, historique et pairs"
description: "Vérifiez la santé de qBittorrent, mesurez ce que pèse votre bibliothèque, voyez ce qui a été envoyé au fil du temps et où sont vos pairs."
lang: fr
translation: reference/status-and-reports/
---
<!-- translates: docs/reference/status-and-reports.md 82eb1e6fb45a -->

# État et rapports

```bash
qbit-ops status --watch --interval 10
qbit-ops torrents stats --category sonarr
qbit-ops report --since 2026-01-01 --by tracker
qbit-ops peers --by client
```

## 🩺 L'état

| Option | Effet |
| --- | --- |
| `--watch` | Rafraîchit jusqu'à ce que vous l'arrêtiez |
| `--interval SECONDS` | Période de `--watch` (`5` par défaut) |
| `--quiet` | N'affiche rien : le code de sortie dit la santé |

Le code de sortie vaut `0` si tout est sain, `1` pour un avertissement, `2` si
c'est critique, `3` si c'est indisponible.

- Un chiffre qui n'a pas été mesuré vaut `unavailable` (`null` en JSON),
  jamais `0`.
- La commande montre la place libre de chaque dossier de destination utilisé
  (avant l'API Web `2.15.2`, seulement celle du dossier par défaut). Avec
  `--watch`, elle est lue toutes les cinq minutes, et aussitôt pour un nouveau
  dossier.

## 📟 Une ligne pour votre barre d'état

```bash
qbit-ops status --format bar      # tmux, polybar, sketchybar
qbit-ops status --format waybar   # JSON pour un module personnalisé de waybar
qbit-ops status --format xbar     # extension pour xbar et SwiftBar
```

La commande affiche `↓ 2.0 MiB/s ↑ 340.0 KiB/s, active 3, errors 0` (`active`
veut dire en train de transférer). Réglez `"return-type": "json"` sur le module waybar.

- Ces formats sortent toujours avec le code `0` et refusent `--watch`, `--quiet`
  et `--interval`.
- En cas de problème, une simple ligne `offline` s'affiche, sans la cause :
  lancez `qbit-ops status` pour la lire.
- **Vérifiez d'abord `qbit-ops status`.** Avec un mauvais mot de passe, vous ne
  voyez que `offline` pendant que qBittorrent finit par bannir votre adresse.

## 📊 Les statistiques de la bibliothèque

`torrents stats` accepte les [filtres](../filtres.md), `--hash` et `--all`.

| Bloc | Mesure |
| --- | --- |
| `library` | Les torrents que vous avez sélectionnés, présents maintenant |
| `instance` | Les compteurs de qBittorrent depuis toujours, torrents supprimés compris |

`instance` ne s'affiche que si vous ne passez ni filtre, ni `--hash`, ni
`--all`. Le ratio de la sélection est le total envoyé divisé par le total
téléchargé. Une valeur absente est laissée de côté, et non comptée comme `0` :
un total Wasted partiel s'écrit `≥ 1.2 GiB (3 without a value)`.

Un long total s'écrit avec `1y` (365 jours) et `1mo` (30 jours).

## 📅 Ce qui a été envoyé et reçu

`report` lit un historique local et ne contacte rien. `--by` regroupe par
`category`, `tag`, `tracker` ou `torrent` ; `--since` fixe le premier jour ;
`--calendar` donne à la place une ligne par jour, sans `--by`. Les filtres de
tracker, de catégorie et de tag restreignent le rapport.

- `qbit-ops tui` enregistre l'historique tant qu'il est ouvert ; cron peut le
  faire [quand la TUI est fermée](#quand-la-tui-est-fermée).
- Un jour sans relevé est `unknown`, jamais zéro ; un jour relevé en partie
  s'affiche `at least`. Le détail jour par jour de chaque torrent est gardé
  31 jours, puis mois par mois.
- Un torrent présent sur deux trackers ou portant deux tags compte dans chacun :
  la somme des lignes peut donc dépasser le total.
- Le fichier est dans `$XDG_STATE_HOME/qbit-ops/history/` (`~/.local/state` par
  défaut), avec un fichier `.journal` : copiez-les ou supprimez-les ensemble.
- `keep_history` (`off`, `3months`, `1year`, `3years`) et
  `history_max_megabytes` (20) se trouvent dans `tui.json`.

### Quand la TUI est fermée

`qbit-ops history record` ajoute un relevé et s'arrête ; il en faut deux pour une
quantité. Pour que cron la lance, sous Linux ou macOS :

```bash
qbit-ops history schedule                 # montre la ligne pour votre crontab
qbit-ops history schedule --no-dry-run    # l'ajoute, une fois confirmée
qbit-ops history unschedule --no-dry-run  # la retire
```

- `--every` accepte 5, 6, 10, 12, 15 (par défaut), 20, 30 ou 60 minutes. Ce
  qu'un torrent envoie entre le dernier relevé et sa suppression n'est pas compté.
- Il n'y a qu'une ligne, et planifier de nouveau la remplace : nommez plusieurs
  instances d'un coup, avec `--instance home,seedbox` ou `all`.
- La ligne est d'abord lancée comme cron la lance, et n'est pas ajoutée si elle
  échoue : cron n'a ni les variables de votre shell ni un coffre déverrouillé. Votre
  mot de passe ne va jamais dans la crontab : il reste dans le fichier qu'écrit
  `qbit-ops init`.
- La ligne n'affiche rien, et cron n'envoie donc aucun mail. Quand des jours
  restent inconnus, relancez la même commande `history schedule --no-dry-run` :
  elle dit pourquoi la ligne échoue.
- L'historique reste sur la machine qui fait les relevés : planifiez-les là où
  vous le lisez. La TUI peut être ouverte en même temps, rien ne compte deux fois.
- Sans cron, `history schedule` affiche la commande à donner à un autre
  planificateur (un timer systemd, le Planificateur de tâches de Windows).

Avec Docker, la ligne va dans la crontab de l'hôte, et l'historique dans un
volume. Le fichier contient `QBIT_HOST`, `QBIT_USER` et `QBIT_PASSWORD`, une
ligne `NOM=valeur` chacun, sans guillemets :

```text
*/15 * * * * /usr/bin/docker run --rm --env-file /path/to/qbit-ops.env -e TZ=Europe/London -v qbit-ops:/data -e XDG_STATE_HOME=/data ghcr.io/lecoqq/qbit-ops:latest history record >/dev/null 2>&1
```

Cron a besoin du chemin complet de `docker` (`command -v docker`), et les jours sont
ceux d'UTC sans `TZ`. `report` et `tui` lisent l'historique avec les mêmes `-v` et
`-e`.

## 👥 Les pairs

`peers` compte les pairs avec qui vos torrents échangent des données en ce
moment, par `country` (par défaut), `client` ou `source`, avec `--by`. Elle
accepte les mêmes filtres que `stats` et lit au plus les 500 torrents actifs les
plus rapides.

- Un pair présent sur trois torrents compte trois fois.
- Aucune adresse ni aucun port de pair n'est gardé. Un nom de client qui n'a
  pas l'air d'en être un compte comme `Unknown` : un nom d'hôte ou une
  adresse IP ne s'affiche donc jamais.

## 🖥️ Dans la TUI

```bash
qbit-ops tui --interval 10
```

`--interval` règle la fréquence du rafraîchissement, à la place de **Refresh
Every** dans les réglages (`,`). La recherche `/`, en direct, trouve un hash dès
1 caractère.

## 🏷️ Les versions

`qbit-ops version` montre les versions de qbit-ops, de Python, de qBittorrent et
de l'API Web. Un serveur injoignable apparaît comme `unavailable`, avec le code
de sortie `0` : `qbit-ops doctor` dit pourquoi.
