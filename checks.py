"""Vérifications de droits communes aux commandes."""
import os

import discord
from discord import app_commands


def admin_role() -> str:
    return os.getenv("ADMIN_ROLE", "ArchipelagoAdmin")


def is_admin(user) -> bool:
    return isinstance(user, discord.Member) and any(r.name == admin_role() for r in user.roles)


def archipelago_admin():
    """Réserve une commande aux membres ayant le rôle ADMIN_ROLE."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_admin(interaction.user):
            return True
        raise app_commands.CheckFailure(f"Cette commande est réservée au rôle @{admin_role()}.")
    return app_commands.check(predicate)
