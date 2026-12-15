from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, EntryLog, GuildState, Mvp, TrackEntryState
from laro.domain.track_type import TrackType
from laro.service import channel_service
from laro.service.tracking_service import update_track_time


def make_mvp(id_mvp: int, name: str) -> Mvp:
    return Mvp(id=id_mvp, name=name, map='moc_pryd06', t1=60, t2=70)


def make_entry_log(entry: Mvp, id_user: int) -> EntryLog:
    return EntryLog(entry=entry, date=datetime(2026, 12, 1, 10, 0), id_user=id_user)


class FakeTx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, tb):
        return False


def make_conn(execute_side_effect=None) -> SimpleNamespace:
    conn = SimpleNamespace(transaction=MagicMock(return_value=FakeTx()))
    conn.execute = AsyncMock(side_effect=execute_side_effect)
    return conn


def make_bot(conn) -> tuple[Bot, AsyncMock]:
    pool_acquire = AsyncMock(return_value=conn)
    pool_release = AsyncMock()
    return cast(Bot, SimpleNamespace(pool_acquire=pool_acquire, pool_release=pool_release)), pool_release


def make_channel_state(id_guild: int, logs: list[EntryLog]) -> ChannelState:
    channel_state = ChannelState(id_channel=2, id_guild=id_guild, type=TrackType.MVP)
    channel_state.entry_logs.extend(logs)
    return channel_state


def delete_calls(conn) -> list[tuple[str, tuple]]:
    return [(call.args[0], call.args[1:]) for call in conn.execute.await_args_list if 'DELETE FROM' in call.args[0]]


# A ordem dos logs é do mais novo para o mais antigo e re-rastrear não duplica.
def test_update_track_time_mantem_tres_logs_mais_novo_para_mais_antigo(monkeypatch):
    e1, e2, e3 = make_mvp(1, 'E1'), make_mvp(2, 'E2'), make_mvp(3, 'E3')
    channel_state = make_channel_state(1, [make_entry_log(e2, 10), make_entry_log(e1, 11), make_entry_log(e3, 12)])
    bot, _ = make_bot(make_conn())
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, e2, 0, None, 42))

    assert [log.entry.id for log in channel_state.entry_logs] == [2, 1, 3]
    assert [log.id_user for log in channel_state.entry_logs] == [42, 11, 12]
    update_channel_message.assert_awaited_once()


# O 4º track empurra o log mais antigo para fora: gera DELETE correspondente.
def test_update_track_time_quarto_log_gera_delete_do_mais_antigo(monkeypatch):
    e1, e2, e3, e4 = (make_mvp(i, f'E{i}') for i in range(1, 5))
    channel_state = make_channel_state(1, [make_entry_log(e3, 10), make_entry_log(e2, 11), make_entry_log(e1, 12)])
    conn = make_conn()
    bot, _ = make_bot(conn)
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, e4, 0, None, 42))

    deletes = delete_calls(conn)
    assert len(deletes) == 1
    sql, args = deletes[0]
    assert 'DELETE FROM mvp_guild_log WHERE id_mvp=$1 AND id_guild=$2' in sql
    assert args == (1, 1)  # id_mvp=1 (log mais antigo), id_guild=1
    assert [log.entry.id for log in channel_state.entry_logs] == [4, 3, 2]


# O upsert grava notified=FALSE e o id_ping_user recebido (None sem solo, id com solo).
def test_update_track_time_upsert_notified_false_e_id_ping_user(monkeypatch):
    entry = make_mvp(1, 'E1')
    conn = make_conn()
    bot, _ = make_bot(conn)
    channel_state = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42, None))

    insert_sql = conn.execute.await_args_list[0].args[0]
    insert_args = conn.execute.await_args_list[0].args[1:]
    assert 'notified=FALSE' in insert_sql
    assert 'id_ping_user=EXCLUDED.id_ping_user' in insert_sql
    assert insert_args[3] is None  # sem solo: id_ping_user NULL

    asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42, 42))
    insert_args = conn.execute.await_args_list[-1].args[1:]
    assert insert_args[3] == 42  # com solo: pinga só quem rastreou


# O estado em memória só muda DEPOIS do commit: erro na transação não altera nada e propaga.
# (Rastreia um MVP NOVO no caminho do erro: se a memória fosse atualizada antes do
# commit, entry_logs ganharia o MVP 3 — por isso o assert de [2, 1] pega a mutação.)
def test_update_track_time_erro_na_transacao_nao_muda_memoria(monkeypatch):
    e1, e2, e3 = make_mvp(1, 'E1'), make_mvp(2, 'E2'), make_mvp(3, 'E3')
    channel_state = make_channel_state(1, [make_entry_log(e2, 10), make_entry_log(e1, 11)])
    entry_state = TrackEntryState(entry=e2, track_time=datetime(2026, 12, 1), t1=60, t2=70, notified=True)
    channel_state.entry_states.append(entry_state)
    conn = make_conn(execute_side_effect=Exception('boom'))
    bot, pool_release = make_bot(conn)
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    with pytest.raises(Exception, match='boom'):
        asyncio.run(update_track_time(bot, guild_state, channel_state, e3, 0, None, 42))

    # Memória intacta: logs como estavam (sem o MVP 3), nenhum estado novo e
    # notified ainda True (track_entry não chegou a rodar).
    assert [log.entry.id for log in channel_state.entry_logs] == [2, 1]
    assert len(channel_state.entry_states) == 1
    assert channel_state.entry_states[0].notified is True
    update_channel_message.assert_not_awaited()


