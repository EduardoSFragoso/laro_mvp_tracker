"""Testes do ARTEFATO REAL do docker-compose e da imagem (auditoria, PR 7).

Carregam o docker-compose.yml, o Dockerfile e o dependabot.yml verdadeiros
da raiz do repositório — não mockups — e travam as propriedades exigidas
pelo endurecimento: rotação de logs, limite de memória, imagens por digest,
POSTGRES_PASSWORD obrigatória, endurecimento dos contêineres e cobertura do
Dependabot. Se alguém reabrir um achado da auditoria (log sem teto, memória
sem limite, tag móvel, senha com default), estes testes falham.
"""

import re
from pathlib import Path

import yaml


RAIZ = Path(__file__).resolve().parent.parent

SERVICOS = {'db', 'bot', 'autoheal'}

# imagem:tag@sha256:<64 hex> (tag antes do digest, para o Dependabot e o humano).
IMAGEM_DIGEST_RE = re.compile(r'^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$')

# Limites de memória esperados (compose: mem_limit/memswap_limit).
MEMORIA_ESPERADA = {'bot': '256m', 'db': '384m', 'autoheal': '32m'}


def ler(caminho: str) -> str:
    return (RAIZ / caminho).read_text(encoding='utf-8')


def carregar_compose() -> dict:
    return yaml.safe_load(ler('docker-compose.yml'))


def carregar_dependabot() -> dict:
    return yaml.safe_load(ler('.github/dependabot.yml'))


def carregar_ci() -> dict:
    return yaml.safe_load(ler('.github/workflows/ci.yml'))


# ---------------------------------------------------------------------------
# docker-compose.yml
# ---------------------------------------------------------------------------


def test_todos_os_servicos_tem_rotacao_de_logs():
    compose = carregar_compose()
    assert set(compose['services']) == SERVICOS
    for nome, servico in compose['services'].items():
        logging = servico.get('logging', {})
        assert logging.get('driver') == 'json-file', nome
        options = logging.get('options', {})
        assert options.get('max-size') == '10m', nome
        assert options.get('max-file') == '3', nome


def test_todos_os_servicos_tem_limite_de_memoria_com_memswap_igual():
    compose = carregar_compose()
    for nome, limite in MEMORIA_ESPERADA.items():
        servico = compose['services'][nome]
        assert servico.get('mem_limit') == limite, nome
        # memswap igual ao limite: sem swap extra além do teto.
        assert servico.get('memswap_limit') == limite, nome


def test_todas_as_imagens_tem_tag_e_digest_do_indice():
    compose = carregar_compose()
    for nome, servico in compose['services'].items():
        # O bot é buildado do Dockerfile (FROM coberto pelo teste abaixo);
        # os demais serviços declaram image e precisam de tag@sha256.
        if 'image' not in servico:
            continue
        imagem = servico['image']
        assert IMAGEM_DIGEST_RE.match(imagem), f'{nome}: imagem sem tag@sha256 de 64 hex: {imagem!r}'


def test_dockerfile_from_tem_tag_e_digest():
    linha_from = next(linha for linha in ler('Dockerfile').splitlines() if linha.strip().upper().startswith('FROM '))
    base = linha_from.split('FROM', 1)[1].strip()
    assert IMAGEM_DIGEST_RE.match(base), f'FROM sem tag@sha256 de 64 hex: {base!r}'


def test_postgres_password_obrigatoria_sem_default_de_senha():
    texto = ler('docker-compose.yml')
    # db: interpolação na forma obrigatória (?), nunca com default (:-).
    assert '${POSTGRES_PASSWORD:?' in texto
    # POSTGRES_USER/POSTGRES_DB mantêm defaults; a SENHA não pode ter.
    assert '${POSTGRES_PASSWORD:-' not in texto
    # A mesma forma obrigatória na DATABASE_URL do bot.
    database_url = carregar_compose()['services']['bot']['environment']['DATABASE_URL']
    assert '${POSTGRES_PASSWORD:?' in database_url


