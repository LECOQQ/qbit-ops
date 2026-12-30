---
title: "Brancher Claude, Codex ou Cursor sur qBittorrent avec MCP"
description: "Laissez un agent IA chercher dans votre bibliothèque qBittorrent par le serveur MCP de qbit-ops, depuis Claude, Codex, Cursor, VS Code ou Antigravity CLI."
lang: fr
translation: recipes/connect-an-agent/
---

# Brancher un agent sur votre bibliothèque

Interrogez vos torrents avec vos mots. Le serveur MCP de qbit-ops donne à
votre client IA quelques outils pour chercher dans votre bibliothèque, et le
client le lance sur votre machine. La page
[du serveur MCP](../../MCP.md), en anglais, liste les outils et dit ce que fait
le serveur aujourd'hui.

![Sur votre machine, le client IA parle à qbit-ops, qui parle à qBittorrent. Trois outils vont de l'ensemble au détail : library_summary pour tout, find_torrents pour quelques-uns, inspect_torrent pour un.](../../assets/mcp-flow.fr.svg)

Dans le client, le serveur est la commande `qbit-ops-mcp`. Elle appelle
l'API Web de qBittorrent, sur la même machine ou une autre. En plus des trois
outils du schéma, `aggregate_stats` additionne ce qu'une recherche trouve, et
`explain_torrent` dit pourquoi un torrent est dans son état.

## 📦 Installer et vérifier

Le serveur est un extra du paquet qbit-ops. Installez-le avec uv ou pipx&nbsp;:

```bash
uv tool install "qbit-ops[mcp]"
pipx install "qbit-ops[mcp]"
```

Déjà installé sans l'extra&nbsp;? Ajoutez `--force` à la même commande.
Connectez ensuite qbit-ops et vérifiez&nbsp;:

```bash
qbit-ops init
qbit-ops status
```

Le serveur lit les mêmes réglages que ces commandes&nbsp;: ne mettez ni votre
mot de passe ni votre clé d'API dans la configuration du client. `init`
enregistre la connexion dans vos réglages d'utilisateur, que le serveur
retrouve quel que soit l'endroit d'où le client le lance. Un `.env` avec des
réglages de connexion dans le dossier d'où le client le lance passe devant
eux. Une variable exportée dans votre shell, ou un `.env` rangé dans un autre
dossier, peut ne pas parvenir au serveur.

## 📍 Si le client ne trouve pas la commande

Un client ouvert depuis le dock ou le menu Démarrer n'a pas forcément le
`PATH` de votre terminal. S'il n'arrive pas à lancer `qbit-ops-mcp`, donnez
son chemin complet comme commande. Ceci l'affiche, sous macOS ou Linux&nbsp;:

```bash
command -v qbit-ops-mcp
```

Sous Windows, dans PowerShell&nbsp;:

```powershell
(Get-Command qbit-ops-mcp).Source
```

Dans un fichier JSON, doublez chaque `\` d'un chemin Windows.

## 🤖 Claude Code

```bash
claude mcp add --scope user qbit-ops -- qbit-ops-mcp
```

`--scope user` le rend disponible dans tous vos projets, et l'écrit dans
`~/.claude.json`. Vérifiez avec `claude mcp list`, ou `/mcp` dans une session.
[Documentation de Claude Code](https://code.claude.com/docs/en/mcp).

## 💬 Claude Desktop

Ouvrez les réglages depuis le menu Claude de la barre des menus du système,
puis **Developer** > **Edit Config**. Le fichier `claude_desktop_config.json`
s'ouvre&nbsp;:

| Système | Fichier |
|---|---|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

Si le fichier liste déjà d'autres serveurs, ajoutez seulement l'entrée
`qbit-ops` à côté d'eux. Quittez Claude Desktop complètement, puis rouvrez-le.
Pour vérifier, passez par le bouton **Add files, connectors, and more** de la
zone de saisie, puis **Connectors** > **Manage connectors**, et choisissez
`qbit-ops` pour voir ses outils. S'il n'y est pas, lisez
`mcp-server-qbit-ops.log` dans le dossier des journaux de Claude&nbsp;:
`~/Library/Logs/Claude` sous macOS, `%APPDATA%\Claude\logs` sous Windows,
`~/.config/Claude/logs` sous Linux.
[Documentation MCP](https://modelcontextprotocol.io/docs/develop/connect-local-servers).

## 🧠 Codex

```bash
codex mcp add qbit-ops -- qbit-ops-mcp
```

Ou écrivez-le dans `~/.codex/config.toml`&nbsp;:

```toml
[mcp_servers.qbit-ops]
command = "qbit-ops-mcp"
```

Vérifiez avec `codex mcp list`, ou `/mcp` dans une session.
[Documentation de Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

## 🧩 Cursor, devenu Grok Build

L'application de bureau de Cursor est devenue
[Grok Build](https://forum.cursor.com/t/cursor-is-now-grok-build/179623), et
lit toujours `mcp.json`&nbsp;: `~/.cursor/mcp.json` pour tous les projets,
`.cursor/mcp.json` pour un seul.

```json
{
  "mcpServers": {
    "qbit-ops": {
      "type": "stdio",
      "command": "qbit-ops-mcp"
    }
  }
}
```

Ouvrez **Customize** dans la barre latérale, où chaque serveur a son
interrupteur. Dans une conversation, les outils apparaissent sous
**Available Tools**. Les erreurs sont dans le panneau Output, sous
**MCP Logs**.
[Documentation de Grok Build](https://docs.grok.com/build/agents-window/mcp).

## 💻 VS Code

Pour une conversation qui utilise le moteur **Copilot**, lancez **Chat: Open
Customizations**, puis **MCP Servers** > **Add Server** > **Command (stdio)**,
donnez `qbit-ops-mcp`, et choisissez **Global** > **Copilot Global**. Ou
modifiez vous-même `~/.copilot/mcp-config.json`&nbsp;:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "type": "stdio",
      "command": "qbit-ops-mcp",
      "args": [],
      "tools": ["*"]
    }
  }
}
```

Beaucoup de guides utilisent `.vscode/mcp.json` avec une clé `servers`&nbsp;;
VS Code renvoie désormais les nouvelles configurations Copilot vers le
fichier ci-dessus. Pour vérifier, lancez **MCP: List Servers**, puis posez une
question et dépliez l'appel d'outil dans la conversation.
[Documentation de VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)
et [sa page sur l'ajout d'un serveur](https://code.visualstudio.com/docs/agent-customization/mcp-servers).

## 🚀 Antigravity CLI

Antigravity CLI, la commande `agy`, lit les serveurs de tous vos projets dans
`~/.gemini/config/mcp_config.json`. Ajoutez ceci&nbsp;:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

Vérifiez avec `/mcp` dans une session&nbsp;: chaque serveur y figure avec
l'état de sa connexion et ses outils.
[Documentation MCP d'Antigravity](https://antigravity.google/docs/mcp/).

## 💎 Gemini CLI

Depuis le 18 juin 2026, il ne sert plus les comptes Google AI Pro, Ultra ni les
comptes individuels gratuits. Les licences Gemini Code Assist Standard ou
Enterprise et les clés d'API payantes (Gemini ou Gemini Enterprise Agent
Platform) le gardent
([annonce](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)).
Le même bloc va dans `~/.gemini/settings.json`. Pour vérifier, lancez `/mcp`
dans une session&nbsp;: `qbit-ops` y est marqué `CONNECTED`. Dans un dossier
non approuvé, Gemini CLI ne connecte aucun serveur MCP, et ni `/mcp` ni
`gemini mcp list` ne l'y montrent connecté&nbsp;: lancez d'abord `gemini trust`
([documentation](https://geminicli.com/docs/tools/mcp-server/),
[dossiers de confiance](https://geminicli.com/docs/cli/trusted-folders/)).

## ❓ Posez vos questions

Le client choisit ses appels&nbsp;; voici ceux à attendre.

- **«&nbsp;Quels torrents de 20 Go ou plus, partagés depuis au moins 30
  jours, ont un ratio de 1 au plus&nbsp;? Ça fait combien en tout&nbsp;?&nbsp;»**

    `find_torrents` avec `{"size_min": "20GB", "seeded_for": "30d",
    "ratio_max": 1}`, puis `aggregate_stats` avec les mêmes.

- **«&nbsp;Qu'est-ce qui prend le plus de place dans ma catégorie
  films&nbsp;?&nbsp;»**

    `find_torrents` avec `{"category": "films", "sort": "size",
    "descending": true}`.

- **«&nbsp;Pourquoi mon téléchargement d'ubuntu est bloqué&nbsp;?&nbsp;»**

    `find_torrents` avec `{"name_contains": "ubuntu"}`, puis `explain_torrent`
    sur celui que vous visez.

- **«&nbsp;Quels torrents tracker.example n'enregistre plus&nbsp;?&nbsp;»**

    `find_torrents` avec `{"tracker": "tracker.example",
    "unregistered": true}`.

## ✋ Changer, avec votre accord

Les changements sont désactivés par défaut. `--allow-changes` les active. Dans
un fichier JSON, ajoutez-le à l'entrée&nbsp;:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp",
      "args": ["--allow-changes"]
    }
  }
}
```

Dans Claude Code, lancez `claude mcp remove qbit-ops` si vous l'aviez déjà
ajouté, puis&nbsp;:

```bash
claude mcp add --scope user qbit-ops -- qbit-ops-mcp --allow-changes
```

L'agent prépare un aperçu, votre client vous pose la question, et rien ne part
sans un oui. Il peut mettre en pause, reprendre, réannoncer, ajouter ou retirer
des tags et limiter les débits. Il ne peut ni supprimer, ni changer un tracker
ou une catégorie.

**N'activez cela que dans un client qui vous affiche la question**&nbsp;: c'est
lui qui la pose, et il pourrait y répondre seul. Le détail est sur la page
[du serveur MCP](../../MCP.md), en anglais.

## 🔑 Changer de passkey ou de tracker

Dites ce qui a changé, avec vos mots&nbsp;:

- **«&nbsp;Ma passkey sur tracker.example a changé.&nbsp;»**

    `prepare_tracker_change` avec `{"tracker": "tracker.example"}`.

- **«&nbsp;old.example a déménagé vers new.example.&nbsp;»**

    `prepare_tracker_change` avec `{"tracker": "old.example",
    "new_host": "new.example"}`.

L'outil ne prend que des noms d'hôte, port compris si l'adresse en a un,
jamais une URL d'annonce. Il répond combien de torrents annoncent à cet hôte
et, s'il y a quelque chose à changer, la commande `qbit-ops` à taper dans
votre propre terminal. Cette commande montre un aperçu, `--no-dry-run`
l'applique, et la passkey s'y tape à une invite masquée. Pour un tracker
déménagé, la nouvelle adresse de la commande est supposée&nbsp;: mettez celle
que donne le tracker, en gardant `{passkey}` s'il y est. Les recettes
[changer sa passkey](changer-sa-passkey.md) et
[suivre un tracker qui a déménagé](tracker-demenage.md) vous guident.

**Ne collez jamais une passkey, ni une URL d'annonce, dans la conversation.**

## 🚧 Ce qui n'a pas été essayé

Aucun client n'a été installé ni lancé pour cette page. Les commandes et les
emplacements de fichiers viennent de la documentation liée dans chaque
section, lue le 25 décembre 2026.
