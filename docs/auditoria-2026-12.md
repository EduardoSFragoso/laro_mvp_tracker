# Auditoria externa — relatório de fechamento (2026-12)

Relatório curto e honesto da auditoria externa feita em 2026-12-14 a 2026-12-16.
Cada linha foi conferida no `git log` e no código atual antes de ser marcada.
Detalhes de operação ficam no `handoff.md`; a verificação de infraestrutura de
2026-12-14 está em `docs/auditoria-infra.md` (seção 7).

## Achados por severidade

### Alta

| Achado | Resolvido em | Status |
|---|---|---|
| `load_database` (on_ready) apagava do banco todo servidor ausente de `bot.guilds` — uma queda momentânea do Discord destruiria rastreios de servidores ativos a cada reconexão | PRs #35 (fim do DELETE no on_ready), #36 (join/available nunca apagam; só `on_guild_remove` apaga) e #41 (guarda para eventos que chegam antes do `on_ready`) | Resolvido |
| Não existia handler `on_guild_available`: servidor que voltava de indisponibilidade ficava sem `GuildState` até a próxima reconexão | PR #36 (`ensure_guild_state` compartilhado + handler registrado em `src/app.py`) | Resolvido |
| Backup sem validação antes do upload: dump vazio/truncado porém gzip-válido sobrescreveria o objeto bom no OCI | PR #42 (`scripts/backup_laro.sh` valida descompactado, tamanho mínimo, linha final e tabelas antes do PUT) | Resolvido |

### Média

| Achado | Resolvido em | Status |
|---|---|---|
| Zero testes de caracterização e nada testando o banco real; refatorações futuras sem rede de segurança | PR #29 (Parte A com fakes; Parte B com Postgres real, `TEST_DATABASE_URL` e trava de banco `_test`) | Resolvido |
| CI instalava pytest/ruff/pyright/pip-audit sem versão; actions por tag móvel (`@v7`); Dependabot alterava `src/requirements.txt` mas a imagem instalava um arquivo de lock separado que ele não atualizava — divergência invisível à CI | PR #30 (actions por SHA, versões fixadas em `requirements-dev.txt`, closure único em `src/requirements.txt`, job `docker` informativo) | Resolvido |
| Timer rodava `while True` sem try/except: exceção derrubava o TaskGroup e o processo; `update_track_time` com corrida (dois rastreios simultâneos divergiam memória/banco); `!track` sem limite de frequência; select de track aceitava cliques de qualquer pessoa | PR #37 (try/except por servidor/canal com `CancelledError` intacto, `asyncio.Lock` por canal, cooldown de 3 s com teto de mapa, `TrackView.interaction_check`) | Resolvido |
| Compose: logs json-file sem teto, sem limite de memória, `POSTGRES_PASSWORD` caía para `postgres` se faltasse, imagens por tag móvel, contêineres sem endurecimento | PR #38 (rotação 10 MiB × 3, limites bot 256m/db 384m/autoheal 32m, `${POSTGRES_PASSWORD:?}`, digests multi-arquitetura, `no-new-privileges`/`read_only`/`cap_drop`) | Resolvido |
| Script de backup vivia só na VM (não versionado), deixava dump parcial em falha, sem ping `/fail`, sem ensaio de restauração | PR #42 (scripts versionados + `scripts/restore_test.sh` + end-to-end na CI) | Resolvido |

### Baixa

| Achado | Resolvido em | Status |
|---|---|---|
| Resquícios do projeto base na raiz (arquivo de configuração remanescente do Fly.io e comentário no `.dockerignore`), e-mail pessoal e namespace de bucket em docs, número fixo de testes no handoff, typo | PR #28 | Resolvido |
| Docs com `pg_dump` fixando usuário e banco (`-U postgres laro`; origem de dumps soltos na pasta do projeto) e `psql` com usuário fixo divergente do usuário real do contêiner | PR #38 (comando passa a usar `$POSTGRES_USER`/`$POSTGRES_DB` do contêiner) | Resolvido |
| Dependabot propunha major do Postgres (16 → 19), incompatível com o volume | PR #42 (`ignore` de `semver-major` no ecossistema docker-compose) | Resolvido |
| Comandos por DM mal documentados (`!guilds`/`!notify`/`!sync`/`!channels` só para a dona do app; `!notify` manda DM em massa sem confirmação) | PR #28 (documentação do comportamento atual, sem mudar código) | Resolvido |
| Limpeza na VM: 2 dumps soltos de 2026-11-23 na pasta do projeto e 2 imagens sem uso (`postgres:16` antiga e `autoheal:latest`) apagados | Ação operacional do dono em 2026-12-16 (sem PR; registrada no `handoff.md`) | Resolvido |

