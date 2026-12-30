---
title: "CLI et TUI pour changer trackers et passkeys en masse dans qBittorrent"
description: "Un outil de terminal pour votre seedbox ou votre serveur : changez passkeys, trackers et catégories sur tous vos torrents qBittorrent, avec un aperçu d'abord."
lang: fr
template: home.html
translation: .
hide:
  - toc
---

# Modifier des centaines de torrents sans en casser un&nbsp;seul

Un outil pour qBittorrent, deux entrées : une **TUI** pour regarder vivre votre
bibliothèque, et une **ligne de commande** pour l'automatiser. Les deux
montrent exactement ce qu'un changement à vos torrents va toucher avant qu'il ne
touche à quoi que ce soit.

```bash
brew install LECOQQ/qbit-ops/qbit-ops      # Homebrew
uv tool install "qbit-ops[tui]"            # partout avec Python 3.12+
```

[Installer et connecter](installer.md){ .md-button }

<figure class="qo-hero">
  <video class="qo-video" autoplay muted loop playsinline controls preload="metadata" width="1920" height="1290" poster="../assets/tui-globe-poster.webp" aria-label="La page Overview de la TUI : un globe tourne, les pays de vos pairs éclairés, avec les débits d'envoi et de réception et ce qui demande votre attention.">
    <source src="../assets/tui-globe.mp4" type="video/mp4">
    <a href="../assets/tui-overview.webp">La page Overview de la TUI.</a>
  </video>
</figure>

<div class="qo-ways">
  <a href="#regarder-en-direct"><strong>Regarder en direct</strong><span>Votre trafic sur un globe, vos disques en mosaïque, une année de seed, et toutes les actions dans un seul menu.</span><code>qbit-ops tui</code></a>
  <a href="#automatiser"><strong>Automatiser</strong><span>Chaque changement à vos torrents en commande, une sortie JSON, des codes de sortie stables : prêt pour cron, fzf et votre barre d'état.</span><code>qbit-ops --help</code></a>
</div>

## Regarder en direct

La page Overview, ci-dessus, dit où part votre envoi, sur un globe éclairé par
votre trafic, et ce qui vous attend aujourd'hui. Les autres pages sont à une
touche. [Faites le tour](tui/index.md).

/// tab | Torrents

<a href="../assets/tui-torrents.webp" aria-label="Ouvrir la capture de Torrents en grand"><img src="../assets/tui-torrents.webp" width="1920" height="1290" loading="lazy" alt="La page Torrents : une liste avec taille, état et débit, et le torrent sous le curseur."></a>

Une recherche qui propose un nom en cas de faute de frappe, des filtres qui s'additionnent, et toutes les actions dans un seul menu.

///

/// tab | Trackers

<a href="../assets/tui-trackers.webp" aria-label="Ouvrir la capture de Trackers en grand"><img src="../assets/tui-trackers.webp" width="1920" height="1290" loading="lazy" alt="La page Trackers : les trackers, leur état, et combien de torrents dépendent de chacun."></a>

Celui qui vous lâche, et tout ce qui en dépend.

///

/// tab | Space

<a href="../assets/tui-space.webp" aria-label="Ouvrir la capture de Space en grand"><img src="../assets/tui-space.webp" width="1920" height="1290" loading="lazy" alt="La page Space : chaque torrent est un pavé à la mesure de son poids, rangé par dossier et coloré par son état."></a>

Vos disques en mosaïque : ce qui envoie, ce qui échoue, ce qui dort.

///

/// tab | Sans lien dur

<a href="../assets/tui-space-light-up.webp" aria-label="Ouvrir la capture de Space filtrée en grand"><img src="../assets/tui-space-light-up.webp" width="1920" height="1290" loading="lazy" alt="La page Space avec un filtre : seuls les torrents sans lien dur ailleurs sont éclairés, avec la place qu'ils prennent."></a>

