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


def make_conn(execute_side_effect=None, db_guild_row: dict | None = None) -> SimpleNamespace:
    conn = SimpleNamespace()
    conn.transaction = MagicMock(return_value=FakeTx(conn))
    conn.execute = AsyncMock(side_effect=execute_side_effect)
    # Caminho do ensure_guild_state: linha da tabela guild (None = servidor
    # realmente novo) e queries de entradas/logs (restauração).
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


# PR 5: NENHUM evento de entrada apaga dados. Servidor com linhas antigas no
# banco (queda não coberta ou saída não rastreada): linhas PRESERVADAS e
# estado reconstruído a partir delas (invertido do "início limpo" do PR #35).
def test_on_guild_join_novo_preserva_linhas_antigas_e_reconstroi_estado():
    conn = make_conn(db_guild_row=guild_row(1))
    bot, guild_states, _pool_release = make_bot(conn)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    # Nenhum DELETE: só leitura (e INSERT se não houvesse linha — aqui há).
    sqls = [c.args[0] for c in conn.execute.await_args_list]
    assert sqls == []
    assert conn.fetchrow.await_args.args[0] == 'SELECT * FROM guild WHERE id=$1'
    # Estado reconstruído com as configurações do banco.
    assert guild_states[1].custom is False
    assert guild_states[1].mobile is True
    assert guild_states[1].timezone == 'America/Sao_Paulo'
    assert guild_states[1].id_notification_role == 55


def test_on_guild_join_novo_insere_linha_com_defaults():
    conn = make_conn(db_guild_row=None)  # servidor realmente novo
    bot, guild_states, _pool_release = make_bot(conn)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    sqls = [c.args[0] for c in conn.execute.await_args_list]
    assert sqls == ['INSERT INTO guild(id)VALUES($1) ON CONFLICT (id) DO NOTHING']
    assert conn.execute.await_args_list[0].args[1] == 1
    # Estado novo, com os defaults do schema.
    assert guild_states[1].custom is True
    assert guild_states[1].id_mvp_channel is None


def test_on_guild_join_repetido_nao_levanta_erro_nem_toca_no_banco():
    conn = make_conn()
    bot, guild_states, _pool_release = make_bot(conn)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))
    total = conn.execute.await_count + conn.fetchrow.await_count

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    assert conn.execute.await_count + conn.fetchrow.await_count == total  # nada novo
    assert 1 in guild_states


def test_on_guild_join_erro_de_banco_mantem_memoria_intacta():
    conn = make_conn(execute_side_effect=Exception('boom'))
    bot, guild_states, pool_release = make_bot(conn)

    with pytest.raises(Exception, match='boom'):
        asyncio.run(on_guild_join(cast(discord.Guild, make_guild(1)), bot))

    assert 1 not in guild_states  # estado só entra depois de todo o trabalho de banco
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
