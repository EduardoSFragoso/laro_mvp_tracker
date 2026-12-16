"""Testes do ARTEFATO REAL das documentações (auditoria, PR 9).

Carregam README.md, handoff.md e os docs/ verdadeiros — não mockups — e
travam o fechamento da auditoria: links relativos que existem, ausência
de resquícios (requirements.lock, fly.toml, psql -U laro, pg_dump -U
postgres laro, contagem fixa de testes), consistência do .env.example
com o README e scripts citados. Se um doc reabrir um achado ou apontar
para arquivo inexistente, estes testes falham.
"""

import re
from pathlib import Path


RAIZ = Path(__file__).resolve().parent.parent

# Strings que não podem mais aparecer nas documentações (achados fechados).
PROIBIDAS = (
    'requirements.lock',
    'fly.toml',
    'psql -U laro',
    'pg_dump -U postgres laro',
    '58 testes',
)


def ler(caminho: Path) -> str:
    return caminho.read_text(encoding='utf-8')


def documentos() -> list[Path]:
    docs = [RAIZ / 'README.md', RAIZ / 'handoff.md']
    docs.extend(sorted((RAIZ / 'docs').glob('*.md')))
    return docs


def links_relativos(texto: str) -> list[str]:
    """Links markdown relativos, ignorando âncoras e URLs http(s)."""
    links = []
    for alvo in re.findall(r'\[[^\]]+\]\(([^)\s]+)\)', texto):
        if alvo.startswith(('http://', 'https://', '#')):
            continue
        caminho = alvo.split('#', 1)[0]
        if caminho:
            links.append(caminho)
    return links


def test_links_relativos_apontam_para_arquivo_existente():
    for doc in documentos():
        for alvo in links_relativos(ler(doc)):
            destino = (doc.parent / alvo).resolve()
            assert destino.exists(), f'{doc.name}: link quebrado -> {alvo}'


def test_documentos_sem_resquicios_da_auditoria():
    for doc in documentos():
        texto = ler(doc)
        for proibida in PROIBIDAS:
            assert proibida not in texto, f'{doc.name} contém {proibida!r}'


def test_variaveis_do_env_example_aparecem_no_readme():
    readme = ler(RAIZ / 'README.md')
    for linha in ler(RAIZ / '.env.example').splitlines():
        linha = linha.strip()
        if not linha or linha.startswith('#'):
            continue
        variavel = linha.split('=', 1)[0]
        assert variavel in readme, f'{variavel} do .env.example não aparece no README'


def test_scripts_citados_no_handoff_ou_readme():
    citados = ler(RAIZ / 'handoff.md') + ler(RAIZ / 'README.md')
    for script in sorted((RAIZ / 'scripts').iterdir()):
        assert script.name in citados, f'scripts/{script.name} não é citado no handoff nem no README'
