#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# previsao.sh — previsão completa (sondagem ou modelo + GOES-19) para um observatório.
# Uso: ./previsao.sh [--cron] [horario_alvo_ISO]     ex.: ./previsao.sh 2026-11-25T00:00Z
#   --cron: só roda entre o pôr do sol (menos CRON_ANTES_MIN) e o início do crepúsculo matutino;
#           fora disso sai em silêncio. Permite um cron fixo que acompanha o pôr do sol ao longo do ano.
# Configuração da máquina em config.local.sh (veja config.local.sh.example).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
CONF="$DIR/astro_config.toml"
if [[ ! -f "$DIR/config.local.sh" ]]; then
    echo "Crie $DIR/config.local.sh a partir de config.local.sh.example" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "$DIR/config.local.sh"
PY="${PY:-python3}"
LOG_QUIET_MIN="${LOG_QUIET_MIN:-15}"

MODO_CRON=0
if [[ "${1:-}" == "--cron" ]]; then MODO_CRON=1; shift; fi
if [[ "$MODO_CRON" == "1" ]]; then
    "$PY" "$DIR/sol.py" --lat "$LAT" --lon "$LON" --janela-cron --antes-min "${CRON_ANTES_MIN:-30}" 2>/dev/null \
        || exit 0
fi

TARGET="${1:-}"
# Sem alvo informado: 00Z da noite corrente (antes das 12Z = a 00Z de hoje; depois = a de amanhã)
if [[ -z "$TARGET" ]]; then
    if (( 10#$(date -u +%H) >= 12 )); then TARGET="$(date -u -d tomorrow +%Y-%m-%dT00:00Z)"
    else TARGET="$(date -u +%Y-%m-%dT00:00Z)"; fi
fi
mkdir -p "$OUT"

# Usa o log mais recente que NÃO foi modificado nos últimos $LOG_QUIET_MIN minutos
# (ou seja, cuja recepção já terminou). Sondagens em voo são ignoradas.
LOG="$(find "$SONDE_LOGS" -maxdepth 1 -name '*_sonde.log' -mmin +"$LOG_QUIET_MIN" -printf '%T@ %p\n' \
      | sort -n | tail -1 | cut -d' ' -f2-)"
if [[ -z "$LOG" ]]; then echo "Nenhum log de sonda concluído em $SONDE_LOGS" >&2; exit 1; fi
EMVOO="$(find "$SONDE_LOGS" -maxdepth 1 -name '*_sonde.log' -mmin -"$LOG_QUIET_MIN" | head -1)"
[[ -n "$EMVOO" ]] && echo "Aviso: $(basename "$EMVOO") ainda está sendo recebido; usando $(basename "$LOG")." >&2

STAMP="$(date -u +%Y%m%dT%H%MZ)"
BASE="$OUT/${SITE}_${STAMP}"
TGT=(); [[ -n "$TARGET" ]] && TGT=(--target "$TARGET")

# Reserva quando não há radiossonda recente (ex.: noite sem lançamento):
#   com internet → perfil do modelo numérico (GFS/ECMWF via Open-Meteo) para o horário-alvo;
#   sem internet → segue com a última sonda (normalmente a das 12Z), com aviso no relatório.
SONDA_IDADE_MAX_H="${SONDA_IDADE_MAX_H:-8}"
USAR_MODELO="${USAR_MODELO:-1}"
LANC="$(sed -n '2p' "$LOG" | cut -d, -f1)"
IDADE_H="$(( ( $(date -u +%s) - $(date -u -d "$LANC" +%s) ) / 3600 ))"
if [[ "$USAR_MODELO" == "1" && "$IDADE_H" -ge "$SONDA_IDADE_MAX_H" ]]; then
    # perfil do modelo no horário mais útil: o alvo, ou a hora atual se o alvo já passou
    if (( $(date -u -d "$TARGET" +%s) < $(date -u +%s) - 1800 )); then
        ALVO_MOD="$(date -u -d '+30 min' +%Y-%m-%dT%H:00Z)"
    else
        ALVO_MOD="$TARGET"
    fi
    MLOG="$OUT/modelo/${SITE}_${STAMP}_modelo.log"
    MOD_ARGS=(); [[ -n "${MODELOS:-}" ]] && MOD_ARGS=(--modelos "$MODELOS")
    if "$PY" "$DIR/perfil_modelo.py" --lat "$LAT" --lon "$LON" --alvo "$ALVO_MOD" --saida "$MLOG" "${MOD_ARGS[@]}"; then
        echo "Radiossonda com ${IDADE_H} h ($(basename "$LOG")); usando o perfil do modelo para $ALVO_MOD." >&2
        LOG="$MLOG"
        TGT=(--target "$ALVO_MOD")
    else
        echo "Aviso: sem perfil de modelo (sem internet?); usando a radiossonda de ${IDADE_H} h: $(basename "$LOG")." >&2
    fi
fi
COMMON=(--site "$SITE" --lat "$LAT" --lon "$LON" --obs-elev "$ELEV" --config "$CONF" "${TGT[@]}")

# Série horária do Open-Meteo para a noite inteira (20:00–06:00 locais), usada na consolidação
# sonda + API + GOES. Sem internet o relatório segue só com sonda e satélite.
API_ARGS=()
if [[ "${USAR_API:-1}" == "1" ]]; then
    AJSON="$OUT/modelo/${SITE}_${STAMP}_horario.json"
    T0="$(date -u -d "$TARGET" +%s)"
    INI="$(date -u -d "@$(( T0 - 2*3600 ))" +%Y-%m-%dT%H:00Z)"
    FIM="$(date -u -d "@$(( T0 + 10*3600 ))" +%Y-%m-%dT%H:00Z)"
    MOD_ARGS=(); [[ -n "${MODELOS:-}" ]] && MOD_ARGS=(--modelos "$MODELOS")
    if "$PY" "$DIR/perfil_modelo.py" --lat "$LAT" --lon "$LON" --alvo "$TARGET" --inicio "$INI" --fim "$FIM" \
           --horario-json "$AJSON" "${MOD_ARGS[@]}" > /dev/null; then
        API_ARGS=(--api-json "$AJSON")
    else
        echo "Aviso: série horária do Open-Meteo indisponível; consolidação só com sonda e GOES." >&2
    fi
fi

# 1) sondagem → JSON com ventos e condições no observatório
"$PY" "$DIR/astro_sounding.py" "$LOG" "${COMMON[@]}" \
    --json "$BASE.sonda.json" --pdf "$BASE.sonda.pdf" --png "$BASE.skewt.png" > /dev/null

# 2) satélite (usa os ventos da sondagem para olhar contra o vento)
"$PY" "$DIR/goes_nowcast.py" --root "$GOES_ROOT" --site "$SITE" --lat "$LAT" --lon "$LON" \
    --config "$CONF" --sounding-json "$BASE.sonda.json" \
    --l2-root "$GOES_L2" --lrit-dir "$GOES_LRIT" \
    --json "$BASE.goes.json" --png "$BASE.goes.png"

# 3) relatório final combinado
"$PY" "$DIR/astro_sounding.py" "$LOG" "${COMMON[@]}" --sat-json "$BASE.goes.json" "${API_ARGS[@]}" \
    --json "$BASE.json" --pdf "$BASE.pdf" --png "$BASE.skewt.png"

rm -f "$BASE.sonda.pdf"
echo "Relatório: $BASE.pdf"

# 4) publicação opcional na GitHub Page
if [[ "${PUBLICAR:-0}" == "1" ]]; then
    "$DIR/publicar.sh" || echo "Aviso: falha ao publicar (o relatório local foi gerado)." >&2
fi
