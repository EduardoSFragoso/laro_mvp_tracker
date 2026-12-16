#!/bin/bash
# Ensaio de restauração do backup do Laro: restaura um dump num contêiner
# Postgres DESCARTÁVEL e confere schema + dados. NUNCA toca no laro-db nem no
# volume laro_pgdata: contêiner com nome laro-restore-test-<pid>, --rm, sem
# volume nomeado e sem portas publicadas.
#
# Uso: scripts/restore_test.sh [caminho-do-dump.sql.gz]
#      sem argumento: usa o dump mais recente em $BACKUP_DIR (padrão ~/backup_laro).
#
# Imprime RESTORE_OK (exit 0) ou RESTORE_FAIL com o motivo (exit 1).
# Sobrescrevível por ambiente: BACKUP_DIR, COMPOSE_FILE (de onde saem a imagem
# do serviço db e o caminho do sql/laro.sql — nada é duplicado no script).
set -euo pipefail
umask 077

BACKUP_DIR="${BACKUP_DIR:-$HOME/backup_laro}"
COMPOSE_FILE="${COMPOSE_FILE:-$HOME/laro_mvp_tracker/docker-compose.yml}"

DUMP="${1:-}"
if [ -z "$DUMP" ]; then
  # shellcheck disable=SC2012  # ls -t é portátil (find -printf não existe no macOS)
  DUMP=$(ls -1t "$BACKUP_DIR"/*.sql.gz 2>/dev/null | head -n 1 || true)
fi
if [ -z "$DUMP" ] || [ ! -f "$DUMP" ]; then
  echo "RESTORE_FAIL: dump não encontrado (${DUMP:-<nenhum>})" >&2
  exit 1
fi

# Mesma imagem do serviço db, lida do docker-compose.yml (não duplicar digest).
IMAGEM=$(awk '$1 == "db:" {f=1} f && $1 == "image:" {print $2; exit}' "$COMPOSE_FILE")
if [ -z "$IMAGEM" ]; then
  echo "RESTORE_FAIL: imagem do serviço db não encontrada em $COMPOSE_FILE" >&2
  exit 1
fi
SQL_FILE="$(dirname "$COMPOSE_FILE")/sql/laro.sql"
if [ ! -f "$SQL_FILE" ]; then
  echo "RESTORE_FAIL: sql/laro.sql não encontrado em $(dirname "$COMPOSE_FILE")" >&2
  exit 1
fi

# Tabelas esperadas: derivadas do schema de verdade (sql/laro.sql).
ESPERADAS=$(grep -oE 'CREATE TABLE [a-z_]+' "$SQL_FILE" | awk '{print $3}' | sort -u)
if [ -z "$ESPERADAS" ]; then
  echo "RESTORE_FAIL: nenhuma tabela derivada de $SQL_FILE" >&2
  exit 1
fi

NOME="laro-restore-test-$$"
CONTAINER=""
cleanup() {
  if [ -n "$CONTAINER" ]; then
    docker rm -f "$CONTAINER" > /dev/null 2>&1 || true
  fi
  rm -f "${LOGS_TMP:-}" 2> /dev/null || true
}
trap cleanup EXIT INT TERM

CONTAINER="$NOME"
# Contêiner sem portas e descartável: trust é suficiente (a imagem do
# Postgres exige POSTGRES_PASSWORD ou este método para inicializar).
docker run -d --name "$NOME" --rm \
  --memory 256m --memory-swap 256m \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_DB=restore_teste \
  -e POSTGRES_HOST_AUTH_METHOD=trust \
  "$IMAGEM" > /dev/null

# Espera configurável para os testes (padrão 30s).
ESPERA="${RESTORE_WAIT_SECS:-30}"
LOGS_TMP="$(mktemp)"
PRONTO=0
for _ in $(seq 1 "$ESPERA"); do
  # O entrypoint do postgres imprime "database system is ready to accept
  # connections" DUAS vezes: para o servidor TEMPORÁRIO do initdb (que é
  # encerrado pelo próprio initdb) e para o servidor FINAL. pg_isready
  # sozinho, ou contar -ge 1 em todos os logs, aceita o servidor temporário
  # e o restore falha. Exigir: linha "PostgreSQL init process complete" e,
  # DEPOIS dela, uma mensagem de pronto. Logs vão para arquivo (sem
  # `grep -q` em pipeline sob pipefail).
  docker logs "$NOME" > "$LOGS_TMP" 2>&1 || true
  PRONTOS_DEPOIS=$(awk '
    /PostgreSQL init process complete; ready for start up\./ {f = 1; next}
    f && /database system is ready to accept connections/ {c++}
    END {print c + 0}
  ' "$LOGS_TMP")
  if [ "$PRONTOS_DEPOIS" -ge 1 ] \
    && docker exec "$NOME" pg_isready -U postgres -d restore_teste > /dev/null 2>&1; then
    PRONTO=1
    break
  fi
  sleep 1
done
if [ "$PRONTO" != 1 ]; then
  echo "RESTORE_FAIL: postgres de teste não ficou pronto em ${ESPERA}s" >&2
  exit 1
fi

# Restaura com ON_ERROR_STOP: qualquer erro do psql derruba o ensaio.
if ! gzip -dc "$DUMP" | docker exec -i "$NOME" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' > /dev/null; then
  echo 'RESTORE_FAIL: psql -v ON_ERROR_STOP=1 falhou ao restaurar o dump' >&2
  exit 1
fi

PSQL() {
  docker exec "$NOME" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c "$1"' sh "$1"
}

# Nenhuma tabela esperada pode estar ausente.
ATUAIS=$(PSQL "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='public'" | sort -u)
FALTANDO=$(comm -23 <(printf '%s\n' "$ESPERADAS") <(printf '%s\n' "$ATUAIS"))
if [ -n "$FALTANDO" ]; then
  echo "RESTORE_FAIL: tabelas ausentes após restaurar: $FALTANDO" >&2
  exit 1
fi

# mvp precisa ter linhas (o seed do schema carrega 64 MVPs); as demais podem ter 0.
LINHAS_MVP=$(PSQL 'SELECT count(*) FROM mvp')
# A contagem tem que ser um inteiro: saída vazia, erro do psql ou texto
# qualquer indicam restore duvidoso — não seguir com RESTORE_OK.
if ! printf '%s' "$LINHAS_MVP" | grep -Eq '^[0-9]+$'; then
  echo "RESTORE_FAIL: contagem de mvp inválida ('$LINHAS_MVP')" >&2
  exit 1
fi
if [ "$LINHAS_MVP" -eq 0 ]; then
  echo 'RESTORE_FAIL: tabela mvp restaurada sem nenhuma linha' >&2
  exit 1
fi

echo 'RESTORE_OK'
