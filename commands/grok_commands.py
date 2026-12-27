##
## SORABOT, 2026
## grok_commands.py
## File description:
## Slash commands to manage Grok Bot agent aliases and gateway health.
##

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from models.grok_agent_registry import GrokAgentRegistry
from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError


class GrokBridgeCommands(commands.Cog):
    """Manage Grok Bot bridge aliases and connectivity."""

    grok = app_commands.Group(name="grok", description="Grok Bot multi-agent bridge")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.registry = GrokAgentRegistry()

    @grok.command(name="status", description="Check Grok Bot gateway connectivity")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def grok_status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        client = GrokBotGatewayClient()
        if not client.is_configured():
            await interaction.followup.send(
                "Gateway not configured. Set `GROKBOT_GATEWAY_URL` and "
                "`GROKBOT_GATEWAY_TOKEN` (Tailscale only — never expose :1340 publicly).",
                ephemeral=True,
            )
            return
        try:
            health = client.health()
            agents = client.list_agents()
            aliases = self.registry.list_aliases()
            await interaction.followup.send(
                "Grok Bot gateway reachable.\n"
                f"Health: `{health}`\n"
                f"Live agents: **{len(agents)}**\n"
                f"Registered aliases: **{len(aliases)}**",
                ephemeral=True,
            )
        except GrokBotGatewayError as exc:
            await interaction.followup.send(f"Gateway error: {exc}", ephemeral=True)

    @grok.command(name="agents", description="List registered Grok Bot agent aliases")
    @app_commands.guild_only()
    async def grok_agents(self, interaction: discord.Interaction):
        await interaction.response.send_message(self.registry.format_list()[:1900], ephemeral=True)

    @grok.command(name="set-agent", description="Map an alias to a Grok Bot agent UUID")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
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
        try:
            meta = self.registry.set_alias(alias, agent_id, name=name)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Alias `{alias}` → `{meta['agent_id']}` ({meta.get('name')})",
            ephemeral=True,
        )

    @grok.command(name="remove-agent", description="Remove a Grok Bot agent alias")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(alias="Alias to remove")
    async def grok_remove_agent(self, interaction: discord.Interaction, alias: str):
        removed = self.registry.remove_alias(alias)
        if removed:
            await interaction.response.send_message(f"Alias `{alias}` removed.", ephemeral=True)
        else:
            await interaction.response.send_message(f"Alias `{alias}` not found.", ephemeral=True)

    @grok.command(name="sync", description="Refresh alias display names from the live gateway roster")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def grok_sync(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        client = GrokBotGatewayClient()
        if not client.is_configured():
            await interaction.followup.send("Gateway not configured.", ephemeral=True)
            return
        try:
            updated = self.registry.sync_names_from_gateway(client)
            live = client.list_agents()
            lines = [f"Synced names for **{updated}** alias(es).", "", "Live roster:"]
            for agent in live[:20]:
                agent_id = agent.get("id") or agent.get("agentId") or "?"
                name = agent.get("name") or "(unnamed)"
                lines.append(f"- {name} (`{agent_id}`)")
            if len(live) > 20:
                lines.append(f"... and {len(live) - 20} more")
            await interaction.followup.send("\n".join(lines)[:1900], ephemeral=True)
        except GrokBotGatewayError as exc:
            await interaction.followup.send(f"Gateway error: {exc}", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GrokBridgeCommands(bot))
