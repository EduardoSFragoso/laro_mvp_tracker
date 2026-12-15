"""Cooldown do comando !track, por (servidor, usuário).

Cada !track faz transação no banco e edita a mensagem do canal (rate limit
do Discord): limitar a frequência por usuário protege os dois. O cooldown
NÃO se aplica ao clique no select — ele é continuação de um !track já
aceito. O modal ➕ da mensagem viva é OUTRO ponto de entrada de rastreio e
hoje TAMBÉM não passa pelo cooldown (só pelo lock de consistência do canal).

Janela fixa (TRACK_COOLDOWN_SECS) sem variável de ambiente: é um limite de
proteção, não configuração operacional.
"""

from __future__ import annotations

import time
from collections.abc import Callable


# Janela mínima entre dois !track do mesmo usuário no mesmo servidor.
TRACK_COOLDOWN_SECS = 3
# Teto rígido do mapa: acima disso, entradas expiradas são removidas e, se
# ainda sobrar, as mais antigas são descartadas (o mapa nunca cresce sem limite).
_MAP_LIMIT = 1000

CooldownKey = tuple[int, int]  # (guild_id, user_id)


class Cooldown:
    """Cooldown com relógio injetável (testável sem dormir)."""

    def __init__(self, window_secs: float = TRACK_COOLDOWN_SECS, clock: Callable[[], float] = time.monotonic):
        self._window = window_secs
        self._clock = clock
        self._hits: dict[CooldownKey, float] = {}

    def check(self, key: CooldownKey) -> bool:
        """Registra a chamada e diz se ela passou (True) ou está na janela (False).

        Tentativas bloqueadas NÃO renovam a janela (o cooldown conta do
        rastreio aceito anterior).
        """
        now = self._clock()
        self._trim(now)
        last = self._hits.get(key)
        if last is not None and now - last < self._window:
            return False
        self._hits[key] = now
        return True

    def _trim(self, now: float) -> None:
        if len(self._hits) < _MAP_LIMIT:
            return
        for key, hit_at in list(self._hits.items()):
            if now - hit_at >= self._window:
                del self._hits[key]
        # Reserva espaço para a entrada que será gravada: o mapa nunca passa
        # do teto, descartando as mais antigas.
        while len(self._hits) >= _MAP_LIMIT:
            del self._hits[min(self._hits, key=self._hits.get)]  # type: ignore[arg-type,func-returns-value]


# Instância única usada pelo track_core (ponto de entrada do !track).
track_cooldown = Cooldown()
