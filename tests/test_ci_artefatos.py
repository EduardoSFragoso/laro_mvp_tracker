"""Testes do ARTEFATO REAL de CI e dependências (auditoria, PR 3).

Carregam os arquivos verdadeiros da raiz do repositório — não mockups — e
travam as propriedades exigidas pela auditoria: actions por SHA, job com
timeout, requirements só com `==` e Dockerfile instalando o closure
pinado. Se alguém mudar o workflow, o dependabot.yml ou os requirements
de um jeito que reabra um achado da auditoria, estes testes falham.
"""

import re
from pathlib import Path

import yaml


RAIZ = Path(__file__).resolve().parent.parent

# Jobs exigidos pelo ruleset da branch main (checks obrigatórios).
JOBS_EXIGIDOS = {'checks', 'types', 'audit'}


def ler(caminho: str) -> str:
    return (RAIZ / caminho).read_text(encoding='utf-8')


def carregar_ci() -> dict:
    return yaml.safe_load(ler('.github/workflows/ci.yml'))


def todos_os_jobs(ci: dict) -> dict:
    """Jobs concretos, expandindo a matriz em nomes `job/versao`."""
    jobs = {}
    for nome, job in ci['jobs'].items():
        jobs[nome] = job
        if 'matrix' in job.get('strategy', {}):
            for versao in job['strategy']['matrix']['python-version']:
                jobs[f'{nome} ({versao})'] = job
    return jobs


# ---------------------------------------------------------------------------
# ci.yml
# ---------------------------------------------------------------------------


USES_RE = re.compile(r'^([\w./-]+)@([0-9a-f]{40})\s+#\s+(v[\w.]+)\s*$')


def test_ci_todo_uses_e_sha_de_40_com_comentario_de_versao():
    for linha in ler('.github/workflows/ci.yml').splitlines():
        linha = linha.strip()
        if linha.startswith('- uses:') or linha.startswith('uses:'):
            uses = linha.split('uses:', 1)[1].strip()
            match = USES_RE.match(uses)
            assert match, f'uses sem SHA de 40 hex + comentário de versão: {uses!r}'


def test_ci_todo_checkout_tem_persist_credentials_false():
    # Sem credencial persistida no workspace: o token do checkout não pode
    # vazar para steps seguintes (auditoria).
    for nome, job in carregar_ci()['jobs'].items():
        for step in job.get('steps', []):
            uses = step.get('uses') or ''
            if not uses.startswith('actions/checkout'):
                continue
            persist = step.get('with', {}).get('persist-credentials')
            assert persist is False, f'job {nome}: {uses} sem persist-credentials: false'


def test_ci_permissions_do_topo_e_somente_contents_read():
    ci = carregar_ci()
    assert ci['permissions'] == {'contents': 'read'}


def test_ci_todo_job_tem_timeout_minutes():
    for nome, job in carregar_ci()['jobs'].items():
        timeout = job.get('timeout-minutes')
        assert isinstance(timeout, int) and timeout > 0, f'job {nome} sem timeout-minutes'


def test_ci_jobs_exigidos_pelo_ruleset_continuam_existentes():
    nomes = set(carregar_ci()['jobs'])
    faltando = JOBS_EXIGIDOS - nomes
    assert not faltando, f'jobs exigidos pelo ruleset sumiram: {faltando}'


def test_ci_checks_cobre_as_tres_versoes_da_matriz():
    checks = carregar_ci()['jobs']['checks']
    versoes = checks['strategy']['matrix']['python-version']
    assert versoes == ['3.13', '3.14', '3.15']


def test_ci_nenhum_pip_install_instala_pacote_solo():
    # Todo `pip install` (direto ou via .venv/bin) só pode usar `-r arquivo`;
    # pacote solto no pip install não é pinado nem auditado.
    pip_install_re = re.compile(r'^(?:[\w./-]*pip3?)\s+install\s+(.+)$')
    for nome, job in carregar_ci()['jobs'].items():
        for step in job.get('steps', []):
            run = step.get('run')
            if not run:
                continue
            for linha in run.splitlines():
                linha = linha.strip()
                match = pip_install_re.match(linha)
                if not match:
                    continue
                tokens = match.group(1).split()
                assert all(t.startswith('-') or t.endswith('.txt') for t in tokens), (
                    f'job {nome}: pip install com pacote fora de arquivo: {linha!r}'
                )


