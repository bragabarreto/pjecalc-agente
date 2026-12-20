"""Honorários sem as multas na base (20/12/2026, 0001097-98).

A base "Bruto" dos honorários no PJE-Calc é `Calculo.calcularBrutoDevidoAoReclamante()`,
que soma as multas da página Multas e Indenizações devidas ao reclamante (e
desconta as devidas ao reclamado). Não há opção para deixá-las de fora. Quando a
sentença exclui a multa da base dos honorários (ex.: litigância de má-fé), o
honorário da prévia traz `excluir_multas_da_base: true` e, DEPOIS da liquidação:

    alíquota a lançar = alíquota da sentença × (bruto − multas) ÷ bruto

A redução é gravada na PRÉVIA e a reexecução (clique do usuário, #80-DW) a
lança — mesma mecânica da limitação à inicial. O bot só aplica a prévia.

⚠ A alíquota do honorário no PJE-Calc tem 2 casas decimais (TBHONORARIOCALCULO.
RVLALIQUOTA NUMERIC(5,2)): o resultado fica a até 0,005% da base do valor exato.
O quadro devolvido informa o valor exato, o que a alíquota arredondada produz e
a diferença.
"""
from __future__ import annotations

from typing import Any

from modules import pjc_leitura as _pl

TOLERANCIA_ALIQUOTA = 0.005  # menor passo do campo é 0,01


def _pct(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f * 100 if f <= 1 else f


def calcular(previa: dict, resumo: dict) -> dict | None:
    """Quadro por honorário marcado. None se nenhum honorário pede a exclusão."""
    marcados = [h for h in previa.get("honorarios") or []
                if isinstance(h, dict) and h.get("excluir_multas_da_base")
                and _pl._enum(h.get("tipo_valor") or "CALCULADO") == "CALCULADO"]
    if not marcados:
        return None
    multas = _pl.multas_na_base_do_bruto(resumo.get("multas") or [])
    linhas, avisos = [], []
    for h in marcados:
        dev = _pl._enum(h.get("tipo_devedor") or h.get("devedor"))
        aliq_s = _pct(h.get("aliquota_sentenca_pct") if h.get("aliquota_sentenca_pct") is not None
                      else h.get("aliquota_pct"))
        no_pjc = next((y for y in resumo.get("honorarios") or []
                       if y.get("devedor") == dev and y.get("tipo_valor") == "CALCULADO"), None)
        if aliq_s is None or no_pjc is None or not no_pjc.get("base"):
            avisos.append(f"honorário do {dev.lower()} não encontrado no PJC com base apurada — alíquota não ajustada")
            continue
        if not str(no_pjc.get("base_para_apuracao") or "").startswith("BRUTO"):
            # "Verbas que não compõem o principal" não soma multas
            avisos.append(f"honorário do {dev.lower()}: a base {no_pjc.get('base_para_apuracao')} não inclui multas")
            continue
        base = no_pjc["base"]
        alvo = aliq_s * (base - multas) / base if base else aliq_s
        alvo_2 = round(alvo + 1e-9, 2)
        exato = round((base - multas) * aliq_s / 100, 2)
        linhas.append({"devedor": dev, "aliquota_sentenca_pct": round(aliq_s, 4), "base_bruto": base,
                       "multas_na_base": multas, "aliquota_a_lancar_pct": alvo_2,
                       "aliquota_no_pjc_pct": no_pjc.get("aliquota_pct"),
                       "valor_exato": exato, "valor_com_aliquota_arredondada": round(base * alvo_2 / 100, 2),
                       "diferenca": round(base * alvo_2 / 100 - exato, 2),
                       "ajustar": abs((no_pjc.get("aliquota_pct") or 0) - alvo_2) > TOLERANCIA_ALIQUOTA})
    if not marcados or (not linhas and not avisos):
        return None
    return {"linhas": linhas, "avisos": avisos, "ha_ajuste": any(l["ajustar"] for l in linhas)}


def aplicar_na_previa(previa: dict, resultado: dict) -> list[str]:
    """Grava a alíquota a lançar nos honorários marcados. Devolve o que mudou."""
    feitas = []
    por_dev = {l["devedor"]: l for l in (resultado or {}).get("linhas") or [] if l.get("ajustar")}
    for h in previa.get("honorarios") or []:
        if not (isinstance(h, dict) and h.get("excluir_multas_da_base")):
            continue
        l = por_dev.get(_pl._enum(h.get("tipo_devedor") or h.get("devedor")))
        if not l:
            continue
        if h.get("aliquota_sentenca_pct") is None:
            h["aliquota_sentenca_pct"] = l["aliquota_sentenca_pct"]
        h["aliquota_pct"] = l["aliquota_a_lancar_pct"]
        feitas.append(f"honorário do {l['devedor'].lower()}: alíquota {l['aliquota_sentenca_pct']:g}% → "
                      f"{l['aliquota_a_lancar_pct']:.2f}% (multas de R$ {l['multas_na_base']:.2f} fora da base)")
    return feitas
