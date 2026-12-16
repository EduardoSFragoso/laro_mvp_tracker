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
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import asyncpg
import discord
import pytest

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, EntryLog, GuildState, Mvp
from laro.domain.track_type import TrackType
from laro.event.on_guild_available import on_guild_available
from laro.event.on_guild_join import on_guild_join
from laro.event.on_guild_remove import on_guild_remove
from laro.event.on_ready import load_database
from laro.service import channel_service, guild_service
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


# PROTEÇÃO NOVA (PR 4): queda do Discord simulada — bot.guilds vazio com
# servidores e entradas no banco; load_database NÃO apaga nada e o aviso é
# emitido. Linhas órfãs de mvp_guild não quebram load_db_entries (o código
# itera guild_states, não as linhas do banco).
def test_db_load_database_preserva_servidor_ausente_com_queda_do_discord(conn, run, caplog):
    guild_a, guild_b = 888, 889

    async def seed(guild_id: int):
        await conn.execute('INSERT INTO guild(id)VALUES($1)', guild_id)
        await conn.execute('INSERT INTO mvp_guild(id_mvp,id_guild,track_time)VALUES($1,$2,now())', 1, guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)',
            1,
            guild_id,
            42,
        )

    async def scenario():
        await seed(guild_a)
        await seed(guild_b)
        # Queda do Discord: bot.guilds vazio, mas 2 servidores com entradas no banco.
        bot, _ = make_guild_bot(conn, guild_ids=[])
        # load_db_entries REAL: as linhas órfãs são simplesmente ignoradas.
        await load_database(bot, conn)

    with caplog.at_level(logging.WARNING, logger='laro.event.on_ready'):
        run(scenario())

    for guild_id in (guild_a, guild_b):
        for tabela, coluna in (('guild', 'id'), ('mvp_guild', 'id_guild'), ('mvp_guild_log', 'id_guild')):
            n = run(conn.fetchval(f'SELECT count(*) FROM {tabela} WHERE {coluna}=$1', guild_id))
            assert n > 0, f'{tabela} do servidor {guild_id} foi apagada — NÃO deveria'
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 1
    assert '2 servidor(es)' in avisos[0] and '888' in avisos[0] and '889' in avisos[0]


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


# CARACTERIZAÇÃO (PR 5): servidor ausente no load_database só recupera
# estado+entradas na PRÓXIMA carga (nova reconexão) — entre a queda e a
# recarga, o servidor fica ignorado. O PR 5 resolve com on_guild_available.
def test_db_servidor_ausente_volta_somente_na_proxima_carga(conn, run):
    guild_id = 888

    async def seed():
        await conn.execute('INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild(id_mvp,id_guild,track_time,notified)VALUES($1,$2,now(),TRUE)',
            1,
            guild_id,
        )
        await conn.execute(
            'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)',
            1,
            guild_id,
            42,
        )

    async def carga(guild_ids):
        bot, _ = make_guild_bot(conn, guild_ids=guild_ids)
        for g in bot.guilds:  # type: ignore[attr-defined]
            object.__setattr__(g, 'text_channels', [])  # init_channel sai cedo (canal não encontrado)
        bot.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        await load_database(bot, conn)
        return bot

    run(seed())

    # Queda: load_database roda sem o servidor — linhas preservadas, sem estado.
    run(carga([]))
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', guild_id)) == 1

    # O servidor "volta" — mas hoje SÓ recupera o estado na próxima carga.
    bot = run(carga([guild_id]))
    guild_state = bot.guild_states[guild_id]  # type: ignore[attr-defined]
    assert guild_state.custom is False
    assert guild_state.mobile is True
    channel_state = guild_state.channel_states[1]
    assert [e.entry.id for e in channel_state.entry_states] == [1]
    assert channel_state.entry_states[0].notified is True  # restaurado (sem re-ping)
    assert [log.entry.id for log in channel_state.entry_logs] == [1]


def test_db_join_duas_vezes_nao_duplica(conn, run):
    bot, _ = make_guild_bot(conn)
    guild = SimpleNamespace(id=555, name='G555')

    async def scenario():
        await on_guild_join(cast(discord.Guild, guild), bot)
        await on_guild_join(cast(discord.Guild, guild), bot)  # repetido: já conhecido, nada a fazer

    run(scenario())

    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', 555)) == 1


