---
title: "Les sept thèmes de la TUI de qbit-ops"
description: "Midnight, Dusk, Aurora, Catppuccin, Ember, Graphite et Paper : choisissez les couleurs de qbit-ops tui d'une seule touche."
lang: fr
translation: THEMES/
---
<!-- translates: docs/THEMES.md 867557979427 -->

# Les thèmes

![La page Overview en sept bandes verticales, un thème par bande.](../assets/tui-themes.webp)

Sept thèmes. Dans chacun, une couleur dit ce que vous envoyez et une autre ce
que vous recevez.

## 🖼️ Les sept

### Midnight

![La page Overview dans le thème Midnight.](../assets/tui-theme-midnight.webp)

Bleu nuit, ambre et bleu glacé. Le thème par défaut, pour un terminal sombre à
toute heure.

### Dusk

![La page Overview dans le thème Dusk.](../assets/tui-theme-dusk.webp)

Prune, corail et lavande. Pour qui aime les violets doux.

### Aurora

![La page Overview dans le thème Aurora.](../assets/tui-theme-aurora.webp)

Vert profond, menthe et violet. Pour qui préfère les verts froids.

### Catppuccin

![La page Overview dans le thème Catppuccin.](../assets/tui-theme-catppuccin.webp)

Les pastels de Catppuccin Mocha. Pour qui l'a déjà partout.

### Ember

![La page Overview dans le thème Ember.](../assets/tui-theme-ember.webp)

Brun chaud, orange et bleu pâle. Pour une pièce peu éclairée, le soir.

### Graphite

![La page Overview dans le thème Graphite.](../assets/tui-theme-graphite.webp)

Des gris neutres, peu de couleur. Pour un écran discret à côté de vos autres
fenêtres.

### Paper

![La page Overview dans le thème Paper.](../assets/tui-theme-paper.webp)

Encre sombre sur blanc chaud. Pour un terminal clair ou une pièce lumineuse.

## 🎨 Changer de thème

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="../assets/tui-theme-switch-poster.webp" aria-label="Le menu des thèmes s'ouvre sur la page Overview et les sept thèmes se suivent.">
  <source src="../assets/tui-theme-switch.mp4" type="video/mp4">
  <a href="../assets/tui-theme-switch.mp4">Enregistrement : les sept thèmes, l'un après l'autre.</a>
</video>

1. Appuyez sur `t`.
2. Déplacez-vous avec `↑` et `↓`. La page change à mesure.
3. `enter` garde le thème, `esc` revient au précédent.

`qbit-ops tui` retient votre choix, dans `tui.json`, à côté de ses autres
réglages. Vous pouvez aussi choisir un thème dans les réglages : touche `,`.

## 🌈 Garder toutes les couleurs par SSH

Par SSH, Ghostty, kitty, Alacritty et foot sont reconnus à leur nom et gardent
toutes leurs couleurs. iTerm2 aussi, sur un serveur qui accepte les variables
`LC_*`, comme le font Debian et Ubuntu. Ailleurs, un thème peut paraître plus
grossier que sur cette page : la connexion ne dit pas quelles couleurs le
terminal affiche, et `qbit-ops tui` s'en tient alors à 256 ou moins.
Dites-le-lui :

```bash
COLORTERM=truecolor qbit-ops tui
```

Pour le garder, ajoutez `export COLORTERM=truecolor` au `~/.bashrc` ou au
`~/.zshrc` du serveur. Ne le faites pas dans `screen` 4, qui n'affiche pas ces
couleurs.
