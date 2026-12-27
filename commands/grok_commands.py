##
## SORABOT, 2026
## grok_commands.py
## File description:
## Slash commands to manage Grok Bot agent aliases and gateway health.
##

from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from models.grok_access import is_grok_authorized
from models.grok_agent_registry import GrokAgentRegistry, GrokRegistryError
from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError

DISCORD_MESSAGE_LIMIT = 2000
logger = logging.getLogger("sorabot.grok")


def _truncate(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def grok_authorized_only():
    """Restrict a command to the bot owner and users listed in GROK_ALLOWED_USER_IDS."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if await is_grok_authorized(interaction.client, interaction.user):
            return True
        raise app_commands.CheckFailure("grok_not_authorized")

    return app_commands.check(predicate)


class GrokBridgeCommands(commands.Cog):
    """Manage Grok Bot bridge aliases and connectivity."""

    grok = app_commands.Group(name="grok", description="Grok Bot multi-agent bridge")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.registry = GrokAgentRegistry()

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            message = "Cette commande est réservée aux personnes autorisées par le propriétaire du bot."
        else:
            message = "La commande a échoué (détails dans les journaux du serveur)."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
        if not isinstance(error, app_commands.CheckFailure):
            logger.error("/grok command failed", exc_info=error)

    @grok.command(name="status", description="Check Grok Bot gateway connectivity")
    @app_commands.guild_only()
    @grok_authorized_only()
    async def grok_status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        client = GrokBotGatewayClient()
        if not client.is_configured():
            await interaction.followup.send(
                client.url_error
                or "Gateway not configured. Set `GROKBOT_GATEWAY_URL` and "
                "`GROKBOT_GATEWAY_TOKEN` (Tailscale only — never expose :1340 publicly).",
                ephemeral=True,
            )
            return
        try:
            health = await asyncio.to_thread(client.health)
            agents = await asyncio.to_thread(client.list_agents)
            aliases = await asyncio.to_thread(self.registry.list_aliases)
        except (GrokBotGatewayError, GrokRegistryError) as exc:
            await interaction.followup.send(_truncate(f"Error: {exc}"), ephemeral=True)
            return
        health_text = str(health)[:300]
        await interaction.followup.send(
            _truncate(
                "Grok Bot gateway reachable.\n"
                f"Health: `{health_text}`\n"
                f"Live agents: **{len(agents)}**\n"
                f"Registered aliases: **{len(aliases)}**"
            ),
            ephemeral=True,
        )

    @grok.command(name="agents", description="List registered Grok Bot agent aliases")
    @app_commands.guild_only()
    @grok_authorized_only()
    async def grok_agents(self, interaction: discord.Interaction):
        try:
            text = await asyncio.to_thread(self.registry.format_list)
        except GrokRegistryError as exc:
            text = f"Error: {exc}"
        await interaction.response.send_message(_truncate(text), ephemeral=True)

    @grok.command(name="set-agent", description="Map an alias to a Grok Bot agent UUID")
    @app_commands.guild_only()
    @grok_authorized_only()
    @app_commands.describe(
        alias="Friendly name used in Discord chat (e.g. engineering)",
        agent_id="Grok Bot agent UUID from the live roster",
        name="Optional display name",
    )
    async def grok_set_agent(
        self,
        interaction: discord.Interaction,
        alias: str,
        agent_id: str,
        name: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True)
        client = GrokBotGatewayClient()
        if not client.is_configured():
            await interaction.followup.send(
                "Gateway not configured: the agent cannot be verified, alias not saved.",
                ephemeral=True,
            )
            return
        try:
            exists = await asyncio.to_thread(client.agent_exists, agent_id)
        except GrokBotGatewayError as exc:
            await interaction.followup.send(
                _truncate(f"Cannot verify the agent ({exc}); alias not saved."),
                ephemeral=True,
            )
            return
        if not exists:
            await interaction.followup.send(
                f"Agent `{agent_id[:80]}` not found in the live roster; alias not saved.",
                ephemeral=True,
            )
            return
        try:
            meta = await asyncio.to_thread(self.registry.set_alias, alias, agent_id, name=name)
        except (ValueError, GrokRegistryError) as exc:
            await interaction.followup.send(_truncate(str(exc)), ephemeral=True)
            return
        await interaction.followup.send(
            _truncate(f"Alias `{alias}` → `{meta['agent_id']}` ({meta.get('name')})"),
            ephemeral=True,
        )

    @grok.command(name="remove-agent", description="Remove a Grok Bot agent alias")
    @app_commands.guild_only()
    @grok_authorized_only()
    @app_commands.describe(alias="Alias to remove")
    async def grok_remove_agent(self, interaction: discord.Interaction, alias: str):
        try:
            removed = await asyncio.to_thread(self.registry.remove_alias, alias)
        except GrokRegistryError as exc:
            await interaction.response.send_message(_truncate(f"Error: {exc}"), ephemeral=True)
            return
        text = f"Alias `{alias}` removed." if removed else f"Alias `{alias}` not found."
        await interaction.response.send_message(_truncate(text), ephemeral=True)

    @grok.command(name="sync", description="Refresh alias display names from the live gateway roster")
    @app_commands.guild_only()
    @grok_authorized_only()
    async def grok_sync(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        client = GrokBotGatewayClient()
        if not client.is_configured():
            await interaction.followup.send("Gateway not configured.", ephemeral=True)
            return
        try:
            updated = await asyncio.to_thread(self.registry.sync_names_from_gateway, client)
            live = await asyncio.to_thread(client.list_agents)
        except (GrokBotGatewayError, GrokRegistryError) as exc:
            await interaction.followup.send(_truncate(f"Error: {exc}"), ephemeral=True)
            return
        lines = [f"Synced names for **{updated}** alias(es).", "", "Live roster:"]
        for agent in live[:20]:
            agent_id = agent.get("id") or agent.get("agentId") or "?"
            agent_name = str(agent.get("name") or "(unnamed)")[:80]
            lines.append(f"- {agent_name} (`{agent_id}`)")
        if len(live) > 20:
            lines.append(f"... and {len(live) - 20} more")
        await interaction.followup.send(_truncate("\n".join(lines)), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GrokBridgeCommands(bot))
