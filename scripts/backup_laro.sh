#!/bin/bash
# Backup diario do Postgres do Laro: dump -> gzip -> validação -> OCI PAR -> healthchecks.
#
# Segredos NUNCA neste arquivo: a URL do PAR de escrita fica em $PAR_URL_FILE
# e o ping do healthchecks em $HC_URL_FILE (ambos perm 600, fora do repo).
# O script nunca imprime o conteúdo dessas URLs (nem em mensagens de erro).
#
# Caminhos padrão (iguais ao script anterior na VM); sobrescreva por ambiente:
#   BACKUP_DIR    (padrão ~/backup_laro)
#   COMPOSE_FILE  (padrão ~/laro_mvp_tracker/docker-compose.yml)
#   PAR_URL_FILE  (padrão ~/.laro_par_url)
#   HC_URL_FILE   (padrão ~/.laro_backup_hc_url)
#
# Diferenças em relação ao script antigo: dump nasce em arquivo temporário e
# só vira $TS.sql.gz depois de validado e enviado (nada de dump parcial);
# validação ANTES do upload (dump vazio/truncado não sobrescreve o objeto bom
# no OCI); falha dispara ping /fail no healthchecks; umask 077.
set -euo pipefail
umask 077

BACKUP_DIR="${BACKUP_DIR:-$HOME/backup_laro}"
COMPOSE_FILE="${COMPOSE_FILE:-$HOME/laro_mvp_tracker/docker-compose.yml}"
PAR_URL_FILE="${PAR_URL_FILE:-$HOME/.laro_par_url}"
HC_URL_FILE="${HC_URL_FILE:-$HOME/.laro_backup_hc_url}"

# Ping de falha: best effort, nunca mascara o erro original e nunca imprime a URL.
ping_falha() {
  curl -sf -m 10 "$HC_URL/fail" > /dev/null || true
}

URL="$(cat "$PAR_URL_FILE")"
HC_URL="$(cat "$HC_URL_FILE")"

mkdir -p "$BACKUP_DIR"
TS=$(date -u +%Y%m%d_%H%M%S)
DUMP="$BACKUP_DIR/$TS.sql.gz"
# Dump nasce em temporário: se qualquer etapa falhar, o trap apaga e o
# diretório de backup não fica com arquivo parcial.
TMP="$(mktemp "$BACKUP_DIR/.dump_tmp.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

# Dump via docker (pipefail: saída 1 do docker propaga para o pipeline).
if ! docker compose -f "$COMPOSE_FILE" exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > "$TMP"; then
  echo 'backup_laro: falha no pg_dump (docker).' >&2
  ping_falha
  exit 1
fi

# ---------------------------------------------------------------------------
# Validação ANTES do upload: um dump vazio ou truncado (porém gzip-válido)
# não pode sobrescrever o objeto bom no OCI.
# ---------------------------------------------------------------------------
if ! gzip -t "$TMP"; then
  echo 'backup_laro: dump corrompido (gzip -t falhou); upload cancelado.' >&2
  ping_falha
  exit 1
fi

TAM_DECOMPACTADO=$(gzip -dc "$TMP" | wc -c)
if [ "$TAM_DECOMPACTADO" -lt 1024 ]; then
  echo "backup_laro: dump descompactado tem $TAM_DECOMPACTADO bytes (mínimo 1024); upload cancelado." >&2
  ping_falha
  exit 1
fi

# Linha final do pg_dump (versões novas imprimem \unrestrict depois; tanto faz).
if ! gzip -dc "$TMP" | grep -q 'PostgreSQL database dump complete'; then
  echo 'backup_laro: dump sem a linha final "PostgreSQL database dump complete" (truncado); upload cancelado.' >&2
  ping_falha
  exit 1
fi

# Tabelas essenciais presentes no dump.
if ! gzip -dc "$TMP" | grep -q 'CREATE TABLE public.guild ('; then
  echo 'backup_laro: dump sem CREATE TABLE public.guild; upload cancelado.' >&2
  ping_falha
  exit 1
fi
if ! gzip -dc "$TMP" | grep -q 'CREATE TABLE public.mvp ('; then
  echo 'backup_laro: dump sem CREATE TABLE public.mvp; upload cancelado.' >&2
  ping_falha
  exit 1
fi

# Upload para o OCI (objeto fixo laro-latest.sql.gz; credencial = PAR de escrita).
if ! curl -sf -X PUT --data-binary @"$TMP" "$URL"; then
  echo 'backup_laro: falha no upload para o OCI.' >&2
  ping_falha
  exit 1
fi

# Só agora o dump vira arquivo definitivo (validado e enviado).
# chmod explícito: não depender só do umask do ambiente.
mv "$TMP" "$DUMP"
chmod 600 "$DUMP"

# Rotação local: só mantém dumps dos últimos 7 dias (após upload bem-sucedido).
find "$BACKUP_DIR" -maxdepth 1 -name '*.sql.gz' -mtime +7 -delete

curl -sf -m 10 "$HC_URL" > /dev/null
