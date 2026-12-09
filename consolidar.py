# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 João — projeto wykrota-nowcast
"""
consolidar.py — Combina radiossonda, Open-Meteo e GOES-19 em notas horárias de seeing e
transparência (escala 1–10), com pesos que dependem da idade da radiossonda de Confins. A grade
cobre a noite astronômica (Sol abaixo de −18°), e o seeing do Open-Meteo é calculado hora a hora pelo
mesmo método físico (Cn²) usado na sonda, aplicado ao perfil vertical do modelo.

Regras (pesos padrão; ajustáveis na seção [consolidacao] do astro_config.toml):

Seeing
  Δt ≤ 3 h        Sonda 45% · Open-Meteo 35% · GOES 20%
  3 h < Δt ≤ 6 h  Sonda 25% · Open-Meteo 55% · GOES 20%
  Δt > 6 h        Open-Meteo 80% · GOES 20%
Transparência
  hora atual (há imagem GOES)  GOES 55% · Sonda 30% (se Δt ≤ 6 h) · Open-Meteo 15%
                               (Δt > 6 h: GOES 70% · Open-Meteo 30%)
  hora atual sem imagem própria a última imagem, com peso cheio até 1 h de idade e caindo até zero
                               às 3 h (o restante vai para sonda e Open-Meteo)
  horas futuras                Open-Meteo, corrigido pelo viés GOES−modelo da hora atual, misturado à
                               persistência da última imagem: 60% em +1 h, 35% em +2 h, 15% em +3 h

Δt é a diferença, em horas, entre o lançamento da sonda e a hora avaliada. Fonte ausente
(sem internet, sem imagem naquela hora, sonda vencida) tem o peso redistribuído
proporcionalmente entre as que existem.

Só biblioteca padrão; compatível com Python 3.11.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import sol

PADRAO = {
    "seeing_recente": {"sonda": 0.45, "api": 0.35, "goes": 0.20},
    "seeing_intermediaria": {"sonda": 0.25, "api": 0.55, "goes": 0.20},
    "seeing_antiga": {"sonda": 0.0, "api": 0.80, "goes": 0.20},
    "transp_agora": {"goes": 0.55, "sonda": 0.30, "api": 0.15},
    "transp_agora_sem_sonda": {"goes": 0.70, "sonda": 0.0, "api": 0.30},
    "dt_recente_h": 3.0,
    "dt_intermediaria_h": 6.0,
    "janela_goes_min": 35,          # imagem GOES vale para a hora se estiver a até isto
    "goes_idade_cheia_h": 1.0,      # hora atual sem imagem própria: a última vale peso cheio até esta idade…
    "goes_idade_max_h": 3.0,        # … e perde peso linearmente até zero nesta idade
    "persistencia_goes": [0.6, 0.35, 0.15],  # peso da última imagem nas horas seguintes (+1 h, +2 h, +3 h)
    "vies_tau_h": 3.0,              # decaimento do viés GOES−modelo nas horas futuras
    "janela": "crepusculo",         # "crepusculo": noite astronômica (Sol < −18°); "fixa": horários abaixo
    "noite_inicio_local": 20,       # janela fixa (e reserva sem coordenadas): 20:00 …
    "noite_fim_local": 6,           # … até 06:00
    "fator_modelo_arcsec": 1.0,     # multiplica o seeing físico do perfil do modelo (calibre com verificar.py)
    # Open-Meteo → nota de seeing: vento em 250 hPa (m/s) e CAPE (J/kg)
    "api_jato_ms": [[15.0, 9], [25.0, 8], [35.0, 6], [45.0, 5], [55.0, 4], [999.0, 3]],
    "api_cape_jkg": [[500.0, 1], [1500.0, 2], [2500.0, 3]],
    # Open-Meteo → nota de transparência: cobertura de nuvens, visibilidade e umidade
    "api_vis_m": [[10000.0, 1], [5000.0, 2]],          # visibilidade ABAIXO do limiar desconta
    "api_ur2m": [[95.0, 1]],
    # GOES → nota de seeing: fração de topos frios em 50 km, CAPE do DSI, topos muito frios
    "goes_topo_frio_fator": 8.0,
    "goes_dsi_cape": [[1000.0, 2], [2000.0, 3]],
    "goes_acht_k": 220.0,
    "penal_cirrus": 2.25,
}

# nota de seeing → arcsec típico (centro de cada faixa da tabela de notas)
ARCSEC_DE_NOTA = {10: 0.65, 9: 0.78, 8: 0.93, 7: 1.13, 6: 1.38, 5: 1.65, 4: 1.95, 3: 2.3, 2: 2.75, 1: 3.3}


def _degrau(v: float | None, tabela: list, acima: bool = True) -> float:
    """Valor do maior limiar ultrapassado (acima=True) ou do menor não alcançado (acima=False)."""
    if v is None:
        return 0
    out = 0
    for lim, val in tabela:
        if (acima and v >= lim) or (not acima and v < lim):
            out = val
    return out


def _clamp10(x: float) -> int:
    return int(max(1, min(10, math.floor(x + 0.5))))


def arcsec_de_nota(n: float) -> float:
    return ARCSEC_DE_NOTA[_clamp10(n)]


# ----------------------------------------------------------------------------
# Seeing físico a partir do perfil do modelo (mesmo método da radiossonda)
# ----------------------------------------------------------------------------
G = 9.80665


def _es(t_c: float) -> float:
    return 6.112 * math.exp(17.67 * t_c / (t_c + 243.5))


def _tropopausa(lv: list[dict]) -> float | None:
    """Altitude da tropopausa (critério da OMM simplificado: lapse ≤ 2 K/km por 2 km, acima de 500 hPa)."""
    for i in range(len(lv) - 1):
        if lv[i]["p"] > 500:
            continue
        acima = [x for x in lv[i + 1:] if x["z"] <= lv[i]["z"] + 2000]
        if not acima:
            continue
        dz = (lv[i + 1]["z"] - lv[i]["z"]) / 1000
        if dz <= 0 or (lv[i]["t"] - lv[i + 1]["t"]) / dz > 2:
            continue
        if all((lv[i]["t"] - x["t"]) / ((x["z"] - lv[i]["z"]) / 1000) <= 2 for x in acima if x["z"] > lv[i]["z"]):
            return lv[i]["z"]
    return None


def seeing_perfil(niveis: list, z_ini: float | None, sc: dict, p_topo: float = 100.0) -> dict | None:
    """
    Seeing (FWHM, arcsec) de um perfil do modelo: niveis = [[z, p, T°C, UR%, vel m/s, dir°], ...].
    Cn² de Tatarskii em camadas de sc["camada_cn2_m"], do observatório até a tropopausa (ou p_topo),
    como em astro_sounding.seeing_fisico. A resolução do modelo suaviza camadas finas: o resultado tende
    a ser otimista e pode ser corrigido por fator_modelo_arcsec.
    """
    lv = []
    for z, p, t, rh, ws, wd in sorted(niveis):
        e = rh / 100 * _es(t)
        r = 0.622 * e / max(p - e, 1.0)
        tk = t + 273.15
        th = tk * (1000 / p) ** 0.2857
        lv.append(dict(z=z, p=p, t=t, th=th, thv=th * (1 + 0.61 * r),
                       u=-ws * math.sin(math.radians(wd)), v=-ws * math.cos(math.radians(wd))))
    if len(lv) < 6:
        return None
    zs = [x["z"] for x in lv]

    def at(k: str, z: float) -> float:
        i = min(max(bisect_right(zs, z) - 1, 0), len(zs) - 2)
        a, b = lv[i], lv[i + 1]
        f = (z - a["z"]) / (b["z"] - a["z"]) if b["z"] > a["z"] else 0.0
        if k == "p":
            return math.exp(math.log(a["p"]) + f * (math.log(b["p"]) - math.log(a["p"])))
        return a[k] + f * (b[k] - a[k])

    z0 = max(z_ini if z_ini is not None else zs[0], zs[0])
    topo = max((x["z"] for x in lv if x["p"] >= p_topo), default=zs[-1])
    trop = _tropopausa(lv)
    z_fim = min(trop, topo) if trop else topo
    dz = sc["camada_cn2_m"]
    if z_fim - z0 < 2 * dz:
        return None
    lam = sc["lambda_nm"] * 1e-9
    L43 = sc["L0_m"] ** (4.0 / 3.0)
    ric, fmin = sc["ri_critico"], sc["fator_estavel_min"]
    J = 0.0
    while z0 + dz / 2 < z_fim:
        z1 = min(z0 + dz, z_fim)
        h = z1 - z0
        du, dv = at("u", z1) - at("u", z0), at("v", z1) - at("v", z0)
        S2 = (du * du + dv * dv) / (h * h)
        tv0, tv1 = at("thv", z0), at("thv", z1)
        n2 = G / (0.5 * (tv0 + tv1)) * (tv1 - tv0) / h
        ri = n2 / S2 if S2 > 1e-10 else float("inf")
        f = 1.0 if ri < ric else max(fmin, ric / ri)
        pm = 0.5 * (at("p", z0) + at("p", z1))
        tm = 0.5 * (at("t", z0) + at("t", z1)) + 273.15
        M = 79e-6 * pm / (tm * tm) * (at("th", z1) - at("th", z0)) / h
        J += 2.8 * M * M * L43 * f * h
        z0 = z1
    if J <= 0:
        return None
    k = 2 * math.pi / lam
    r0 = (0.423 * k * k * J) ** (-3.0 / 5.0)
    return dict(arcsec=0.98 * lam / r0 * 206265.0, r0_cm=r0 * 100, z_fim=z_fim)


def nota_de_arcsec(arcsec: float, limites: list) -> int:
    """Mesma tabela da radiossonda: ≤ limites[0] = 10, ≤ limites[1] = 9, …, ≥ último = 1."""
    for i, lim in enumerate(limites):
        if arcsec <= lim + 1e-9 and i < len(limites) - 1:
            return 10 - i
    return 1 if arcsec >= limites[-1] else 2


# ----------------------------------------------------------------------------
# Notas por fonte
# ----------------------------------------------------------------------------
def nota_api_seeing(w250: float | None, cape: float | None, c: dict) -> int | None:
    if w250 is None:
        return None
    base = next(n for lim, n in c["api_jato_ms"] if w250 < lim)
    return _clamp10(base - _degrau(cape, c["api_cape_jkg"]))


def nota_api_transp(cc: float | None, vis: float | None, ur2: float | None, c: dict) -> int | None:
    if cc is None:
        return None
    pen = 0.0
    if vis is not None:
        pen += max((v for lim, v in c["api_vis_m"] if vis < lim), default=0)
    pen += _degrau(ur2, c["api_ur2m"])
    return _clamp10(1 + 9 * (1 - cc / 100.0) - pen)


def nota_goes_seeing(frio50: float | None, dsi_cape: float | None, acht_p10: float | None, c: dict) -> int | None:
    if frio50 is None:
        return None
    pen = c["goes_topo_frio_fator"] * frio50 + _degrau(dsi_cape, c["goes_dsi_cape"])
    if acht_p10 is not None and acht_p10 < c["goes_acht_k"]:
        pen += 1
    return _clamp10(10 - pen)


def nota_goes_transp_quadro(claro25: float, cirrus25: float, c: dict) -> int:
    return _clamp10(1 + 9 * claro25 - c["penal_cirrus"] * cirrus25)


# ----------------------------------------------------------------------------
# Pesos
# ----------------------------------------------------------------------------
def _renorm(pesos: dict, disponivel: dict) -> dict:
    p = {k: (v if disponivel.get(k) else 0.0) for k, v in pesos.items()}
    s = sum(p.values())
    return {k: (v / s if s > 0 else 0.0) for k, v in p.items()}


def pesos_seeing(dt_h: float | None, disp: dict, c: dict) -> dict:
    if dt_h is not None and abs(dt_h) <= c["dt_recente_h"]:
        base = c["seeing_recente"]
    elif dt_h is not None and abs(dt_h) <= c["dt_intermediaria_h"]:
        base = c["seeing_intermediaria"]
    else:
        base = c["seeing_antiga"]
    return _renorm(base, disp)


def pesos_transp_agora(dt_h: float | None, disp: dict, c: dict) -> dict:
    sonda_ok = dt_h is not None and abs(dt_h) <= c["dt_intermediaria_h"]
    base = c["transp_agora"] if sonda_ok else c["transp_agora_sem_sonda"]
    return _renorm(base, disp)


def fator_idade(idade_h: float, c: dict) -> float:
    """Peso relativo de uma imagem GOES pela idade: 1 até goes_idade_cheia_h, 0 a partir de goes_idade_max_h."""
    ini, fim = c["goes_idade_cheia_h"], c["goes_idade_max_h"]
    if idade_h <= ini:
        return 1.0
    if idade_h >= fim:
        return 0.0
    return (fim - idade_h) / (fim - ini)


def _mistura(com: dict, sem: dict, f: float) -> dict:
    """Pesos com a fonte GOES (fração f) e sem ela (1 − f); sem outras fontes, fica o GOES."""
    if sum(sem.values()) <= 0:
        return com
    return {k: f * com[k] + (1 - f) * sem[k] for k in com}


def fonte_tag(ps: dict, pt: dict) -> str:
    """Fontes com peso relevante na hora (média dos pesos de seeing e transparência)."""
    nomes = [("sonda", "Sonda"), ("goes", "GOES"), ("api", "API")]
    peso = {k: (ps.get(k, 0) + pt.get(k, 0)) / 2 for k, _ in nomes}
    # as duas fontes que mais pesam (com pelo menos 20%), na ordem Sonda, GOES, API
    top = sorted((k for k in peso if peso[k] >= 0.2), key=lambda k: -peso[k])[:2]
    usadas = [rot for k, rot in nomes if k in top]
    return "+".join(usadas) if usadas else "—"


# ----------------------------------------------------------------------------
# Consolidação
# ----------------------------------------------------------------------------
def janela_noite(ref_utc: datetime, tz: ZoneInfo, c: dict, lat: float | None = None,
                 lon: float | None = None) -> list[datetime]:
    """
    Horas cheias (UTC) da noite que contém ref_utc. Com coordenadas e janela "crepusculo": do fim do
    crepúsculo astronômico vespertino ao início do matutino (uma hora entra se estiver a até 30 min
    da noite astronômica). Sem coordenadas, ou janela "fixa": noite_inicio_local … noite_fim_local.
    """
    dia = sol.dia_da_noite(ref_utc, tz)
    ini = fim = None
    if c.get("janela", "crepusculo") == "crepusculo" and lat is not None and lon is not None:
        n = sol.noite(dia, tz, lat, lon)
        if n["fim_crepusculo"] and n["inicio_crepusculo"]:
            ini, fim = n["fim_crepusculo"], n["inicio_crepusculo"]
    if ini is None:
        ini = datetime(dia.year, dia.month, dia.day, c["noite_inicio_local"], tzinfo=tz)
        fim = datetime(dia.year, dia.month, dia.day, c["noite_fim_local"], tzinfo=tz) + timedelta(days=1)
    meia = timedelta(minutes=30)
    h = (ini - meia).astimezone(timezone.utc)
    h = h.replace(minute=0, second=0, microsecond=0) + (timedelta(hours=1) if h.minute or h.second else timedelta(0))
    horas = []
    while h <= fim + meia:
        horas.append(h)
        h += timedelta(hours=1)
    return horas


def consolidar(horas: list[datetime], agora: datetime, sonda: dict | None, goes: dict | None,
               api: dict | None, c: dict, seeing_cfg: dict | None = None, z_obs: float | None = None,
               p_topo: float = 100.0) -> list[dict]:
    """
    sonda: {"lancamento": dt, "seeing_nota": int, "seeing_arcsec": float|None, "transp_nota": int,
            "vento_local_pen": float}
    goes:  {"quadros": [{"tempo": dt, "claro25": f, "cirrus25": f, "frio50": f}], "transp_atual": int,
            "tempo_atual": dt, "dsi_cape": f|None, "acht_p10": f|None}
    api:   {dt_hora: {"cc", "vis", "ur2", "cape", "w250", "niveis": [[z, p, T, UR, vel, dir], ...]}}
    seeing_cfg: seção [seeing] (lambda_nm, camada_cn2_m, L0_m, ri_critico, fator_estavel_min,
                limites_arcsec); com ela e "niveis", o seeing da API é o físico (Cn²) do perfil do modelo.
    """
    janela = timedelta(minutes=c["janela_goes_min"])
    # viés GOES − modelo na hora da última imagem (para corrigir as horas futuras)
    vies, t_vies = None, None
    if goes and api:
        t0 = goes["tempo_atual"]
        hora0 = min(api, key=lambda h: abs((h - t0).total_seconds()), default=None)
        if hora0 is not None and abs((hora0 - t0).total_seconds()) <= 3600:
            a0 = api[hora0]
            ta0 = nota_api_transp(a0.get("cc"), a0.get("vis"), a0.get("ur2"), c)
            if ta0 is not None:
                vies, t_vies = goes["transp_atual"] - ta0, t0

    ultimo = goes["quadros"][-1] if goes and goes.get("quadros") else None
    idade_agora = None if ultimo is None else max(0.0, (agora - ultimo["tempo"]).total_seconds() / 3600)
    out = []
    for h in horas:
        dt = None if not sonda else (h - sonda["lancamento"]).total_seconds() / 3600
        sonda_valida = sonda is not None and dt is not None and abs(dt) <= c["dt_intermediaria_h"]
        # GOES: imagem a até `janela` da hora (peso cheio). Na hora atual sem imagem própria (recepção
        # atrasada ou passagem incompleta), vale a última imagem com peso que cai com a idade dela.
        q, f_goes, idade_q = None, 0.0, None
        if goes and h <= agora + janela:
            cand = [x for x in goes["quadros"] if abs(x["tempo"] - h) <= janela]
            if cand:
                q, f_goes = min(cand, key=lambda x: abs(x["tempo"] - h)), 1.0
            elif ultimo is not None and h > ultimo["tempo"]:
                idade_q = (h - ultimo["tempo"]).total_seconds() / 3600
                f_goes = fator_idade(idade_q, c)
                q = ultimo if f_goes > 0 else None
        a = (api or {}).get(h)

        # Open-Meteo: seeing físico do perfil da hora; sem perfil, a estimativa pelo jato em 250 hPa
        api_arc, api_fis = None, None
        if a and seeing_cfg and a.get("niveis"):
            api_fis = seeing_perfil(a["niveis"], z_obs, seeing_cfg, p_topo)
        if api_fis:
            api_arc = api_fis["arcsec"] * c.get("fator_modelo_arcsec", 1.0)
            n_api = _clamp10(nota_de_arcsec(api_arc, seeing_cfg["limites_arcsec"])
                             - _degrau(a.get("cape"), c["api_cape_jkg"]))
        else:
            n_api = nota_api_seeing(a.get("w250"), a.get("cape"), c) if a else None
            api_arc = arcsec_de_nota(n_api) if n_api is not None else None
        comp_s = {"sonda": sonda["seeing_nota"] if sonda_valida else None, "api": n_api, "goes": None}
        if q is not None:
            atual = q is goes["quadros"][-1]
            comp_s["goes"] = nota_goes_seeing(q.get("frio50"), goes.get("dsi_cape") if atual else None,
                                              goes.get("acht_p10") if atual else None, c)
        disp_s = {k: v is not None for k, v in comp_s.items()}
        ps = pesos_seeing(dt if sonda_valida else None, disp_s, c)
        if q is not None and f_goes < 1.0:
            ps = _mistura(ps, pesos_seeing(dt if sonda_valida else None, dict(disp_s, goes=False), c), f_goes)

        # transparência
        comp_t = {"sonda": sonda["transp_nota"] if sonda_valida else None,
                  "api": nota_api_transp(a.get("cc"), a.get("vis"), a.get("ur2"), c) if a else None,
                  "goes": None}
        if q is not None:
            comp_t["goes"] = (goes["transp_atual"] if q is goes["quadros"][-1]
                              else nota_goes_transp_quadro(q["claro25"], q["cirrus25"], c))
            disp_t = {k: v is not None for k, v in comp_t.items()}
            pt = pesos_transp_agora(dt if sonda_valida else None, disp_t, c)
            if f_goes < 1.0:
                pt = _mistura(pt, pesos_transp_agora(dt if sonda_valida else None, dict(disp_t, goes=False), c),
                              f_goes)
            modo = "agora" if f_goes >= 1.0 and idade_q is None else "imagem atrasada"
        else:
            # hora futura (ou sem imagem): Open-Meteo, corrigido pelo viés, misturado à persistência da
            # última imagem GOES nas primeiras horas; sem API, a sonda se ainda válida
            p_pers = 0.0
            if ultimo is not None and h > agora + janela:
                lead = (h - agora).total_seconds() / 3600
                i = max(0, math.ceil(lead - 1e-9) - 1)   # até +1 h → 0, até +2 h → 1, …
                pers = c.get("persistencia_goes", [])
                if 0 <= i < len(pers):
                    p_pers = pers[i] * fator_idade(idade_agora, c)
            if p_pers > 0:
                comp_t["goes"] = goes["transp_atual"]
            if comp_t["api"] is not None:
                if vies is not None and h > t_vies:
                    lead_v = (h - t_vies).total_seconds() / 3600
                    comp_t["api"] = _clamp10(comp_t["api"] + vies * math.exp(-lead_v / c["vies_tau_h"]))
                pt = {"goes": p_pers, "sonda": 0.0, "api": 1.0 - p_pers}
            elif comp_t["sonda"] is not None:
                pt = {"goes": p_pers, "sonda": 1.0 - p_pers, "api": 0.0}
            elif p_pers > 0:
                pt = {"goes": 1.0, "sonda": 0.0, "api": 0.0}
            else:
                pt = {"goes": 0.0, "sonda": 0.0, "api": 0.0}
            modo = "previsao" if p_pers == 0 else "previsao+persistencia"

        s_nota = t_nota = s_arc = None
        if sum(ps.values()) > 0:
            s_val = sum(ps[k] * comp_s[k] for k in ps if comp_s[k] is not None)
            if sonda_valida and sonda.get("vento_local_pen"):
                s_val -= sonda["vento_local_pen"]
            s_nota = _clamp10(s_val)
            # arcsec: média ponderada das fontes que estimam arcsec (sonda física e API)
            arcs = {}
            if comp_s["sonda"] is not None and sonda.get("seeing_arcsec"):
                arcs["sonda"] = sonda["seeing_arcsec"]
            if comp_s["api"] is not None and api_arc is not None:
                arcs["api"] = api_arc
            wa = sum(ps[k] for k in arcs)
            s_arc = (sum(ps[k] * arcs[k] for k in arcs) / wa) if wa > 0 else arcsec_de_nota(s_nota)
        if sum(pt.values()) > 0:
            t_nota = _clamp10(sum(pt[k] * comp_t[k] for k in pt if comp_t[k] is not None))

        out.append(dict(utc=h.isoformat(), modo=modo, dt_sonda_h=None if dt is None else round(dt, 1),
                        seeing_nota=s_nota, seeing_arcsec=None if s_arc is None else round(s_arc, 2),
                        transp_nota=t_nota, fonte=fonte_tag(ps, pt),
                        pesos_seeing={k: round(v, 2) for k, v in ps.items()},
                        pesos_transp={k: round(v, 2) for k, v in pt.items()},
                        seeing_api_arcsec=None if api_arc is None else round(api_arc, 2),
                        seeing_api_metodo=None if a is None else ("físico (perfil)" if api_fis else "jato 250 hPa"),
                        idade_goes_h=None if idade_q is None else round(idade_q, 1),
                        componentes_seeing=comp_s, componentes_transp=comp_t))
    return out


def hora_referencia(horario: list[dict], agora: datetime, alvo: datetime) -> int:
    """Índice da hora usada nas notas principais: a hora atual, se estiver na noite; senão o alvo."""
    if not horario:
        return -1
    ts = [datetime.fromisoformat(x["utc"]) for x in horario]
    ref = agora if ts[0] - timedelta(minutes=30) <= agora <= ts[-1] + timedelta(minutes=30) else alvo
    return min(range(len(ts)), key=lambda i: abs((ts[i] - ref).total_seconds()))
