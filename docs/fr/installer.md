---
title: "Installer qbit-ops avec uv, pipx, Homebrew ou Docker"
description: "Toutes les façons d'installer qbit-ops, la CLI et la TUI pour qBittorrent : Homebrew, uv, pipx, Docker, script ou Windows, puis complétion et mise à jour."
lang: fr
translation: INSTALL/
---
<!-- translates: docs/INSTALL.md 9aa0af36601b -->

# Installer

```bash
brew install LECOQQ/qbit-ops/qbit-ops    # ou l'une des façons ci-dessous
qbit-ops init                            # se connecter à votre qBittorrent
```

Il vous faut un qBittorrent dont la Web UI est activée. uv et pipx demandent
Python 3.12 ou plus récent. Voyez ensuite [Connexion](reference/connexion.md).

## 🍺 Homebrew

```bash
brew install LECOQQ/qbit-ops/qbit-ops
```

La TUI est incluse.

## 🐍 uv

```bash
uv tool install qbit-ops            # la ligne de commande
uv tool install "qbit-ops[tui]"     # avec la TUI
uv tool install "qbit-ops[mcp]"     # avec le serveur MCP, expérimental
```

## 📦 pipx

```bash
pipx install qbit-ops
pipx install "qbit-ops[tui]"
pipx install "qbit-ops[mcp]"
```

## 🐳 Docker

Pour amd64 et arm64 :

```bash
docker run --rm -it \
  -e QBIT_HOST -e QBIT_USER -e QBIT_PASSWORD \
  ghcr.io/lecoqq/qbit-ops:latest status
```

- Remplacez `status` par `tui` pour l'interface en terminal.
- Avec une clé d'API, passez `-e QBIT_HOST -e QBIT_API_KEY`.
- qbit-ops lit les liens durs dans les fichiers eux-mêmes : montez le dossier
  de téléchargement en lecture seule au chemin que qBittorrent lui donne, avec
  `-v /path/on/host:/downloads:ro`
  ([où sont les fichiers](reference/suppression-et-espace.md#-où-sont-les-fichiers)).
- Pour une installation durable, voyez
  [l'exemple Compose](https://github.com/LECOQQ/qbit-ops/blob/main/docs/examples/docker-compose.yml).

L'image de chaque version porte une provenance de construction signée. Vérifiez
qu'elle a été construite depuis ce dépôt, à partir du tag de la version :

```bash
gh attestation verify oci://ghcr.io/lecoqq/qbit-ops:<version> -R LECOQQ/qbit-ops \
  --signer-workflow LECOQQ/qbit-ops/.github/workflows/publish-container.yml \
  --source-ref refs/tags/v<version>
```

Une image plus ancienne porte une branche comme référence : pour elle, retirez
`--source-ref`.

## 📥 Script d'installation

Le script installe [uv](https://docs.astral.sh/uv/), puis qbit-ops : Python
n'est pas nécessaire.

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.11.0/scripts/install.sh | sh # x-release-please-version
```

Pour le contrôler avant de l'exécuter, une somme de contrôle est publiée à
côté :

```bash
curl -LsSf https://raw.githubusercontent.com/LECOQQ/qbit-ops/v0.11.0/scripts/install.sh.sha256 # x-release-please-version
```

## 🪟 Sous Windows

Utilisez [uv](#-uv) ou [pipx](#-pipx), puis dans PowerShell :

```powershell
qbit-ops init
qbit-ops status
```

Le script, Homebrew et les commandes Docker ci-dessus ne fonctionnent pas tels
quels sous Windows. Ces étapes n'ont pas été essayées sur une vraie machine
Windows.

**Protégez votre dossier.** Le fichier de réglages,
`%USERPROFILE%\.config\qbit-ops\.env` (ou sous `XDG_CONFIG_HOME`), contient en
clair votre mot de passe ou votre clé d'API.

- Windows n'a pas de mode `0600`, et qbit-ops ne pose aucune permission sur le
  fichier.
- Avec Python 3.12.4 ou plus récent, un dossier `qbit-ops` créé par qbit-ops est
  réservé à votre utilisateur et aux administrateurs. Un dossier qui existe déjà
  garde ses permissions.
- Il en va de même pour le dossier d'un fichier `backup export --output`, qui
  contient vos passkeys.
- Protégez le dossier, pas le fichier : le fichier est remplacé à chaque
  écriture.

## 🔑 Un mot de passe tiré d'une commande

`QBIT_PASSWORD_COMMAND` : voyez
[Connexion](reference/connexion.md#-un-mot-de-passe-tiré-dune-commande).

## ⌨️ Complétion

```bash
qbit-ops --install-completion
```

Pour bash, zsh, fish et PowerShell. Elle complète les commandes, les options,
les valeurs fixes, ainsi que vos catégories, vos tags et vos hôtes de tracker.

- Vos noms viennent d'un cache dans `~/.cache/qbit-ops/`, rempli au fil de votre
  utilisation et lisible par vous seul (sauf sous Windows).
- **Sous PowerShell**, l'installation lance aussi
  `Set-ExecutionPolicy Unrestricted -Scope CurrentUser`. Vérifiez d'abord que
  vous le voulez.

## ⬆️ Mettre à jour

```bash
brew upgrade qbit-ops
uv tool upgrade qbit-ops      # aussi après le script
pipx upgrade qbit-ops
```

Après le script, `uv tool uninstall qbit-ops` désinstalle qbit-ops. Si vous avez
[planifié l'historique](reference/etat-et-rapports.md#quand-la-tui-est-fermée),
lancez d'abord `qbit-ops history unschedule --no-dry-run` : sa ligne resterait dans
votre crontab.
