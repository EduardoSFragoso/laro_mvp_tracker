"""Testes do on_guild_available e on_guild_unavailable (PR 5, Parte A).

Contrato: nenhum evento de entrada/retorno apaga dados. on_guild_available
reconstrói o GuildState via ensure_guild_state (mesmo caminho do join);
on_guild_unavailable é só observabilidade — não mexe em estado nem em banco.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import discord

from laro.domain.bot import Bot
from laro.domain.models import GuildState
from laro.event.on_guild_available import on_guild_available
from laro.event.on_guild_unavailable import on_guild_unavailable


def make_conn(db_guild_row: dict | None = None) -> SimpleNamespace:
    conn = SimpleNamespace()
    conn.execute = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=db_guild_row)
    conn.fetch = AsyncMock(return_value=[])
    return conn


def guild_row(id_guild: int) -> dict:
    return {
        'id': id_guild,
        'custom': False,
        'mobile': True,
        'timezone': 'America/Sao_Paulo',
        'id_mvp_channel': None,
        'id_notification_role': 55,
    }


def make_bot(conn) -> tuple[Bot, dict]:
    guild_states: dict = {}
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            pool_acquire=AsyncMock(return_value=conn),
            pool_release=AsyncMock(),
        ),
    )
    return bot, guild_states


def make_guild(id_guild: int) -> SimpleNamespace:
    return SimpleNamespace(id=id_guild, name=f'G{id_guild}')


# Servidor que volta de indisponibilidade com linha no banco: estado
# reconstruído a partir das configurações guardadas, ZERO DELETE.
def test_on_guild_available_reconstroi_estado_sem_apagar_nada():
    conn = make_conn(db_guild_row=guild_row(1))
    bot, guild_states = make_bot(conn)

    asyncio.run(on_guild_available(cast(discord.Guild, make_guild(1)), bot))

    sqls = [c.args[0] for c in conn.execute.await_args_list]
    assert not any('DELETE' in sql for sql in sqls)
    assert 1 in guild_states
    assert guild_states[1].custom is False
    assert guild_states[1].mobile is True
    assert guild_states[1].id_notification_role == 55


# Servidor que volta sem linha no banco (removido antes do on_guild_remove
# antigo, por exemplo): INSERT com defaults — também sem DELETE nenhum.
def test_on_guild_available_sem_linha_insere_com_defaults_sem_delete():
    conn = make_conn(db_guild_row=None)
    bot, guild_states = make_bot(conn)

    asyncio.run(on_guild_available(cast(discord.Guild, make_guild(1)), bot))

    sqls = [c.args[0] for c in conn.execute.await_args_list]
    assert sqls == ['INSERT INTO guild(id)VALUES($1) ON CONFLICT (id) DO NOTHING']
    assert 1 in guild_states
    assert guild_states[1].custom is True  # default do schema


# Evento repetido de available (servidor já conhecido): zero chamadas ao banco.
def test_on_guild_available_repetido_nao_toca_no_banco():
    conn = make_conn(db_guild_row=guild_row(1))
    bot, guild_states = make_bot(conn)

    asyncio.run(on_guild_available(cast(discord.Guild, make_guild(1)), bot))
    total = conn.execute.await_count + conn.fetchrow.await_count + conn.fetch.await_count

    asyncio.run(on_guild_available(cast(discord.Guild, make_guild(1)), bot))

    assert conn.execute.await_count + conn.fetchrow.await_count + conn.fetch.await_count == total
    assert 1 in guild_states


# on_guild_unavailable é só log: nada em guild_states (mesmos objetos, nada
# removido nem substituído) e nenhuma chamada ao banco.
def test_on_guild_unavailable_nao_muda_estado_nem_banco():
    conn = make_conn()
    bot, guild_states = make_bot(conn)
    estado_1 = GuildState(id_guild=1)
    estado_2 = GuildState(id_guild=2)
    guild_states[1] = estado_1
    guild_states[2] = estado_2
    bot.pool_acquire = AsyncMock(side_effect=AssertionError('não deveria tocar no banco'))  # type: ignore[misc]

    asyncio.run(on_guild_unavailable(cast(discord.Guild, make_guild(1)), bot))

    # Os dois estados continuam no dicionário, como os MESMOS objetos.
    assert guild_states[1] is estado_1
    assert guild_states[2] is estado_2
