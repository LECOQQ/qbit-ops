---
title: "The seven themes of the qbit-ops TUI"
description: "Midnight, Dusk, Aurora, Catppuccin, Ember, Graphite and Paper: pick the colours of qbit-ops tui with one key."
translation: fr/themes/
---

# Themes

![The Overview page in seven vertical bands, one theme per band.](assets/tui-themes.webp)

Seven themes. In each, one colour is for what you send and another for what
you receive.

## 🖼️ The seven

### Midnight

![The Overview page in the Midnight theme.](assets/tui-theme-midnight.webp)

Deep blue, amber and ice. The default, for a dark terminal at any hour.

### Dusk

![The Overview page in the Dusk theme.](assets/tui-theme-dusk.webp)

Plum, coral and lavender. For those who like soft purples.

### Aurora

![The Overview page in the Aurora theme.](assets/tui-theme-aurora.webp)

Dark green, mint and violet. For those who want cool greens.

### Catppuccin

![The Overview page in the Catppuccin theme.](assets/tui-theme-catppuccin.webp)

The pastels of Catppuccin Mocha. For those who have it everywhere already.

### Ember

![The Overview page in the Ember theme.](assets/tui-theme-ember.webp)

Warm brown, orange and pale blue. For a dim room in the evening.

### Graphite

![The Overview page in the Graphite theme.](assets/tui-theme-graphite.webp)

Neutral greys, with little colour. For a quiet screen beside your other
windows.

### Paper

![The Overview page in the Paper theme.](assets/tui-theme-paper.webp)

Dark ink on warm white. For a light terminal or a bright room.

## 🎨 Change the theme

<video controls muted loop playsinline preload="metadata" width="1920" height="1290" style="max-width:100%;height:auto" poster="assets/tui-theme-switch-poster.webp" aria-label="The theme menu opens on the Overview page and the seven themes follow one another.">
  <source src="assets/tui-theme-switch.mp4" type="video/mp4">
  <a href="assets/tui-theme-switch.mp4">Recording: the seven themes, one after the other.</a>
</video>

1. Press `t`.
2. Move with `↑` and `↓`. The page changes as you move.
3. Press `enter` to keep the theme, or `esc` to go back to the previous one.

`qbit-ops tui` remembers your choice, in `tui.json` beside its other settings.
You can also choose a theme in the settings: press `,`.

## 🌈 Keep every colour over SSH

Over SSH, Ghostty, kitty, Alacritty and foot are known by their name, and keep
every colour. So does iTerm2, on a server that accepts the `LC_*` variables, as
Debian and Ubuntu do. Elsewhere, a theme can look rougher than on this page: the
connection does not say which colours the terminal shows, and `qbit-ops tui`
then keeps to 256 or fewer. Say it yourself:

```bash
COLORTERM=truecolor qbit-ops tui
```

To keep it, add `export COLORTERM=truecolor` to the `~/.bashrc` or `~/.zshrc`
of the server. Leave it out inside `screen` 4, which does not show these
colours.
