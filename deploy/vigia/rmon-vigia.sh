#!/usr/bin/env bash
# Vigia externo do RMon: roda FORA da VM do RMon (cron a cada 2 min) e avisa no
# Telegram quando o painel some ou quando a coleta para.
#
# Por que existe: em 04/12/2026 a VM do RMon ficou 5 dias pausada pelo
# hipervisor (disco do host cheio) e ninguem soube - quem avisaria era o
# proprio RMon. Este script e o vigia de quem vigia.
#
# Dois problemas, um aviso cada (so na transicao, com lembrete e "voltou"):
#   fora    - /healthz nao responde em VIGIA_FALHAS verificacoes seguidas
#             (uma so falha e o restart normal do servico)
#   parado  - /healthz responde, mas o ultimo ciclo de coleta terminou ha mais
#             de VIGIA_COLETA_MAX_S segundos: sem coleta, sem alerta nenhum
#
# Configuracao em ~/.rmon-vigia.env (chmod 600), lida como VAR=valor:
#   RMON_TELEGRAM_TOKEN, RMON_TELEGRAM_CHAT_ID  - os mesmos do .env do RMon
#   VIGIA_URL            padrao http://10.10.10.110:8080/healthz
#   VIGIA_HOST           host para o ping (padrao: o da URL)
#   VIGIA_DICA_SEM_PING  o que olhar quando nem o ping responde
#   VIGIA_FALHAS (2), VIGIA_COLETA_MAX_S (600), VIGIA_LEMBRETE_H (4)
#   VIGIA_TZ             fuso das horas na mensagem (padrao America/Recife; a
#                        maquina que vigia pode estar em UTC, como o .161)
#
# Uso: rmon-vigia.sh          verificacao normal (o cron)
#      rmon-vigia.sh --teste  manda uma mensagem de teste e sai
set -u

ENV_FILE="${VIGIA_ENV:-$HOME/.rmon-vigia.env}"
ESTADO="${VIGIA_ESTADO:-$HOME/.rmon-vigia.estado}"

# Le VAR=valor sem executar o arquivo (o token nao passa por eval/source).
if [ -r "$ENV_FILE" ]; then
  while IFS= read -r linha || [ -n "$linha" ]; do
    linha="${linha%$'\r'}"
    case "$linha" in ''|\#*) continue ;; esac
    chave="${linha%%=*}"; valor="${linha#*=}"
    case "$chave" in
      RMON_TELEGRAM_TOKEN|RMON_TELEGRAM_CHAT_ID|VIGIA_URL|VIGIA_HOST|VIGIA_DICA_SEM_PING|\
      VIGIA_FALHAS|VIGIA_COLETA_MAX_S|VIGIA_LEMBRETE_H|VIGIA_TZ)
        valor="${valor#\"}"; valor="${valor%\"}"; valor="${valor#\'}"; valor="${valor%\'}"
        # variavel ja exportada (teste) vence o arquivo
        [ -z "${!chave:-}" ] && printf -v "$chave" '%s' "$valor" ;;
    esac
  done < "$ENV_FILE"
fi

URL="${VIGIA_URL:-http://10.10.10.110:8080/healthz}"
HOST="${VIGIA_HOST:-$(printf '%s' "$URL" | sed -E 's#^[a-z]+://([^/:]+).*#\1#')}"
FALHAS_MIN="${VIGIA_FALHAS:-2}"
COLETA_MAX="${VIGIA_COLETA_MAX_S:-600}"
LEMBRETE_S=$(( ${VIGIA_LEMBRETE_H:-4} * 3600 ))
DICA_SEM_PING="${VIGIA_DICA_SEM_PING:-Ver no hipervisor se a VM está ligada, pausada ou travada.}"
AGORA="${VIGIA_AGORA:-$(date +%s)}"
# Horas na mensagem sempre no fuso do RMon, nao no da maquina que vigia.
export TZ="${VIGIA_TZ:-America/Recife}"
QUEM="$(hostname -s 2>/dev/null || hostname)"

hora() { date -d "@$1" '+%H:%M de %d/%m' 2>/dev/null || date -r "$1" '+%H:%M de %d/%m'; }

duracao() {
  local s=$1 d h m
  d=$(( s / 86400 )); h=$(( s % 86400 / 3600 )); m=$(( s % 3600 / 60 ))
  if [ "$d" -gt 0 ]; then printf '%dd %dh' "$d" "$h"
  elif [ "$h" -gt 0 ]; then printf '%dh%02d' "$h" "$m"
  else printf '%d min' "$m"; fi
}