# PR 5 (INVERTIDO do PR #35): join de servidor com linhas antigas no banco
# PRESERVA tudo e reconstrói o estado a partir das linhas — nada é apagado.
def test_db_join_novo_preserva_linhas_antigas_e_reconstroi_estado(conn, run):
    bot, guild_states = make_guild_bot(conn)
    guild_id = 555

    async def scenario():
        # Resíduo de uma estadia anterior: settings + rastreio + log.
        await conn.execute('INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild(id_mvp,id_guild,track_time,notified)VALUES($1,$2,now(),TRUE)',
            1,
            guild_id,
        )
        await conn.execute(
            'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)',
            1,
            guild_id,
            42,
        )
        bot.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G555')), bot)

    run(scenario())

    # Linhas antigas PRESERVADAS (invertido do "início limpo" do PR #35).
    row = run(conn.fetchrow('SELECT * FROM guild WHERE id=$1', guild_id))
    assert row['custom'] is False  # a configuração antiga continua lá...
    assert row['mobile'] is True
    assert row['id_mvp_channel'] == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', guild_id)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild_log WHERE id_guild=$1', guild_id)) == 1
    # ...e o estado foi reconstruído a partir delas, com entradas restauradas.
    guild_state = guild_states[guild_id]
    assert guild_state.custom is False and guild_state.mobile is True
    channel_state = guild_state.channel_states[1]
    assert [e.entry.id for e in channel_state.entry_states] == [1]
    assert channel_state.entry_states[0].notified is True  # sem re-ping de janela antiga
    assert [log.entry.id for log in channel_state.entry_logs] == [1]


# Join de servidor JÁ conhecido: zero mudança no banco (evento repetido não
# pode apagar as linhas existentes).
def test_db_join_conhecido_nao_toca_no_banco(conn, run):
    bot, _ = make_guild_bot(conn)
    guild_id = 555

    async def scenario():
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G555')), bot)
        await conn.execute('INSERT INTO mvp_guild(id_mvp,id_guild,track_time)VALUES($1,$2,now())', 1, guild_id)
        bot2, guild_states = make_guild_bot(conn)
        guild_states[guild_id] = GuildState(id_guild=guild_id)  # já conhecido
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G555')), bot2)

    run(scenario())

    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', guild_id)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', guild_id)) == 1


# Falha de banco no meio do ensure (restauração de entradas): guild_states
# intacto, linhas preservadas e conexão devolvida — nada fica pela metade.
def test_db_join_erro_de_banco_mantem_memoria_intacta(conn, run):
    class ConnQuebra:
        """Delega ao conn real, mas quebra na restauração de entradas."""

        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        async def fetch(self, *args, **kwargs):
            if 'mvp_guild' in args[0]:
                raise RuntimeError('boom')
            return await self._real.fetch(*args, **kwargs)

    bot, _ = make_guild_bot(conn)
    guild_id = 555

    async def seed():
        # id_mvp_channel configurado: é o que faz o ensure montar o ChannelState
        # e chamar a restauração de entradas (onde o conn quebra).
        await conn.execute('INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id)
        await conn.execute('INSERT INTO mvp_guild(id_mvp,id_guild,track_time)VALUES($1,$2,now())', 1, guild_id)

    run(seed())

    bot2, guild_states2 = make_guild_bot(conn)
    pool_quebra = FakePool(ConnQuebra(conn))
    bot2 = cast(
        Bot,
        SimpleNamespace(
            guilds=[],
            guild_states=guild_states2,
            mvp_list=[make_mvp(1)],
            pool_acquire=pool_quebra.acquire,
            pool_release=pool_quebra.release,
        ),
    )

    async def falha():
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G555')), bot2)

    with pytest.raises(RuntimeError, match='boom'):
        run(falha())

    assert guild_id not in guild_states2  # memória intacta
    # As linhas antigas do servidor continuam no banco (nada foi apagado).
    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', guild_id)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', guild_id)) == 1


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


# ---------------------------------------------------------------------------
# PR 5: on_guild_available e cadeia real de queda/retorno do Discord.
# ---------------------------------------------------------------------------


