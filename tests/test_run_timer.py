"""Testes do timer à prova de exceção (PR 6, Parte A).

- _run_timer (REAL, de src/app.py): exceção em um dos timers não encerra o
  loop — o ciclo seguinte roda e o outro timer não é afetado; CancelledError
  continua propagando (o TaskGroup precisa poder cancelar).
- TrackTimer.timer (REAL): erro em um canal não impede os outros de serem
  atualizados; CancelledError propaga.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

import app
from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState, Mvp, TrackEntryState
from laro.domain.track_type import TrackType
from laro.service import channel_service
from laro.timer import event_timer, track_timer


def make_bot() -> tuple:
    guild_state = GuildState(id_guild=1)
    bot = cast(
        Bot,
        SimpleNamespace(
            tracker_ready=True,
            settings=SimpleNamespace(timer_delay_secs=0),
            guilds=[SimpleNamespace(id=1)],
            get_guild_state=lambda gid: guild_state,
        ),
    )
    return bot, guild_state


# PASSO 0 (premissa): no código ATUAL, uma exceção dentro do track_timer
# encerra o _run_timer (e, no TaskGroup, o processo do bot).
def test_run_timer_excecao_no_track_timer_nao_encerra_o_loop(monkeypatch):
    chamadas = {'event': 0, 'track': 0}

    async def fake_event_timer(bot):
        chamadas['event'] += 1

    async def fake_track_timer(bot):
        chamadas['track'] += 1
        if chamadas['track'] == 1:
            raise RuntimeError('boom no track_timer')

    dormidas = 0

    async def fake_sleep(secs):
        nonlocal dormidas
        dormidas += 1
        if dormidas >= 3:
            raise asyncio.CancelledError  # encerra o loop após 3 ciclos completos

    monkeypatch.setattr(event_timer.EventTimer, 'timer', staticmethod(fake_event_timer))
    monkeypatch.setattr(track_timer.TrackTimer, 'timer', staticmethod(fake_track_timer))
    monkeypatch.setattr(app.asyncio, 'sleep', fake_sleep)

    bot, _ = make_bot()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app._run_timer(bot))

    # O erro no 1º ciclo não impediu o event_timer nem os ciclos seguintes.
    assert chamadas['event'] == 3
    assert chamadas['track'] == 3


# PASSO 0 (premissa): no código ATUAL, erro em um canal aborta o TrackTimer
# antes de atualizar o canal seguinte.
def test_track_timer_erro_em_um_canal_nao_impede_o_outro(monkeypatch):
    bot, guild_state = make_bot()
    canal_1 = ChannelState(id_channel=1, id_guild=1, type=TrackType.MVP)
    canal_2 = ChannelState(id_channel=2, id_guild=1, type=TrackType.MVP)
    for canal in (canal_1, canal_2):
        canal.entry_states.append(
            TrackEntryState(
                entry=Mvp(id=1, name='E1', map='moc_pryd06', t1=60, t2=70),
                track_time=datetime.now() - timedelta(minutes=5),
                t1=60,
                t2=70,
            )
        )
    guild_state.channel_states = {1: canal_1, 2: canal_2}
    atualizados: list[int] = []

    async def fake_update_channel_message(bot, channel_state):
        atualizados.append(channel_state.id_channel)
        if channel_state.id_channel == 1:
            raise RuntimeError('boom no canal 1')

    monkeypatch.setattr(channel_service, 'update_channel_message', fake_update_channel_message)
    monkeypatch.setattr(channel_service, 'update_notification', AsyncMock())

    asyncio.run(track_timer.TrackTimer.timer(bot))

    assert atualizados == [1, 2]  # o canal 2 é atualizado mesmo com erro no 1


# CancelledError NÃO pode ser engolido pelo try/except por canal.
def test_track_timer_cancellederror_propaga(monkeypatch):
    bot, guild_state = make_bot()
    canal_1 = ChannelState(id_channel=1, id_guild=1, type=TrackType.MVP)
    canal_1.entry_states.append(
        TrackEntryState(
            entry=Mvp(id=1, name='E1', map='moc_pryd06', t1=60, t2=70),
            track_time=datetime.now() - timedelta(minutes=5),
            t1=60,
            t2=70,
        )
    )
    guild_state.channel_states = {1: canal_1}

    async def fake_update_channel_message(bot, channel_state):
        raise asyncio.CancelledError

    monkeypatch.setattr(channel_service, 'update_channel_message', fake_update_channel_message)
    monkeypatch.setattr(channel_service, 'update_notification', AsyncMock())

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(track_timer.TrackTimer.timer(bot))
