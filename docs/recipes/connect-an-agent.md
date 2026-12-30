---
title: "Connect Claude, Codex or Cursor to qBittorrent over MCP"
description: "Let an AI agent search your qBittorrent library through the qbit-ops MCP server: the setup for Claude, Codex, Cursor, VS Code and Antigravity CLI."
translation: fr/recettes/brancher-un-agent/
---

# Connect an agent to your library

Ask about your torrents in plain words. The qbit-ops MCP server gives your AI
client a few tools to search your library, and the client starts it on your
machine. [The MCP server](../MCP.md) page lists the tools and says what the
server does today.

![On your machine, the AI client talks to qbit-ops, which talks to qBittorrent. Three tools go from the whole to the detail: library_summary for everything, find_torrents for a few, inspect_torrent for one.](../assets/mcp-flow.svg)

In the client, the server is the `qbit-ops-mcp` command. It calls the
qBittorrent Web API, on the same machine or another. Beside the three tools
of the drawing, `aggregate_stats` adds up what a search matches, and
`explain_torrent` says why a torrent is in its state.

## 📦 Install and check

The server is an extra of the qbit-ops package. Install it with uv or pipx:

```bash
uv tool install "qbit-ops[mcp]"
pipx install "qbit-ops[mcp]"
```

Already installed without the extra? Add `--force` to the same command. Then
connect qbit-ops and check:

```bash
qbit-ops init
qbit-ops status
```

The server reads the same settings as these commands, so do not put your
password or your API key in the client's config. `init` saves the connection
to your user settings, which the server finds wherever the client starts it.
A `.env` with connection settings in the folder the client starts it from
takes precedence over them. A variable exported in your shell, or a `.env` in
another folder, may not reach the server.

## 📍 When a client does not find the command

A client opened from the dock or the start menu may not have the `PATH` of
your terminal. If it cannot start `qbit-ops-mcp`, give the full path as the
command. This prints it, on macOS or Linux:

```bash
command -v qbit-ops-mcp
```

On Windows, in PowerShell:

```powershell
(Get-Command qbit-ops-mcp).Source
```

