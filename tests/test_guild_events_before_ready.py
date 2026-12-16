"""on_guild_available / on_guild_join chegam ANTES do on_ready (PR 7b).

Premissa do PR 5/#36 quebra: _delay_ready (discord/state.py 606-650) despacha
guild_available/guild_join para cada servidor ANTES do ready — a cada
(re)conexão. Na partida fria a pool não existe e o handler levanta
PoolNotInitializedError (ERROR com traceback por servidor); na reconexão, a
pool existe e tracker_ready ficou True do ciclo anterior, então o handler
correria em paralelo com o load_database do on_ready.

Contrato novo: na janela de partida (tracker_ready falso OU _ready_state do
ConnectionState existente — criado em parse_ready, apagado ao fim de
_delay_ready), o handler registra log.info e retorna sem tocar em banco nem
em guild_states. on_ready cuida do carregamento completo.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import state as discord_state

from laro.domain.bot import Bot
from laro.event.on_guild_available import on_guild_available
from laro.event.on_guild_join import on_guild_join


def make_guild(id_guild: int) -> SimpleNamespace:
    return SimpleNamespace(id=id_guild, name=f'G{id_guild}')


def make_bot_frio() -> tuple[Bot, dict, AsyncMock]:
    """Bot na partida fria: tracker_ready falso (on_ready ainda não rodou).

    A pool fake existe (não-None) de propósito: prova que a guarda depende de
    tracker_ready/_ready_state, não de pool None — na produção a pool é None
    nesse momento, mas a guarda não pode depender só disso (janela de
    reconexão tem pool viva)."""
    guild_states: dict = {}
    pool_acquire = AsyncMock(side_effect=AssertionError('banco não pode ser tocado na partida'))
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            tracker_ready=False,
            pool=object(),
            pool_acquire=pool_acquire,
            pool_release=AsyncMock(),
        ),
    )
    return bot, guild_states, pool_acquire


def make_bot_reconectando() -> tuple[Bot, dict, AsyncMock]:
    """Bot na janela de reconexão: tracker_ready True (stale), pool existente,
    mas o ConnectionState está no meio do _delay_ready (_ready_state existe)."""
    guild_states: dict = {}
    pool_acquire = AsyncMock(side_effect=AssertionError('banco não pode ser tocado na partida'))
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            tracker_ready=True,
            pool=object(),
            pool_acquire=pool_acquire,
            pool_release=AsyncMock(),
            _connection=SimpleNamespace(_ready_state=asyncio.Queue()),
        ),
    )
    return bot, guild_states, pool_acquire


def guild_row(id_guild: int) -> dict:
    return {
        'id': id_guild,
        'custom': False,
        'mobile': True,
        'timezone': 'America/Sao_Paulo',
        'id_mvp_channel': None,
        'id_notification_role': 55,
    }


def make_bot_pronto(db_guild_row: dict | None) -> tuple[Bot, dict, AsyncMock]:
    """Bot pronto (comportamento atual, inalterado)."""
    conn = SimpleNamespace()
    conn.execute = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=db_guild_row)
    conn.fetch = AsyncMock(return_value=[])
    guild_states: dict = {}
    pool_acquire = AsyncMock(return_value=conn)
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            tracker_ready=True,
            pool_acquire=pool_acquire,
            pool_release=AsyncMock(),
        ),
    )
    return bot, guild_states, pool_acquire


# ---------------------------------------------------------------------------
# Parte A: partida fria (tracker_ready falso) — zero banco, zero exceção
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('handler', [on_guild_available, on_guild_join])
def test_handler_bot_nao_pronto_nao_toca_no_banco_nem_no_estado(handler):
    bot, guild_states, pool_acquire = make_bot_frio()

    asyncio.run(handler(cast(discord.Guild, make_guild(1)), bot))  # não pode levantar

    pool_acquire.assert_not_awaited()
    assert guild_states == {}


@pytest.mark.parametrize('handler', [on_guild_available, on_guild_join])
def test_handler_bot_nao_pronto_registra_info_sem_erro(handler, caplog):
    bot, _, _ = make_bot_frio()

    with caplog.at_level(logging.INFO, logger='laro'):
        asyncio.run(handler(cast(discord.Guild, make_guild(1)), bot))

    erros = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert erros == [], f'ERROR inesperado: {[r.getMessage() for r in erros]}'
    assert any('on_ready cuidará do carregamento' in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# Parte A: janela de reconexão (tracker_ready stale True, _ready_state ativo)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('handler', [on_guild_available, on_guild_join])
def test_handler_janela_de_reconexao_nao_toca_no_banco(handler):
    # tracker_ready ficou True do ciclo anterior, mas o burst de
    # guild_available/guild_join vem ANTES do on_ready da reconexão:
    # _ready_state (ConnectionState) existe durante o _delay_ready.
    bot, guild_states, pool_acquire = make_bot_reconectando()

    asyncio.run(handler(cast(discord.Guild, make_guild(1)), bot))

    pool_acquire.assert_not_awaited()
    assert guild_states == {}


# ---------------------------------------------------------------------------
# Parte A: comportamento ATUAL preservado quando o bot está pronto
# ---------------------------------------------------------------------------


def test_on_guild_available_bot_pronto_servidor_desconhecido_carrega_do_banco():
    bot, guild_states, pool_acquire = make_bot_pronto(db_guild_row=guild_row(1))

    asyncio.run(on_guild_available(cast(discord.Guild, make_guild(1)), bot))

    pool_acquire.assert_awaited()
    assert 1 in guild_states
    assert guild_states[1].mobile is True


def test_on_guild_join_bot_pronto_servidor_desconhecido_carrega_do_banco():
    bot, guild_states, pool_acquire = make_bot_pronto(db_guild_row=None)

    asyncio.run(on_guild_join(cast(discord.Guild, make_guild(2)), bot))

    pool_acquire.assert_awaited()
    assert 2 in guild_states


# ---------------------------------------------------------------------------
# ARTEFATO REAL do discord.py: ordem de partida guild_available → ready
# ---------------------------------------------------------------------------

GUILD_DATA = {
    'id': 123,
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

READY_USER = {
    'id': 42,
    'username': 'tester',
    'discriminator': '0001',
    'avatar': None,
    'bot': True,
}


def make_state_que_registra(bot_frio: Bot) -> tuple[discord_state.ConnectionState, list[tuple]]:
    """ConnectionState REAL; o dispatch de guild_available chama o handler REAL
    registrado (como no app.py) com o bot frio da partida."""
    eventos: list[tuple] = []

    def dispatch(event: str, *args) -> None:
        eventos.append((event, args))
        if event == 'guild_available':
            asyncio.get_running_loop().create_task(on_guild_available(args[0], bot_frio))

    conn_state = discord_state.ConnectionState(
        dispatch=dispatch,
        handlers={},
        hooks={},
        http=MagicMock(),
        intents=discord.Intents(guilds=True),
    )
    conn_state.guild_ready_timeout = 0.05
    return conn_state, eventos


def test_partida_real_guild_available_antes_do_ready(caplog):
    guild_states: dict = {}
    pool_acquire = AsyncMock(side_effect=AssertionError('banco não pode ser tocado na partida'))
    bot = cast(
        Bot,
        SimpleNamespace(
            guild_states=guild_states,
            tracker_ready=False,
            pool=object(),
            pool_acquire=pool_acquire,
            pool_release=AsyncMock(),
        ),
    )
    conn_state, eventos = make_state_que_registra(bot)

    async def partida():
        # READY: servidor chega como stub unavailable (parse_ready só o
        # adiciona ao estado e cria a fila _ready_state).
        ready_payload = {
            'user': dict(READY_USER),
            'guilds': [{**GUILD_DATA, 'unavailable': True}],
            'session_id': 'x',
            'shard': [0, 1],
        }
        conn_state.parse_ready(cast(Any, ready_payload))
        # GUILD_CREATE com unavailable=false: vai para a fila do _delay_ready.
        conn_state.parse_guild_create(cast(Any, {**GUILD_DATA, 'unavailable': False}))
        assert getattr(conn_state, '_ready_state', None) is not None
        await asyncio.sleep(0.3)  # _delay_ready roda: burst + ready

    with caplog.at_level(logging.INFO, logger='laro'):
        asyncio.run(partida())

    ordem = [evento for evento, _ in eventos]
    assert 'guild_available' in ordem and 'ready' in ordem
    # A PREMISSA QUEBRADA: guild_available despachado ANTES de ready.
    assert ordem.index('guild_available') < ordem.index('ready'), ordem

    # O handler REAL, ligado ao dispatch, não levanta, não registra ERROR,
    # não toca em guild_states nem no banco — on_ready cuidará do carregamento.
    pool_acquire.assert_not_awaited()
    assert guild_states == {}
    erros = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert erros == [], f'ERROR inesperado: {[r.getMessage() for r in erros]}'
