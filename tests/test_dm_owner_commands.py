from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import discord

from laro.domain.bot import Bot
from laro.event import on_message as on_message_module


OWNER_ID = 7
BOT_ID = 999


class FakeDMChannel(discord.DMChannel):
    """Subclasse (DMChannel usa __slots__): passa nos isinstance e grava o .send."""

    send: AsyncMock  # anotação sobrepõe o método herdado para o pyright

    def __init__(self):
        self.send = AsyncMock()


def make_message(content: str, author_id: int = OWNER_ID) -> tuple[discord.Message, FakeDMChannel]:
    message = SimpleNamespace(content=content, author=SimpleNamespace(id=author_id), channel=FakeDMChannel())
    return cast(discord.Message, message), cast(FakeDMChannel, message.channel)


def make_bot(guilds: list | None = None, command_prefix: str = '!') -> Bot:
    return cast(
        Bot,
        SimpleNamespace(
            user=SimpleNamespace(id=BOT_ID),
            application=SimpleNamespace(owner=SimpleNamespace(id=OWNER_ID)),
            guilds=guilds or [],
            get_guild_state=lambda _guild_id: None,
            fetch_user=AsyncMock(),
            settings=SimpleNamespace(command_prefix=command_prefix),
            tracker_ready=True,
        ),
    )


class FakeMember:
    def __str__(self):
        return 'Dona'


# A dona do app consegue !guilds em DM (lista os servidores via embed).
def test_dm_owner_guilds():
    guild = SimpleNamespace(id=1, name='G1', owner_id=OWNER_ID, fetch_member=AsyncMock(return_value=FakeMember()))
    bot = make_bot(guilds=[guild])
    message, channel = make_message('!guilds')

    asyncio.run(on_message_module.on_message(bot, message))

    channel.send.assert_awaited_once()
    embed = channel.send.await_args.kwargs['embed']
    assert embed.title == 'Guilds'
    assert 'G1 | Dona | 1' in embed.fields[0].value


# !sync em DM responde o texto fixo atual.
def test_dm_owner_sync():
    bot = make_bot()
    message, channel = make_message('!sync')

    asyncio.run(on_message_module.on_message(bot, message))

    channel.send.assert_awaited_once_with('Slash commands are no longer used (commands are prefix-based).')


# !channels em DM responde com o embed de canais (vazio quando sem guild_state).
def test_dm_owner_channels():
    bot = make_bot()
    message, channel = make_message('!channels')

    asyncio.run(on_message_module.on_message(bot, message))

    embed = channel.send.await_args.kwargs['embed']
    assert embed.title == 'Channels'
    assert embed.fields[0].value == 'Empty'


# !notify com texto: uma DM por dono ÚNICO de servidor (dono repetido recebe uma só;
# dono None é pulado) e a confirmação com a contagem.
def test_dm_owner_notify_envia_uma_dm_por_dono_unico():
    users = {11: SimpleNamespace(send=AsyncMock()), 22: SimpleNamespace(send=AsyncMock())}
    guilds = [
        SimpleNamespace(id=1, owner_id=11),
        SimpleNamespace(id=2, owner_id=11),  # dono repetido
        SimpleNamespace(id=3, owner_id=22),
        SimpleNamespace(id=4, owner_id=None),  # sem dono: pulado
    ]
    bot = make_bot(guilds=guilds)
    bot.fetch_user = AsyncMock(side_effect=lambda user_id: users.get(user_id))
    message, channel = make_message('!notify manutencao')

    asyncio.run(on_message_module.on_message(bot, message))

    users[11].send.assert_awaited_once()  # dono repetido recebe UMA DM
    users[22].send.assert_awaited_once()
    channel.send.assert_awaited_once_with('Notification sent to 2 users.')


# !notify sem texto retorna sem enviar nada.
def test_dm_owner_notify_sem_texto_nao_envia():
    bot = make_bot()
    message, channel = make_message('!notify')

    asyncio.run(on_message_module.on_message(bot, message))

    channel.send.assert_not_awaited()
    cast(AsyncMock, bot.fetch_user).assert_not_awaited()


# Qualquer outra pessoa em DM não dispara nada (nem dispatcher, nem resposta).
def test_dm_de_outro_usuario_nao_processa_nada(monkeypatch):
    bot = make_bot()
    message, channel = make_message('!guilds', author_id=BOT_ID + 1)
    dispatch = AsyncMock()
    monkeypatch.setattr(on_message_module, '_dispatch_cmd', dispatch)

    asyncio.run(on_message_module.on_message(bot, message))

    channel.send.assert_not_awaited()
    dispatch.assert_not_awaited()


# COMPORTAMENTO ATUAL: os comandos de DM usam prefixo "!" fixo — COMMAND_PREFIX
# configurado (aqui '>>') não muda isso. O PR 4 pode reavaliar; hoje é assim.
def test_dm_usa_prefixo_fixo_independente_de_command_prefix(monkeypatch):
    bot = make_bot(command_prefix='>>')
    dispatch = AsyncMock()
    monkeypatch.setattr(on_message_module, '_dispatch_cmd', dispatch)

    # '!guilds' com COMMAND_PREFIX='>>': processa igual.
    message_bang, channel_bang = make_message('!guilds')
    asyncio.run(on_message_module.on_message(bot, message_bang))
    channel_bang.send.assert_awaited_once()

    # '>>guilds' em DM: não é reconhecido, nada acontece.
    message_prefix, channel_prefix = make_message('>>guilds')
    asyncio.run(on_message_module.on_message(bot, message_prefix))
    channel_prefix.send.assert_not_awaited()


# Mensagem de DM nunca chega ao dispatcher de servidores (que exige TextChannel).
def test_dm_nao_chega_ao_dispatcher_de_servidor(monkeypatch):
    bot = make_bot()
    message, _channel = make_message('!track Amon Ra')
    dispatch = AsyncMock()
    monkeypatch.setattr(on_message_module, '_dispatch_cmd', dispatch)

    asyncio.run(on_message_module.on_message(bot, message))

    dispatch.assert_not_awaited()