def conn_gravando_sql(real):
    """Proxy do conn real que grava todo SQL executado (para provar ausência/presença de DELETE)."""

    class ConnGravando:
        def __init__(self, real, gravados: list[str]):
            self._real = real
            self._gravados = gravados

        def __getattr__(self, name):
            return getattr(self._real, name)

        async def execute(self, *args, **kwargs):
            self._gravados.append(args[0])
            return await self._real.execute(*args, **kwargs)

        async def fetch(self, *args, **kwargs):
            self._gravados.append(args[0])
            return await self._real.fetch(*args, **kwargs)

        async def fetchrow(self, *args, **kwargs):
            self._gravados.append(args[0])
            return await self._real.fetchrow(*args, **kwargs)

        def transaction(self):
            return self._real.transaction()

    return ConnGravando


def test_db_available_reconstroi_estado_sem_apagar_nada(conn, run):
    guild_id = 777

    async def seed():
        await conn.execute('INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild(id_mvp,id_guild,track_time,notified)VALUES($1,$2,now(),TRUE)',
            1,
            guild_id,
        )
        await conn.execute(
            'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,now(),$3)',
            1,
            guild_id,
            42,
        )

    async def scenario():
        await seed()
        bot, guild_states = make_guild_bot(conn, guild_ids=[guild_id])
        for g in bot.guilds:  # type: ignore[attr-defined]
            object.__setattr__(g, 'text_channels', [])  # init_channel sai cedo (canal não encontrado)
        bot.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        await on_guild_available(cast(discord.Guild, SimpleNamespace(id=guild_id, name=f'G{guild_id}')), bot)
        return bot, guild_states

    bot, guild_states = run(scenario())

    # Linhas antigas preservadas e estado reconstruído a partir delas.
    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', guild_id)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild WHERE id_guild=$1', guild_id)) == 1
    assert run(conn.fetchval('SELECT count(*) FROM mvp_guild_log WHERE id_guild=$1', guild_id)) == 1
    guild_state = guild_states[guild_id]
    assert guild_state.custom is False and guild_state.mobile is True
    channel_state = guild_state.channel_states[1]
    assert [e.entry.id for e in channel_state.entry_states] == [1]
    assert channel_state.entry_states[0].notified is True  # sem re-ping de janela antiga
    assert [log.entry.id for log in channel_state.entry_logs] == [1]


