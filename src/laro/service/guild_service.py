"""Serviço de ciclo de vida dos servidores (guild) em memória.

Funções compartilhadas por load_database (on_ready), on_guild_join e
on_guild_available: montar o GuildState a partir da linha da tabela `guild`
e restaurar entradas/logs de um servidor que (re)aparece.
"""

from __future__ import annotations

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState
from laro.domain.track_type import TrackType
from laro.service import entry_service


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
