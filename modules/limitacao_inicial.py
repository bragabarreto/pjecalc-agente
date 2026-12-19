"""Limitação da condenação aos valores da petição inicial.

Só quando a SENTENÇA manda (regra do usuário, 06/12/2026). O limite é por
PEDIDO — cada parcela principal e cada reflexo, individualmente, pelo valor
que a inicial lhe atribuiu; global só se a sentença assim determinar. A
comparação é nominal (devido − pago das ocorrências, sem juros nem correção).

O PJE-Calc não tem campo de limitação. O fator só é conhecido depois de uma
liquidação: `calcular` lê o .PJC exportado; `aplicar_na_previa` grava na
PRÉVIA o multiplicador (ou o valor informado) já reduzido e o comentário com
a conta — a reexecução, que o usuário dispara, lança o que a prévia mostra.

Bloco na prévia (`limitacao_inicial`):
    {"aplicar": true, "modo": "POR_PEDIDO" | "GLOBAL", "valor_global_brl": null,
     "pedidos": [{"parcela": "<nome da verba ou do reflexo>", "valor_brl": 0.0,
                  "fator_aplicado": null}]}
"""
from __future__ import annotations

import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

TOLERANCIA_BRL = 0.05


def _chave(nome) -> str:
    sem = unicodedata.normalize("NFD", str(nome or ""))
    sem = "".join(c for c in sem if unicodedata.category(c) != "Mn").upper()
    ch = re.sub(r"[^A-Z0-9%/+]+", " ", sem).strip()
    # rótulo do PJE-Calc: "REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE …"
    return ch.replace("REPOUSO SEMANAL REMUNERADO E FERIADO", "REPOUSO SEMANAL REMUNERADO")


# " E REPOUSO SEMANAL REMUNERADO": com o repouso na base (OJ 394) o PJE-Calc
# renomeia o reflexo para "<reflexo> SOBRE <verba> E REPOUSO SEMANAL REMUNERADO
# E FERIADO" — segue sendo o mesmo pedido.
_SUFIXOS_DESDOBRAMENTO = (" OJ 394", " REMUNERACAO VARIAVEL", " E REPOUSO SEMANAL REMUNERADO")


def _grupo(nome) -> str:
    """Chave do PEDIDO: a verba dividida pelo sistema (OJ 394, Súmula 340)
    responde junta pelo valor que a inicial deu ao pedido."""
    ch = _chave(nome)
    mudou = True
    while mudou:
        mudou = False
        for suf in _SUFIXOS_DESDOBRAMENTO:
            if ch.endswith(suf):
                ch, mudou = ch[: -len(suf)].strip(), True
    return ch


def _num(txt) -> float:
    try:
        return float(txt)
    except (TypeError, ValueError):
        return 0.0


def apurado_do_pjc(pjc_bytes: bytes) -> dict[str, dict]:
    """{chave: {"nome", "valor", "multiplicador", "reflexo"}} das parcelas ATIVAS
    do .PJC: soma nominal de (devido − pago) das ocorrências ativas."""
    z = zipfile.ZipFile(io.BytesIO(pjc_bytes))
    root = ET.fromstring(z.read(z.namelist()[0]).decode("iso-8859-1", "replace"))
    parcelas: dict[str, dict] = {}
    for el in root.iter():
        if el.tag not in ("Calculada", "Informada", "Reflexo"):
            continue
        ocs = el.find("ocorrencias")  # só o filho direto (o XStream aninha a principal no reflexo)
        nome = (el.findtext("nome") or el.findtext("descricao") or "").strip()
        if ocs is None or not nome or el.findtext("ativo") == "false" or _chave(nome) in parcelas:
            continue
        total, mult = 0.0, None
        for lista in ocs:
            for it in lista:
                d = {c.tag: c.text for c in it}
                if d.get("ativo") == "false":
                    continue
                total += _num(d.get("devido")) - _num(d.get("pago"))
                if mult is None and d.get("multiplicador") not in (None, "null"):
                    mult = _num(d.get("multiplicador"))
        parcelas[_chave(nome)] = {"nome": " ".join(nome.split()), "valor": round(total, 2),
                                  "multiplicador": mult, "reflexo": el.tag == "Reflexo"}
    return parcelas


def _principal_do_reflexo(previa: dict, grupo_reflexo: str) -> str | None:
    for v in previa.get("verbas_principais") or []:
        for r in v.get("reflexos") or []:
            if _grupo(r.get("expresso_reflex_alvo") or r.get("nome")) == grupo_reflexo:
                return _grupo(v.get("nome_pjecalc") or v.get("expresso_alvo"))
    return None


def _agrupar(apurado: dict[str, dict]) -> dict[str, dict]:
    grupos: dict[str, dict] = {}
    for ch, p in apurado.items():
        g = grupos.setdefault(_grupo(p["nome"]), {"nome": p["nome"], "valor": 0.0, "reflexo": p["reflexo"], "mult": {}})
        if len(p["nome"]) < len(g["nome"]):
            g["nome"] = p["nome"]
        g["valor"] = round(g["valor"] + p["valor"], 2)
        g["mult"][ch] = p["multiplicador"]
    return grupos