# A conexão é sempre devolvida ao pool, inclusive em caso de erro (e uma única vez no sucesso).
def test_update_track_time_devolve_conexao_ao_pool(monkeypatch):
    entry = make_mvp(1, 'E1')
    conn = make_conn()
    bot, pool_release = make_bot(conn)
    channel_state = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42))
    pool_release.assert_awaited_once_with(conn)

    conn_erro = make_conn(execute_side_effect=Exception('boom'))
    bot_erro, pool_release_erro = make_bot(conn_erro)
    with pytest.raises(Exception, match='boom'):
        asyncio.run(update_track_time(bot_erro, guild_state, channel_state, entry, 0, None, 42))
    pool_release_erro.assert_awaited_once_with(conn_erro)


# ---------------------------------------------------------------------------
# PR 6: lock por canal no update_track_time.
# ---------------------------------------------------------------------------


# O lock está segurado durante a transação no banco (cálculo + banco + memória
# são um bloco crítico único).
def test_update_track_time_segura_lock_durante_a_transacao(monkeypatch):
    entry = make_mvp(1, 'E1')
    channel_state = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    lock_during_tx: list[bool] = []

    async def spy_execute(*args, **kwargs):
        lock_during_tx.append(channel_state.track_lock.locked())
        return None

    conn = make_conn()
    conn.execute = spy_execute
    bot, _ = make_bot(conn)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42))

    assert lock_during_tx == [True, True]  # upsert da entry + upsert do log
    assert channel_state.track_lock.locked() is False  # liberado no fim


# A chamada ao Discord (update_channel_message) acontece FORA do lock.
def test_update_track_time_chama_discord_fora_do_lock(monkeypatch):
    entry = make_mvp(1, 'E1')
    channel_state = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    bot, _ = make_bot(make_conn())

    async def fake_update_channel_message(bot, cs):
        assert not cs.track_lock.locked(), 'update_channel_message rodou com o lock segurado'

    monkeypatch.setattr(channel_service, 'update_channel_message', fake_update_channel_message)

    asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42))


# Falha de banco: lock liberado, memória intacta e um segundo rastreio depois
# funciona normalmente.
def test_update_track_time_erro_libera_lock_e_segundo_rastreio_funciona(monkeypatch):
    entry = make_mvp(1, 'E1')
    channel_state = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    bot, _ = make_bot(make_conn(execute_side_effect=Exception('boom')))
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)

    with pytest.raises(Exception, match='boom'):
        asyncio.run(update_track_time(bot, guild_state, channel_state, entry, 0, None, 42))

    assert channel_state.track_lock.locked() is False

    bot_ok, _ = make_bot(make_conn())
    asyncio.run(update_track_time(bot_ok, guild_state, channel_state, entry, 0, None, 42))
    assert [log.entry.id for log in channel_state.entry_logs] == [1]


# Canais diferentes não se bloqueiam entre si: com o update_track_time do
# canal A PRESO dentro da transação (conn que espera um Event), o do canal B
# COMPLETA enquanto o de A ainda está preso — nada de lock global.
def test_update_track_time_canais_diferentes_nao_se_bloqueiam(monkeypatch):
    entry = make_mvp(1, 'E1')
    canal_a = make_channel_state(1, [])
    canal_b = make_channel_state(1, [])
    guild_state = GuildState(id_guild=1)
    update_channel_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'update_channel_message', update_channel_message)
    conn_normal = make_conn()

    async def scenario():
        transacao_a_comecou = asyncio.Event()
        liberar_a = asyncio.Event()

        class ConnPreso:
            """Conn do canal A: a transação entra e fica presa num Event."""

            def transaction(self):
                return self

            async def __aenter__(self):
                transacao_a_comecou.set()  # lock do canal A já está segurado
                await liberar_a.wait()

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def execute(self, *args, **kwargs):
                return None

        bot_a = make_bot(ConnPreso())[0]
        bot_b = make_bot(conn_normal)[0]

        # Canal A: preso dentro da transação (e, portanto, segurando o track_lock dele).
        task_a = asyncio.create_task(update_track_time(bot_a, guild_state, canal_a, entry, 0, None, 42))
        await transacao_a_comecou.wait()

        # Canal B COMPLETA (timeout de 2s) enquanto o A ainda está preso:
        # um lock global (no lugar ou além do por canal) estouraria o timeout.
        await asyncio.wait_for(update_track_time(bot_b, guild_state, canal_b, entry, 0, None, 43), timeout=2)

        liberar_a.set()
        await asyncio.wait_for(task_a, timeout=2)

    asyncio.run(scenario())

    assert [log.entry.id for log in canal_b.entry_logs] == [1]
