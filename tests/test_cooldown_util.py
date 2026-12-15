"""Testes do cooldown do !track (PR 6).

- Cooldown real com relógio injetado: janela, chaves independentes, teto.
- Dispatch real de on_message: segundo !track na janela não chega ao
  track_by_message e reage ⏳; outros comandos do mesmo usuário não são
  bloqueados.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState
from laro.domain.track_type import TrackType
from laro.event.on_message import on_message
from laro.service import channel_service
from laro.util import cooldown_util
from laro.util.cooldown_util import TRACK_COOLDOWN_SECS, Cooldown


# Mesmo usuário dentro da janela é bloqueado; fora, passa.
def test_cooldown_bloqueia_dentro_da_janela_e_libera_fora():
    agora = 1000.0
    cooldown = Cooldown(window_secs=TRACK_COOLDOWN_SECS, clock=lambda: agora)
    chave = (7, 42)

    assert cooldown.check(chave) is True
    assert cooldown.check(chave) is False  # 0s depois

    agora += TRACK_COOLDOWN_SECS - 0.5
    assert cooldown.check(chave) is False  # ainda na janela

    agora += 0.5
    assert cooldown.check(chave) is True  # janela fechada


# Usuários e servidores diferentes não se afetam.
def test_cooldown_chaves_sao_independentes():
    cooldown = Cooldown(clock=lambda: 1000.0)

    assert cooldown.check((7, 42)) is True
    assert cooldown.check((7, 43)) is True  # outro usuário
    assert cooldown.check((8, 42)) is True  # outro servidor
    assert cooldown.check((7, 42)) is False  # a mesma chave segue bloqueada


# O mapa nunca passa do teto: entradas expiradas saem e, se ainda sobrar,
# as mais antigas são descartadas.
def test_cooldown_mapa_tem_teto_rigido():
    agora = 0.0
    cooldown = Cooldown(clock=lambda: agora)

    for i in range(1500):
        assert cooldown.check((i, i)) is True  # chaves novas sempre passam

    assert len(cooldown._hits) <= 1000

    # Expiração: todas as entradas velhas saem quando o relógio anda.
    agora += TRACK_COOLDOWN_SECS + 1
    cooldown.check((999_999, 1))  # dispara o trim
    assert len(cooldown._hits) == 1


# ---------------------------------------------------------------------------
# Dispatch real de on_message com mensagens fake.
# ---------------------------------------------------------------------------


def make_track_message(user_id: int, content: str) -> discord.Message:
    message = MagicMock(spec=discord.Message)
    message.content = content
    message.author = SimpleNamespace(id=user_id, bot=False)
    message.guild = SimpleNamespace(id=7)
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 5
    message.channel = channel
    message.add_reaction = AsyncMock()
    return cast(discord.Message, message)


def make_bot_for_dispatch() -> tuple[Bot, GuildState]:
    guild_state = GuildState(id_guild=7)
    guild_state.channel_states = {5: ChannelState(id_channel=5, id_guild=7, type=TrackType.MVP)}
    bot = cast(
        Bot,
        SimpleNamespace(
            user=SimpleNamespace(id=1),
            tracker_ready=True,
            settings=SimpleNamespace(command_prefix='!'),
            get_guild_state=lambda gid: guild_state,
        ),
    )
    return bot, guild_state


@pytest.fixture()
def _cooldown_controlado(monkeypatch):
    agora = 1000.0
    cooldown = Cooldown(clock=lambda: agora)
    monkeypatch.setattr(cooldown_util, 'track_cooldown', cooldown)
    return cooldown, agora


def test_segundo_track_na_janela_reage_e_nao_chama_track(monkeypatch, _cooldown_controlado):
    bot, _guild_state = make_bot_for_dispatch()
    track_by_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'validate_channel', lambda bot, channel: None)
    monkeypatch.setattr(channel_service, 'track_by_message', track_by_message)

    primeira = make_track_message(42, '!track mola')
    segunda = make_track_message(42, '!track mola')

    asyncio.run(on_message(bot, primeira))
    track_by_message.assert_awaited_once()
    cast(AsyncMock, primeira.add_reaction).assert_not_awaited()

    asyncio.run(on_message(bot, segunda))
    # Bloqueado: reage ⏳, sem texto e sem nova execução do rastreio.
    cast(AsyncMock, segunda.add_reaction).assert_awaited_once_with('⏳')
    track_by_message.assert_awaited_once()


def test_outros_comandos_do_mesmo_usuario_nao_sao_bloqueados(monkeypatch, _cooldown_controlado):
    bot, _guild_state = make_bot_for_dispatch()
    monkeypatch.setattr(channel_service, 'validate_channel', lambda bot, channel: None)
    monkeypatch.setattr(channel_service, 'track_by_message', AsyncMock())
    woe_core = AsyncMock()
    from laro.command import woe

    monkeypatch.setattr(woe, 'woe_core', woe_core)

    # !track consome a janela do usuário...
    asyncio.run(on_message(bot, make_track_message(42, '!track mola')))

    # ...mas !woe do mesmo usuário no mesmo instante passa normalmente.
    mensagem_woe = make_track_message(42, '!woe')
    asyncio.run(on_message(bot, mensagem_woe))

    woe_core.assert_awaited_once()
    cast(AsyncMock, mensagem_woe.add_reaction).assert_not_awaited()


def test_usuarios_diferentes_no_mesmo_canal_nao_se_bloqueiam(monkeypatch, _cooldown_controlado):
    bot, _guild_state = make_bot_for_dispatch()
    track_by_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'validate_channel', lambda bot, channel: None)
    monkeypatch.setattr(channel_service, 'track_by_message', track_by_message)

    asyncio.run(on_message(bot, make_track_message(42, '!track mola')))
    asyncio.run(on_message(bot, make_track_message(43, '!track mola')))

    assert track_by_message.await_count == 2


# O cooldown NÃO se aplica ao clique no select (a seleção completa um comando
# já aceito): mesmo com a janela do usuário consumida pelo !track, o select
# do autor chama update_track_time normalmente.
def test_select_nao_passa_pelo_cooldown(monkeypatch, _cooldown_controlado):
    from laro.domain.models import Mvp
    from laro.ui.channel_views import TrackSelect

    bot, _guild_state = make_bot_for_dispatch()
    monkeypatch.setattr(channel_service, 'validate_channel', lambda bot, channel: None)
    track_by_message = AsyncMock()
    monkeypatch.setattr(channel_service, 'track_by_message', track_by_message)
    update_track_time = AsyncMock(return_value='ok')
    monkeypatch.setattr(channel_service, 'update_track_time', update_track_time)

    # O !track consome a janela de (7, 42).
    asyncio.run(on_message(bot, make_track_message(42, '!track mola')))
    track_by_message.assert_awaited_once()

    # O clique no select do mesmo usuário NÃO é bloqueado pelo cooldown.
    mvp = Mvp(id=1, name='Mola', map='moc_pryd06', t1=60, t2=70)
    select = TrackSelect(bot=bot, opts=[mvp], mins_ago=0, user_time=None)
    monkeypatch.setattr(TrackSelect, 'values', property(lambda self: ['1']))
    edit_message = AsyncMock()
    interaction = cast(
        discord.Interaction,
        SimpleNamespace(
            guild_id=7,
            channel_id=5,
            user=SimpleNamespace(id=42),
            response=SimpleNamespace(edit_message=edit_message),
        ),
    )

    asyncio.run(select.callback(interaction))

    update_track_time.assert_awaited_once()
    edit_message.assert_awaited_once()
