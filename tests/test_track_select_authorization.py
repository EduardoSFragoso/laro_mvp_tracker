"""Testes do TrackView/TrackSelect (PR 6): só quem usou o !track escolhe.

Segue o padrão de tests/test_confirmation_authorization.py com as classes
reais de src/laro/ui/channel_views.py.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import discord

from laro.domain.bot import Bot
from laro.domain.models import ChannelState, GuildState, Mvp
from laro.domain.track_type import TrackType
from laro.service import channel_service
from laro.ui.channel_views import TrackSelect, TrackView


def make_mvp(id_mvp: int) -> Mvp:
    return Mvp(id=id_mvp, name=f'MVP {id_mvp}', map='moc_pryd06', t1=60, t2=70)


def make_view(requester_id: int) -> TrackView:
    bot = cast(Bot, SimpleNamespace())
    return TrackView(bot=bot, opts=[make_mvp(1), make_mvp(2)], mins_ago=0, user_time=None, requester_id=requester_id)


# O autor do !track é aceito no select.
def test_track_view_aceita_o_autor_do_comando():
    view = make_view(requester_id=42)
    response = AsyncMock()
    interaction = cast(
        discord.Interaction,
        SimpleNamespace(user=SimpleNamespace(id=42), response=SimpleNamespace(send_message=response)),
    )

    assert asyncio.run(view.interaction_check(interaction)) is True
    response.assert_not_awaited()


# Outra pessoa do canal é rejeitada com mensagem efêmera e o clique é ignorado
# — mesmo que tenha Gerenciar Servidor (aqui só quem pediu pode escolher).
def test_track_view_rejeita_outro_usuario_com_mensagem_efemera():
    view = make_view(requester_id=42)
    response = AsyncMock()
    interaction = cast(
        discord.Interaction,
        SimpleNamespace(user=SimpleNamespace(id=99), response=SimpleNamespace(send_message=response)),
    )

    assert asyncio.run(view.interaction_check(interaction)) is False
    response.assert_awaited_once_with('Apenas quem usou o comando pode escolher.', ephemeral=True)

    # Ter Gerenciar Servidor NÃO autoriza: a regra é ser quem pediu.
    admin_response = AsyncMock()
    interaction_admin = cast(
        discord.Interaction,
        SimpleNamespace(
            user=SimpleNamespace(id=99, guild_permissions=SimpleNamespace(manage_guild=True)),
            response=SimpleNamespace(send_message=admin_response),
        ),
    )

    assert asyncio.run(view.interaction_check(interaction_admin)) is False
    admin_response.assert_awaited_once_with('Apenas quem usou o comando pode escolher.', ephemeral=True)


# O callback do select REAL chama update_track_time quando a interação passa
# (o autor) — prova de que a rejeição acima é o que impede o rastreio alheio.
def test_track_select_do_autor_chama_update_track_time(monkeypatch):
    guild_state = GuildState(id_guild=7)
    guild_state.channel_states = {5: ChannelState(id_channel=5, id_guild=7, type=TrackType.MVP)}
    bot = cast(Bot, SimpleNamespace(get_guild_state=lambda gid: guild_state))
    select = TrackSelect(bot=bot, opts=[make_mvp(1), make_mvp(2)], mins_ago=0, user_time=None)
    # Select.values é propriedade só de leitura do discord.py (vem do payload
    # da interação); o fake injeta a escolha '2' (MVP id 2).
    monkeypatch.setattr(TrackSelect, 'values', property(lambda self: ['2']))
    update_track_time = AsyncMock(return_value='ok')
    monkeypatch.setattr(channel_service, 'update_track_time', update_track_time)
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
    call = update_track_time.await_args
    assert call is not None and call.args[6] == 42  # id_user é o do autor
    edit_message.assert_awaited_once()