# Envia ao Telegram. VIGIA_SAIDA (testes) grava num arquivo em vez de enviar.
enviar() {
  if [ -n "${VIGIA_SAIDA:-}" ]; then
    printf '%s\n---\n' "$1" >> "$VIGIA_SAIDA"; return 0
  fi
  if [ -z "${RMON_TELEGRAM_TOKEN:-}" ] || [ -z "${RMON_TELEGRAM_CHAT_ID:-}" ]; then
    echo "rmon-vigia: Telegram nao configurado em $ENV_FILE" >&2; return 1
  fi
  # Token pelo stdin (-K -): nao aparece no ps de quem estiver na maquina.
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$RMON_TELEGRAM_TOKEN" |
    curl -fsS -m 20 -o /dev/null -K - \
      --data-urlencode "chat_id=$RMON_TELEGRAM_CHAT_ID" \
      --data-urlencode "disable_web_page_preview=true" \
      --data-urlencode "text=$1"
}

if [ "${1:-}" = "--teste" ]; then
  enviar "⚪ Teste do vigia do RMon (em $QUEM). Se esta mensagem chegou, o aviso de RMon fora do ar vai chegar aqui." \
    && echo "rmon-vigia: mensagem de teste enviada"
  exit $?
fi

# ---- estado anterior ---------------------------------------------------------
estado=ok; falhas=0; desde=""; avisado=0
if [ -r "$ESTADO" ]; then
  while IFS='=' read -r k v; do
    case "$k" in estado) estado="$v" ;; falhas) falhas="$v" ;; desde) desde="$v" ;; avisado) avisado="$v" ;; esac
  done < "$ESTADO"
fi
salvar() { printf 'estado=%s\nfalhas=%s\ndesde=%s\navisado=%s\n' "$estado" "$falhas" "$desde" "$avisado" > "$ESTADO.tmp" \
  && mv -f "$ESTADO.tmp" "$ESTADO"; }

# ---- verificacao -------------------------------------------------------------
problema=""; idade=""
if corpo="$(curl -fsS -m 15 "$URL" 2>/dev/null)" && printf '%s' "$corpo" | grep -q '"status": *"ok"'; then
  idade="$(printf '%s' "$corpo" | sed -nE 's/.*"coleta_s": *([0-9]+).*/\1/p')"
  if [ -n "$idade" ] && [ "$idade" -gt "$COLETA_MAX" ]; then
    problema=parado
  fi
else
  problema=fora
fi

if [ -z "$problema" ]; then
  if [ "$estado" != ok ]; then
    inicio="${desde:-$AGORA}"
    if enviar "✅ RMon voltou. Ficou $( [ "$estado" = parado ] && echo 'sem coletar' || echo 'fora do ar' ) por $(duracao $(( AGORA - inicio ))) (desde $(hora "$inicio"))."; then
      estado=ok
    fi
  fi
  [ "$estado" = ok ] && { falhas=0; desde=""; avisado=0; }
  salvar; exit 0
fi

# fora: espera VIGIA_FALHAS verificacoes seguidas. parado: a idade ja prova
# que dura (mais de COLETA_MAX segundos), entao avisa na primeira.
falhas=$(( falhas + 1 ))
[ -z "$desde" ] && desde="$AGORA"
if [ "$problema" = parado ]; then
  desde=$(( AGORA - idade ))
  [ "$falhas" -lt "$FALHAS_MIN" ] && falhas="$FALHAS_MIN"
fi
if [ "$falhas" -lt "$FALHAS_MIN" ]; then salvar; exit 0; fi

if [ "$problema" = fora ]; then
  if ping -c 1 -W 3 "$HOST" >/dev/null 2>&1; then
    dica="A VM responde a ping: o problema é no serviço. Ver: systemctl status rmon e journalctl -u rmon."
  else
    dica="A VM não responde nem a ping. $DICA_SEM_PING"
  fi
  texto="🔴 RMon fora do ar
O painel não responde desde $(hora "$desde") ($falhas verificações seguidas, vistas de $QUEM).
Sem o RMon, nenhum alerta dos servidores chega.
$dica"
else
  texto="🔴 RMon sem coletar
O painel responde, mas a última coleta terminou há $(duracao "$idade") (desde $(hora "$desde")).
Sem coleta, nenhum alerta dos servidores chega. Ver: journalctl -u rmon."
fi

if [ "$estado" != "$problema" ]; then
  enviar "$texto" && { estado="$problema"; avisado="$AGORA"; }
elif [ $(( AGORA - avisado )) -ge "$LEMBRETE_S" ]; then
  enviar "🔴 Lembrete: ${texto#🔴 }" && avisado="$AGORA"
fi
salvar
