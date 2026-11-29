#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 João — projeto wykrota-nowcast
"""
sol.py — Pôr do sol e crepúsculos para o observatório (só biblioteca padrão; Python 3.11+).

Usado de duas formas:
  * como módulo, pelo consolidar.py, para limitar a grade horária à noite astronômica
    (Sol abaixo de −18°);
  * na linha de comando, pelo previsao.sh --cron, para rodar só entre o pôr do sol e o início do
    crepúsculo matutino.

Uso:
    python3 sol.py --lat -19.824167 --lon -43.690278              # resumo da noite corrente
    python3 sol.py --lat ... --lon ... --janela-cron --antes-min 30 # código 0 = dentro da janela
Precisão: cerca de 1–2 minutos (fórmulas da NOAA), suficiente para agendar e montar a grade.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

H_POR_DO_SOL = -0.833      # refração + semidiâmetro
H_ASTRONOMICO = -18.0


def elevacao_solar(dt: datetime, lat: float, lon: float) -> float:
    """Elevação do centro do Sol (graus) para um instante com fuso horário."""
    u = dt.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    hora = u.hour + u.minute / 60 + u.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hora - 12) / 24)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    tst = hora * 60 + eqt + 4 * lon
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cz))))


def _cruzamento(t0: datetime, t1: datetime, lat, lon, h, descendo: bool) -> datetime | None:
    """Primeiro instante em [t0, t1] em que a elevação cruza h (descendo ou subindo)."""
    passo = timedelta(minutes=5)
    a, ea = t0, elevacao_solar(t0, lat, lon)
    while a < t1:
        b = min(a + passo, t1)
        eb = elevacao_solar(b, lat, lon)
        if (descendo and ea > h >= eb) or (not descendo and ea < h <= eb):
            for _ in range(20):  # bisseção até poucos segundos
                m = a + (b - a) / 2
                em = elevacao_solar(m, lat, lon)
                if (em > h) == descendo:
                    a, ea = m, em
                else:
                    b = m
            return b
        a, ea = b, eb
    return None


def noite(dia_local: date, tz: ZoneInfo, lat: float, lon: float) -> dict:
    """Instantes da noite que começa na tarde de `dia_local` (horário local)."""
    meio_dia = datetime(dia_local.year, dia_local.month, dia_local.day, 12, tzinfo=tz)
    fim = meio_dia + timedelta(days=1)
    por = _cruzamento(meio_dia, fim, lat, lon, H_POR_DO_SOL, True)
    ini_astro = _cruzamento(meio_dia, fim, lat, lon, H_ASTRONOMICO, True)
    fim_astro = _cruzamento(ini_astro or meio_dia, fim, lat, lon, H_ASTRONOMICO, False)
    nascer = _cruzamento(fim_astro or meio_dia, fim, lat, lon, H_POR_DO_SOL, False)
    return dict(por_do_sol=por, fim_crepusculo=ini_astro, inicio_crepusculo=fim_astro, nascer=nascer)


def dia_da_noite(t: datetime, tz: ZoneInfo) -> date:
    """A noite 'de hoje' vai das 12h às 12h do dia seguinte."""
    loc = t.astimezone(tz)
    return loc.date() if loc.hour >= 12 else (loc - timedelta(days=1)).date()


def main() -> int:
    ap = argparse.ArgumentParser(description="Pôr do sol e crepúsculo astronômico do observatório")
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--fuso", default="America/Sao_Paulo")
    ap.add_argument("--agora", help="instante de referência ISO (padrão: relógio)")
    ap.add_argument("--janela-cron", action="store_true",
                    help="código 0 se agora está entre (pôr do sol − antes-min) e o início do crepúsculo matutino")
    ap.add_argument("--antes-min", type=float, default=30.0)
    a = ap.parse_args()
    tz = ZoneInfo(a.fuso)
    agora = datetime.now(timezone.utc) if not a.agora else datetime.fromisoformat(a.agora.replace("Z", "+00:00"))
    if agora.tzinfo is None:
        agora = agora.replace(tzinfo=tz)
    n = noite(dia_da_noite(agora, tz), tz, a.lat, a.lon)

    def f(x):
        return "—" if x is None else x.astimezone(tz).strftime("%d/%m %H:%M")

    if a.janela_cron:
        ini = (n["por_do_sol"] or n["fim_crepusculo"]) - timedelta(minutes=a.antes_min)
        fim = n["inicio_crepusculo"] or n["nascer"]
        dentro = ini is not None and fim is not None and ini <= agora <= fim
        if not dentro:
            print(f"fora da janela noturna ({f(ini)} a {f(fim)})", file=sys.stderr)
        return 0 if dentro else 1
    print(f"Pôr do sol            {f(n['por_do_sol'])}")
    print(f"Noite astronômica     {f(n['fim_crepusculo'])} → {f(n['inicio_crepusculo'])}")
    print(f"Nascer do sol         {f(n['nascer'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
