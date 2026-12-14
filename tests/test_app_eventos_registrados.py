"""Teste do ARTEFATO REAL do app: handlers de servidor registrados no bot.

Importa o src/app.py REAL em um subprocesso (PYTHONPATH=src) e confere que
on_guild_join, on_guild_remove, on_guild_available e on_guild_unavailable
estão registrados no bot. O import do app é seguro: load_settings tolera
ambiente sem .env (campos voltam None/default) e nenhuma conexão é aberta.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

PROBE = (
    'import app\n'
    "handlers = ['on_guild_join', 'on_guild_remove', 'on_guild_available', 'on_guild_unavailable']\n"
    'missing = [h for h in handlers if not callable(getattr(app.bot, h, None))]\n'
    "print('MISSING:' + ','.join(missing) if missing else 'OK')\n"
)


def test_app_registra_os_quatro_handlers_de_servidor():
    env = {**os.environ, 'PYTHONPATH': 'src'}
    result = subprocess.run(
        [sys.executable, '-c', PROBE],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f'import do app falhou: {result.stderr}'
    assert result.stdout.strip() == 'OK', result.stdout
