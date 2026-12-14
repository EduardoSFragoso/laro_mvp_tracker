from __future__ import annotations

import logging

import discord

from laro.domain.bot import Bot
from laro.service import guild_service


log = logging.getLogger(__name__)


async def on_guild_available(guild: discord.Guild, bot: Bot) -> None:
    # Servidor que volta de indisponibilidade: reconstrói o GuildState a
    # partir do banco, sem apagar nada (mesmo caminho do on_guild_join).
    log.info(f'Guild {guild.name} is available again.')
    await guild_service.ensure_guild_state(bot, guild)
