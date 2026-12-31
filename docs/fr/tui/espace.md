---
title: "Voir ce qui remplit le disque de qBittorrent dans la TUI"
description: "La page Space de qbit-ops tui dessine chaque torrent à sa taille, trouve les liens durs et dit combien sa suppression libérerait."
lang: fr
translation: tui/space/
---
<!-- translates: docs/tui/space.md e7c9048e41b7 -->

# Space

![La page Space : un onglet par dossier, une case par torrent à sa taille, et en dessous la place libre maintenant et après une suppression.](../../assets/tui-space.webp)

Appuyez sur `4` dans `qbit-ops tui`.

## 👀 Ce que vous voyez

- Un onglet par dossier, avec sa taille. **Whole Disk** vient en premier.
- Une case par torrent, grande comme sa taille. Les plus petits partagent une case.
- La partie pleine d'une case est ce qui est déjà sur le disque.
- La couleur donne l'état : en échec, perdu ou bloqué, en envoi, en réception, au repos ou arrêté. La ligne sous la carte additionne chacun. Une case qui demande votre attention porte aussi un signe : `×` pour en échec, `!` pour perdu ou bloqué.
- En bas à gauche : le torrent sous le curseur, ce qu'il fait, sa taille, son ratio, ses seeds et son âge. Une fois les fichiers lus, s'il a un lien dur.
- En bas à droite : la place libre maintenant, ce qu'une suppression libérerait et ce que vous auriez ensuite.

## 🎯 Ce que vous pouvez faire

Trouvez les gros torrents dont vous n'avez plus besoin. Allez sur une case et lisez ce que sa suppression libérerait. Sélectionnez plusieurs cases pour voir leur total, puis ouvrez les actions pour les supprimer. Vous voyez ce qui va partir avant que rien ne parte.

### Light Up

Appuyez sur `f` pour garder certains torrents allumés et estomper les autres :

- **Not Hardlinked** : aucun de leurs fichiers n'a de lien hors de vos torrents. Les fichiers qui font moins d'un dixième du plus gros, comme les sous-titres, ne comptent pas.
- **Quiet for 90 Days** : aucune activité depuis 90 jours, et pas en téléchargement.

Avec les deux, un torrent doit répondre aux deux. `ctrl+a` sélectionne tous les torrents allumés.

![Page Space avec Light Up : les torrents dont les fichiers n'ont aucun lien dur restent allumés sur la carte.](../../assets/tui-space-light-up.webp)

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="../../assets/tui-space-film-poster.webp" aria-label="Choisir quoi supprimer sur la page Space : allumer les fichiers sans lien dur, puis voir l'aperçu d'une suppression et la place qu'elle libérerait, sans rien supprimer.">
  <source src="../../assets/tui-space-film.mp4" type="video/mp4">
  <a href="../../assets/tui-space-film.mp4">Enregistrement : choisir quoi supprimer sur la page Space.</a>
</video>

### Liens durs

Un lien dur donne un second nom à un fichier, souvent dans votre médiathèque. Supprimer la copie du torrent ne libère alors rien. Pour les trouver, qbit-ops lit vos fichiers sur cet ordinateur : noms, tailles et nombres de liens. Il n'y écrit rien.

### Find the Files

qBittorrent et cet ordinateur peuvent nommer le même disque différemment. Quand aucun de vos fichiers n'est trouvé, Light Up affiche « files not found here ». Quand seuls ceux d'un disque manquent, une ligne sous l'interrupteur affiche « some not found here ». `enter` ouvre alors **Find the Files** : une ligne par disque de qBittorrent, quatre au plus. Tapez où il se trouve sur cet ordinateur :

- qBittorrent tourne ici dans Docker : la partie du volume avant les deux-points. Avec `/mnt/films:/data/films`, tapez `/mnt/films` en face de `/data/films`. Si la ligne va plus loin, ajoutez la suite : `/mnt/films/new` en face de `/data/films/new`. Si elle s'arrête au-dessus de plusieurs volumes, tapez le dossier au-dessus d'eux : `/mnt` en face de `/data` quand il y a aussi `/mnt/series:/data/series`.
- qBittorrent tourne sur un autre ordinateur, un NAS par exemple : le dossier où son disque est monté ici, comme `/Volumes/films` sur un Mac.
- Le disque n'est pas sur cet ordinateur : laissez la ligne vide. Ses torrents restent « unknown ».

Save cherche un de vos torrents dans chaque dossier et garde les dossiers où il en trouve un. Les autres lignes disent que rien n'a été trouvé, ou que le dossier n'a pas répondu. Un dossier déjà dans vos réglages est rempli d'avance : videz sa ligne pour l'en retirer.

Sur un partage réseau, les liens durs peuvent rester « unknown » une fois les fichiers trouvés : macOS compte un seul lien pour chaque fichier d'un partage SMB.

Des dossiers qui ont la même place libre comptent pour un seul disque. S'ils sont séparés sur cet ordinateur, écrivez chacun à la main : voyez [où sont les fichiers](../reference/suppression-et-espace.md#-où-sont-les-fichiers).

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| `↑` `↓` `←` `→` | Aller sur une autre case |
| `tab` / `shift+tab` | Dossier suivant ou précédent |
| `enter` | Ouvrir le dossier. Dans un dossier, ouvrir le torrent dans Torrents |
| `f` | Light Up |
| `space` | Sélectionner la case |
| `ctrl+a` | Sélectionner les torrents allumés |
| `a` | Actions sur la sélection, ou sur la case |
| `esc` | Vider la sélection, puis Light Up, puis revenir à Whole Disk |
| `?` | Toutes les touches |