Éclairez ce que rien d'autre n'utilise, sélectionnez-le, et voyez la place que sa suppression rendrait.

///

/// tab | History

<a href="../assets/tui-history.webp" aria-label="Ouvrir la capture de History en grand"><img src="../assets/tui-history.webp" width="1920" height="1290" loading="lazy" alt="La page History : un calendrier de ce qui a été envoyé chaque jour, et les derniers changements et problèmes en dessous."></a>

Une année de seed, jour après jour, et ce qui s'est passé chaque jour.

///

/// tab | Tous ensemble

<a href="../assets/tui-all-together.webp" aria-label="Ouvrir la capture de All Together en grand"><img src="../assets/tui-all-together.webp" width="1920" height="1290" loading="lazy" alt="La page Overview de toutes les instances à la fois, avec un globe de leurs pairs."></a>

Plusieurs qBittorrent, un seul écran. On passe de l'un à l'autre avec la lettre o.

///

Elle s'ouvre dès 80 colonnes sur 24 lignes.

## Sept thèmes, une touche

Appuyez sur `t` pour les essayer sur la page ouverte.
[En choisir un](themes.md).

/// tab | Les sept

<a href="../assets/tui-themes.webp" aria-label="Ouvrir la capture des sept thèmes en grand"><img src="../assets/tui-themes.webp" width="1920" height="1290" loading="lazy" alt="La page Overview partagée entre les sept thèmes."></a>

///

/// tab | Midnight

<a href="../assets/tui-theme-midnight.webp" aria-label="Ouvrir la capture de Midnight en grand"><img src="../assets/tui-theme-midnight.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Midnight."></a>

///

/// tab | Dusk

<a href="../assets/tui-theme-dusk.webp" aria-label="Ouvrir la capture de Dusk en grand"><img src="../assets/tui-theme-dusk.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Dusk."></a>

///

/// tab | Aurora

<a href="../assets/tui-theme-aurora.webp" aria-label="Ouvrir la capture d'Aurora en grand"><img src="../assets/tui-theme-aurora.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Aurora."></a>

///

/// tab | Catppuccin

<a href="../assets/tui-theme-catppuccin.webp" aria-label="Ouvrir la capture de Catppuccin en grand"><img src="../assets/tui-theme-catppuccin.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Catppuccin."></a>

///

/// tab | Ember

<a href="../assets/tui-theme-ember.webp" aria-label="Ouvrir la capture d'Ember en grand"><img src="../assets/tui-theme-ember.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Ember."></a>

///

/// tab | Graphite

<a href="../assets/tui-theme-graphite.webp" aria-label="Ouvrir la capture de Graphite en grand"><img src="../assets/tui-theme-graphite.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Graphite."></a>

///

/// tab | Paper

<a href="../assets/tui-theme-paper.webp" aria-label="Ouvrir la capture de Paper en grand"><img src="../assets/tui-theme-paper.webp" width="1920" height="1290" loading="lazy" alt="La page Overview dans le thème Paper."></a>

///

## Automatiser

Chaque changement que la TUI fait à vos torrents, une commande le fait aussi,
avec du JSON pour vos scripts et des
[codes de sortie](erreurs-et-codes-de-sortie.md) fiables. Ici, une passkey qui a
fuité est remplacée sur dix torrents : un aperçu, puis le changement.

<video class="qo-video" controls muted playsinline preload="metadata" width="1920" height="1290" poster="../assets/cli-passkey.webp" aria-label="Enregistrement d'un terminal : les deux passkeys tapées à des invites cachées, un aperçu de 10 torrents à changer, puis la même commande appliquée et confirmée.">
  <source src="../assets/cli-passkey.mp4" type="video/mp4">
  <a href="../assets/cli-passkey.mp4">Enregistrement : une passkey remplacée sur 10 torrents, en aperçu puis appliquée.</a>
</video>

- **Chaque nuit, depuis cron.** Mettez en pause ce qu'aucun tracker ne porte plus.

    ```bash
    qbit-ops torrents pause \
      --tracker-health critical --no-dry-run
    ```

