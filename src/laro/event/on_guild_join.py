from __future__ import annotations

import logging

import discord

from laro.domain.bot import Bot
from laro.service import guild_service


log = logging.getLogger(__name__)


async def on_guild_join(guild: discord.Guild, bot: Bot) -> None:
    log.info(f'Joined to {guild.name}.')
    # Nenhum evento de entrada apaga dados (nem resíduos): servidor com
    # histórico antigo no banco recupera as configurações e os rastreios
    # guardados. Só on_guild_remove apaga (saída real, evento confiável).
    # Mesma janela de partida do on_guild_available (ver lá).
    if guild_service.bot_em_partida(bot):
        log.info(f'Guild {guild.id} chegou antes do on_ready; on_ready cuidará do carregamento.')
        return
    await guild_service.ensure_guild_state(bot, guild)
