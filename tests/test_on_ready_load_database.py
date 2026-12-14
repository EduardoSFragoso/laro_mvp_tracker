from __future__ import annotations

import asyncio
import logging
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


# Servidor no banco e ausente de bot.guilds é PRESERVADO (sem DELETE) e o
# aviso de órfãos é emitido. Proteção contra queda do Discord: GUILD_DELETE
# com unavailable=true não dispara guild_remove (ver test_discord_state_artefato.py),
# e on_ready roda a cada reconexão — apagar destruiria rastreios de servidores ativos.
def test_load_database_preserva_servidor_ausente_e_emite_aviso(caplog):
    bot, pool_acquire, _ = make_bot([1])
    conn = FakeConn([guild_row(1), guild_row(2)])
    pool_acquire.return_value = conn

    with caplog.at_level(logging.WARNING, logger='laro.event.on_ready'):
        asyncio.run(load_database(bot, conn))

    # Nenhum DELETE: o servidor ausente (2) e suas entradas ficam no banco.
    assert [sql for sql, args in conn.executes if 'DELETE' in sql] == []
    # Aviso único com quantidade e IDs dos órfãos.
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 1
    assert '1 servidor(es)' in avisos[0] and '2' in avisos[0]
    # O servidor presente continua carregado normalmente.
    assert 1 in bot.guild_states
    assert bot.guild_states[1].custom is True


# CARACTERIZAÇÃO (PR 5): servidor no banco e ausente de bot.guilds no
# load_database continua SEM GuildState mesmo depois de "voltar" (aparecer
# em bot.guilds). Hoje ele só recupera o estado na próxima carga (nova
# reconexão): on_message responde "Bot is still starting up" (get_guild_state
# None) e o TrackTimer o pula (continue). O PR 5 resolve com on_guild_available.
def test_servidor_que_volta_depois_do_load_continua_sem_estado():
    bot, pool_acquire, _ = make_bot([1])
    conn = FakeConn([guild_row(1), guild_row(2)])
    pool_acquire.return_value = conn

    asyncio.run(load_database(bot, conn))

    # O servidor 2 "volta": aparece em bot.guilds depois da carga.
    bot.guilds = [*bot.guilds, SimpleNamespace(id=2, name='G2')]  # type: ignore[attr-defined]

    assert 2 in [g.id for g in bot.guilds]
    assert bot.guild_states.get(2) is None  # segue sem estado até a próxima carga


# Falha de banco durante a carga: o erro propaga (on_ready fecha o bot).
# O guild_state de cada servidor é criado ANTES do INSERT dele (comportamento
# pré-existente), então servidores já processados — inclusive o que falhou —
# ficam em memória sem a linha no banco; na reconexão seguinte a carga recomeça.
def test_load_database_falha_de_banco_durante_a_carga():
    # O servidor 3 existe no banco e não está em bot.guilds (órfão, só aviso);
    # o servidor 2 é novo: o INSERT dele é o primeiro execute e é ele que falha.
    bot, pool_acquire, _ = make_bot([1, 2])
    conn = FakeConn([guild_row(1), guild_row(3)], execute_side_effect=Exception('boom'))
    pool_acquire.return_value = conn

    with pytest.raises(Exception, match='boom'):
        asyncio.run(load_database(bot, conn))

    # Servidor já carregado com settings do banco (1) continua lá;
    # o novo (2) ficou em memória com defaults, sem a linha correspondente.
    assert bot.guild_states[1].custom is True
    assert 2 in bot.guild_states
