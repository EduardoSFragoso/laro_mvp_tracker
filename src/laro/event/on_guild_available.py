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
    # Partida fria (pool None) ou burst de guild_available/guild_join que o
    # _delay_ready despacha ANTES do on_ready (inclusive na reconexão): tocar
    # no banco aqui levanta PoolNotInitializedError (ERROR por servidor no
    # log) ou correria em paralelo com o load_database. on_ready cuida do
    # carregamento de todos os servidores.
    if guild_service.bot_em_partida(bot):
        log.info(f'Guild {guild.id} chegou antes do on_ready; on_ready cuidará do carregamento.')
        return
    await guild_service.ensure_guild_state(bot, guild)