- **À la main, avec fzf.** Puis regardez ce que le changement donnerait.

    ```sh
    qbit-ops torrents list --format lines \
      | fzf --multi \
      | qbit-ops torrents pause \
          --hashes-from -
    ```

- **Ce que rien n'utilise plus.** Aucun lien dur ailleurs, calme depuis 90 jours.

    ```bash
    qbit-ops torrents list \
      --not-hardlinked --inactive-for 90d
    ```

- **Dans votre barre d'état.** Une ligne pour tmux, waybar ou SwiftBar.

    ```bash
    qbit-ops status --format bar
    ```

    ```text
    ↓ 0 B/s ↑ 2.0 MiB/s, active 3, errors 0
    ```

## Des filtres qui s'additionnent

Dites exactement de quels torrents il s'agit, regardez la liste, puis donnez les
mêmes mots au changement. Il y en a plus de quarante ; dans la TUI, appuyez sur
`f`.

```bash
qbit-ops torrents list \
  --category films --category series \
  --ratio-min 2 --exclude-tag keep

qbit-ops torrents delete \
  --category films --category series \
  --ratio-min 2 --exclude-tag keep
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

[Tous les filtres, avec des exemples](filtres.md).

## Que voulez-vous faire ?

- **Trackers**
    - [Changer sa passkey partout](recettes/changer-sa-passkey.md) `trackers replace-passkey`
    - [Suivre un tracker qui a déménagé](recettes/tracker-demenage.md) `trackers replace`
    - [Savoir pourquoi des torrents sont bloqués](recettes/torrents-bloques.md) `explain torrent`
- **Place**
    - [Libérer de la place, sans toucher à ce qui doit encore seeder](recettes/liberer-de-la-place.md) `torrents delete`
    - [Garder les torrents rares, retirer les très partagés](recettes/liberer-de-la-place.md#-ou-choisir-selon-lessaim) `--seeds-min`
    - [Retirer les torrents qu'un tracker a supprimés](recettes/torrents-bloques.md#retire-par-le-tracker) `--unregistered`
- **Torrents**
    - [Ajouter un lien magnet depuis le terminal](recettes/ajouter-un-magnet.md) `torrents add`
    - [Renommer une catégorie, taguer par tracker](recettes/categories-et-tags.md) `torrents category`
    - [Ralentir une catégorie ou un tracker](recettes/limiter-la-vitesse.md) `torrents throttle`
    - [Changer de machine, ou passer à Docker](recettes/changer-de-machine.md) `torrents import`
    - [Remettre catégories, tags et trackers](reference/sauvegarde-et-restauration.md) `backup restore`
- **Automatisation**
    - [Mettre en pause ou relancer depuis un lanceur](recettes/lanceurs.md)
    - [Voir l'état dans la barre de menus de macOS](recettes/lanceurs.md#-la-barre-de-menus-de-macos-avec-xbar-ou-swiftbar)
    - [Interroger ses torrents depuis un client IA](recettes/brancher-un-agent.md)
    - [Laisser un agent changer seulement ce que vous approuvez](mcp.md)

## Voir avant de changer

Votre tracker a déménagé, et trois cents torrents ne sont pas au courant.

```bash
qbit-ops trackers replace \
  --source old.example --target \
  "https://new.example/announce/{passkey}"
```

```text
scanned            2418
matched            2418
matched source     312
already had target 4
would modify       312
would replace URLs 308
would remove URLs  4
status             PREVIEW (dry-run)
```

Rien n'a encore changé. La même commande avec `--no-dry-run` l'applique.

## Aller plus loin

[Toutes les commandes](commandes.md) ·
[Codes de sortie, pour les scripts](erreurs-et-codes-de-sortie.md) ·
[Versions de qBittorrent testées, en anglais](../COMPATIBILITY.md) ·
[Serveur MCP](mcp.md)
