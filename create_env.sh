#!/usr/bin/env bash
# Write a starter .env file. Fill in real secrets before running the bot.
# Usage: ./create_env.sh [--force]   (--force overwrites an existing .env)

set -euo pipefail
umask 077

if [ -e .env ] && [ "${1:-}" != "--force" ]; then
    echo "Refusing to overwrite the existing .env (use --force to replace it)." >&2
    exit 1
fi

cat > .env <<'ENV'
# Copy values from .env.example and fill in real secrets. Never commit .env.

ENCRYPTION_KEY=your_fernet_encryption_key_here
TOKEN=your_discord_bot_token_here
OPENROUTER_API_KEY=your_openrouter_api_key_here
# OPENAI_API_KEY=   # used only when OPENROUTER_API_KEY is not set

# Optional GitHub fallback for chat commands when users have not linked a PAT
# GITHUB_TOKEN=your_github_token_here
# GITHUB_REPO_OWNER=your_github_username_or_org_here
# GITHUB_REPO_NAME=your_github_repo_name_here

# Optional legacy channel/role fallbacks (prefer /setup per guild)
# WELCOME_CHANNEL_ID=
# BOT_CHANNEL_ID=
# ROLE_ID=
# BOT_CHAT_CHANNEL_ID=

# Grok Bot access control: comma-separated Discord user IDs allowed to delegate
# tasks and use /grok (the bot application owner is always allowed)
# GROK_ALLOWED_USER_IDS=123456789012345678,234567890123456789

# Grok Bot host gateway (Tailscale / VPN / SSH tunnel only — never public)
# GROKBOT_GATEWAY_URL=http://100.x.x.x:1340
# GROKBOT_GATEWAY_TOKEN=
# SAND_GATEWAY_URL=     # legacy alias of GROKBOT_GATEWAY_URL
# SAND_GATEWAY_TOKEN=   # legacy alias of GROKBOT_GATEWAY_TOKEN

# Remote MCP server for Grok Bot cloud connectors
# MCP_ENABLED=true
# MCP_HOST=127.0.0.1
# MCP_PORT=8765
# MCP_AUTH_TOKEN=       # at least 32 characters: openssl rand -hex 32
# MCP_PUBLIC_URL=https://your-domain.example
# MCP_ALLOWED_ORIGINS=  # comma-separated; defaults to the origin of MCP_PUBLIC_URL

# MCP Discord tools: comma-separated guild IDs (empty = Discord tools disabled)
# MCP_ALLOWED_GUILD_IDS=123456789012345678

# MCP GitHub tools (both required, otherwise GitHub tools are disabled)
# MCP_GITHUB_TOKEN=     # dedicated fine-grained token, minimal permissions
# MCP_GITHUB_REPOS=owner/repo,owner/other-repo
# MCP_GITHUB_BRANCH_PREFIX=   # optional, e.g. grok/
ENV

chmod 600 .env
echo "Starter .env written (permissions 600). Fill in the real values before starting the bot."
