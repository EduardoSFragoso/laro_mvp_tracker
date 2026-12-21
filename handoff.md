# Handoff — laro_mvp_tracker

Estado do projeto, comandos e armadilhas para quem continuar. Atualizado junto das mudanças estruturais.

## O que é

Bot Discord de tracker de MVP (Ragnarok LATAM) em Python 3.13-3.15, rodando em Docker na VM Oracle `laro-vnic` (VM.Standard.E2.1.Micro, Ubuntu 24.04, ~1 GB RAM). Postgres 16 em container no mesmo compose. Repo público: `EduardoSFragoso/laro_mvp_tracker`.

## Estrutura

```text
src/
    app.py                  # entrypoint (bot + timers + health server)
    laro/
        command/            # comandos !foo (dispatcher em event/on_message.py)
        event/              # handlers de eventos (on_ready, on_message, ...)
        service/
            channel_service.py  # lifecycle, painel e limpeza do canal
            tracking_service.py # resolução de MVP e gravação de rastreios
            event_service.py    # eventos WOE (TypedDicts de weekly_event.py)
            monitoring_service.py  # /health + heartbeat (HEARTBEAT_URL)
        ui/
            channel_views.py    # views, botões, select e modal do Discord
        timer/              # event_timer (avisos de respawn)
        util/               # track_util (cálculo de janelas de respawn)
sql/                        # schema + seed LATAM (usado na 1a subida do volume)
Dockerfile                  # python:3.15.2-alpine
docker-compose.yml          # db + bot + autoheal
.github/workflows/ci.yml    # CI: checks (3 Pythons) + types (pyright) + audit
docs/                       # auditoria-infra, configuracao-repositorio, decisoes, hosting-oracle
pyrightconfig.json          # basic mode, venvPath .venv, src+tests
```

## Comandos de dev (PC)

```bash
pip install -r src/requirements.txt -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/ruff.exe check .
.venv/Scripts/ruff.exe format --check .
.venv/Scripts/python.exe -m pyright          # 0 errors (basic)
```

### Testes de integração (Postgres real; test_db_integration.py)

Sem `TEST_DATABASE_URL` esses testes são **pulados** (suite continua verde). Com a variável, eles carregam o `sql/laro.sql` real — por isso a trava de segurança recusa (falta, não pula) banco sem sufixo `_test`, host fora de `localhost`/`127.0.0.1`/`postgres` (serviço da CI) ou URL igual a `DATABASE_URL`. Na CI, o job `checks` sobe um service `postgres:16` efêmero (`POSTGRES_DB=laro_test`) e exporta `TEST_DATABASE_URL` — rede de segurança exigida pelo AGENTS.md antes de refatorar (PR 4).

Postgres **descartável** local (Windows/Git Bash) — NUNCA usar o `laro-db` nem o volume `laro_pgdata` (a porta 5433 pode cair na armadilha WinNAT; usar outra alta):

```bash
docker run -d --rm --name laro-test-db-pytest -e POSTGRES_DB=laro_test \
  -e POSTGRES_PASSWORD=laro_test -p 127.0.0.1:55432:5432 postgres:16
TEST_DATABASE_URL='postgresql://postgres:laro_test@127.0.0.1:55432/laro_test' \
  .venv/Scripts/python.exe -m pytest -q
docker stop laro-test-db-pytest   # container --rm: remove sozinho
```

### Testes que documentavam riscos (resolvidos no PR 4, 2026-12-14)

Os dois testes que fixavam o comportamento de risco do `load_database` foram renomeados e invertidos para travar a proteção nova (servidor ausente é PRESERVADO e o aviso é emitido): `test_load_database_preserva_servidor_ausente_e_emite_aviso` (Parte A) e `test_db_load_database_preserva_servidor_ausente_com_queda_do_discord` (Parte B, simula queda com `bot.guilds` vazio). A premissa do discord.py está travada em `tests/test_discord_state_artefato.py` (usa o `ConnectionState` REAL da biblioteca instalada).

## Servidores órfãos (política desde o PR 4, estendida no PR 5)

