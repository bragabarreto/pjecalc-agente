"""Coluna "Base (Histórico)" das Ocorrências do FGTS nos meses incompletos.

Com "Proporcionalizar FGTS" desmarcado (padrão, decisão do usuário), o PJE-Calc
usa o salário cheio em todo mês: certo nas férias gozadas, a maior nos meses de
admissão e dispensa e nos dias de falta injustificada (enriquecimento sem
causa). Estes meses entram na prévia com a base proporcional, pela mesma conta
do PJE-Calc (`CalculoDoProporcionalizar`): dias ÷ 30 (÷ 28 ou 29 em fevereiro),
mês de 31 dias inteiro = 30 dias, faltas descontadas.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import re
from typing import Any

_SM = [(2010, 1, 510.0), (2011, 1, 540.0), (2011, 3, 545.0), (2012, 1, 622.0), (2013, 1, 678.0),
       (2014, 1, 724.0), (2015, 1, 788.0), (2016, 1, 880.0), (2017, 1, 937.0), (2018, 1, 954.0),
       (2019, 1, 998.0), (2020, 1, 1039.0), (2020, 2, 1045.0), (2021, 1, 1100.0), (2022, 1, 1212.0),
       (2023, 1, 1302.0), (2023, 5, 1320.0), (2024, 1, 1412.0), (2025, 1, 1518.0), (2026, 1, 1621.0)]


def _data(s: Any) -> _dt.date | None:
    try:
        return _dt.datetime.strptime(str(s or "").strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _comp(s: Any) -> tuple[int, int] | None:
    m = re.match(r"^(\d{1,2})/(\d{4})$", str(s or "").strip())
    return (int(m[2]), int(m[1])) if m else None


def _vizinho(k: tuple[int, int], passo: int) -> tuple[int, int]:
    n = k[0] * 12 + k[1] - 1 + passo
    return n // 12, n % 12 + 1


def _salario_minimo(k: tuple[int, int]) -> float | None:
    # 2026 é o último ano da tabela: depois dele o valor é desconhecido.
    if k[0] > _SM[-1][0]:
        return None
    return next((v for a, m, v in reversed(_SM) if (a, m) <= k), None)


def _valor(h: dict, k: tuple[int, int], pc: dict) -> float | None:
    """Valor do histórico na competência; 0 fora da vigência; None se depende
    de tabela que o app não tem."""
    ini, fim = _comp(h.get("competencia_inicial")), _comp(h.get("competencia_final"))
    if (ini and k < ini) or (fim and k > fim):
        return 0.0
    if h.get("tipo_valor") == "CALCULADO":
        c = h.get("calculado") or {}
        ref = {"SALARIO_MINIMO": _salario_minimo(k),
               "MAIOR_REMUNERACAO": pc.get("valor_maior_remuneracao_brl")}.get(c.get("base_referencia"))
        return None if ref is None else float(ref) * float(c.get("quantidade_pct") or 0)
    v = h.get("valor_brl")
    passos = sorted((_comp(e.get("competencia")), e.get("valor_brl")) for e in h.get("evolucao") or []
                    if isinstance(e, dict) and _comp(e.get("competencia")) and e.get("valor_brl") is not None)
    for c, x in passos:
        if c <= k:
            v = x
    return float(v or 0)


def _dias(k: tuple[int, int], ini: _dt.date, fim: _dt.date, faltas: list) -> tuple[int, int]:
    """(dias devidos, divisor) do mês, como `CalculoDoProporcionalizar`."""
    ult = calendar.monthrange(*k)[1]
    a, b = max(ini, _dt.date(*k, 1)), min(fim, _dt.date(*k, ult))
    total = (b - a).days + 1
    exc = 1 if total == 31 else 0
    exc += sum(max((min(fb, b) - max(fa, a)).days + 1, 0) for fa, fb in faltas)
    return min(max(total - exc, 0), 30), ult if ult < 30 else 30


def normalizar(data: dict) -> None:
    """Preenche `fgts.bases_historico_mensais`. Linha digitada na revisão
    (sem `automatico`) prevalece; as automáticas são refeitas a cada passada."""
    fgts, pc = data.get("fgts"), data.get("parametros_calculo") or {}
    if not isinstance(fgts, dict):
        return
    linhas = {x["competencia"]: x for x in fgts.get("bases_historico_mensais") or []
              if isinstance(x, dict) and x.get("competencia") and not x.get("automatico")}
    hists = [h for h in data.get("historico_salarial") or [] if isinstance(h, dict)
             and (h.get("incidencias") or {}).get("fgts")
             and not (h.get("incidencias") or {}).get("proporcionalizar_fgts")]
    # Histórico com a opção marcada é reduzido pelo próprio PJE-Calc.
    misto = any((h.get("incidencias") or {}).get("fgts") and (h.get("incidencias") or {}).get("proporcionalizar_fgts")
                for h in data.get("historico_salarial") or [] if isinstance(h, dict))
    inicios = [d for d in (_data(pc.get("data_admissao")), _data(pc.get("data_inicio_calculo"))) if d]
    fim = _data(pc.get("data_demissao")) or _data(pc.get("data_termino_calculo"))
    if hists and not misto and inicios and fim:
        ini = max(inicios)
        faltas = [(a, b) for f in data.get("faltas") or [] if isinstance(f, dict) and not f.get("justificada")
                  for a, b in [(_data(f.get("data_inicio")), _data(f.get("data_fim")))] if a and b]
        k, ultimo = (ini.year, ini.month), (fim.year, fim.month)
        while k <= ultimo:
            dias, div = _dias(k, ini, fim, faltas)
            comp = f"{k[1]:02d}/{k[0]}"
            if dias < div and comp not in linhas:
                viz = _vizinho(k, 1 if k == (ini.year, ini.month) and k != ultimo else -1)
                total, cheio = 0.0, 0.0
                for h in hists:
                    v = _valor(h, k, pc)
                    if v is None:
                        total = None
                        break
                    ref = _valor(h, viz, pc) or 0.0
                    # Comissão e outras variáveis: o valor do mês já é o que foi
                    # pago. Salário fixo que já veio proporcional não reduz de novo.
                    pronto = h.get("parcela") == "VARIAVEL" or (
                        h.get("evolucao") and ref and v <= ref * dias / div * 1.02)
                    total += v if pronto else v * dias / div
                    cheio += v
                if total is None or cheio - total > 0.005:
                    # O PJE-Calc não aceita zero como base informada (volta a
                    # calcular o mês cheio): mês todo de faltas fica em 0,01.
                    linhas[comp] = {"competencia": comp, "automatico": True,
                                    "valor_brl": None if total is None else max(round(total + 1e-9, 2), 0.01)}
            k = _vizinho(k, 1)
    if linhas or "bases_historico_mensais" in fgts:
        fgts["bases_historico_mensais"] = [linhas[c] for c in sorted(linhas, key=lambda c: _comp(c) or (0, 0))]
