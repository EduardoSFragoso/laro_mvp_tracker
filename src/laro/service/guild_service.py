"""Serviço de ciclo de vida dos servidores (guild) em memória.

Funções compartilhadas por load_database (on_ready), on_guild_join e
on_guild_available: montar o GuildState a partir da linha da tabela `guild`
e restaurar entradas/logs de um servidor que (re)aparece.
"""

from __future__ import annotations

import logging

import discord

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState
from laro.domain.track_type import TrackType
from laro.service import channel_service, entry_service


log = logging.getLogger(__name__)


def aplicar_linha_db(guild_state: GuildState, db_guild) -> None:
    """Copia as settings da linha da tabela `guild` para o GuildState.

    Monta também o ChannelState do canal de MVP configurado. Função pura em
    memória: não toca no banco nem no Discord. Reutilizada por load_database,
    on_guild_join e on_guild_available para que servidor que volta do banco
    recupere exatamente as mesmas configurações.
    """
    guild_state.custom = db_guild['custom']
    guild_state.mobile = db_guild['mobile']
    guild_state.timezone = db_guild['timezone']
    guild_state.id_mvp_channel = db_guild['id_mvp_channel']
    guild_state.id_notification_role = db_guild['id_notification_role']
    if guild_state.id_mvp_channel is not None:
        guild_state.channel_states[guild_state.id_mvp_channel] = ChannelState(
            id_channel=guild_state.id_mvp_channel,
            id_guild=guild_state.id_guild,
            type=TrackType.MVP,
        )


async def restaurar_entradas_e_logs(bot: Bot, guild_state: GuildState, conn) -> None:
    """Restaura entradas e histórico recente dos canais de track do servidor.

    Reaproveita entry_service.load_channel_entries (mesma rotina do restart):
    o servidor que volta de indisponibilidade recupera rastreios e logs sem
    re-pingar janelas já avisadas (notified/id_ping_user restaurados).
    """
    for channel_state in guild_state.channel_states.values():
        await entry_service.load_channel_entries(bot, conn, channel_state)


def bot_em_partida(bot: Bot) -> bool:
    """Verdadeiro durante a janela de partida do discord.py (antes do on_ready).

    _delay_ready (discord/state.py 606-650) despacha guild_available/guild_join
    para cada servidor ANTES do ready — a cada (re)conexão. Na partida fria a
    pool não existe (tracker_ready falso, bot.py 21). Na reconexão, porém,
    tracker_ready ficou True do ciclo anterior (on_ready só o marca False no
    PRÓPRIO início, que ocorre depois do burst) e o event _ready do client
    também não é limpo (client.py 371-372/621): o sinal confiável da janela é
    _connection._ready_state, criado em parse_ready (state.py 658) e apagado
    ao fim de _delay_ready (state.py 641). getattr com defaults mantém os fakes
    dos testes (sem tracker_ready/_connection) se comportando como bot pronto.
    """
    if not getattr(bot, 'tracker_ready', True):
        return True
    connection = getattr(bot, '_connection', None)
    return getattr(connection, '_ready_state', None) is not None


async def ensure_guild_state(bot: Bot, guild: discord.Guild) -> None:
    """Garante que o servidor tenha GuildState e linha no banco — sem apagar NADA.

    Caminho único de entrada/retorno de servidor (on_guild_join e
    on_guild_available). Princípio: nenhum evento de entrada/retorno apaga
    dados; só on_guild_remove apaga (evento confiável de saída real).

    - servidor já em bot.guild_states: só log, zero chamadas ao banco;
    - linha existe na tabela guild (servidor que volta de queda/saída não
      rastreada): NÃO apaga nada; monta o GuildState a partir da linha,
      restaura entradas/logs e inicializa os canais (init_channel tolera
      canal guardado inexistente: retorna cedo, sem exceção);
    - linha não existe (servidor realmente novo): INSERT com defaults do
      schema e GuildState novo.

    Falha de banco: nada muda em memória, o erro propaga e a conexão volta
    ao pool. O estado só entra em bot.guild_states depois de todo o trabalho
    de banco terminar.
    """
    if guild.id in bot.guild_states:
        log.info(f'Guild {guild.id} already known; nothing to do.')
        return
    conn = await bot.pool_acquire()
    try:
        db_guild = await conn.fetchrow('SELECT * FROM guild WHERE id=$1', guild.id)
        guild_state = GuildState(id_guild=guild.id)
        if db_guild is None:
            # ON CONFLICT: join e available simultâneos do mesmo servidor (duas
            # corrotinas correndo antes de o estado entrar em guild_states) não
            # podem levantar duplicate key — só um dos INSERTs vale.
            await conn.execute('INSERT INTO guild(id)VALUES($1) ON CONFLICT (id) DO NOTHING', guild.id)
        else:
            aplicar_linha_db(guild_state, db_guild)
        await restaurar_entradas_e_logs(bot, guild_state, conn)
        # Estado só fica visível depois de todo o trabalho de banco terminar.
        bot.guild_states[guild.id] = guild_state
        for channel_state in guild_state.channel_states.values():
            await channel_service.init_channel(bot, channel_state)
    finally:
        await bot.pool_release(conn)