def test_db_nao_publica_porta():
    servico_db = carregar_compose()['services']['db']
    assert 'ports' not in servico_db


def test_volumes_do_db_inalterados():
    volumes = carregar_compose()['services']['db']['volumes']
    assert 'laro_pgdata:/var/lib/postgresql/data' in volumes
    ro = [v for v in volumes if v.endswith(':ro')]
    assert len(ro) == 2, volumes
    assert any('01_schema.sql' in v for v in ro)
    assert any('02_reseed_mvp_latam.sql' in v for v in ro)


def test_endurecimento_do_bot():
    bot = carregar_compose()['services']['bot']
    assert 'no-new-privileges:true' in bot.get('security_opt', [])
    assert 'ALL' in bot.get('cap_drop', [])
    assert bot.get('read_only') is True
    assert '/tmp' in bot.get('tmpfs', [])


def test_endurecimento_do_autoheal():
    autoheal = carregar_compose()['services']['autoheal']
    assert 'no-new-privileges:true' in autoheal.get('security_opt', [])
    assert autoheal.get('read_only') is True
    # Sem cap_drop no autoheal (a imagem precisa das capacidades padrão).
    assert 'cap_drop' not in autoheal


def test_autoheal_sem_rede_e_somente_o_docker_sock():
    autoheal = carregar_compose()['services']['autoheal']
    assert autoheal.get('network_mode') == 'none'
    assert autoheal.get('volumes') == ['/var/run/docker.sock:/var/run/docker.sock']


def test_db_tem_apenas_no_new_privileges():
    db = carregar_compose()['services']['db']
    assert db.get('security_opt') == ['no-new-privileges:true']
    assert 'read_only' not in db
    assert 'cap_drop' not in db


# ---------------------------------------------------------------------------
# Endurecimento negativo: nenhum serviço pode ganhar privilégios extras
# ---------------------------------------------------------------------------


def test_nenhum_servico_tem_flags_de_privilegio():
    for nome, servico in carregar_compose()['services'].items():
        # Sem modo privilegiado, sem capacidades adicionais, sem dispositivos
        # de host e sem compartilhar namespaces (pid/ipc/userns) com o host.
        for chave in ('privileged', 'cap_add', 'devices', 'pid', 'ipc', 'userns_mode'):
            assert chave not in servico, f'{nome}: {chave} não permitido'
        # network_mode: só o 'none' do autoheal (host expõe tudo).
        rede = servico.get('network_mode')
        assert rede in (None, 'none'), f'{nome}: network_mode {rede!r} não permitido'
        # Nunca rodar como root explicitamente.
        usuario = servico.get('user')
        assert usuario not in ('root', '0'), f'{nome}: user {usuario!r} não permitido'


def test_bot_nao_monta_volume_nenhum():
    # O bot não monta nada hoje (tmpfs /tmp não é volume) e não pode passar
    # a montar — em particular o docker.sock.
    bot = carregar_compose()['services']['bot']
    assert bot.get('volumes', []) == [], bot.get('volumes')


def test_docker_sock_somente_no_autoheal():
    for nome, servico in carregar_compose()['services'].items():
        for volume in servico.get('volumes', []):
            if 'docker.sock' in volume:
                assert nome == 'autoheal', f'{nome} não pode montar docker.sock'


# ---------------------------------------------------------------------------
# dependabot.yml
# ---------------------------------------------------------------------------


def test_dependabot_cobre_docker_compose():
    updates = carregar_dependabot()['updates']
    ecossistemas = {(u['package-ecosystem'], u['directory']) for u in updates}
    assert ('docker-compose', '/') in ecossistemas
    assert ('docker', '/') in ecossistemas
    # UMA entry pip na raiz: entrada /src separada gera PRs duplicados
    # (ver test_dependabot_pip_uma_unica_entrada_com_runtime_e_cooldown).
    assert ('pip', '/') in ecossistemas
    assert ('github-actions', '/') in ecossistemas


