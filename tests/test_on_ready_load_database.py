from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from laro.domain.bot import Bot
from laro.event.on_ready import load_database
from laro.service import channel_service, entry_service


class FakeTx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.conn.committed.extend(self.conn.pending)
        else:
            raise exc  # transação abortada: nada é "commitado" no registro do fake
        return False


class FakeConn:
    """Substituto do conn do asyncpg que registra os SQLs executados."""

    def __init__(self, guild_rows: list, execute_side_effect=None):
        self.guild_rows = guild_rows
        self.execute_side_effect = execute_side_effect
        self.executes: list[tuple[str, tuple]] = []  # todos os execute chamados
        self.pending: list[tuple[str, tuple]] = []  # executes da transação atual
        self.committed: list[tuple[str, tuple]] = []  # executes que sobreviveram a uma transação
        self.transactions = 0

    async def fetch(self, sql: str, *args):
        if 'pg_catalog.pg_tables' in sql:
            return [SimpleNamespace(tablename='mvp')]
        if 'FROM guild' in sql:
            return self.guild_rows
        if 'FROM mvp_alias' in sql:
            return []
        if 'FROM mvp' in sql:
            return []
        raise AssertionError(f'fetch inesperado: {sql}')

    def transaction(self):
        self.transactions += 1
        return FakeTx(self)

    async def execute(self, sql: str, *args):
        if self.execute_side_effect is not None:
            raise self.execute_side_effect
        registro = (sql, args)
        self.executes.append(registro)
        if self.pending is not None:
            self.pending.append(registro)


def make_bot(guild_ids: list[int]) -> tuple[Bot, AsyncMock, AsyncMock]:
    conn = FakeConn([])
    pool_acquire = AsyncMock(return_value=conn)
    pool_release = AsyncMock()
    bot = cast(
        Bot,
        SimpleNamespace(
            guilds=[SimpleNamespace(id=i, name=f'G{i}') for i in guild_ids],
            guild_states={},
            mvp_list=[],
            pool_acquire=pool_acquire,
            pool_release=pool_release,
        ),
    )
    return bot, pool_acquire, pool_release


def guild_row(id_guild: int, id_mvp_channel: int | None = None) -> dict:
    # dict (e não SimpleNamespace): o código acessa os campos como Records do asyncpg.
    return {
        'id': id_guild,
        'custom': True,
        'mobile': False,
        'timezone': None,
        'id_mvp_channel': id_mvp_channel,
        'id_notification_role': None,
    }


@pytest.fixture(autouse=True)
def _isolar_acesso_a_discord(monkeypatch):
    """load_db_entries e init_channel tocam no Discord; o foco aqui é o banco e o estado."""
    monkeypatch.setattr(entry_service, 'load_db_entries', AsyncMock())
    monkeypatch.setattr(channel_service, 'init_channel', AsyncMock())


# Servidor presente em bot.guilds é mantido e carregado; servidor novo recebe INSERT em guild.
def test_load_database_mantem_presente_e_insere_novo():
    bot, pool_acquire, _ = make_bot([1, 2])
    conn = FakeConn([guild_row(1)])
    pool_acquire.return_value = conn

    asyncio.run(load_database(bot, conn))

    inserts = [(sql, args) for sql, args in conn.executes if 'INSERT INTO guild' in sql]
    assert inserts == [('INSERT INTO guild(id)VALUES($1)', (2,))]
    # Servidor presente: settings carregadas e nenhum DELETE para ele.
    assert bot.guild_states[1].custom is True
    deletes = [sql for sql, args in conn.executes if 'DELETE' in sql]
    assert deletes == []


# COMPORTAMENTO ATUAL DE RISCO: servidor no banco e ausente de bot.guilds é apagado
# (mvp_guild, mvp_guild_log e guild) dentro de UMA transação.
# Risco conhecido: se o Discord reportar um servidor como indisponível na reconexão,
# este bloco remove os rastreios dele. O PR 4 vai mudar esse comportamento de propósito;
# até lá, este teste documenta o que acontece hoje e DEVE falhar quando o PR 4 mudar.
def test_load_database_apaga_servidor_ausente_comportamento_atual():
    bot, pool_acquire, _ = make_bot([1])
    conn = FakeConn([guild_row(1), guild_row(2)])
    pool_acquire.return_value = conn

    asyncio.run(load_database(bot, conn))

    deletes = [(sql, args) for sql, args in conn.executes if 'DELETE' in sql]
    assert len(deletes) == 3
    sqls = ' | '.join(sql for sql, args in deletes)
    assert 'DELETE FROM mvp_guild WHERE id_guild=$1' in sqls
    assert 'DELETE FROM mvp_guild_log WHERE id_guild=$1' in sqls
    assert 'DELETE FROM guild WHERE id=$1' in sqls
    # Os três DELETEs miram o servidor ausente (2), nunca o presente (1).
    assert {args[0] for sql, args in deletes} == {2}
    # E tudo aconteceu dentro de UMA transação.
    assert conn.transactions == 1
    # O servidor presente continua carregado.
    assert 1 in bot.guild_states


# Falha de banco durante o cleanup não deixa guild_states pela metade: hoje o erro
# propaga ANTES do loop que cria estados, e on_ready fecha o bot — nada é carregado.
def test_load_database_falha_de_banco_antes_de_criar_estados():
    # O servidor 3 existe no banco e não está em bot.guilds: o cleanup dele
    # é o primeiro execute, e é ele que falha.
    bot, pool_acquire, _ = make_bot([1, 2])
    conn = FakeConn([guild_row(1), guild_row(2), guild_row(3)], execute_side_effect=Exception('boom'))
    pool_acquire.return_value = conn

    with pytest.raises(Exception, match='boom'):
        asyncio.run(load_database(bot, conn))

    # Comportamento atual: nenhum guild_state é criado (o erro vem antes do loop de carga).
    assert bot.guild_states == {}