# ---------------------------------------------------------------------------
# requirements (runtime e dev)
# ---------------------------------------------------------------------------


LINHA_PINADA_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*==[0-9][^\s#]*$')


def _assert_somente_pins(conteudo: str, arquivo: str) -> None:
    for linha in conteudo.splitlines():
        linha = linha.strip()
        if not linha or linha.startswith('#'):
            continue
        assert LINHA_PINADA_RE.match(linha), f'{arquivo}: linha sem pin exato (==) ou com spec solta/URL: {linha!r}'


def test_requirements_runtime_somente_com_pin_exato():
    _assert_somente_pins(ler('src/requirements.txt'), 'src/requirements.txt')


def test_requirements_dev_somente_com_pin_exato():
    _assert_somente_pins(ler('requirements-dev.txt'), 'requirements-dev.txt')


def test_requirements_runtime_lista_as_diretas_no_cabecalho():
    conteudo = ler('src/requirements.txt')
    cabecalho = '\n'.join(linha for linha in conteudo.splitlines() if linha.startswith('#'))
    diretas = {
        'discord.py',
        'asyncpg',
        'pytz',
        'python-dotenv',
        'audioop-lts',
    }
    for pacote in diretas:
        assert pacote in cabecalho, f'direta {pacote} fora do cabeçalho'
        linha_pinada = re.search(rf'^{re.escape(pacote)}==', conteudo, re.MULTILINE)
        assert linha_pinada, f'direta {pacote} sem pin no closure'


def test_dockerfile_instala_o_closure_pinado_e_arquivo_existe():
    assert (RAIZ / 'src' / 'requirements.txt').is_file()
    dockerfile = ler('Dockerfile')
    assert '-r requirements.txt' in dockerfile
    # WORKDIR /app + COPY src ./ : todo arquivo passado a `pip install -r`
    # precisa existir em src/ (pega referência a arquivo renomeado/apagado).
    for ref in re.finditer(r'-r\s+(\S+)', dockerfile):
        assert (RAIZ / 'src' / ref.group(1)).is_file(), f'Dockerfile instala {ref.group(1)!r}, que não existe em src/'
    assert 'HEALTH_PORT' in dockerfile


# ---------------------------------------------------------------------------
# dependabot.yml
# ---------------------------------------------------------------------------


def test_dependabot_cobre_os_quatro_ecossistemas():
    config = yaml.safe_load(ler('.github/dependabot.yml'))
    entradas = {(u['package-ecosystem'], u['directory']) for u in config['updates']}
    esperado = {
        ('pip', '/'),
        ('github-actions', '/'),
        ('docker', '/'),
        ('docker-compose', '/'),
    }
    assert esperado <= entradas, f'ecossistemas ausentes: {esperado - entradas}'


def test_dependabot_pip_uma_unica_entrada_com_runtime_e_cooldown():
    # UMA entry pip só: blocos sobrepostos do mesmo ecossistema violam a
    # documentação do Dependabot ("no overlap in directories defined") e
    # geram PRs duplicados — aconteceu com o #47 (avulso) e o #48 (agrupado)
    # para o mesmo idna em src/requirements.txt.
    config = yaml.safe_load(ler('.github/dependabot.yml'))
    pips = [u for u in config['updates'] if u['package-ecosystem'] == 'pip']
    assert len(pips) == 1, f'pip com {len(pips)} entradas: risco de PRs duplicados'
    pip = pips[0]
    assert pip['directory'] == '/', 'entry pip na raiz: a varredura recursiva cobre src/'
    grupo = pip.get('groups', {}).get('runtime', {})
    assert grupo.get('dependency-type') == 'production', 'grupo runtime sem dependency-type: production'
    cooldown = pip.get('cooldown', {})
    assert cooldown.get('default-days') == 7, 'pip sem cooldown de 7 dias: risco de bump de versão recém-publicada'
