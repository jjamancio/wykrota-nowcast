#!/usr/bin/env bash
# Limpeza dos dados recebidos e de arquivos intermediários do wykrota-nowcast
set -euo pipefail
G=/media/joao/dados/goesdata
OUT="$HOME/astro_previsoes"

DIAS_IMAGENS=7     # pastas de horário do GOES-19 (Full Disk e L2)
DIAS_LRIT=2        # arquivos .lrit
DIAS_OUTROS=2      # Mesoscale, GOES-18, EMWIN etc.
DIAS_PDF=30        # PDFs locais (a página só mostra 7 dias)

# Pastas de horário inteiras (evita deixar uma pasta com metade dos canais)
for d in "$G/IMAGES/GOES-19/Full Disk" "$G/L2/GOES-19/Full Disk"; do
  find "$d" -mindepth 1 -maxdepth 1 -type d -mtime +"$DIAS_IMAGENS" -exec rm -rf {} +
done
for d in "$G/IMAGES/GOES-19/Mesoscale 1" "$G/IMAGES/GOES-19/Mesoscale 2" "$G/IMAGES/GOES-18/Full Disk"; do
  [ -d "$d" ] && find "$d" -mindepth 1 -maxdepth 1 -type d -mtime +"$DIAS_OUTROS" -exec rm -rf {} +
done
find "$G/LRIT" -type f -name '*.lrit' -mtime +"$DIAS_LRIT" -delete
find "$G/EMWIN" -type f -mtime +"$DIAS_OUTROS" -delete

# Saídas locais: apaga intermediários e PDFs antigos, mantém os JSON finais
find "$OUT" -maxdepth 1 -type f \( -name '*.sonda.json' -o -name '*.goes.json' -o -name '*.goes.png' -o -name '*.skewt.png' \) -mtime +2 -delete
find "$OUT" -maxdepth 1 -type f -name '*.pdf' -mtime +"$DIAS_PDF" -delete
