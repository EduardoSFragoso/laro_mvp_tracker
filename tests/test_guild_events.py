from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from laro.domain.bot import Bot
from laro.event.on_guild_join import on_guild_join
from laro.event.on_guild_remove import on_guild_remove


class FakeTx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            raise exc
        return False


def make_conn(execute_side_effect=None) -> SimpleNamespace:
    conn = SimpleNamespace()
    conn.transaction = MagicMock(return_value=FakeTx(conn))
    conn.execute = AsyncMock(side_effect=execute_side_effect)
    return conn


def make_bot(conn, guild_state_ids: list[int] | None = None) -> tuple[Bot, dict, AsyncMock]:
    guild_states: dict = {gid: SimpleNamespace(id=gid) for gid in (guild_state_ids or [])}
    pool_release = AsyncMock()
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            pool_acquire=AsyncMock(return_value=conn),
            pool_release=pool_release,
        ),
    )
    return bot, guild_states, pool_release


def make_guild(id_guild: int) -> SimpleNamespace:
    return SimpleNamespace(id=id_guild, name=f'G{id_guild}')


# Join: servidor já em guild_states => zero chamadas ao banco (evento repetido
# ou espúrio não pode apagar nada). Servidor novo: limpeza das linhas antigas
# + INSERT numa ÚNICA transação e estado criado só depois do commit; join
# repetido (agora já conhecido) não levanta erro nem toca no banco.
def test_on_guild_join_servidor_conhecido_nao_toca_no_banco():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn, guild_state_ids=[1])

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    assert conn.execute.await_count == 0
    assert conn.transaction.call_count == 0


def test_on_guild_join_novo_limpa_linhas_antigas_e_insere_numa_transacao():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    calls = conn.execute.await_args_list
    assert len(calls) == 4  # 3 DELETEs + 1 INSERT, todos na mesma transação
    sqls = [c.args[0] for c in calls]
    assert sqls == [
        'DELETE FROM mvp_guild WHERE id_guild=$1',
        'DELETE FROM mvp_guild_log WHERE id_guild=$1',
        'DELETE FROM guild WHERE id=$1',
        'INSERT INTO guild(id)VALUES($1)',
    ]
    assert {c.args[1] for c in calls} == {1}
    assert conn.transaction.call_count == 1
    # Estado em memória criado só depois da transação.
    assert 1 in guild_states


def test_on_guild_join_repetido_nao_levanta_erro_nem_toca_no_banco():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))
    primeira = conn.execute.await_count

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    assert conn.execute.await_count == primeira  # nada novo no banco
    assert 1 in guild_states


def test_on_guild_join_erro_de_banco_mantem_memoria_intacta():
    conn = make_conn(execute_side_effect=Exception('boom'))
    bot, guild_states, pool_release = make_bot(conn)

    with pytest.raises(Exception, match='boom'):
        asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    assert 1 not in guild_states  # estado criado só depois do commit
    pool_release.assert_awaited_once_with(conn)  # conexão devolvida mesmo com erro


# Remove: apaga mvp_guild, mvp_guild_log e guild numa transação e faz pop do guild_state.
def test_on_guild_remove_apaga_tres_tabelas_e_faz_pop():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn, guild_state_ids=[7])

    asyncio.run(on_guild_remove(cast(discord.Guild, make_guild(7)), bot))

    sqls = [call.args[0] for call in conn.execute.await_args_list]
    assert 'DELETE FROM mvp_guild WHERE id_guild=$1' in sqls
    assert 'DELETE FROM mvp_guild_log WHERE id_guild=$1' in sqls
    assert 'DELETE FROM guild WHERE id=$1' in sqls
    # Os três DELETEs miram o mesmo servidor, dentro de UMA transação.
    assert {call.args[1] for call in conn.execute.await_args_list} == {7}
    assert conn.transaction.call_count == 1
    # Estado em memória removido.
    assert 7 not in guild_states


# Remove de um servidor sem estado em memória: sem KeyError, banco ainda é limpo.
def test_on_guild_remove_sem_estado_nao_levanta_keyerror():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn, guild_state_ids=[])

    asyncio.run(on_guild_remove(cast(discord.Guild, make_guild(9)), bot))

    assert len(conn.execute.await_args_list) == 3
    assert 9 not in guild_states


# Se o banco falhar, o estado em memória NÃO é removido (o pop vem depois do commit).
def test_on_guild_remove_erro_de_banco_mantem_estado_em_memoria():
    conn = make_conn(execute_side_effect=Exception('boom'))
    bot, guild_states, pool_release = make_bot(conn, guild_state_ids=[7])

    with pytest.raises(Exception, match='boom'):
        asyncio.run(on_guild_remove(cast(discord.Guild, make_guild(7)), bot))

    assert 7 in guild_states
    pool_release.assert_awaited_once_with(conn)