### Aceitos (decisão do dono, 2026-12-16)

| Item | Status |
|---|---|
| App conecta com o usuário dono das tabelas (`POSTGRES_USER`); sem role de menor privilégio e sem migrações versionadas | Aceito (mitigações existentes citadas no `handoff.md`, seção "Decisões do dono e riscos aceitos") |
| Modal ➕ não passa pelo cooldown do `!track` (só pelo lock de consistência) | Aceito (documentado no PR #37 e no `handoff.md`) |
| Servidor removido e readicionado recupera configurações e rastreios guardados em vez de começar do zero | Aceito (trade-off documentado no PR #36) |
| `docker.sock` montado no `autoheal` | Aceito (risco documentado; socket-proxy listado como melhoria futura no PR #38) |

### Opcionais (não feitos)

| Item | Status |
|---|---|
| Higiene na VM: desativar `rpcbind`, `PermitRootLogin no`, revisar `ip6tables`, conferir `unattended-upgrades` | Opcional (lista no `handoff.md`) |
| Socket-proxy na frente do `docker.sock` do `autoheal` | Opcional |
| Limpeza manual de órfãos no banco (resíduos de servidores que saíram sem remoção rastreada) | Opcional (só com backup antes e confirmação do dono) |

## O que a auditoria NÃO conseguiu verificar

- **Comportamento real do Discord em quedas**: as premissas (GUILD_DELETE com `unavailable=true` → só `guild_unavailable`; retorno → `guild_available`) foram confirmadas apenas no código do discord.py 2.7.1 instalado (`discord/state.py`, travado por testes de artefato real). O comportamento em produção foi observado uma vez (log do achado do PR 7b), sem experimento controlado.
- **`unattended-upgrades`** na VM: não verificado.
- **Ruleset do GitHub** além dos nomes das checks exigidas (configuração de repositório não é acessível ao agente; só o dono altera).
- **Arquitetura da VM** (ARM ou amd64): por isso as imagens usam digest do índice multi-arquitetura, que serve para ambas.
- **Restauração em Docker de produção real**: o ensaio do PR #42 foi num contêiner descartável com dump real de produção, não no contêiner `db` da VM.
- **Console do OCI**: só o que o dono confirmou em 2026-12-16 (versioning, ciclo de vida, policy de IAM, PAR, primeira rodada e ensaio com `RESTORE_OK`). O primeiro ciclo automático com 2 versões (backup de 2026-12-17 04:00 UTC) segue como checklist aberto no `handoff.md`.
- **`PermitRootLogin without-password`**: valor relatado pelo dono; não consta nos docs do repo.

## Lições do processo

- **PR #36 assumiu que `guild_available` não ocorria antes do `on_ready`** — errado: `_delay_ready` despacha os eventos de servidor antes do `ready` em toda (re)conexão. Em produção, a partida fria produzia um ERROR com traceback por servidor. Corrigido no PR #41 com a guarda `bot_em_partida` (`src/laro/service/guild_service.py`, L55), chamada nos handlers `on_guild_join` (`src/laro/event/on_guild_join.py`, L20) e `on_guild_available` (`src/laro/event/on_guild_available.py`, L23) ANTES de `ensure_guild_state`, e teste com o `ConnectionState` real. Lição: premissa sobre ordem de eventos da biblioteca precisa de teste com o artefato real desde o primeiro PR.
- **O script de backup do PR #42 rejeitava dumps grandes**: `gzip -dc | grep -q` sob `set -o pipefail` faz o `grep -q` sair cedo, o gzip levar SIGPIPE (141) e o pipeline falhar — um dump válido de ~400 KB era rejeitado. Corrigido no mesmo PR (descompactar uma vez para arquivo temporário e grepar sobre o arquivo). Lição: `grep -q` em pipeline com `pipefail` é armadilha clássica; os testes de backup usam dumps grandes justamente por causa disso.
