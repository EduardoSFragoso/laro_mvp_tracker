"""Testes de integração contra um Postgres REAL.

Carregam o sql/laro.sql de verdade (o mesmo montado no docker-entrypoint-initdb.d)
e exercitam as funções reais com asyncpg. Só rodam com TEST_DATABASE_URL definida;
sem ela, tudo é pulado (o dev local sem Docker continua verde).

TRAVA DE SEGURANÇA: o sql/laro.sql começa com DROP TABLE — nunca pode rodar contra
o banco de produção. A URL de teste é validada antes de qualquer execução (nome do
banco terminando em "_test", host local ou serviço da CI, e diferente de DATABASE_URL).

Os testes compartilham UM event loop (a conexão asyncpg fica presa ao loop que a
criou — asyncio.run por teste fecharia o loop dela).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import asyncpg
import discord
import pytest

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState, Mvp
from laro.domain.track_type import TrackType
from laro.event.on_guild_join import on_guild_join
from laro.event.on_guild_remove import on_guild_remove
from laro.event.on_ready import load_database
from laro.service import channel_service
from laro.service.tracking_service import update_track_time


TEST_DATABASE_URL = os.environ.get('TEST_DATABASE_URL')
SQL_FILE = Path(__file__).parent.parent / 'sql' / 'laro.sql'

# Hosts permitidos: máquina local e o serviço efêmero da CI (service do job checks).
HOSTS_PERMITIDOS = {'localhost', '127.0.0.1', 'postgres'}


def validate_test_database_url(url: str) -> None:
    """Recusa (falta, não pula) URLs que possam apontar para o banco de produção."""
    parsed = urlparse(url)
    dbname = parsed.path.lstrip('/')
    host = parsed.hostname
    if not dbname.endswith('_test'):
        pytest.fail(
            f'Banco de teste deve terminar em "_test" (recebido: {dbname!r}). '
            'O sql/laro.sql faz DROP TABLE — nunca rodar contra laro/produção.'
        )
    if host not in HOSTS_PERMITIDOS:
        pytest.fail(f'Host de teste deve ser local ou o serviço da CI (recebido: {host!r}).')
    database_url = os.environ.get('DATABASE_URL')
    if database_url and url == database_url:
        pytest.fail('TEST_DATABASE_URL igual a DATABASE_URL: recusado (risco de apagar o banco real).')


pytestmark = pytest.mark.skipif(
    TEST_DATABASE_URL is None,
    reason='TEST_DATABASE_URL não definida — integração pulada (ver handoff.md p/ subir Postgres descartável)',
)


@pytest.fixture(scope='module')
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def conn(loop):
    assert TEST_DATABASE_URL is not None  # skipif do módulo garante
    validate_test_database_url(TEST_DATABASE_URL)
    connection = loop.run_until_complete(asyncpg.connect(TEST_DATABASE_URL))
    loop.run_until_complete(connection.execute(SQL_FILE.read_text(encoding='utf-8')))
    yield connection
    loop.run_until_complete(connection.close())


@pytest.fixture()
def run(loop):
    return loop.run_until_complete


@pytest.fixture(autouse=True)
def _sem_toque_no_discord(monkeypatch):
    """update_channel_message tocaria em canais do Discord; aqui o foco é o banco."""
    monkeypatch.setattr(channel_service, 'update_channel_message', AsyncMock())


class FakePool:
    """Pool mínimo: devolve sempre o conn real da fixture."""

    def __init__(self, conn):
        self.conn = conn

    async def acquire(self):
        return self.conn

    async def release(self, c):
        return None


def make_guild_bot(conn, guild_ids: list[int] | None = None) -> tuple[Bot, dict]:
    guild_states: dict = {}
    pool = FakePool(conn)
    bot = cast(
        Bot,
        SimpleNamespace(
            guilds=[SimpleNamespace(id=i, name=f'G{i}') for i in (guild_ids or [])],
            guild_states=guild_states,
            mvp_list=[],
            pool_acquire=pool.acquire,
            pool_release=pool.release,
        ),
    )
    return bot, guild_states


def make_track_bot(conn) -> Bot:
    """Bot fake só com o que update_track_time usa: pool com o conn real."""
    pool = FakePool(conn)
    return cast(Bot, SimpleNamespace(pool_acquire=pool.acquire, pool_release=pool.release))


def make_mvp(id_mvp: int) -> Mvp:
    # O seed real vai de id 1 a 64; nome/mapa só aparecem em memória.
    return Mvp(id=id_mvp, name=f'MVP {id_mvp}', map='moc_pryd06', t1=60, t2=70)


def make_channel_state(id_guild: int) -> ChannelState:
    return ChannelState(id_channel=1, id_guild=id_guild, type=TrackType.MVP)


# ---------------------------------------------------------------------------
# Cenários (sql/laro.sql real + asyncpg real)
# ---------------------------------------------------------------------------


def test_db_tres_logs_e_delete_dos_antigos(conn, run):
    bot = make_track_bot(conn)
    guild_state = GuildState(id_guild=777)
    channel_state = make_channel_state(777)

    async def scenario():
        for i in range(1, 5):  # 4 tracks: o log do 1º sai
            await update_track_time(bot, guild_state, channel_state, make_mvp(i), 0, None, 42)

    run(scenario())

    logs = run(conn.fetch('SELECT id_mvp FROM mvp_guild_log WHERE id_guild=$1 ORDER BY date DESC, id_mvp DESC', 777))
    assert [r['id_mvp'] for r in logs] == [4, 3, 2]  # máx. 3 logs, do mais novo; log do MVP 1 apagado
    # mvp_guild mantém todos os rastreios (só o log rotaciona).
    rastreios = run(conn.fetch('SELECT id_mvp FROM mvp_guild WHERE id_guild=$1', 777))
    assert {r['id_mvp'] for r in rastreios} == {1, 2, 3, 4}


def test_db_upsert_reseta_notified_e_grava_ping_user(conn, run):
    bot = make_track_bot(conn)
    guild_state = GuildState(id_guild=777)
    channel_state = make_channel_state(777)
    entry = make_mvp(1)

    async def scenario():
        await update_track_time(bot, guild_state, channel_state, entry, 0, None, 42, 42)  # solo
        row = await conn.fetchrow(
            'SELECT notified, id_ping_user FROM mvp_guild WHERE id_guild=$1 AND id_mvp=$2', 777, 1
        )
        await conn.execute('UPDATE mvp_guild SET notified=TRUE WHERE id_guild=$1 AND id_mvp=$2', 777, 1)
        # Re-rastrear (sem solo) reseta notified e limpa o ping pessoal.
        await update_track_time(bot, guild_state, channel_state, entry, 0, None, 42, None)
        row_depois = await conn.fetchrow(
            'SELECT notified, id_ping_user FROM mvp_guild WHERE id_guild=$1 AND id_mvp=$2', 777, 1
        )
        return row, row_depois

    row_antes, row_depois = run(scenario())

    assert row_antes['notified'] is False
    assert row_antes['id_ping_user'] == 42  # solo: pinga só quem rastreou
    assert row_depois['notified'] is False  # re-rastreio reseta o flag de aviso
    assert row_depois['id_ping_user'] is None  # sem solo: volta ao ping da role


# COMPORTAMENTO ATUAL DE RISCO: load_database apaga do banco o servidor ausente de
# bot.guilds (mvp_guild, mvp_guild_log e guild) dentro de uma transação.
# Risco conhecido (queda/indisponibilidade do Discord na reconexão); o PR 4 vai
# mudar isso de propósito — este teste documenta o hoje e deve falhar quando mudar.
def test_db_load_database_apaga_servidor_ausente_comportamento_atual(conn, run, monkeypatch):
    from laro.service import entry_service

    async def fake_load_db_entries(bot, c):
        return None

    monkeypatch.setattr(entry_service, 'load_db_entries', fake_load_db_entries)
    monkeypatch.setattr(channel_service, 'init_channel', AsyncMock())

    guild_id = 888
    run(conn.execute('INSERT INTO guild(id)VALUES($1)', guild_id))
    run(conn.execute('INSERT INTO mvp_guild(id_mvp,id_guild,track_time)VALUES($1,$2,now())', 1, guild_id))
    run(conn.execute('INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)', 1, guild_id, 42))

    # O servidor 888 existe no banco mas não está em bot.guilds.
    bot, _ = make_guild_bot(conn, guild_ids=[])
    run(load_database(bot, conn))

    for tabela, coluna in (('guild', 'id'), ('mvp_guild', 'id_guild'), ('mvp_guild_log', 'id_guild')):
        n = run(conn.fetchval(f'SELECT count(*) FROM {tabela} WHERE {coluna}=$1', guild_id))
        assert n == 0, f'{tabela} deveria ter sido apagada (comportamento atual de risco)'


def test_db_remove_apaga_as_tres_tabelas_e_deixa_o_resto(conn, run):
    bot, _ = make_guild_bot(conn)

    async def seed(guild_id: int):
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id, name=f'G{guild_id}')), bot)
        await conn.execute('INSERT INTO mvp_guild(id_mvp,id_guild,track_time)VALUES($1,$2,now())', 1, guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)', 1, guild_id, 42
        )

    async def scenario():
        await seed(888)
        await seed(999)
        # Remove só o 888; mvp (catálogo global) e o servidor 999 ficam.
        await on_guild_remove(cast(discord.Guild, SimpleNamespace(id=888, name='G888')), bot)

    run(scenario())

    for tabela, coluna in (('guild', 'id'), ('mvp_guild', 'id_guild'), ('mvp_guild_log', 'id_guild')):
        n = run(conn.fetchval(f'SELECT count(*) FROM {tabela} WHERE {coluna}=$1', 888))
        assert n == 0, f'{tabela} do servidor 888 deveria estar vazia'
    # O resto permanece intacto.
    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', 999)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', 999)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild_log WHERE id_guild=$1', 999)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp')) == 64  # catálogo global não é tocado


def test_db_join_duas_vezes_nao_duplica(conn, run):
    bot, _ = make_guild_bot(conn)
    guild = SimpleNamespace(id=555, name='G555')

    async def scenario():
        await on_guild_join(cast(discord.Guild, guild), bot)
        await on_guild_join(cast(discord.Guild, guild), bot)

    run(scenario())

    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', 555)) == 1


# ---------------------------------------------------------------------------
# Trava de segurança (obrigatória): recusa, não pula.
# ---------------------------------------------------------------------------


def test_trava_recusa_banco_sem_sufixo_test():
    with pytest.raises(pytest.fail.Exception):
        validate_test_database_url('postgresql://postgres:senha@localhost:5432/laro')


def test_trava_recusa_host_fora_da_lista():
    with pytest.raises(pytest.fail.Exception):
        validate_test_database_url('postgresql://postgres:senha@db.interno.com:5432/laro_test')


def test_trava_recusa_url_igual_a_database_url(monkeypatch):
    url = 'postgresql://postgres:senha@localhost:5432/laro_test'
    monkeypatch.setenv('DATABASE_URL', url)
    with pytest.raises(pytest.fail.Exception):
        validate_test_database_url(url)
