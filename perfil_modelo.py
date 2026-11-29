#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 João — projeto wykrota-nowcast
"""
perfil_modelo.py — Perfil vertical de modelo numérico (GFS ou ECMWF) via Open-Meteo, como
reserva quando não há radiossonda recente.

Baixa temperatura, umidade relativa, vento e altura geopotencial nos níveis de pressão para o
ponto e o horário pedidos, descarta os níveis abaixo do terreno, densifica o perfil a cada 10 m
e grava um arquivo no MESMO formato do log do radiosonde_auto_rx. Assim o astro_sounding.py
processa o perfil do modelo exatamente como processaria uma sondagem.

Modelos tentados em ordem (o primeiro que responder com dados vence). O GFS vem primeiro por ter
resolução vertical bem maior (níveis a cada 25 hPa na baixa troposfera), o que importa para o
cálculo físico do seeing; o ECMWF aberto (0,25°) tem só 13 níveis.

Dados: Open-Meteo.com (CC BY 4.0), uso gratuito não comercial. Só usa a biblioteca padrão.

Uso:
    python3 perfil_modelo.py --lat -19.824167 --lon -43.690278 --alvo 2026-11-28T00:00Z \
        --saida ~/astro_previsoes/modelo/Wykrota_20261128T0000Z_modelo.log
Código de saída: 0 = ok; 2 = sem acesso à internet ou nenhum modelo respondeu.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.open-meteo.com/v1/forecast"
# Identificadores aceitos pelo Open-Meteo variam entre versões; tenta em ordem.
MODELOS_PADRAO = ["ncep_gfs_seamless", "gfs_seamless", "gfs025", "ecmwf_ifs025", "ecmwf_ifs"]
NOME_MODELO = {"ncep_gfs_seamless": "GFS", "gfs_seamless": "GFS", "gfs025": "GFS",
               "ecmwf_ifs025": "ECMWF", "ecmwf_ifs": "ECMWF"}
# União dos níveis do GFS e do ECMWF (níveis inexistentes no modelo voltam vazios e são ignorados)
NIVEIS = [1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 725, 700, 675, 650, 625, 600, 575,
          550, 525, 500, 475, 450, 425, 400, 375, 350, 325, 300, 275, 250, 225, 200, 175, 150, 125, 100, 70, 50]
VARS = ["temperature", "relative_humidity", "wind_speed", "wind_direction", "geopotential_height"]
CAMPOS_LOG = ["timestamp", "serial", "frame", "lat", "lon", "alt", "vel_v", "vel_h", "heading", "temp",
              "humidity", "pressure", "type", "freq_mhz", "snr", "f_error_hz", "sats", "batt_v", "burst_timer",
              "aux_data"]


def baixar(lat, lon, alvo: datetime, modelo: str, timeout: float):
    hora = alvo.strftime("%Y-%m-%dT%H:00")
    hourly = [f"{v}_{p}hPa" for p in NIVEIS for v in VARS]
    hourly += ["temperature_2m", "relative_humidity_2m", "wind_speed_10m", "wind_direction_10m", "surface_pressure"]
    q = dict(latitude=f"{lat:.4f}", longitude=f"{lon:.4f}", hourly=",".join(hourly), models=modelo,
             wind_speed_unit="ms", timezone="GMT", start_hour=hora, end_hour=hora)
    url = API + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "wykrota-nowcast (github.com/jjamancio/wykrota-nowcast)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


VARS_HORARIO = ["cloud_cover", "cloud_cover_high", "visibility", "relative_humidity_2m", "cape", "wind_speed_250hPa"]


def baixar_horario(lat, lon, inicio: datetime, fim: datetime, modelo: str, timeout: float):
    """Série horária usada na consolidação: nuvens, visibilidade, UR 2 m, CAPE, jato em 250 hPa e o perfil
    vertical completo de cada hora (para o seeing físico hora a hora)."""
    hourly = VARS_HORARIO + [f"{v}_{p}hPa" for p in NIVEIS for v in VARS]
    hourly += ["temperature_2m", "wind_speed_10m", "wind_direction_10m", "surface_pressure"]
    q = dict(latitude=f"{lat:.4f}", longitude=f"{lon:.4f}", hourly=",".join(dict.fromkeys(hourly)), models=modelo,
             wind_speed_unit="ms", timezone="GMT", start_hour=inicio.strftime("%Y-%m-%dT%H:00"),
             end_hour=fim.strftime("%Y-%m-%dT%H:00"))
    url = API + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "wykrota-nowcast (github.com/jjamancio/wykrota-nowcast)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def horario_de_resposta(js, modelo):
    """Converte a resposta em {hora ISO UTC: {cc, cc_alta, vis, ur2, cape, w250}}."""
    h = js.get("hourly") or {}
    tempos = h.get("time") or []
    if not tempos:
        raise ValueError("resposta sem dados horários")
    mapa = {"cloud_cover": "cc", "cloud_cover_high": "cc_alta", "visibility": "vis",
            "relative_humidity_2m": "ur2", "cape": "cape", "wind_speed_250hPa": "w250"}
    horas = {}
    for i, t in enumerate(tempos):
        reg = {}
        for k, curto in mapa.items():
            arr = h.get(k) or []
            reg[curto] = None if i >= len(arr) or arr[i] is None else float(arr[i])
        if reg["cc"] is None and reg["w250"] is None:
            continue
        try:
            niveis, _ = perfil_de_resposta(js, None, i)
            reg["niveis"] = [[round(n["z"], 1), round(n["p"], 2), round(n["t"], 2), round(n["rh"], 1),
                              round(n["ws"], 2), round(n["wd"])] for n in niveis]
        except (ValueError, KeyError, TypeError):
            reg["niveis"] = None  # sem perfil nesta hora: a consolidação usa o jato em 250 hPa
        horas[t + ":00Z" if len(t) == 16 else t] = reg
    if not horas:
        raise ValueError("série horária vazia")
    return dict(fonte="Open-Meteo", modelo=NOME_MODELO.get(modelo, modelo.upper()), id_modelo=modelo,
                gerado_utc=datetime.now(timezone.utc).isoformat(timespec="minutes"), horas=horas)


def perfil_de_resposta(js, elev_minima=None, i=0):
    """Extrai a lista de níveis (z, p, T, UR, vel, dir) da hora de índice i de uma resposta do Open-Meteo."""
    h = js.get("hourly") or {}
    if not h.get("time"):
        raise ValueError("resposta sem dados horários")
    elev = js.get("elevation")
    base = max(x for x in (elev, elev_minima) if x is not None) if (elev is not None or elev_minima is not None) else None

    def v(chave):
        arr = h.get(chave)
        return None if not arr or i >= len(arr) or arr[i] is None else float(arr[i])

    niveis = []
    for p in NIVEIS:
        z, t, rh = v(f"geopotential_height_{p}hPa"), v(f"temperature_{p}hPa"), v(f"relative_humidity_{p}hPa")
        ws, wd = v(f"wind_speed_{p}hPa"), v(f"wind_direction_{p}hPa")
        if None in (z, t, rh, ws, wd):
            continue
        if base is not None and z <= base + 20:
            continue  # nível abaixo do terreno (valor extrapolado pelo modelo)
        niveis.append(dict(z=z, p=float(p), t=t, rh=rh, ws=ws, wd=wd))
    # ponto de superfície (2 m / 10 m), na elevação da grade do modelo
    t2, rh2, ws10, wd10, ps = (v("temperature_2m"), v("relative_humidity_2m"), v("wind_speed_10m"),
                              v("wind_direction_10m"), v("surface_pressure"))
    if elev is not None and None not in (t2, rh2, ws10, wd10, ps) and (elev_minima is None or elev >= elev_minima - 300):
        niveis.append(dict(z=float(elev) + 2, p=ps, t=t2, rh=rh2, ws=ws10, wd=wd10))
    niveis.sort(key=lambda x: x["z"])
    if len(niveis) < 8:
        raise ValueError(f"poucos níveis válidos ({len(niveis)})")
    return niveis, elev


def densificar(niveis, passo=10.0):
    """Interpola o perfil a cada `passo` metros (T, UR e vento linear em z; pressão log-linear)."""
    from bisect import bisect_right
    zs = [n["z"] for n in niveis]
    out, z = [], zs[0]
    while z <= zs[-1] + 1e-6:
        i = min(max(bisect_right(zs, z) - 1, 0), len(zs) - 2)
        a, b = niveis[i], niveis[i + 1]
        f = (z - a["z"]) / (b["z"] - a["z"]) if b["z"] > a["z"] else 0.0
        p = math.exp(math.log(a["p"]) + f * (math.log(b["p"]) - math.log(a["p"])))
        ua, va = -a["ws"] * math.sin(math.radians(a["wd"])), -a["ws"] * math.cos(math.radians(a["wd"]))
        ub, vb = -b["ws"] * math.sin(math.radians(b["wd"])), -b["ws"] * math.cos(math.radians(b["wd"]))
        u, v = ua + f * (ub - ua), va + f * (vb - va)
        out.append(dict(z=z, p=p, t=a["t"] + f * (b["t"] - a["t"]),
                        rh=min(100.0, max(0.5, a["rh"] + f * (b["rh"] - a["rh"]))),
                        ws=math.hypot(u, v), wd=(math.degrees(math.atan2(-u, -v)) + 360) % 360))
        z += passo
    return out


def gravar_log(pontos, alvo, lat, lon, modelo, saida: Path):
    nome = NOME_MODELO.get(modelo, modelo.upper())
    saida.parent.mkdir(parents=True, exist_ok=True)
    with open(saida, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CAMPOS_LOG)
        t0 = alvo
        z0 = pontos[0]["z"]
        for i, pt in enumerate(pontos):
            # "subida" fictícia a 5 m/s, só para manter o formato do log do auto_rx
            ts = t0 + timedelta(seconds=(pt["z"] - z0) / 5.0)
            heading = (pt["wd"] + 180.0) % 360.0  # o log guarda o rumo do deslocamento
            w.writerow([ts.strftime("%Y-%m-%dT%H:%M:%S.000Z"), f"{nome}-{alvo:%Y%m%d%H}", i, f"{lat:.5f}",
                        f"{lon:.5f}", f"{pt['z']:.1f}", "5.0", f"{pt['ws']:.2f}", f"{heading:.1f}", f"{pt['t']:.2f}",
                        f"{pt['rh']:.1f}", f"{pt['p']:.2f}", f"MODELO-{nome}", "", "", "", "", "", "", modelo])
    return nome


def main():
    ap = argparse.ArgumentParser(description="Perfil de modelo (Open-Meteo) no formato do log do auto_rx")
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--alvo", required=True, help="horário UTC do perfil, ISO (ex.: 2026-11-28T00:00Z)")
    ap.add_argument("--saida", type=Path, help="log do perfil vertical (formato auto_rx)")
    ap.add_argument("--horario-json", type=Path,
                    help="grava também a série horária da noite (nuvens, visibilidade, UR, CAPE, jato) neste JSON")
    ap.add_argument("--inicio", help="início da série horária, ISO UTC (padrão: alvo − 6 h)")
    ap.add_argument("--fim", help="fim da série horária, ISO UTC (padrão: alvo + 8 h)")
    ap.add_argument("--modelos", default=",".join(MODELOS_PADRAO), help="lista separada por vírgulas, em ordem")
    ap.add_argument("--elev-minima", type=float, help="descarta níveis abaixo desta altitude (m), ex.: o observatório")
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--resposta", type=Path, help="usar um JSON salvo do Open-Meteo em vez de baixar (testes)")
    args = ap.parse_args()

    alvo = datetime.fromisoformat(args.alvo.replace("Z", "+00:00"))
    alvo = alvo if alvo.tzinfo else alvo.replace(tzinfo=timezone.utc)
    alvo = (alvo + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    if not args.saida and not args.horario_json:
        ap.error("informe --saida e/ou --horario-json")

    def _iso(txt, padrao):
        if not txt:
            return padrao
        d = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

    if args.horario_json:
        inicio, fim = _iso(args.inicio, alvo - timedelta(hours=6)), _iso(args.fim, alvo + timedelta(hours=8))
        erros_h, ok = [], False
        for modelo in [m.strip() for m in args.modelos.split(",") if m.strip()]:
            try:
                js = (json.loads(args.resposta.read_text()) if args.resposta
                      else baixar_horario(args.lat, args.lon, inicio, fim, modelo, args.timeout))
                if js.get("error"):
                    raise ValueError(js.get("reason", "erro da API"))
                serie = horario_de_resposta(js, modelo)
                args.horario_json.parent.mkdir(parents=True, exist_ok=True)
                args.horario_json.write_text(json.dumps(serie, ensure_ascii=False, indent=1))
                print(f"Série horária {serie['modelo']}: {len(serie['horas'])} h → {args.horario_json}")
                ok = True
                break
            except urllib.error.HTTPError as e:
                erros_h.append(f"{modelo}: HTTP {e.code}")
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
                print(f"Sem acesso ao Open-Meteo: {e}", file=sys.stderr)
                return 2
            except Exception as e:  # noqa: BLE001
                erros_h.append(f"{modelo}: {e}")
            if args.resposta:
                break
        if not ok:
            print("Série horária indisponível: " + "; ".join(erros_h), file=sys.stderr)
            if not args.saida:
                return 2
        if not args.saida:
            return 0

    erros = []
    for modelo in [m.strip() for m in args.modelos.split(",") if m.strip()]:
        try:
            js = json.loads(args.resposta.read_text()) if args.resposta else baixar(args.lat, args.lon, alvo, modelo,
                                                                                     args.timeout)
            if js.get("error"):
                raise ValueError(js.get("reason", "erro da API"))
            niveis, elev = perfil_de_resposta(js, args.elev_minima)
            pontos = densificar(niveis)
            nome = gravar_log(pontos, alvo, args.lat, args.lon, modelo, args.saida)
            print(f"Perfil {nome} ({modelo}) válido para {alvo:%Y-%m-%d %H:%MZ}: {len(niveis)} níveis, "
                  f"de {niveis[0]['z']:.0f} a {niveis[-1]['z']:.0f} m (grade a {elev} m). Log: {args.saida}")
            return 0
        except urllib.error.HTTPError as e:
            erros.append(f"{modelo}: HTTP {e.code}")  # modelo inválido → tenta o próximo
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            print(f"Sem acesso ao Open-Meteo: {e}", file=sys.stderr)
            return 2
        except Exception as e:  # noqa: BLE001
            erros.append(f"{modelo}: {e}")
        if args.resposta:
            break
    print("Nenhum modelo respondeu com dados: " + "; ".join(erros), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