# Cadeia REAL do discord.py: queda (GUILD_DELETE unavailable=true) → retorno
# (GUILD_CREATE unavailable=false) → handler on_guild_available registrado
# recupera o GuildState do banco SEM NENHUM DELETE.
def test_db_cadeia_real_discord_queda_e_retorno(conn, run):
    from unittest.mock import MagicMock

    from discord import state as discord_state

    from laro.event.on_guild_available import on_guild_available as evt_available

    guild_id = 123
    eventos: list[str] = []

    def dispatch(event: str, *args) -> None:
        eventos.append(event)

    conn_state = discord_state.ConnectionState(
        dispatch=dispatch,
        handlers={},
        hooks={},
        http=MagicMock(),
        intents=discord.Intents(guilds=True),
    )
    data = {
        'id': guild_id,
        'name': 'Servidor de Teste',
        'unavailable': False,
        'features': [],
        'members': [],
        'channels': [],
        'threads': [],
        'presences': [],
        'voice_states': [],
        'emojis': [],
        'stickers': [],
        'roles': [],
        'large': False,
    }
    guild = discord.Guild(state=conn_state, data=cast(Any, data))
    conn_state._guilds[guild.id] = guild

    async def scenario():
        await conn.execute('INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id)
        await conn.execute(
            'INSERT INTO mvp_guild(id_mvp,id_guild,track_time,notified)VALUES($1,$2,now(),TRUE)',
            1,
            guild_id,
        )
        # Queda: só guild_unavailable, servidor CONTINUA no estado do bot.
        conn_state.parse_guild_delete({'id': str(guild_id), 'unavailable': True})
        # Retorno: guild_available (nunca guild_join).
        conn_state.parse_guild_create(cast(Any, {**data, 'unavailable': False}))

    run(scenario())

    assert eventos == ['guild_unavailable', 'guild_available'], f'eventos: {eventos}'
    assert guild_id in conn_state._guilds

    # O handler registrado no app entra em ação com o guild REAL da biblioteca.
    async def recupera():
        sqls: list[str] = []
        conn_gravando = conn_gravando_sql(conn)(conn, sqls)
        bot, guild_states = make_guild_bot(conn_gravando, guild_ids=[])
        bot.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        await evt_available(cast(discord.Guild, guild), bot)
        return guild_states, sqls

    guild_states, sqls = run(recupera())

    assert guild_id in guild_states  # GuildState recuperado
    assert not any('DELETE' in sql for sql in sqls), f'DELETE executado: {sqls}'


# REGRESSÃO (contrato do PR 5): NENHUM caminho de entrada/retorno (load_database,
# on_guild_join, on_guild_available) executa DELETE. Só on_guild_remove apaga.
def test_db_nenhum_caminho_de_entrada_executa_delete(conn, run):
    guild_id = 666

    async def scenario():
        sqls: list[str] = []
        conn_gravando = conn_gravando_sql(conn)(conn, sqls)
        bot, guild_states = make_guild_bot(conn_gravando, guild_ids=[guild_id])
        for g in bot.guilds:  # type: ignore[attr-defined]
            object.__setattr__(g, 'text_channels', [])  # init_channel sai cedo
        bot.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        await conn_gravando.execute(
            'INSERT INTO guild(id,custom,mobile,id_mvp_channel)VALUES($1,FALSE,TRUE,1)', guild_id
        )
        await conn_gravando.execute(
            'INSERT INTO mvp_guild(id_mvp,id_guild,track_time,notified)VALUES($1,$2,now(),TRUE)',
            1,
            guild_id,
        )
        # Novo bot "pós-queda": servidor presente no banco, ausente em memória.
        bot2, _ = make_guild_bot(conn_gravando, guild_ids=[guild_id])
        for g in bot2.guilds:  # type: ignore[attr-defined]
            object.__setattr__(g, 'text_channels', [])
        bot2.mvp_list.append(make_mvp(1))  # type: ignore[attr-defined]
        sqls.clear()
        await load_database(bot2, conn_gravando)
        await on_guild_join(cast(discord.Guild, SimpleNamespace(id=guild_id + 1, name='G667')), bot2)
        await on_guild_available(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G666')), bot2)
        deletes_entrada = [sql for sql in sqls if 'DELETE' in sql]
        # Contrato de remoção: on_guild_remove continua com os 3 DELETEs.
        await on_guild_remove(cast(discord.Guild, SimpleNamespace(id=guild_id, name='G666')), bot2)
        deletes_remove = [sql for sql in sqls if 'DELETE' in sql]
        return deletes_entrada, deletes_remove

    deletes_entrada, deletes_remove = run(scenario())

    assert deletes_entrada == [], f'DELETE em caminho de entrada/retorno: {deletes_entrada}'
    assert len(deletes_remove) == 3


# Join/available SIMULTÂNEOS do mesmo servidor novo: com pool real (duas
# conexões), as duas corrotinas leem a tabela antes de qualquer INSERT; o
# ON CONFLICT (id) DO NOTHING garante que a corrida não levante duplicate
# key. Fica UMA linha em guild e o servidor entra em guild_states.
def test_db_ensure_simultaneo_servidor_novo_nao_duplica_nem_levanta_erro(conn, run):
    guild_id = 999

    async def scenario():
        pool = await asyncpg.create_pool(TEST_DATABASE_URL, min_size=2, max_size=2)
        try:
            bot = cast(
                Bot,
                SimpleNamespace(
                    guilds=[],
                    guild_states={},
                    mvp_list=[],
                    pool_acquire=pool.acquire,
                    pool_release=pool.release,
                ),
            )
            guild_a = cast(discord.Guild, SimpleNamespace(id=guild_id, name='G999'))
            guild_b = cast(discord.Guild, SimpleNamespace(id=guild_id, name='G999'))
            await asyncio.gather(
                guild_service.ensure_guild_state(bot, guild_a),
                guild_service.ensure_guild_state(bot, guild_b),
            )
            return bot
        finally:
            await pool.close()

    bot = run(scenario())

    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', guild_id)) == 1
    assert guild_id in bot.guild_states


# PASSO 0 (PR 6, premissa): dois rastreios CONCORRENTES no mesmo canal partem
# do mesmo entry_logs antigo (cálculo antes dos awaits) e o segundo
# sobrescreve o primeiro em memória — entry_logs diverge do banco. Atrase o
# pool_acquire para tornar a corrida determinística.
def test_db_dois_rastreios_concorrentes_mesmo_canal_convergem(conn, run):
    guild_id = 500

    async def seed():
        await conn.execute('INSERT INTO guild(id)VALUES($1)', guild_id)
        # Três logs antigos no banco e na memória (estado inicial igual). A
        # data vem do Python (como o código de produção usa datetime.now()),
        # para a ordem do banco (ORDER BY date DESC) ser comparável.
        for offset, id_mvp in enumerate((1, 2, 3)):
            await conn.execute(
                'INSERT INTO mvp_guild_log(id_mvp,id_guild,date,id_user)VALUES($1,$2,$3,$4)',
                id_mvp,
                guild_id,
                datetime.now() - timedelta(minutes=3 - offset),
                10 + offset,
            )

    run(seed())

    async def scenario():
        pool = await asyncpg.create_pool(TEST_DATABASE_URL, min_size=2, max_size=2)
        try:
            real_acquire = pool.acquire

            async def slow_acquire():
                # Torna a corrida determinística: ambas as corrotinas calculam
                # os logs a partir do MESMO estado antes de qualquer transação.
                await asyncio.sleep(0.2)
                return await real_acquire()

            bot = cast(
                Bot,
                SimpleNamespace(
                    mvp_list=[make_mvp(1), make_mvp(2), make_mvp(3), make_mvp(4), make_mvp(5)],
                    pool_acquire=slow_acquire,
                    pool_release=pool.release,
                ),
            )
            guild_state = GuildState(id_guild=guild_id)
            channel_state = make_channel_state(guild_id)
            for id_mvp, id_user in ((1, 10), (2, 11), (3, 12)):
                channel_state.entry_logs.append(EntryLog(entry=make_mvp(id_mvp), date=datetime.now(), id_user=id_user))
            await asyncio.gather(
                update_track_time(bot, guild_state, channel_state, make_mvp(4), 0, None, 40),
                update_track_time(bot, guild_state, channel_state, make_mvp(5), 0, None, 50),
            )
            return channel_state
        finally:
            await pool.close()

    channel_state = run(scenario())

    # Memória e banco precisam ter EXATAMENTE os mesmos 3 logs mais recentes,
    # na mesma ordem (mais novo para o mais antigo).
    mem_ids = [log.entry.id for log in channel_state.entry_logs]
    db_ids = [
        row['id_mvp']
        for row in run(conn.fetch('SELECT id_mvp FROM mvp_guild_log WHERE id_guild=$1 ORDER BY date DESC', guild_id))
    ]
    assert len(mem_ids) == 3
    assert mem_ids == db_ids, f'memória {mem_ids} != banco {db_ids}'


# PR 7b: burst de guild_available/guild_join chega ANTES do on_ready (o
# _delay_ready do discord.py despacha antes do ready). Com o bot fora da
# janela de partida ele carregaria do banco; com o bot NÃO pronto, a guarda
# tem que impedir QUALQUER acesso (leitura ou escrita) ao banco.
def test_db_bot_nao_pronto_join_e_available_zero_acesso_ao_banco(conn, run):
    guild_id = 990

    run(conn.execute('INSERT INTO guild(id)VALUES($1)', guild_id))
    acessos = []

    async def pool_acquire():
        acessos.append(1)
        raise AssertionError('banco não pode ser tocado com o bot não pronto')

    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states={},
            tracker_ready=False,  # partida fria: pool ainda não criada
            pool_acquire=pool_acquire,
            pool_release=AsyncMock(),
        ),
    )
    guild = cast(discord.Guild, SimpleNamespace(id=guild_id, name='G990'))

    run(on_guild_join(guild, bot))
    run(on_guild_available(guild, bot))

    assert acessos == [], f'{len(acessos)} acesso(s) ao banco com bot não pronto'
    assert bot.guild_states == {}
    # Nada escrito: a linha pré-existente segue intacta.
    assert run(conn.fetchval('SELECT count(*) FROM guild WHERE id=$1', guild_id)) == 1
