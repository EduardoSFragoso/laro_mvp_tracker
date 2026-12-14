"""CARACTERIZAÇÃO (PR 5, sem consertar): init_channel com canal guardado inexistente.

Quando o id_mvp_channel salvo no banco não existe mais no Discord (canal
apagado, bot sem acesso), init_channel retorna cedo (channel is None →
return, channel_service.py L236-237): sem exceção, sem tocar no Discord e
sem atualizar nada. O ChannelState continua com id_message/id_help_message
antigos (podem apontar para mensagens de um canal que sumiu) e o servidor
fica sem painel até alguém reconfigurar o canal.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from laro.domain.bot import Bot
from laro.domain.models import ChannelState
from laro.domain.track_type import TrackType
from laro.service import channel_service


@pytest.fixture
def bot() -> object:
    # guild sem text_channels: get_channel_from_guild não acha o canal
    # guardado → channel None → init_channel retorna cedo.
    return SimpleNamespace(guilds=[SimpleNamespace(id=888, text_channels=[])])


def test_init_channel_canal_guardado_inexistente_nao_lanca_nem_toca_no_discord(bot, monkeypatch):
    # Prova que a saída cedo não toca no Discord: qualquer chamada de envio/
    # atualização quebraria o teste.
    monkeypatch.setattr(channel_service, 'update_channel_message', AsyncMock())
    monkeypatch.setattr(channel_service, 'send_help_message', AsyncMock())
    channel_state = ChannelState(id_channel=42, id_guild=888, type=TrackType.MVP)
    channel_state.id_message = 111
    channel_state.id_help_message = 222

    resultado = asyncio.run(channel_service.init_channel(cast(Bot, bot), channel_state))

    assert resultado is None  # retorno cedo, sem exceção
    channel_service.update_channel_message.assert_not_awaited()
    channel_service.send_help_message.assert_not_awaited()
    # Estado intocado: mensagens antigas seguem lá (stale), nada foi recriado.
    assert channel_state.id_message == 111
    assert channel_state.id_help_message == 222