def calcular(previa: dict, pjc_bytes: bytes) -> dict | None:
    """Quadro inicial × apurado × fator. None se a prévia não manda limitar."""
    lim = previa.get("limitacao_inicial") or {}
    if not lim.get("aplicar"):
        return None
    apurado = _agrupar(apurado_do_pjc(pjc_bytes))
    modo = str(lim.get("modo") or "POR_PEDIDO").upper()
    linhas, avisos = [], []

    if modo == "GLOBAL":
        total = round(sum(p["valor"] for p in apurado.values()), 2)
        teto = _num(lim.get("valor_global_brl"))
        fator = 1.0 if (teto <= 0 or total <= teto + TOLERANCIA_BRL) else teto / total
        if teto <= 0:
            avisos.append("limitação global sem valor da inicial — nada a comparar")
        for ch, p in apurado.items():
            if not p["reflexo"]:  # os reflexos acompanham a principal
                linhas.append({"parcela": p["nome"], "reflexo": False, "inicial": None,
                               "apurado": p["valor"], "fator": round(fator, 8),
                               "mult": p["mult"]})
        return {"modo": modo, "linhas": linhas, "avisos": avisos, "total_apurado": total,
                "valor_global": teto, "ha_reducao": fator < 1.0}

    fator_da_principal: dict[str, float] = {}
    pedidos = [p for p in (lim.get("pedidos") or []) if isinstance(p, dict) and p.get("parcela")]
    # principais primeiro: o reflexo já encolhe com a principal
    pedidos.sort(key=lambda p: bool((apurado.get(_grupo(p["parcela"])) or {}).get("reflexo")))
    for ped in pedidos:
        ch = _grupo(ped["parcela"])
        ap = apurado.get(ch)
        inicial = _num(ped.get("valor_brl"))
        if ap is None:
            avisos.append(f"'{ped['parcela']}' tem valor na inicial mas não está no cálculo")
            continue
        if inicial <= 0:
            avisos.append(f"'{ped['parcela']}' sem valor na inicial — não limitado")
            continue
        valor = ap["valor"]
        if ap["reflexo"]:
            valor *= fator_da_principal.get(_principal_do_reflexo(previa, ch) or "", 1.0)
        fator = 1.0 if valor <= inicial + TOLERANCIA_BRL else inicial / valor
        if not ap["reflexo"]:
            fator_da_principal[ch] = fator
        linhas.append({"parcela": ap["nome"], "reflexo": ap["reflexo"], "inicial": round(inicial, 2),
                       "apurado": round(valor, 2), "fator": round(fator, 8),
                       "mult": ap["mult"]})
    com_valor = {_grupo(p["parcela"]) for p in pedidos}
    for ch, p in apurado.items():
        if ch not in com_valor and abs(p["valor"]) > TOLERANCIA_BRL:
            avisos.append(f"'{p['nome']}' (R$ {p['valor']:,.2f}) não tem valor da inicial informado — não limitado")
    return {"modo": modo, "linhas": linhas, "avisos": avisos,
            "ha_reducao": any(l["fator"] < 1.0 for l in linhas)}


def _comentario(atual, linha: dict) -> str:
    novo = (f"LIMITACAO A INICIAL: apurado R$ {linha['apurado']:.2f}"
            + (f", pedido R$ {linha['inicial']:.2f}" if linha.get("inicial") else "")
            + f", fator {linha['fator']:.6f}.")
    resto = re.sub(r"LIMITACAO A INICIAL:.*?fator \d+\.\d+\.\s*", "", str(atual or "")).strip()
    from modules.json_normalizer import limitar_comentario
    return limitar_comentario(f"{novo} {resto}")


def aplicar_na_previa(previa: dict, resultado: dict) -> list[str]:
    """Grava na prévia a redução das parcelas com fator < 1. Devolve o que fez."""
    feitas = []
    por_chave = {_grupo(l["parcela"]): l for l in resultado.get("linhas") or [] if l["fator"] < 1.0}
    if not por_chave:
        return feitas
    for v in previa.get("verbas_principais") or []:
        p = v.get("parametros") or {}
        linha = por_chave.get(_grupo(v.get("nome_pjecalc") or v.get("expresso_alvo")))
        if linha:
            f = linha["fator"]
            fc, vd = p.get("formula_calculado"), p.get("valor_devido")
            # a prévia em memória pode trazer o enum do schema (model_dump), não a string
            if str(getattr(p.get("valor"), "value", p.get("valor")) or "").upper() == "CALCULADO" and isinstance(fc, dict):
                fc["multiplicador"] = round(_num(fc.get("multiplicador") or 1.0) * f, 8)
            elif isinstance(vd, dict) and vd.get("valor_informado_brl"):
                vd["valor_informado_brl"] = round(_num(vd["valor_informado_brl"]) * f, 2)
            for e in ((v.get("ocorrencias_override") or {}).get("valores_mensais") or []):
                if isinstance(e, dict) and e.get("valor_devido"):
                    e["valor_devido"] = round(_num(e["valor_devido"]) * f, 2)
            p["comentarios"] = _comentario(p.get("comentarios"), linha)
            feitas.append(f"{v.get('nome_pjecalc')}: fator {f:.6f}")
        for r in v.get("reflexos") or []:
            nome_r = r.get("expresso_reflex_alvo") or r.get("nome")
            linha = por_chave.get(_grupo(nome_r))
            if not linha:
                continue
            ov = r.get("parametros_override")
            if not isinstance(ov, dict):
                ov = r["parametros_override"] = {}
            _mults = linha.get("mult") or {}
            _ch_r = _chave(nome_r)
            _m_pjc = _mults.get(_ch_r) or next(
                (m for k, m in _mults.items() if k.startswith(_ch_r + " E ")), None)
            base = _num(ov.get("multiplicador_limitado") or _m_pjc or 1.0)
            ov["multiplicador_limitado"] = round(base * linha["fator"], 8)
            ov["comentarios"] = _comentario(ov.get("comentarios"), linha)
            feitas.append(f"{nome_r}: fator {linha['fator']:.6f}")
    for ped in (previa.get("limitacao_inicial") or {}).get("pedidos") or []:
        linha = por_chave.get(_grupo(ped.get("parcela")))
        if linha:
            ped["fator_aplicado"] = round(_num(ped.get("fator_aplicado") or 1.0) * linha["fator"], 8)
    return feitas
