##
## SORABOT, 2026
## grok_delegation_view.py
## File description:
## Discord buttons that confirm or cancel a stored Grok delegation proposal.
##

from __future__ import annotations

import asyncio
import logging

import discord

from models.grok_access import is_grok_authorized
from models.grok_proposals import GrokProposal, GrokProposalStore
from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError

logger = logging.getLogger("sorabot.grok")

DISCORD_MESSAGE_LIMIT = 2000
# Limits concurrent gateway deliveries started from Discord buttons.
_DELIVERY_SEMAPHORE = asyncio.Semaphore(2)


def _truncate(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def format_delivery_result(proposal: GrokProposal, result: dict) -> str:
    lines = [
        f"Tâche envoyée à **{proposal.agent_ref}** (`{proposal.agent_id}`).",
        f"Acceptée par la passerelle : {'oui' if result.get('accepted') else 'incertain'}.",
    ]
    if proposal.wait:
        lines.append(f"Agent revenu au repos : {'oui' if result.get('idle') else 'non (délai dépassé)'}.")
        reply = result.get("reply")
        if reply:
            lines.append(f"Réponse :\n{reply}")
    return _truncate("\n".join(lines))


class GrokDelegationView(discord.ui.View):
    """Confirm/Cancel buttons usable once, by the proposal author only."""

    def __init__(self, bot, store: GrokProposalStore, proposal: GrokProposal):
        super().__init__(timeout=store.ttl_seconds)
        self.bot = bot
        self.store = store
        self.proposal = proposal
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.proposal.author_id:
            await interaction.response.send_message(
                "Seul l'auteur de la demande peut confirmer ou annuler cette délégation.",
                ephemeral=True,
            )
            return False
        return True

    def _disable_all(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

    @discord.ui.button(label="Confirmer", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        proposal = self.store.consume(self.proposal.proposal_id, interaction.user.id)
        self._disable_all()
        self.stop()
        if proposal is None:
            await interaction.response.edit_message(view=self)
            await interaction.followup.send("Cette proposition a expiré ou a déjà été traitée.", ephemeral=True)
            return
        if not await is_grok_authorized(self.bot, interaction.user):
            await interaction.response.edit_message(view=self)
            await interaction.followup.send("Vous n'êtes plus autorisé à utiliser Grok Bot.", ephemeral=True)
            return

        await interaction.response.edit_message(view=self)
        client = GrokBotGatewayClient()
        try:
            async with _DELIVERY_SEMAPHORE:
                result = await asyncio.to_thread(
                    client.send_prompt,
                    agent_id=proposal.agent_id,
                    prompt=proposal.prompt,
                    wait=proposal.wait,
                )
        except GrokBotGatewayError as exc:
            await interaction.followup.send(_truncate(f"Échec de l'envoi à Grok Bot : {exc}"))
            return
        except Exception:
            logger.exception("Unexpected error while delivering a Grok delegation")
            await interaction.followup.send("Échec de l'envoi à Grok Bot (détails dans les journaux du serveur).")
            return

        await interaction.followup.send(
            format_delivery_result(proposal, result),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        proposal = self.store.consume(self.proposal.proposal_id, interaction.user.id)
        self._disable_all()
        self.stop()
        await interaction.response.edit_message(view=self)
        if proposal is not None:
            await interaction.followup.send("Délégation annulée. Rien n'a été envoyé.")

    async def on_timeout(self) -> None:
        self.store.discard(self.proposal.proposal_id)
        self._disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