In a JSON file, write each `\` of a Windows path twice.

## 🤖 Claude Code

```bash
claude mcp add --scope user qbit-ops -- qbit-ops-mcp
```

`--scope user` makes it available in every project, and writes it to
`~/.claude.json`. Check with `claude mcp list`, or `/mcp` in a session.
[Claude Code documentation](https://code.claude.com/docs/en/mcp).

## 💬 Claude Desktop

Open the settings from the Claude menu of the system menu bar, then
**Developer** > **Edit Config**. This opens `claude_desktop_config.json`:

| System | File |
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

If the file already lists other servers, add only the `qbit-ops` entry next to
them. Quit Claude Desktop completely and open it again. To check, use the
**Add files, connectors, and more** button of the message box, then
**Connectors** > **Manage connectors**: select `qbit-ops` to see its tools.
If it is not there, read `mcp-server-qbit-ops.log` in Claude's log folder:
`~/Library/Logs/Claude` on macOS, `%APPDATA%\Claude\logs` on Windows,
`~/.config/Claude/logs` on Linux.
[MCP documentation](https://modelcontextprotocol.io/docs/develop/connect-local-servers).

## 🧠 Codex

```bash
codex mcp add qbit-ops -- qbit-ops-mcp
```

Or write it in `~/.codex/config.toml`:

```toml
[mcp_servers.qbit-ops]
command = "qbit-ops-mcp"
```

Check with `codex mcp list`, or `/mcp` in a session.
[Codex documentation](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

## 🧩 Cursor, now Grok Build

Cursor's desktop app is now the
[Grok Build desktop app](https://forum.cursor.com/t/cursor-is-now-grok-build/179623),
and still reads `mcp.json`: `~/.cursor/mcp.json` for every project,
`.cursor/mcp.json` for one.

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

Open **Customize** in the sidebar, where each server has a switch. In a chat,
the tools appear under **Available Tools**. Errors are in the Output panel,
under **MCP Logs**.
[Grok Build documentation](https://docs.grok.com/build/agents-window/mcp).

## 💻 VS Code

For a chat that uses the **Copilot** harness, run **Chat: Open
Customizations**, then **MCP Servers** > **Add Server** > **Command (stdio)**,
give `qbit-ops-mcp`, and choose **Global** > **Copilot Global**. Or edit
`~/.copilot/mcp-config.json` yourself:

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

Many guides use `.vscode/mcp.json` with a `servers` key: VS Code now points new
Copilot setups to the file above instead. To check, run **MCP: List Servers**,
then ask a question and expand the tool call in the conversation.
[VS Code documentation](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)
and [its page on adding a server](https://code.visualstudio.com/docs/agent-customization/mcp-servers).

## 🚀 Antigravity CLI

Antigravity CLI, the `agy` command, reads the servers of all your projects from
`~/.gemini/config/mcp_config.json`. Add this:

```json
{
  "mcpServers": {
    "qbit-ops": {
      "command": "qbit-ops-mcp"
    }
  }
}
```

Check with `/mcp` in a session: each server is listed with its connection
status and tools.
[Antigravity MCP documentation](https://antigravity.google/docs/mcp/).

## 💎 Gemini CLI

Since 18 June 2026, it no longer serves Google AI Pro, Ultra or free individual
accounts. Gemini Code Assist Standard or Enterprise licences and paid API keys
(Gemini or Gemini Enterprise Agent Platform) keep it
([announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)).
The same block goes in `~/.gemini/settings.json`. To check, run `/mcp` in a
session: `qbit-ops` shows as `CONNECTED`. In an untrusted folder, Gemini CLI
connects no MCP server, so neither `/mcp` nor `gemini mcp list` shows it
connected there: run `gemini trust` first
([documentation](https://geminicli.com/docs/tools/mcp-server/),
[trusted folders](https://geminicli.com/docs/cli/trusted-folders/)).

## ❓ Ask it

The client chooses its calls; these are the ones to expect.

- **"Which torrents of 20 GB or more, seeded for at least 30 days, have a
  ratio of 1 at most? How much is that?"**

    `find_torrents` with `{"size_min": "20GB", "seeded_for": "30d",
    "ratio_max": 1}`, then `aggregate_stats` with the same.

- **"What takes the most space in my films category?"**

    `find_torrents` with `{"category": "films", "sort": "size",
    "descending": true}`.

- **"Why is my ubuntu download stuck?"**

    `find_torrents` with `{"name_contains": "ubuntu"}`, then `explain_torrent`
    on the one you mean.

- **"Which torrents does tracker.example no longer register?"**

    `find_torrents` with `{"tracker": "tracker.example",
    "unregistered": true}`.

## ✋ Changes, with your approval

Changes are off by default. `--allow-changes` turns them on. In a JSON file,
add it to the entry:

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

In Claude Code, run `claude mcp remove qbit-ops` if you added it already, then:

```bash
claude mcp add --scope user qbit-ops -- qbit-ops-mcp --allow-changes
```

The agent prepares a preview, your client asks you the question, and nothing
is sent without a yes. It can pause, start, reannounce, add or remove tags
and set rate limits. It cannot delete, or change a tracker or a category.

**Turn this on only in a client that shows you the question**: the client is
what asks, and it could answer on its own. More on
[the MCP server](../MCP.md) page.

## 🔑 Passkey or tracker changes

Say what changed, in plain words:

- **"My passkey on tracker.example changed."**

    `prepare_tracker_change` with `{"tracker": "tracker.example"}`.

- **"old.example moved to new.example."**

    `prepare_tracker_change` with `{"tracker": "old.example",
    "new_host": "new.example"}`.

The tool takes hosts only, the port included if the address has one, never an
announce URL. It answers how many torrents announce to that host and, when
there is something to change, the `qbit-ops` command to run in your own
terminal. That command shows a preview, `--no-dry-run` applies it, and a
passkey is typed there at a hidden prompt. For a tracker that moved, the new
address in the command is a guess: put the one the tracker gives, keeping
`{passkey}` if it is there. The recipes
[change your passkey](change-passkey.md) and
[follow a tracker that moved](tracker-moved.md) take you through it.

**Never paste a passkey, or an announce URL, into the conversation.**

## 🚧 What was not tried

No client was installed or run for this page. The commands and file locations
come from the documentation linked in each section, read on 25 December 2026.
