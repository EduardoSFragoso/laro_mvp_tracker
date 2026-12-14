"""Teste do ARTEFATO REAL do discord.py (premissa do PR 4 — proteção do banco).

A proteção implementada no PR 4 (load_database não apaga servidores ausentes
de bot.guilds) se apoia numa premissa da biblioteca: uma queda momentânea de
gateway NÃO remove o servidor do estado do bot. Este teste usa o
ConnectionState REAL instalado (discord/state.py, 2.7.1) para travar essa
premissa:

- parse_guild_delete com unavailable=true → dispatch('guild_unavailable'),
  NUNCA 'guild_remove' (state.py ~L1351-1356);
- parse_guild_create de servidor que volta de indisponível (payload com
  unavailable=false) → dispatch('guild_available'), NUNCA 'guild_join'
  (state.py ~L1331-1334).

Se uma versão futura do discord.py mudar isso (ex.: passar a remover o
servidor do estado na indisponibilidade), o load_database voltaria a enxergar
o servidor como ausente — este teste falha e força a revisão da proteção.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import discord
from discord import state as discord_state


# Payload mínimo que o discord.Guild aceita (campos sem default no __init__).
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


def make_state() -> tuple[discord_state.ConnectionState, list[str]]:
    """ConnectionState REAL da biblioteca, com dispatcher que registra os eventos.

    Intents.guilds sem members: _chunk_guilds fica False, então o
    parse_guild_create despacha direto (sem tarefa de chunking no http).
    """
    eventos: list[str] = []

    def dispatch(event: str, *args) -> None:
        eventos.append(event)

    intents = discord.Intents(guilds=True)
    conn_state = discord_state.ConnectionState(
        dispatch=dispatch,
        handlers={},
        hooks={},
        http=MagicMock(),
        intents=intents,
    )
    return conn_state, eventos


def test_guild_delete_indisponivel_nao_remove_servidor_do_estado():
    conn_state, eventos = make_state()
    data = {**GUILD_DATA, 'unavailable': False}
    guild = discord.Guild(state=conn_state, data=cast(Any, data))
    conn_state._guilds[guild.id] = guild

    # Payload GUILD_DELETE de queda momentânea de gateway.
    conn_state.parse_guild_delete({'id': '123', 'unavailable': True})

    assert eventos == ['guild_unavailable'], f'eventos despachados: {eventos}'
    assert guild.unavailable is True
    # O servidor CONTINUA no estado do bot (bot.guilds não o perde).
    assert 123 in conn_state._guilds


def test_guild_create_de_volta_de_indisponivel_nao_e_guild_join():
    conn_state, eventos = make_state()
    data = {**GUILD_DATA, 'unavailable': False}
    guild = discord.Guild(state=conn_state, data=cast(Any, data))
    conn_state._guilds[guild.id] = guild

    # Simula a queda (GUILD_DELETE unavailable=true)…
    conn_state.parse_guild_delete({'id': '123', 'unavailable': True})
    assert eventos == ['guild_unavailable']
    # …e o retorno (GUILD_CREATE com unavailable=false no payload).
    conn_state.parse_guild_create(cast(Any, {**GUILD_DATA, 'unavailable': False}))

    assert eventos == ['guild_unavailable', 'guild_available'], f'eventos despachados: {eventos}'
    assert 123 in conn_state._guilds


# Contraste (garante que o dispatcher não está "sempre em silêncio"): saída REAL
# do servidor (GUILD_DELETE sem unavailable) despacha guild_remove e remove do
# estado — é por isso que on_guild_remove continua sendo a limpeza correta.
def test_guild_delete_sem_unavailable_e_saida_real():
    conn_state, eventos = make_state()
    data = {**GUILD_DATA, 'unavailable': False}
    guild = discord.Guild(state=conn_state, data=cast(Any, data))
    conn_state._guilds[guild.id] = guild

    conn_state.parse_guild_delete({'id': '123'})

    assert eventos == ['guild_remove'], f'eventos despachados: {eventos}'
    assert 123 not in conn_state._guilds
    assert cast(SimpleNamespace, guild).id == 123  # guild real da biblioteca
