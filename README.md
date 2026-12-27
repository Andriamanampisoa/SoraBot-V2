# SoraBot-V2

SoraBot-V2 is intended to serve as a Discord entry point to an AI agent ecosystem (MCP server) and automated workflows. It provides an interactive per-server setup assistant, token management utilities, and modular command handlers while acting as a conversational gateway to backend agents and integrations.

## Main features

- Interactive server configuration assistant (`/setup`) with Discord selectors for channels and roles
- Fine-grained `config` commands to view, set, remove, and reset server settings
- Token management utilities for secure storage and access control of tokens
- Conversation memory support to persist lightweight session state per forum post
- Modular command structure to make adding or updating commands straightforward
- Bidirectional **Grok Bot** bridge: remote MCP tools for Grok → SoraBot, Tailscale gateway for SoraBot → Grok agents

## Primary commands (examples)

The bot exposes several slash commands and helper commands. Main commands include:

- `/setup` — open the interactive configuration assistant
- `/config show` — display the server's current configuration
- `/config set-welcome-channel` — set the welcome channel
- `/config set-bot-chat-channel` — set the bot chat forum (each post is a separate conversation)
- `/config set-startup-channel` — set the startup announcement channel
- `/config set-welcome-role` — set the welcome role
- `/config remove` — remove a specific configuration key
- `/config reset` — reset the server configuration to defaults
- `/link-github` / `/unlink-github` / `/my-tokens` — user GitHub token management
- `/grok status` — check Grok Bot gateway connectivity (Tailscale)
- `/grok agents` — list registered Grok agent aliases
- `/grok set-agent` — map an alias (e.g. `engineering`) to a Grok agent UUID (verified on the gateway)
- `/grok remove-agent` / `/grok sync` — maintain the alias registry
- All `/grok` commands are restricted to the bot owner and `GROK_ALLOWED_USER_IDS`
- `/delete` / `/purge` / `/version` — moderation and info utilities

Note: The exact command names and options are implemented in the `commands/` directory and may be extended.

## Quick start

Prerequisites:

- Python 3.10+ (or compatible)
- A Discord bot token and appropriate bot permissions
- An `ENCRYPTION_KEY` environment variable for secure storage

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

Run locally (recommended: use a `.env` file)

Create a `.env` file in the project root and add your secret values:

```env
# .env (keep this file secret and add it to .gitignore)
ENCRYPTION_KEY=your-encryption-key
TOKEN=your-discord-bot-token
OPENROUTER_API_KEY=your-openrouter-key

# Grok Bot access (bot owner is always allowed)
# GROK_ALLOWED_USER_IDS=123456789012345678

# Grok Bot bridge (Tailscale — never expose :1340 publicly)
# GROKBOT_GATEWAY_URL=http://100.x.x.x:1340
# GROKBOT_GATEWAY_TOKEN=from-host-gateway.json

# Remote MCP for Grok Bot cloud connectors (nginx → 127.0.0.1:8765)
# MCP_ENABLED=true
# MCP_HOST=127.0.0.1
# MCP_PORT=8765
# MCP_AUTH_TOKEN=at-least-32-chars   # openssl rand -hex 32
# MCP_PUBLIC_URL=https://your-domain.example
# MCP_ALLOWED_GUILD_IDS=123456789012345678
# MCP_GITHUB_TOKEN=dedicated-fine-grained-token
# MCP_GITHUB_REPOS=owner/repo
```

Recommended run (using `python-dotenv`):

```bash
python -m pip install python-dotenv
python -m dotenv run -- python main.py
```

Alternative (POSIX shells):

```bash
# load variables from .env into the environment for this session
export $(grep -v '^#' .env | xargs)
python main.py
```

See `.env.example` for the full variable list. `create_env.sh` writes a starter `.env` file
(permissions `600`; it refuses to overwrite an existing `.env` unless you pass `--force`).

## Grok Bot multi-agent bridge

SoraBot can work with [Grok Bot](https://docs.x.ai/grok-bot/overview) in both directions.

### Grok Bot → SoraBot (MCP)

1. Set `MCP_ENABLED=true`, `MCP_AUTH_TOKEN` (at least 32 characters), and optionally `MCP_PUBLIC_URL`.
   Discord tools only act on `MCP_ALLOWED_GUILD_IDS`; GitHub tools need `MCP_GITHUB_TOKEN`
   and the `MCP_GITHUB_REPOS` allowlist. Without them, those tools are disabled.
2. Reverse-proxy HTTPS `/mcp` to `http://127.0.0.1:8765/mcp` (see `docs/nginx-mcp.conf.example`).
3. In Grok Bot, add the connector:  
   `Add this MCP server: https://your-domain.example/mcp`  
   with header `Authorization: Bearer <MCP_AUTH_TOKEN>`.
4. Tools available: `list_guilds`, `list_voice_channels`, `create_scheduled_event`, `send_forum_message`, `github_list_open_prs`, `github_create_branch`, `list_grok_agents`, `delegate_to_grok_agent` (registered agents only).

### SoraBot → Grok Bot (gateway via Tailscale)

The Grok Bot desktop host exposes an **undocumented** local gateway (typically port `1340`). Do **not** put it on the public internet.

1. Install Tailscale on the Grok Bot machine and on the VPS.
2. Copy the token from the host `gateway.json` into `GROKBOT_GATEWAY_TOKEN`.
3. Set `GROKBOT_GATEWAY_URL=http://<tailscale-hostname-or-ip>:1340`.
4. Register aliases: `/grok sync` then `/grok set-agent alias:<name> agent_id:<uuid>`.
5. In the bot-chat forum, an authorized user writes *« demande à mon agent engineering de … »* → SoraBot replies with a **Délégation Grok proposée** and **Confirmer / Annuler** buttons. Only the author can click them, once, within 10 minutes; nothing is sent before the click.

Caveat: the gateway API can change after Grok Bot updates.

## Configuration overview

- Server configuration is managed per-guild via the interactive `/setup` flow or the `config` subcommands. Settings are selected using Discord channel/role selectors when possible.
- Configuration is persisted to a local SQLite database located in the `data/` directory.
- Sensitive values are encrypted using the `ENCRYPTION_KEY` environment variable. Keep this key secret and rotate it if compromised.

## Token and data management

- The project includes tools to store and manage user tokens (`user_tokens/`) and conversation memory (`conversation_memory/`).
- Tokens are encrypted on disk and should never be committed to source control.
- Conversation memory is stored as JSON files for lightweight persistence between sessions.

## Extending and developing

- Commands are located in the `commands/` folder — add new command modules following the existing patterns.
- Core logic is organized under `models/` and `models/chat_agent.py` for agent interactions.
- Use the existing code style and follow the commit guidelines in `CONTRIBUTING.MD` when contributing.

## Basic troubleshooting

- If the bot doesn't start, verify `ENCRYPTION_KEY` and `TOKEN` are set and valid.
- Check `requirements.txt` to ensure all dependencies are installed.
- Inspect the `data/` and `user_tokens/` folders for permission or encryption issues.

## Contributing and license

- Follow the branching and commit message guidelines in `CONTRIBUTING.MD`.
- Token storage details are documented in `docs/token-management.md`.
- This repository is licensed under the terms found in `LICENSE`.

---
