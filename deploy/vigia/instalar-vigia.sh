#!/usr/bin/env bash
# Instala o vigia externo do RMon (rmon-vigia.sh) na maquina que vai vigiar.
# Rode como o usuario comum dessa maquina, NUNCA na propria VM do RMon: se ela
# cair, o vigia cai junto. Nao precisa de sudo (cron do usuario).
#
#   bash deploy/vigia/instalar-vigia.sh
#
# Credenciais do Telegram: as mesmas do RMon (RMON_TELEGRAM_TOKEN e
# RMON_TELEGRAM_CHAT_ID). Se ~/.rmon-vigia.env nao existir, ele e criado a
# partir do stdin quando vier algo por ele, sem passar o token pela tela:
#
#   ssh rmon 'sudo grep ^RMON_TELEGRAM_ /opt/rmon/.env' |
#     ssh <vigia> 'bash ~/rmon-src/deploy/vigia/instalar-vigia.sh'
#
# ou criado com os campos vazios para preencher a mao (chmod 600).
# Na maquina que vigia, a 8080 do RMon tem de estar liberada no ufw da VM.
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESTINO="$HOME/rmon-vigia"
ENV_FILE="$HOME/.rmon-vigia.env"
MARCA="# rmon-vigia"

mkdir -p "$DESTINO"
install -m 755 "$AQUI/rmon-vigia.sh" "$DESTINO/rmon-vigia.sh"
echo "[1/3] script em $DESTINO/rmon-vigia.sh"

if [ ! -s "$ENV_FILE" ]; then
  umask 077
  if [ ! -t 0 ]; then
    grep -E '^(RMON_TELEGRAM_TOKEN|RMON_TELEGRAM_CHAT_ID|VIGIA_[A-Z_]+)=' > "$ENV_FILE" || true
  fi
  if ! grep -q '^RMON_TELEGRAM_TOKEN=.' "$ENV_FILE" 2>/dev/null; then
    cat >> "$ENV_FILE" <<'EOF'
# Preencha com os mesmos valores do /opt/rmon/.env da VM do RMon:
RMON_TELEGRAM_TOKEN=
RMON_TELEGRAM_CHAT_ID=
EOF
    echo "ATENCAO: preencha $ENV_FILE e rode de novo $DESTINO/rmon-vigia.sh --teste" >&2
  fi
fi
chmod 600 "$ENV_FILE"
echo "[2/3] configuracao em $ENV_FILE (600)"

linha="*/2 * * * * $DESTINO/rmon-vigia.sh 2>&1 | logger -t rmon-vigia $MARCA"
( crontab -l 2>/dev/null | grep -vF "$MARCA" || true; echo "$linha" ) | crontab -
echo "[3/3] cron: a cada 2 minutos (crontab -l | grep rmon-vigia)"

if grep -q '^RMON_TELEGRAM_TOKEN=.' "$ENV_FILE"; then
  "$DESTINO/rmon-vigia.sh" --teste
fi
