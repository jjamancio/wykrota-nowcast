#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# limpeza.sh — apaga dados recebidos antigos e arquivos intermediários do wykrota-nowcast.
#
# Uso: ./limpeza.sh            apaga
#      ./limpeza.sh --teste    só lista o que seria apagado
#
# A idade das pastas de horário do SatDump (ex.: 2026-11-25_19-30-20) vem do próprio nome; só quando o
# nome não tem data é usado o horário de modificação. Os limites são em horas exatas (DIAS × 24 h), sem
# o arredondamento do "find -mtime", que na prática mantinha as pastas por até 9 dias.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ -f "$DIR/config.local.sh" ]] && source "$DIR/config.local.sh"

G="${GOES_DADOS:-/media/joao/dados/goesdata}"
OUT="${OUT:-$HOME/astro_previsoes}"

DIAS_IMAGENS="${DIAS_IMAGENS:-7}"   # pastas de horário do GOES-19 (Full Disk e L2)
DIAS_LRIT="${DIAS_LRIT:-2}"         # arquivos .lrit
DIAS_OUTROS="${DIAS_OUTROS:-2}"     # Mesoscale, GOES-18, EMWIN etc.
DIAS_PDF="${DIAS_PDF:-30}"          # PDFs locais (a página só mostra 7 dias)
DIAS_INTERMED=2                     # *.sonda.json, *.goes.json, *.goes.png, *.skewt.png

TESTE=0
[[ "${1:-}" == "--teste" ]] && TESTE=1

AGORA=$(date -u +%s)
TOTAL=0

apagar() {  # apagar <caminho>
    if [[ "$TESTE" == "1" ]]; then
        echo "  apagaria: $1"
    else
        rm -rf -- "$1"
    fi
    TOTAL=$((TOTAL + 1))
}

idade_h() {  # idade_h <caminho>: horas desde a data do nome (UTC) ou, sem data, desde a modificação
    local nome t
    nome="$(basename "$1")"
    if [[ "$nome" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9]{2})-([0-9]{2})-([0-9]{2}) ]]; then
        t=$(date -u -d "${BASH_REMATCH[1]} ${BASH_REMATCH[2]}:${BASH_REMATCH[3]}:${BASH_REMATCH[4]}" +%s 2>/dev/null) \
            || t=$(stat -c %Y "$1")
    else
        t=$(stat -c %Y "$1")
    fi
    echo $(( (AGORA - t) / 3600 ))
}

limpar_pastas() {  # limpar_pastas <pasta-mãe> <dias>: apaga as subpastas de horário inteiras
    local mae="$1" lim=$(( $2 * 24 )) n=0 sub
    if [[ ! -d "$mae" ]]; then
        echo "aviso: pasta não encontrada, ignorada: $mae"
        return
    fi
    while IFS= read -r -d '' sub; do
        if (( $(idade_h "$sub") >= lim )); then
            apagar "$sub"; n=$((n + 1))
        fi
    done < <(find "$mae" -mindepth 1 -maxdepth 1 -type d -print0)
    echo "$mae: $n pasta(s) com mais de $2 dia(s)"
}

limpar_arquivos() {  # limpar_arquivos <pasta> <dias> [expressão do find...]
    local pasta="$1" min=$(( $2 * 24 * 60 )) n=0 f
    shift 2
    if [[ ! -d "$pasta" ]]; then
        echo "aviso: pasta não encontrada, ignorada: $pasta"
        return
    fi
    while IFS= read -r -d '' f; do
        apagar "$f"; n=$((n + 1))
    done < <(find "$pasta" "$@" -type f -mmin +"$min" -print0)
    echo "$pasta: $n arquivo(s) com mais de $(( min / 1440 )) dia(s)"
}

echo "== limpeza $(date '+%d/%m/%Y %H:%M')$([[ "$TESTE" == "1" ]] && echo ' (teste, nada é apagado)')"

if [[ ! -d "$G" ]]; then
    echo "erro: $G não existe (disco desmontado?); nada foi apagado." >&2
    exit 1
fi

# Pastas de horário inteiras (evita deixar uma pasta com metade dos canais)
limpar_pastas "$G/IMAGES/GOES-19/Full Disk" "$DIAS_IMAGENS"
limpar_pastas "$G/L2/GOES-19/Full Disk" "$DIAS_IMAGENS"
for d in "$G/IMAGES/GOES-19/Mesoscale 1" "$G/IMAGES/GOES-19/Mesoscale 2" "$G/IMAGES/GOES-18/Full Disk"; do
    [[ -d "$d" ]] && limpar_pastas "$d" "$DIAS_OUTROS"
done

limpar_arquivos "$G/LRIT" "$DIAS_LRIT" -name '*.lrit'
[[ -d "$G/EMWIN" ]] && limpar_arquivos "$G/EMWIN" "$DIAS_OUTROS"

# Saídas locais: apaga intermediários e PDFs antigos, mantém os JSON finais
limpar_arquivos "$OUT" "$DIAS_INTERMED" -maxdepth 1 \( -name '*.sonda.json' -o -name '*.goes.json' \
    -o -name '*.goes.png' -o -name '*.skewt.png' \)
limpar_arquivos "$OUT" "$DIAS_PDF" -maxdepth 1 -name '*.pdf'

echo "total: $TOTAL item(ns)$([[ "$TESTE" == "1" ]] && echo ' seriam apagados' || echo ' apagados')"