- **Não há mais limpeza automática** de servidores ausentes de `bot.guilds` no `load_database`. Motivo: GUILD_DELETE com `unavailable=true` não dispara `guild_remove` (discord.py 2.7.1, `discord/state.py` L1351-1356: `dispatch('guild_unavailable')` e `return`), e o retorno de indisponibilidade dispara `guild_available`, não `guild_join` (L1331-1334) — ou seja, o servidor some de `bot.guilds` durante uma queda momentânea e volta depois; apagar no on_ready destruiria rastreios de servidores ativos. A saída real do bot segue coberta pelo `on_guild_remove` (GUILD_DELETE sem `unavailable`).
- Como o Discord não lista `bot.guilds` via SQL, órfãos aparecem assim: na inicialização, o log emite `N servidor(es) no banco sem correspondência em bot.guilds ...; linhas PRESERVADAS: <ids>` (procure `WARNING` no log do container: `docker compose logs bot | grep PRESERVADAS`). Para ver o tamanho de cada órfão no banco: `docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, (SELECT count(*) FROM mvp_guild WHERE id_guild=guild.id) AS rastreios, (SELECT count(*) FROM mvp_guild_log WHERE id_guild=guild.id) AS logs FROM guild ORDER BY id;"` (comando de leitura; compare os IDs com os servidores que o bot realmente tem).
- **Qualquer DELETE manual de órfão exige backup antes (`scripts/backup_laro.sh`, instalado como `~/backup_laro.sh` na VM) e confirmação do dono.** Nunca rodar com o bot em indisponibilidade.
- **Nenhum evento de entrada/retorno de servidor apaga dados** (PR 5): `on_guild_join` e `on_guild_available` usam o mesmo caminho (`guild_service.ensure_guild_state`) — servidor já conhecido não toca no banco; servidor com linha antiga recupera configurações e rastreios guardados; servidor realmente novo recebe `INSERT INTO guild(id)` com defaults. **Só `on_guild_remove` apaga** (GUILD_DELETE sem `unavailable`: saída real, evento confiável).
- **Premissa corrigida no PR 7b**: `guild_available`/`guild_join` são despachados NA PARTIDA, antes de `on_ready` — o `_delay_ready` (discord/state.py 606-650) despacha cada servidor (L622-625) e só depois o `ready` (L647), a cada (re)conexão. Na partida fria a pool não existe (era 1 ERROR com traceback por servidor); na reconexão, `tracker_ready` fica True stale (só volta a False dentro do on_ready, que roda depois do burst) e correria em paralelo com o load_database. Guarda em `guild_service.bot_em_partida`: tracker_ready falso OU `_connection._ready_state` existente (criado em parse_ready L658, apagado ao fim de _delay_ready L641 — sinal que cobre também a reconexão) → `log.info` e retorno sem tocar em banco/estado; `on_ready` cuida do carregamento completo.
- Fluxo de eventos de servidor: partida (`_delay_ready`: burst de `on_guild_available`/`on_guild_join` ANTES do `ready`; a guarda acima faz os handlers retornarem sem tocar em nada) → `on_ready` (load_database: cria estado dos presentes, preserva ausentes com aviso no log) → `on_guild_unavailable` (só `log.warning` com o id; não mexe em estado nem banco) → `on_guild_available` (reconstrói GuildState + entradas via `ensure_guild_state`) / `on_guild_join` (mesmo caminho) → `on_guild_remove` (único caminho que apaga: 3 DELETEs numa transação, `pop` do estado só depois do commit). Limitação conhecida: **servidor que volta de queda DURANTE o `on_ready` (janela de ~2 s de load) é ignorado** pela guarda `bot_em_partida` até a próxima reconexão.
- Trade-off aceito (PR 5, substitui o "início limpo" do PR 4/#35): se o bot for **removido e readicionado** a um servidor (sem passar por `on_guild_remove` rastreável, ou após órfão), o servidor recupera as configurações e os rastreios guardados em vez de começar do zero. Custo: resíduos de servidores que saíram sem remoção rastreada permanecem no banco até limpeza manual (com backup e confirmação do dono, ver abaixo).

## Robustez do rastreio e dos timers (desde o PR 6)

- **Timers à prova de exceção**: `TrackTimer.timer` protege cada servidor e cada canal (try/except `Exception` com `log.exception` e ids de servidor/canal; `CancelledError`/`BaseException` NUNCA são capturados) e `_run_timer` (app.py) protege `event_timer` e `track_timer` separadamente. Política trocada de "falha derruba o processo e o restart recupera" para "falha é registrada no log e o ciclo continua". Guarda: `tests/test_run_timer.py`. Atenção: um erro PERSISTENTE num canal registra um traceback completo a cada ciclo (`TIMER_DELAY_SECS`, 5 s por padrão), para cada canal afetado — por isso o deploy deste PR depende da rotação de logs do Docker (PR 7).
- **Lock por canal em `update_track_time`**: `ChannelState.track_lock` (asyncio.Lock por canal) cobre cálculo dos logs, transação no banco e atualização em memória; a chamada ao Discord (`update_channel_message`) fica FORA do lock. Rastreios simultâneos no mesmo canal convergem memória == banco; canais diferentes não se bloqueiam. Guarda: `tests/test_tracking_service.py` (Parte A) e `test_db_dois_rastreios_concorrentes_mesmo_canal_convergem` (Parte B, Postgres real).
- **Cooldown do `!track`**: `util/cooldown_util.py`, janela fixa `TRACK_COOLDOWN_SECS = 3` (constante, sem env), chave `(guild_id, user_id)`, mapa com teto rígido de 1000 chaves (expira e descarta as mais antigas). Aplicado UMA vez no `track_core` — dentro da janela, reage ⏳ e não executa nada. **Não** se aplica ao select nem ao modal ➕: o select é continuação de um `!track` já aceito; o modal ➕ é OUTRO ponto de entrada e hoje NÃO passa pelo cooldown (só pelo lock de consistência). O cooldown é consumido no início do `track_core`, **antes** da validação do canal: um `!track` que falha na validação (canal inválido etc.) também gasta a janela do usuário.
- **Select de track só para quem pediu**: `TrackView` recebe `requester_id` e valida via `is_track_requester` (`util/interaction_util.py`) — outra pessoa recebe mensagem efêmera "Apenas quem usou o comando pode escolher." e o clique é ignorado. Padrão análogo ao `is_confirmation_owner_admin` (não alterado).
- **Pontos de entrada** (listados na auditoria do PR 6): `update_track_time` é alcançado por (1) `!track` → `on_message._cmd_track` → `track_core` → `track_by_message` → `_dispatch_track`; (2) `TrackSelect.callback` (select da resposta de múltiplos matches); (3) modal ➕ da mensagem viva (`ChannelMessageTrackModal.on_submit` → `track_by_interaction` → `_dispatch_track`). O cooldown cobre apenas o caminho (1); o lock cobre os três.
- **Reverter o PR 6**: `git revert` do merge (sem migração nem mudança de schema). Efeito da reversão: volta "exceção no timer derruba o processo (restart recupera)", rastreios simultâneos podem divergir memória/banco, `!track` sem limite de frequência e select aceitando qualquer pessoa do canal.

## Decisões do dono e riscos aceitos (2026-12-16)

- **O app conecta com o usuário DONO das tabelas (`POSTGRES_USER`) e seguirá assim**: não haverá role de menor privilégio nem sistema de migrações versionadas. Risco aceito pelo dono. Mitigações que já existem:
  - db sem portas publicadas (só na rede interna do compose) e `POSTGRES_PASSWORD` obrigatória no compose (PR #38);
  - limites de memória e rotação de logs no compose (PR #38);
  - backup validado antes do envio e restauração ensaiada de ponta a ponta (PR #42);
  - nenhum DELETE automático de servidores ausentes em `on_ready`/join/available (PRs #35, #36 e #41).
- **`sql/laro.sql` começa com `DROP TABLE` de tudo e `sql/seed_mvp_latam.sql` faz `DELETE` nos rastreios**: só rodam no primeiro boot de um volume vazio (via `docker-entrypoint-initdb.d`). **Nunca à mão em produção.** Mudanças de schema são `ALTER` manuais. Procedimento curto para uma mudança de schema:
  1. Backup imediatamente antes (rodar `scripts/backup_laro.sh` à mão e conferir o healthchecks);
  2. Testar o `ALTER` primeiro numa branch descartável local: subir o Postgres descartável de teste (receita na seção "Testes de integração"), aplicar o `ALTER` (e o que mais precisar) num banco carregado com o schema atual, conferir que o bot carrega;
  3. Só então aplicar no banco de produção via `docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "..."'`.
- **Higiene opcional NÃO feita** (para quem continuar; nada disso é exposição hoje):
  - desativar o `rpcbind` (escuta na porta 111; o iptables IPv4 bloqueia e não há IPv6 público);
  - `PermitRootLogin no` (hoje `without-password`, só chave — valor relatado pelo dono);
  - `ip6tables` com política ACCEPT e sem regras (sem exposição enquanto não houver IPv6 público);
  - `unattended-upgrades`: **não verificado**.
- **Feito em 2026-12-16 pelo dono** (limpeza da VM; o agente não acessa a VM): apagados os **2 dumps soltos de 2026-11-23** na pasta do projeto e as **2 imagens sem uso** (`postgres:16` antiga e `autoheal:latest`). Estado final conferido: 3 contêineres healthy; imagens restantes: a do Postgres rodando (puxada por digest) e `autoheal:1.1.0`.

## Deploy na VM (via MobaXterm; agente sugere, aqui executa)

```bash
cd ~/laro_mvp_tracker && git pull && docker compose pull autoheal && docker compose up -d --build bot autoheal
```

Banco: `docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "..."'` (porta NÃO publicada fora do compose; o usuário vem de POSTGRES_USER).

Endurecimento do compose (PR 7): a VM só adota a configuração nova (rotação de logs, limites de memória, digests, contêineres endurecidos, POSTGRES_PASSWORD obrigatória) no próximo `docker compose up -d --build`; o que muda, validar antes (`docker compose config -q`), conferir depois (`docker inspect` de LogConfig/Memory) e reverter: `docs/hosting-oracle.md` seção 7.

No `docker images`, a imagem do Postgres aparece como `postgres:<none>` porque o compose a puxa por digest; **não apagar essa imagem** (o `laro-db` usa).

Rede Oracle: as duas VMs deste ambiente usam a Security List padrão compartilhada. A regra TCP 443 é necessária para outro projeto; mudanças nela afetam ambas as VMs. Não remover sem avaliar esse impacto.

## Fluxo de contribuição (NÃO quebrar)

- Tudo via PR; **merge único = Rebase and merge**; nunca push direto na `main`.
- Ruleset `protege-main` (ativa): exigidas as checks `checks (3.13)/(3.14)/(3.15)`, `audit` e `types`; PR obrigatória; linear history; deletions/force-push bloqueados.
- Config de repositório é alterada só pelo dono (ver `docs/configuracao-repositorio.md`).
- Commits: assunto ≤70 chars, assinatura `Generated by Mistral Vibe` + `Co-Authored-By`.

## Contratos que não podem quebrar

- `/health` deve responder **503** até `tracker_ready` e **200** depois (autoheal e o docker healthcheck dependem disso). `HEALTH_PORT=0` desliga o servidor de health (conta como saudável).
- Heartbeat: `monitoring_service.run_heartbeat` pinga `HEARTBEAT_URL` a cada `HEARTBEAT_SECS` (60s). Monitor: healthchecks.io (period/grace 10 min) → e-mail do dono.
- Aviso de janela de respawn: **mensagem viva** (`ChannelState.notification_message`, título `:bell: Janelas de respawn abertas`) — fica no canal enquanto houver janela aberta (`r1 <= 0 <= r2`) e é deletada quando a última fecha. Exceção na limpeza (`is_msg_can_be_deleted`); no restart, `init_channel` re-adopta o aviso existente e apaga duplicados. Ping só em **janela nova**, na role `guild.id_notification_role` (`!setpingrole`/`!unsetpingrole`) **ou no usuário solo**: `!track <nome> [HHMM] solo` grava `mvp_guild.id_ping_user` (id de quem rastreou) e o aviso dessa janela pinga `<@user>` (`AllowedMentions(users=[...])`) em vez da role; re-rastrear sem `solo` grava `NULL` e volta ao ping da role (decisão por entrada em `_new_window_mentions`; `id_ping_user` restaurado em `load_db_entries`). **Nunca** `@here`/`@everyone` (`AllowedMentions.none()` ou `roles=[role]`/`users=[...]`).
- Flag de aviso persistida: coluna `mvp_guild.notified` (NOT NULL, default FALSE) — gravada `TRUE` quando o aviso sai, `FALSE` ao re-rastrear (`update_track_time`) e restaurada em `load_db_entries` (restart não re-pinga janela já avisada).
- Gate de admin: `ADMIN_COMMANDS` em `event/on_message.py` (`!timezone`, `!unsettimezone`, `!setmvpchannel`, `!unsetmvpchannel`, `!setpingrole`, `!unsetpingrole`, `!clean`, `!mobile`) exigem a permissão **Gerenciar Servidor** do usuário. `!track`, `!woe` e `!settings` (leitura) ficaram abertos.
- Botões de confirmação de `!clean` e `!setmvpchannel`: só o administrador que iniciou a ação pode confirmar ou cancelar, e ele precisa manter **Gerenciar Servidor** até interagir.
- Menções são desativadas por padrão no cliente Discord (`AllowedMentions.none()`); o ping explícito da role de notificação continua permitido quando configurado.
- Docker instala `src/requirements.txt` (closure completo pinado). `.dockerignore` exclui `.env`, arquivos de chave privada e diretórios locais de desenvolvimento.

### Dependências (runtime e dev) — unificado em 2026-12-14

- **Runtime:** `src/requirements.txt` é o ÚNICO arquivo de runtime — closure completo (diretas + transitivas), tudo `==`, com as diretas listadas no cabeçalho. É o que o Dockerfile instala, o que a CI testa e o que o Dependabot atualiza. Para adicionar uma dependência direta: inclua o pin no arquivo + na lista de diretas do cabeçalho (e nada mais — transitivas entram via PR do Dependabot).
- **Dev:** `requirements-dev.txt` fixa pytest, ruff, pyright, pip-audit, PyYAML e sqlglot. Política: só subir versão publicada há 14+ dias (conferir data no PyPI). PyYAML é a única ferramenta nova da auditoria (motivo: `tests/test_ci_artefatos.py` lê o ci.yml/dependabot.yml reais — rede de segurança, registrada conforme AGENTS.md).
- **Dependabot (`.github/dependabot.yml`):** 4 entradas — pip `/` (**ÚNICA entry pip**: a varredura a partir da raiz cobre `requirements-dev.txt` e, recursivamente, `src/requirements.txt`; o grupo `runtime` com `dependency-type: production` agrupa os bumps de runtime num PR semanal e as ferramentas de dev ficam em PRs individuais; `cooldown` `default-days: 7`). Uma entry por ecossistema: blocos sobrepostos do mesmo ecossistema violam a documentação ("no overlap in directories defined") e geram PRs duplicados (aconteceu com os PRs #47 avulso e #48 agrupado para o mesmo idna). `github-actions` (atualiza actions fixadas por SHA, mantendo o comentário de versão), `docker` e `docker-compose` (imagens `tag@sha256` do docker-compose.yml, com ignore de major do Postgres).
- **CI:** actions por SHA de 40 hex com comentário de versão, `persist-credentials: false`, `timeout-minutes: 10` por job, todo `pip install` só via `-r`. Job `docker` (informativo, não exigido pelo ruleset): build da imagem + smoke de imports + validação do compose (config -q com senha de teste; a mesma chamada sem POSTGRES_PASSWORD tem que falhar) + subida do db com --wait conferindo LogConfig/Memory por docker inspect; um step cria um `.env` vazio antes, pois o serviço bot declara `env_file: .env` e o runner não tem o arquivo (o `docker compose config` falha sem ele). `tests/test_compose_artefatos.py` trava o docker-compose.yml, o Dockerfile e o dependabot.yml reais (rotação de logs, memória, digests, senha obrigatória, endurecimento). **A imagem nova só entra em produção no próximo deploy do dono** — o merge deste PR não muda o container da VM.
- Guardiões: `tests/test_ci_artefatos.py` carrega os artefatos reais e falha se alguém reabrir um achado (tag em vez de SHA, pacote solto no pip install, `>=` nos requirements, Dockerfile apontando para arquivo inexistente, job renomeado etc.).
- Painel do canal de tracking: embed amarela única com `title` 👑 MVPs + `thumbnail`; `!mobile` alterna entre 3 colunas e layout 1 coluna. Discord **não** permite `#` headers nem fonte custom em embed (testado em 2026-11; preview de 2 embeds foi rejeitado pelo dono — manter formato atual).
- `on_ready` reutiliza `bot.pool` após reconexões do gateway; não criar pool substituto sem fechar o atual. `tracker_ready` volta a `False` enquanto a conexão é revalidada.
- `app.main` supervisiona os workers com `asyncio.TaskGroup`, fecha o cliente e o pool na saída; falha fatal ao inicializar o banco fecha o bot e deixa o healthcheck sinalizar a indisponibilidade.
- `update_track_time` grava entrada e histórico com `ON CONFLICT` dentro de uma transação; atualiza o estado em memória somente após o commit.
- Alterações de configuração de servidor persistem no banco antes de atualizar o estado em memória; remover um servidor apaga os dados relacionados em uma única transação.
- Desvincular o canal de MVP mantém rastreios e histórico persistidos; ao definir um canal novamente, o serviço restaura esses dados antes de publicá-lo no estado em memória.
- Componentes de interação do canal ficam em `laro/ui/channel_views.py`; callbacks importam o serviço localmente para evitar ciclo de importação.
- `run_coro` captura falhas esperadas da API Discord. Erros de programação propagam para o chamador e ficam visíveis.
- O bot roda como usuário sem privilégios no container. O `autoheal` usa versão fixada e não precisa de rede; no deploy, atualizar essa imagem e recriar `bot` e `autoheal` conforme o comando acima.
- Notificação só marca `notified` depois que o envio/edição no Discord funciona. `notification_pending` vive apenas em memória e permite nova tentativa enquanto a janela continua aberta.
- `bot.guild_states: dict[int, GuildState]` — ao remover servidor, `pop(id, None)`; nunca armazenar `None` (quebra `on_ready`).
- Comandos via DM **não** são ignorados no geral: mensagens em DM com prefixo `!` são processadas se (e só se) a autora for a dona do app (`_is_dm_channel_message` em `event/on_message.py`, checa `bot.application.owner`). Comandos: `!guilds` (lista servidores), `!notify <texto>` (**manda DM em massa aos donos de todos os servidores em que o bot está, sem confirmação**), `!sync` (só responde que slash commands não são usados) e `!channels` (lista canais de track). Detalhes: esses comandos usam o prefixo `!` **fixo** (ignoram `COMMAND_PREFIX`) e operam fora do gate de admin/`tracker_ready`. Para qualquer outra pessoa em DM, nada é processado (`message.guild is None` → return no dispatcher de servidor).
- `.env` nunca lido/commitado pelo agente (AGENTS.md). `.env.example` é o contrato de nomes.

## Armadilhas conhecidas

- `bot.user` e `message.guild` podem ser `None` — todos os handlers atuais já têm guard; pyright basic pega regressões.
- Na VM, `GUILD_ID` vazio crasha (corrigido na PR #9: env vazias viram defaults); o valor real está no `.env` da VM.
- O pyright resolve imports via `.venv` (`venvPath`); em CI o job `types` cria `.venv` e instala `-r src/requirements.txt -r requirements-dev.txt`.
- VM E2.1.Micro tem 1 GB RAM — cuidado com sidecars pesados (autoheal ~10 MB, ok).
- `.env` da VM: senha do Postgres definida manualmente no setup (símbolos `$`, `@`, `:/` perigosos em shell); guardada no gerenciador de senhas do dono.
- `cron` não vem instalada na VM Ubuntu (miniatura Oracle): `sudo apt install cron` antes de criar crontab.
- Colunas novas do esquema: `guild.id_notification_role`, `mvp_guild.notified` (NOT NULL default FALSE) e `mvp_guild.id_ping_user` (nullable). Um banco/volume criado antes dessas features quebra o load (`db_guild['id_notification_role']` via `SELECT *`). Migração manual: `ALTER TABLE guild ADD COLUMN IF NOT EXISTS id_notification_role bigint;` e `ALTER TABLE mvp_guild ADD COLUMN IF NOT EXISTS notified boolean NOT NULL DEFAULT FALSE;` e `ALTER TABLE mvp_guild ADD COLUMN IF NOT EXISTS id_ping_user bigint;`
- Local (Windows): o `db` não publica porta (só existe na rede do compose; acesse com `docker compose exec db psql ...`). Se descomentar o `ports` p/ dev, o bind em `127.0.0.1:5432` pode falhar por faixa reservada do WinNAT/Hyper-V ("bind: ... proibida pelas permissões de acesso").

## Resiliência (como está em produção)

| Camada | Proteção |
|---|---|
| Crash (processo morre) | `restart: unless-stopped` |
| Travado (healthcheck unhealthy) | container `laro-autoheal` reinicia (varre a cada 60s) |
| Tudo morto / VM fora | healthchecks.io → e-mail |
| VM sobrecarregada | alarme Oracle `laro-cpu-alta` (CpuUtilization > 80% por 10 min) → tópico `alertas-laro` → e-mail |
| Memória | limites no compose (bot 256m, db 384m, autoheal 32m, sem swap extra) — observar com `docker stats`; num OOM o contêiner é morto e `restart: unless-stopped` o traz de volta |
| Perda do volume do banco | `~/backup_laro.sh` na VM, cron `0 4 * * *`: dump+gzip → OCI `laro-db-backups` (objeto único via PAR de escrita, com versioning e ciclo de vida de 30 dias desde 2026-12-16) → rotação local 7 dias → ping no healthchecks `backup-laro` (grace 1h). URLs secretas em `~/.laro_par_url` e `~/.laro_backup_hc_url` (600, fora do repo). Detalhes: `docs/auditoria-infra.md` seção 2 |

## Backup e restauração (scripts versionados desde 2026-12-15)

O script que antes vivia só na VM (`~/backup_laro.sh`) agora é versionado: `scripts/backup_laro.sh` (mesmo fluxo e mesmos caminhos padrão, mais validação do dump ANTES do upload e ping `/fail` no healthchecks em qualquer falha) e `scripts/restore_test.sh` (ensaio de restauração em contêiner descartável). Nenhuma URL nos arquivos: segredos continuam em `~/.laro_par_url` e `~/.laro_backup_hc_url` na VM.

**Estado atual (confirmado pelo dono em 2026-12-16, só console do OCI — o agente não acessa a VM nem o OCI)**:
- Script versionado instalado na VM no lugar do antigo; o antigo está guardado como `~/backup_laro.sh.bak` até completar uma semana sem falhas.
- Primeira execução manual do script novo e ensaio de restauração com dump real de produção: sucesso (check `backup-laro` verde no healthchecks e `RESTORE_OK`).
- **Object Versioning** ativado no bucket de backups e regra de **ciclo de vida** criada para apagar versões anteriores após 30 dias, com a policy de IAM `Allow service objectstorage-sa-saopaulo-1 to manage object-family in tenancy` no compartimento raiz (nome no console: `console-iam-policy-20261216-0031`).

**PAR registrado**: nome `laro-backup-upload`, acesso "Permit object writes", alvo o objeto `laro-latest.sql.gz`, expira em **2028-12-31 00:30 UTC**. Tarefa de renovação com data: **criar o novo PAR até 2028-11-30**. Procedimento: criar o novo PAR → gravar a URL em `~/.laro_par_url` (modo 600; nunca em arquivo do repo nem em chat) → rodar o script à mão → conferir o healthchecks → só então apagar o PAR antigo. Um PAR vencido faz o upload falhar e o check `backup-laro` ficar vermelho.

**Instalação do script novo na VM** (executa o dono):
1. Comparar com o atual: `diff ~/backup_laro.sh scripts/backup_laro.sh` (copiando o repo novo antes; o diff deve mostrar só as melhorias de validação/trap).
2. Guardar o antigo até validar: `cp ~/backup_laro.sh ~/backup_laro.sh.bak`.
3. Copiar o novo para `~/backup_laro.sh` e testar uma rodada à mão: `bash ~/backup_laro.sh` — deve criar `~/backup_laro/<timestamp>.sql.gz`, fazer o PUT no OCI e deixar o check `backup-laro` verde no healthchecks.io.
4. Conferir que o cron continua como está (`0 4 * * *`); nada mais muda na VM.

**Ensaio de restauração**: `scripts/restore_test.sh` (na VM ou em qualquer máquina com Docker) — restaura o dump mais recente de `~/backup_laro/` num contêiner Postgres descartável (`laro-restore-test-<pid>`, `--rm`, sem volume nomeado, sem portas) e confere schema + linhas de `mvp`; imprime `RESTORE_OK` ou `RESTORE_FAIL`. Periodicidade sugerida: **mensal** (e após qualquer mudança de schema). A CI roda o par backup+restore de ponta a ponta a cada push (job `docker`).

**Atenção à rotação**: a limpeza local do script apaga **qualquer** `*.sql.gz` com mais de 7 dias dentro de `~/backup_laro/` — inclusive dumps manuais (ex.: `pre_deploy_*.sql.gz` guardados ali). Dump manual que precise durar mais: guarde em outro diretório (ex.: `~/backup_laro/manual/`), não no diretório de rotação.

**Console OCI (confirmado pelo dono em 2026-12-16; referências da documentação)**:
- Ativar **Object Versioning** no bucket `laro-db-backups` (console → bucket → *Versioning*: doc https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/versioning.htm).
- Criar regra de **ciclo de vida** que apaga versões anteriores após 30 dias (doc https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/lifecyclemanagement.htm). Alerta: regras de ciclo de vida exigem uma **policy de IAM** para o serviço Object Storage gerenciar objetos (doc https://docs.oracle.com/en-us/iaas/Content/Identity/Concepts/objectstoragepolicytopics.htm) — sem ela a regra pode não executar.
- Registrado: o PAR atual expira em **2028-12-31 00:30 UTC**; renovação até **2028-11-30** (procedimento completo na seção acima e nas Pendências).
- Com versioning ativo e a regra de ciclo de vida criada, a pendência "objeto único sobrescrito" está **resolvida no console**; falta confirmar o primeiro ciclo automático com 2 versões (checklist nas Pendências).

## Pendências

- Assinatura de commits: se um dia exigir, testar em PR descartável (doc avisa que Rebase and merge pode bloqear).
- Backup: automatizado desde 2026-11-23 (detalhes na tabela de resiliência e em `docs/auditoria-infra.md` seção 2). Rodada diária validada em 2026-12-14 (dumps locais diários e check `backup-laro` verde). Revogar/renovar a URL do PAR **até 2028-11-30** (procedimento na seção "Backup e restauração"). Se desligar ou trocar o fluxo, lembrar de limpar os segredos `~/.laro_par_url` / `~/.laro_backup_hc_url` na VM.
- **[ ] Backup no OCI — conferir o primeiro ciclo com versioning**: depois do backup automático das **04:00 UTC de 2026-12-17**, o objeto `laro-latest.sql.gz` no bucket deve mostrar **2 versões** (a nova e a anterior). A confirmar pelo dono no console do OCI.
- `sql/laro.sql` começa com `DROP TABLE` de tudo e `sql/seed_mvp_latam.sql` faz `DELETE` nos rastreios: só são seguros no primeiro boot de um volume vazio (via `docker-entrypoint-initdb.d`). **Nunca rodar à mão em produção** — apagariam rastreios/settings.
- ~~`load_database` apaga do banco os servidores ausentes de `bot.guilds`~~ **Resolvido no PR 4 (2026-12-14)**: não há mais limpeza automática (seção "Servidores órfãos" acima); órfãos são preservados e sinalizados no log.
- ~~O Dependabot só altera `src/requirements.txt` e não atualiza o lock da imagem~~ **Resolvido em 2026-12-14**: há um único arquivo de runtime (`src/requirements.txt`, closure completo) — o que o Dependabot altera é o que a imagem instala (seção "Dependências" acima).
- Sem rotação de logs do Docker nem limite de memória nos serviços do compose (consumo atual folgado na VM); revisitar se o disco/memória da VM apertarem.
