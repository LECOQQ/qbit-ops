---
title: "Trouver et changer vos torrents dans la TUI de qbit-ops"
description: "La page Torrents de qbit-ops tui cherche, filtre, trie et agit sur de nombreux torrents, et montre ce qui va changer avant de le changer."
lang: fr
translation: tui/torrents/
---
<!-- translates: docs/tui/torrents.md 8277f3038f0f -->

# Torrents

![La page Torrents : une ligne par torrent avec sa taille, son état, son débit, son ratio et ses seeds, et le torrent choisi en dessous.](../../assets/tui-torrents.webp)

Appuyez sur `2` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- Des vues en haut : All, Downloading, Seeding, Stopped, Needs you. **Seeding** montre tous les torrents terminés qui tournent, comme la liste de qBittorrent ; la recherche `state:seeding` laisse de côté ceux qui sont bloqués, qui n'envoient rien. **Needs you** montre ceux pour lesquels `qbit-ops explain torrent` donne l'alerte.
- Une ligne par torrent : nom, taille, état, courbe de débit, ratio, seeds et catégorie.
- En dessous, le torrent sous le curseur : ce qu'il fait, son tracker, son dossier et ses tags.

`enter` ouvre le torrent à côté de la liste : ratio, pairs, dossier, tracker et limites. Le détail donne aussi le nom entier, le début de la réponse du tracker et les octets gâchés. Quand un tracker est en échec, la page [Trackers](trackers.md) cite plus longuement une de ses réponses.

![Un torrent ouvert à côté de la liste : ratio, pairs, dossier, tracker et limites.](../../assets/tui-torrent.webp)

## 🎯 Ce que vous pouvez faire

Cherchez en tapant, ou ouvrez les filtres. Une plage impossible, comme plus de 10 GiB et moins de 1 GiB, est signalée aussitôt. Sélectionnez les torrents voulus, puis mettez en pause, reprenez, réannoncez, changez de catégorie, taguez, bridez ou supprimez. Une fenêtre montre ce qui va changer avant que rien ne change. Vous pouvez aussi y taper une catégorie ou un tag neuf. L'annulation l'enlève des torrents, et son nom reste dans qBittorrent. `u` annule le dernier changement qui peut l'être. Une suppression ne s'annule pas : après elle, `u` propose le changement d'avant.

![La fenêtre de suppression : retirer les torrents seuls, ou avec leurs fichiers, et la place libérée.](../../assets/tui-delete.webp)

La suppression demande ce qui part : les torrents seuls, ou leurs fichiers aussi, avec la place que cela libérerait. Les fichiers qu'un autre torrent utilise sont gardés, sauf si vous choisissez « Delete Shared Files Too » : ce torrent les perd alors. Un fichier qui a un lien dur ailleurs ne libère rien. La fenêtre le compte une fois vos fichiers lus par la page [Space](espace.md). Quand elle ne peut pas le savoir, elle affiche « Hardlinks are not detected. »

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` | Se déplacer |
| `←` `→` | Trier par la colonne suivante |
| `tab` / `shift+tab` | Vue suivante ou précédente |
| `/` | Chercher |
| `f` | Filtres |
| `s` | Trier |
| `enter` | Détails du torrent |
| `space` | Sélectionner |
| `ctrl+a` / `ctrl+d` | Sélectionner tous les torrents affichés, ou aucun |
| `a` | Actions |
| `h` | Copier le hash |
| `r` | Relire le torrent |
| `esc` | Revenir |
| `?` | Toutes les touches |