def test_dependabot_ignore_major_do_postgres_no_docker_compose():
    updates = carregar_dependabot()['updates']
    compose = next(u for u in updates if u['package-ecosystem'] == 'docker-compose')
    # Forma escrita para ser estável para o formatador (CRLF x LF): split
    # fixado pelo magic trailing comma, sem linha que o ruff queira juntar.
    regra_postgres = next(
        (r for r in compose.get('ignore', []) if r.get('dependency-name') == 'postgres'),
        {},
    )
    assert 'version-update:semver-major' in regra_postgres.get('update-types', []), (
        'falta o ignore de major do postgres no ecossistema docker-compose'
    )


# ---------------------------------------------------------------------------
# ci.yml (job docker)
# ---------------------------------------------------------------------------


def test_ci_job_docker_prova_senha_obrigatoria_e_runtime():
    job = carregar_ci()['jobs']['docker']
    nomes = [step.get('name', '') for step in job['steps']]
    # Validação com senha de teste...
    assert any('Validar compose com senha de teste' in n for n in nomes)
    # ...e a MESMA chamada sem a variável, exigindo FALHA.
    assert any('Compose sem POSTGRES_PASSWORD deve falhar' in n for n in nomes)
    texto = ler('.github/workflows/ci.yml')
    assert '! docker compose config -q' in texto
    # Prova de runtime: sobe o db, confere LogConfig/Memory e derruba.
    assert any('confere logging e memória no runtime' in n for n in nomes)
    assert any('Derruba o projeto de teste do CI' in n for n in nomes)
    assert 'down -v' in texto
    # O limite de memória do db (384m) tem que ser conferido de fato no
    # runtime, com o valor em bytes, não só existir no YAML.
    passo_db = next(s for s in job['steps'] if 'confere logging e memória' in s.get('name', ''))
    run_db = passo_db.get('run', '')
    assert '402653184' in run_db and 'HostConfig.Memory' in run_db, run_db


def test_ci_job_docker_prova_o_autoheal_no_runtime():
    job = carregar_ci()['jobs']['docker']
    passo = next((s for s in job['steps'] if 'autoheal' in s.get('name', '').lower()), None)
    assert passo, 'falta o step que sobe o autoheal no runtime'
    run = passo.get('run', '')
    assert 'up -d autoheal' in run, run
    assert 'State.Running' in run, run
    assert 'ReadonlyRootfs' in run, run
    # Logs do contêiner não podem conter "error" nem "denied".
    assert 'grep -i' in run and 'error' in run and 'denied' in run, run


def test_ci_job_docker_rodar_shellcheck_dos_scripts():
    job = carregar_ci()['jobs']['docker']
    passo = next((s for s in job['steps'] if 'Shellcheck' in s.get('name', '')), None)
    assert passo, 'falta o step de shellcheck dos scripts de backup'
    run = passo.get('run', '')
    assert 'shellcheck' in run, run
    assert 'scripts/backup_laro.sh' in run and 'scripts/restore_test.sh' in run, run


def test_ci_job_docker_ensaia_backup_e_restauracao_de_ponta_a_ponta():
    job = carregar_ci()['jobs']['docker']
    passo = next((s for s in job['steps'] if 'ponta a ponta' in s.get('name', '')), None)
    assert passo, 'falta o step end-to-end de backup e restauração'
    run = passo.get('run', '')
    # O script de backup REAL roda, com curl falso (sem rede/segredo)...
    assert 'scripts/backup_laro.sh' in run, run
    assert 'curl_falso' in run, run
    assert 'PAR_URL_FILE' in run and 'HC_URL_FILE' in run, run
    # ...e o ensaio de restauração roda sobre o dump gerado, exigindo RESTORE_OK.
    assert 'scripts/restore_test.sh' in run, run
    assert 'RESTORE_OK' in run, run
    # O passo de derrubar remove também o contêiner do ensaio de restauração.
    passo_down = next(s for s in job['steps'] if 'Derruba o projeto' in s.get('name', ''))
    assert passo_down.get('if') == 'always()'
    run_down = passo_down.get('run', '')
    assert 'laro-restore-test-' in run_down, run_down
