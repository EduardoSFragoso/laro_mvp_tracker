"""Testes do ARTEFATO REAL dos scripts de backup e restauração (PR 8).

Executam o scripts/backup_laro.sh e o scripts/restore_test.sh REAIS via
subprocess, com executáveis falsos de `docker` e `curl` na frente do PATH
(registrando os argumentos) e diretórios temporários — sem rede e sem
segredo nenhum. Travam o contrato do backup: validação antes do upload
(dump vazio/truncado/sem tabelas não sobrescreve o objeto bom no OCI),
nada de dump parcial, ping /fail em falha, rotação só de *.sql.gz e
nenhuma URL no arquivo. E provam o .gitignore com o git de verdade.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


RAIZ = Path(__file__).resolve().parent.parent


def achar_bash() -> str | None:
    """bash de verdade (Git Bash), nunca o stub do WSL que o Windows expõe
    em C:\\Windows\\System32\\bash.exe."""
    bash = shutil.which('bash')
    if bash and 'system32' not in bash.lower():
        return bash
    candidatos = [
        r'C:\Program Files\Git\bin\bash.exe',
        r'C:\Program Files (x86)\Git\bin\bash.exe',
        '/usr/bin/bash',
    ]
    for candidato in candidatos:
        if Path(candidato).exists():
            return candidato
    return None


BASH = achar_bash()

pytestmark = pytest.mark.skipif(
    BASH is None,
    reason='bash não disponível neste ambiente — testes de shell pulados',
)


# Dump plain-SQL válido: >1024 bytes descompactados, linha final do pg_dump e
# as tabelas essenciais (guild e mvp).
def dump_bom() -> str:
    linhas = ['--', '-- dump de teste', '--', 'CREATE TABLE public.guild (', ');', 'CREATE TABLE public.mvp (', ');']
    linhas += [f'-- linha de enchimento {i}' for i in range(120)]
    linhas.append('PostgreSQL database dump complete')
    return '\n'.join(linhas) + '\n'


def dump_sem_enchimento() -> str:
    return (
        'CREATE TABLE public.mvp ();\n'
        'CREATE TABLE public.guild ();\n'
        'PostgreSQL database dump complete\n'
    )


PAR_URL = 'https://par.exemplo/objecto?par=escrita'
HC_URL = 'https://hc.exemplo/ping/backup-laro'


class Fakes:
    """Ambiente de execução: binários falsos de docker/curl + diretórios."""

    def __init__(self, tmp_path: Path, dump: Path | None, docker_falha: bool = False, curl_falha: bool = False):
        self.base = tmp_path
        self.bin_dir = tmp_path / 'bin'
        self.bin_dir.mkdir(parents=True)
        self.backup_dir = tmp_path / 'backup_laro'
        self.backup_dir.mkdir(parents=True)
        self.log = tmp_path / 'fakes.log'

        def script_fake(nome: str, corpo: str) -> None:
            caminho = self.bin_dir / nome
            caminho.write_text(corpo, encoding='utf-8', newline='\n')
            caminho.chmod(0o755)

        falha_docker = '\nexit 1\n' if docker_falha else ''
        falha_curl = '\nexit 22\n' if curl_falha else ''
        gato = f'cat "{dump.as_posix()}"' if dump else 'true'
        script_fake(
            'docker',
            '#!/bin/bash\n'
            f'echo "docker $*" >> "{self.log.as_posix()}"\n'
            f'{falha_docker}'
            f'{gato}\n',
        )
        # curl registra a operação completa e pode falhar (exit 22 = HTTP >= 400).
        script_fake(
            'curl',
            '#!/bin/bash\n'
            f'echo "curl $*" >> "{self.log.as_posix()}"\n'
            f'{falha_curl}'
            'exit 0\n',
        )

        self.par_file = tmp_path / 'par_url'
        self.par_file.write_text(PAR_URL + '\n', encoding='utf-8')
        self.hc_file = tmp_path / 'hc_url'
        self.hc_file.write_text(HC_URL + '\n', encoding='utf-8')

    def env(self) -> dict:
        env = os.environ.copy()
        env['PATH'] = f'{self.bin_dir}{os.pathsep}{env["PATH"]}'
        env['BACKUP_DIR'] = str(self.backup_dir)
        env['PAR_URL_FILE'] = str(self.par_file)
        env['HC_URL_FILE'] = str(self.hc_file)
        return env

    def chamadas(self) -> list[str]:
        return self.log.read_text(encoding='utf-8').splitlines() if self.log.exists() else []

    def puts(self) -> list[str]:
        return [c for c in self.chamadas() if '-X PUT' in c or ' -X' in c and 'PUT' in c]

    def pings_sucesso(self) -> list[str]:
        return [c for c in self.chamadas() if c.startswith('curl') and '/fail' not in c and '-X' not in c]

    def pings_falha(self) -> list[str]:
        return [c for c in self.chamadas() if '/fail' in c]

    def dumps_no_diretorio(self) -> list[str]:
        return sorted(p.name for p in self.backup_dir.glob('*.sql.gz'))

    def rodar_backup(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [BASH, str(RAIZ / 'scripts' / 'backup_laro.sh')],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
        )


def verificar_falha(
    fakes: Fakes,
    resultado: subprocess.CompletedProcess,
    esperado_put: bool = False,
    dumps_antes: list[str] | None = None,
) -> None:
    """Contrato comum de toda falha: exit != 0, nenhum .sql.gz NOVO, ping /fail,
    nenhum ping de sucesso e (salvo falha de upload) nenhum PUT."""
    assert resultado.returncode != 0, f'saída: {resultado.stdout} {resultado.stderr}'
    restantes = fakes.dumps_no_diretorio()
    assert restantes == (dumps_antes or []), f'dumps deixados: {restantes}'
    assert fakes.pings_sucesso() == [], 'ping de sucesso não deveria ter ocorrido'
    assert fakes.pings_falha() != [], 'ping /fail deveria ter sido tentado'
    if esperado_put:
        assert fakes.puts() != []
    else:
        assert fakes.puts() == [], f'PUT indevido: {fakes.puts()}'


def test_caminho_feliz_dump_valido_umask_e_rotacao(tmp_path):
    fakes = Fakes(tmp_path, dump=None)
    # Dump válido é gerado pelo docker fake na hora (via FAKE não: conteúdo embutido).
    dump_arquivo = tmp_path / 'dump_ok.sql'
    dump_arquivo.write_text(dump_bom(), encoding='utf-8', newline='\n')
    fakes2 = Fakes(tmp_path / 'segunda', dump=dump_arquivo)
    # Arquivos antigos para a rotação: um .sql.gz de 10 dias e um .txt de 10 dias.
    antigo_gz = fakes2.backup_dir / '20260101_000000.sql.gz'
    antigo_gz.write_bytes(b'x')
    antigo_gz.touch()
    os.utime(antigo_gz, (1_000_000_000, 1_000_000_000))  # ~2001
    antigo_txt = fakes2.backup_dir / 'anotacao.txt'
    antigo_txt.write_text('x', encoding='utf-8')
    os.utime(antigo_txt, (1_000_000_000, 1_000_000_000))

    resultado = fakes2.rodar_backup()

    assert resultado.returncode == 0, f'saída: {resultado.stdout} {resultado.stderr}'
    # Exatamente UM PUT com a URL do PAR.
    puts = fakes2.puts()
    assert len(puts) == 1 and PAR_URL in puts[0], puts
    # Ping de sucesso (sem /fail) e nenhum ping de falha.
    assert len(fakes2.pings_sucesso()) == 1
    assert fakes2.pings_falha() == []
    # Dump novo existe, com permissão 600 (umask 077), e o antigo .sql.gz saiu.
    dumps = fakes2.dumps_no_diretorio()
    assert len(dumps) == 1
    if os.name == 'posix':
        # No Windows o stat() do Python não reflete o modo POSIX (chmod do
        # Git Bash vale só na visão MSYS2); a checagem rígida fica para a CI
        # em Linux. Aqui basta o script ter umask 077 e chmod 600.
        modo = (fakes2.backup_dir / dumps[0]).stat().st_mode & 0o777
        assert modo == 0o600, oct(modo)
    else:
        texto_script = (RAIZ / 'scripts' / 'backup_laro.sh').read_text(encoding='utf-8')
        assert 'umask 077' in texto_script
        assert 'chmod 600' in texto_script
    assert antigo_gz not in list(fakes2.backup_dir.iterdir())
    # Rotação NÃO apaga o que não é *.sql.gz.
    assert antigo_txt.exists()
    # Nenhuma URL impressa na saída.
    assert PAR_URL not in resultado.stdout and HC_URL not in resultado.stdout


def test_dump_vazio_nao_sobe_nem_pinga_sucesso(tmp_path):
    dump_vazio = tmp_path / 'vazio.sql'
    dump_vazio.write_text('', encoding='utf-8')
    fakes = Fakes(tmp_path / 'c1', dump=dump_vazio)

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado)


def test_dump_truncado_sem_linha_final_nao_sobe(tmp_path):
    # Truncado = texto cortado antes da linha final (gzip continua válido).
    completo = dump_bom()
    truncado = completo[: completo.index('PostgreSQL database dump complete') - 10]
    dump_trunc = tmp_path / 'trunc.sql'
    dump_trunc.write_text(truncado, encoding='utf-8')
    fakes = Fakes(tmp_path / 'c2', dump=dump_trunc)

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado)


def test_dump_sem_as_tabelas_nao_sobe(tmp_path):
    sem_tabelas = '\n'.join(
        [f'-- linha {i}' for i in range(120)] + ['PostgreSQL database dump complete']
    )
    dump_sem = tmp_path / 'sem.sql'
    dump_sem.write_text(sem_tabelas + '\n', encoding='utf-8')
    fakes = Fakes(tmp_path / 'c3', dump=dump_sem)

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado)


def test_docker_com_erro_pipefail_nao_deixa_dump_parcial(tmp_path):
    fakes = Fakes(tmp_path / 'c4', dump=None, docker_falha=True)

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado)
    # NADA pode sobrar no diretório: nem .sql.gz, nem o temporário .dump_tmp.
    assert list(fakes.backup_dir.iterdir()) == [], list(fakes.backup_dir.iterdir())


def test_dump_pequeno_mas_valido_nao_sobe_menor_que_minimo(tmp_path):
    # Válido (linha final e tabelas), porém menor que 1024 bytes descompactado:
    # só a checagem de tamanho pode pegá-lo.
    dump_arquivo = tmp_path / 'pequeno.sql'
    dump_arquivo.write_text(dump_sem_enchimento(), encoding='utf-8')
    fakes = Fakes(tmp_path / 'c6', dump=dump_arquivo)

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado)


def test_upload_falhando_preserva_dumps_antigos_da_rotacao(tmp_path):
    dump_arquivo = tmp_path / 'dump_ok2.sql'
    dump_arquivo.write_text(dump_bom(), encoding='utf-8')
    fakes = Fakes(tmp_path / 'c5', dump=dump_arquivo, curl_falha=True)
    # Dump antigo (> 7 dias): a rotação só pode rodar DEPOIS do upload ok.
    antigo = fakes.backup_dir / '20260101_000000.sql.gz'
    antigo.write_bytes(b'x')
    antigo.touch()
    os.utime(antigo, (1_000_000_000, 1_000_000_000))

    resultado = fakes.rodar_backup()

    verificar_falha(fakes, resultado, esperado_put=True, dumps_antes=['20260101_000000.sql.gz'])
    assert antigo.exists(), 'rotação rodou antes do upload bem-sucedido'


# ---------------------------------------------------------------------------
# Higiene do artefato
# ---------------------------------------------------------------------------


def test_script_de_backup_nao_tem_nenhuma_url():
    texto = (RAIZ / 'scripts' / 'backup_laro.sh').read_text(encoding='utf-8')
    assert 'http://' not in texto and 'https://' not in texto


def test_script_de_backup_valida_o_gzip_antes_do_upload():
    # gzip -t é a validação de integridade do stream; tem que vir ANTES do PUT.
    # (o padrão inclui o "if !": um comentário não conta como validação)
    texto = (RAIZ / 'scripts' / 'backup_laro.sh').read_text(encoding='utf-8')
    pos_gzip_t = texto.find('if ! gzip -t "$TMP"')
    assert pos_gzip_t != -1, 'script não valida o dump com gzip -t'
    assert pos_gzip_t < texto.find('-X PUT'), 'gzip -t precisa vir antes do upload'


def test_restore_test_limpa_o_container_mesmo_quando_o_docker_falha():
    # O trap do restore_test.sh tem que remover o contêiner mesmo quando o
    # docker run falha (Ctrl-C incluído): o docker falso registra as chamadas
    # e falha apenas no `run`.
    base = RAIZ / 'tests' / '.tmp_restore_trap'
    bin_dir = base / 'bin'
    bin_dir.mkdir(parents=True, exist_ok=True)
    log = base / 'fakes.log'
    fake = bin_dir / 'docker'
    fake.write_text(
        '#!/bin/bash\n'
        f'echo "docker $*" >> "{log.as_posix()}"\n'
        'case "$1" in run) exit 1 ;; esac\n'
        'exit 0\n',
        encoding='utf-8',
        newline='\n',
    )
    fake.chmod(0o755)
    # Projeto mínimo: COMPOSE_FILE com imagem do db + sql/laro.sql ao lado.
    proj = base / 'proj'
    proj.mkdir(exist_ok=True)
    (proj / 'docker-compose.yml').write_text(
        'services:\n  db:\n    image: postgres:16\n', encoding='utf-8', newline='\n'
    )
    sql = proj / 'sql'
    sql.mkdir(exist_ok=True)
    (sql / 'laro.sql').write_text('CREATE TABLE mvp (id bigint);\n', encoding='utf-8', newline='\n')
    backup = base / 'backup'
    backup.mkdir(exist_ok=True)
    (backup / '20260101_000000.sql.gz').write_bytes(b'x')

    try:
        env = os.environ.copy()
        env['PATH'] = f'{bin_dir}{os.pathsep}{env["PATH"]}'
        env['BACKUP_DIR'] = str(backup)
        env['COMPOSE_FILE'] = str(proj / 'docker-compose.yml')
        resultado = subprocess.run(
            [BASH, str(RAIZ / 'scripts' / 'restore_test.sh')],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        chamadas = log.read_text(encoding='utf-8').splitlines() if log.exists() else []
    finally:
        shutil.rmtree(base, ignore_errors=True)

    assert resultado.returncode != 0, resultado.stdout
    assert any('run' in c for c in chamadas), chamadas
    # O trap limpou o contêiner mesmo com o run falhando (chamada explícita
    # `docker rm -f`; a linha do run contém "--rm" e não conta).
    assert any(c.startswith('docker rm -f') for c in chamadas), chamadas


def test_script_de_restore_nao_tem_nenhuma_url():
    texto = (RAIZ / 'scripts' / 'restore_test.sh').read_text(encoding='utf-8')
    assert 'http://' not in texto and 'https://' not in texto


def test_sintaxe_bash_de_ambos_os_scripts():
    for script in ('backup_laro.sh', 'restore_test.sh'):
        resultado = subprocess.run(
            [BASH, '-n', str(RAIZ / 'scripts' / script)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert resultado.returncode == 0, f'bash -n {script}: {resultado.stderr}'


def test_git_check_ignore_protege_dumps_e_nao_o_sql():
    # git de verdade: dumps na raiz são ignorados; sql/ não.
    ignorados = [
        'backup-local.sql',
        'backup_sim_teste.sql',
        'algum.sql.gz',
        'backup_laro/x.sql.gz',
    ]
    resultado = subprocess.run(
        ['git', 'check-ignore', *ignorados],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert resultado.returncode == 0, resultado.stderr
    assert sorted(resultado.stdout.split()) == sorted(ignorados)

    resultado = subprocess.run(
        ['git', 'check-ignore', '--no-index', 'sql/laro.sql', 'sql/seed_mvp_latam.sql'],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=30,
    )
    # --no-index: avalia os padrões mesmo para arquivos rastreados (o git
    # nunca ignora um arquivo trackeado, o que mascararia uma regra que
    # alcance sql/). Com --no-index, qualquer regra sobre sql/ aparece.
    assert resultado.returncode == 1, f'sql/ não pode ser ignorado: {resultado.stdout}'
