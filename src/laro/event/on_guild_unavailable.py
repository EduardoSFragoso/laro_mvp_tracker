from __future__ import annotations

import logging

import discord

from laro.domain.bot import Bot


log = logging.getLogger(__name__)


async def on_guild_unavailable(guild: discord.Guild, bot: Bot) -> None:
    # Apenas observabilidade: a queda não muda estado em memória nem banco.
    # O servidor recupera o GuildState no on_guild_available (ou na próxima
    # carga do on_ready). IDs de servidor não são dado pessoal.
    log.warning(f'Guild {guild.id} is unavailable.')
