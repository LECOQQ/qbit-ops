---
interface:
  - src/qbit_ops/tui/canvas/
---

# Design

How qbit-ops looks, wherever it has a face: the project site today, the
TUI next. The site takes its colours from this page
(`docs/stylesheets/site.css`), and `tests/test_design_palette.py` keeps
the two equal. The TUI has its own palettes, in
`src/qbit_ops/tui/canvas/palettes.py`.

## Principles

- **One colour, one meaning.** Orange marks what opens or acts, and
  nothing else. A state has its own colour, and never relies on it alone:
  a word or a sign says the same thing.
- **Calm by default.** Few colours, quiet surfaces. What is healthy takes
  no attention.
- **The task before the feature.** A page starts from what someone needs
  to do, then names the command.
- **Preview, then apply.** What you type and what qbit-ops answers never
  look alike.

## Colours

One family. The orange is the one the TUI has always had, at hue 62 in
OKLCH. The greys carry a trace of it. Blue is its complement, at hue 242.

| Role | Dark | Light | Used for |
|---|---|---|---|
| `bg` | `#1b1815` | `#f9f5ee` | the page |
| `panel` | `#25211d` | `#f0eae1` | what you type: commands, search |
| `term` | `#100e0c` | `#1b1815` | what qbit-ops answers |
| `line` | `#3b3530` | `#dcd5ca` | rules and borders |
| `fg` | `#f0ece5` | `#27221d` | text |
| `soft` | `#b2aba3` | `#635951` | labels, menus, comments |
| `accent` | `#faa24b` | `#a04a04` | links, the open page, the focus |
| `string` | `#89c2ed` | `#1b5d88` | quoted values |

For states. The site shows `ok` only, when a command is copied:

| Role | Dark | Light | Used for |
|---|---|---|---|
| `ok` | `#79d28d` | `#27713d` | done, healthy |
| `warning` | `#efd551` | `#756208` | needs a look |
| `error` | `#f66c6d` | `#b32130` | failed, refused |

- Every text colour keeps a contrast of at least 4.5 on `bg` and on
  `panel`, in both schemes.
- `warning` leans to yellow on purpose: an orange one reads as the accent.

## Type

- Montserrat for titles and labels, Inter for text, Fira Code for code.
  All three are served by the site itself, under the SIL Open Font License.
- Labels wear small capitals. So does the title of the home page, and no
  other sentence.
- Text and tables share one size and one width.
- The title of a page is bare. A section title starts with an emoji that
  tells its role, so a page can be scanned: 👀 preview, ✅ apply, 🩺 check,
  🧭 before you start, 📜 from a script, 🧯 when it goes wrong. The home page
  has none.

## Mark

- The mascot appears once, on the home page.
- Below 64 pixels, use its head alone, cut from the same drawing:
  `docs/assets/site-logo.webp`, or `site-favicon.png` for a browser tab.
  Do not redraw it.
