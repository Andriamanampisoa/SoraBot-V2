#!/usr/bin/env bash
# Write a starter .env file. Fill in real secrets before running the bot.

cat > .env <<'EOF'
# Copy values from .env.example and fill in real secrets. Never commit .env.

ENCRYPTION_KEY=your_fernet_encryption_key_here
TOKEN=your_discord_bot_token_here
OPENROUTER_API_KEY=your_openrouter_api_key_here

# Optional GitHub fallback when users have not linked a PAT
# GITHUB_TOKEN=your_github_token_here
# GITHUB_REPO_OWNER=your_github_username_or_org_here
# GITHUB_REPO_NAME=your_github_repo_name_here

# Optional legacy channel/role fallbacks (prefer /setup per guild)
# WELCOME_CHANNEL_ID=
# BOT_CHANNEL_ID=
# ROLE_ID=
# BOT_CHAT_CHANNEL_ID=

# Grok Bot host gateway (Tailscale / VPN / SSH tunnel only — never public)
# GROKBOT_GATEWAY_URL=http://100.x.x.x:1340
# GROKBOT_GATEWAY_TOKEN=
# SAND_GATEWAY_TOKEN=

# Remote MCP server for Grok Bot cloud connectors
# MCP_ENABLED=true
# MCP_HOST=127.0.0.1
# MCP_PORT=8765
# MCP_AUTH_TOKEN=
# MCP_PUBLIC_URL=https://your-domain.example
EOF
