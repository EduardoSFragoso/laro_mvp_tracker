from __future__ import annotations

import logging

import discord

from laro.domain.bot import Bot
from laro.domain.models import GuildState


log = logging.getLogger(__name__)


async def on_guild_join(guild: discord.Guild, bot: Bot) -> None:
    log.info(f'Joined to {guild.name}.')
    if guild.id in bot.guild_states:
        # Evento repetido ou espúrio: o servidor já tem estado (e linha no
        # banco, criada no load_database ou no primeiro join). Nada a fazer —
        # e principalmente nada a apagar.
        log.info(f'Guild {guild.id} already known; nothing to do.')
        return
    conn = await bot.pool_acquire()
    try:
        # Início limpo: o servidor pode ter ficado no banco de uma saída
        # anterior (linhas de rastreio/settings antigas). Remove as linhas
        # velhas e insere a nova numa ÚNICA transação; o estado em memória
        # só é criado depois do commit (falha de banco => memória intacta).
        async with conn.transaction():
            await conn.execute('DELETE FROM mvp_guild WHERE id_guild=$1', guild.id)
            await conn.execute('DELETE FROM mvp_guild_log WHERE id_guild=$1', guild.id)
            await conn.execute('DELETE FROM guild WHERE id=$1', guild.id)
            await conn.execute('INSERT INTO guild(id)VALUES($1)', guild.id)
        bot.guild_states[guild.id] = GuildState(id_guild=guild.id)
    finally:
        await bot.pool_release(conn)
