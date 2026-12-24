"""Base (Histórico) do FGTS nos meses incompletos: admissão, dispensa e faltas
injustificadas (23/12/2026)."""
import copy

import pytest

from modules import pjc_leitura as pl
from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json
from tests.test_fgts_recolhido_mensal import _bot, _Pagina, _previa, _rec, _valida

FGTS = {"tipo_verba": "PAGAR", "multa": {"ativa": False}, "incide_sobre_historico_contrato": True}


def _caso(adm="15/03/2020", dem="10/01/2023", faltas=(), hist=None, **fgts):
    d = _previa({**copy.deepcopy(FGTS), **fgts})
    d["parametros_calculo"].update(data_admissao=adm, data_inicio_calculo=adm, data_demissao=dem,
                                   data_termino_calculo=dem, data_ajuizamento="10/03/2023")
    d["historico_salarial"][0].update(competencia_inicial=adm[3:], competencia_final=dem[3:], **(hist or {}))
    d["faltas"] = [{"data_inicio": a, "data_fim": b, "justificada": j} for a, b, j in faltas]
    return d


def _bases(d):
    return {b["competencia"]: b["valor_brl"]
            for b in normalize_v2_json(d)["fgts"].get("bases_historico_mensais") or []}


def test_pontas_do_contrato_como_o_pjecalc():
    # Valores medidos no PJE-Calc 2.16.0 com a opção marcada: 566,67 e 333,33.
    assert _bases(_caso()) == {"03/2020": 566.67, "01/2023": 333.33}


@pytest.mark.parametrize("adm,dem,esperado", [
    ("01/03/2020", "31/01/2023", {}),
    ("02/01/2020", "30/01/2023", {}),  # 30 dias de mês de 31 = mês inteiro
    ("15/02/2021", "28/02/2022", {"02/2021": 500.0}),  # 14 de 28
    ("10/05/2021", "20/05/2021", {"05/2021": 366.67}),  # admissão e dispensa no mesmo mês
])
def test_dias_do_mes(adm, dem, esperado):
    assert _bases(_caso(adm, dem)) == esperado


def test_so_falta_injustificada_reduz_e_mes_todo_nao_vira_zero():
    b = _bases(_caso("01/01/2021", "31/12/2021", faltas=[
        ("05/05/2021", "07/05/2021", False), ("10/06/2021", "11/06/2021", True),
        ("01/08/2021", "31/08/2021", False)]))
    assert b == {"05/2021": 900.0, "08/2021": 0.01}


def test_nao_reduz_duas_vezes_nem_parcela_variavel():
    evo = [{"competencia": "03/2020", "valor_brl": 566.67}, {"competencia": "04/2020", "valor_brl": 1000.0}]
    assert _bases(_caso(hist={"evolucao": evo})) == {"01/2023": 333.33}
    d = _caso()
    d["historico_salarial"].append({
        "nome": "COMISSOES", "parcela": "VARIAVEL", "incidencias": {"fgts": True, "cs_inss": False},
        "competencia_inicial": "03/2020", "competencia_final": "01/2023", "tipo_valor": "INFORMADO",
        "valor_brl": 200.0})
    assert _bases(d) == {"03/2020": 766.67, "01/2023": 533.33}


def test_salario_minimo_do_mes_e_tabela_desconhecida():
    sm = {"tipo_valor": "CALCULADO", "valor_brl": None,
          "calculado": {"quantidade_pct": 1.0, "base_referencia": "SALARIO_MINIMO"}}
    assert _bases(_caso(hist=sm)) == {"03/2020": 592.17, "01/2023": 434.0}  # 1.045 × 17/30; 1.302 × 10/30
    sm["calculado"] = {"quantidade_pct": 1.0, "base_referencia": "SALARIO_DA_CATEGORIA"}
    d = normalize_v2_json(_caso(hist=sm))
    p, falta = _valida(d)
    assert "informe a Base (Histórico) de 03/2020, 01/2023" in falta
    assert p.meta.validacao.completude.value == "INCOMPLETO" if hasattr(
        p.meta.validacao.completude, "value") else p.meta.validacao.completude == "INCOMPLETO"


def test_opcao_marcada_ou_sem_fgts_do_contrato_nao_gera_linha():
    d = _caso()
    d["historico_salarial"][0]["incidencias"]["proporcionalizar_fgts"] = True
    assert _bases(d) == {}
    d = _caso()
    d["fgts"].pop("incide_sobre_historico_contrato")
    d["historico_salarial"][0]["incidencias"]["fgts"] = False
    assert _bases(d) == {}


def test_revisao_prevalece_e_automatica_acompanha_o_salario():
    d = normalize_v2_json(_caso())
    assert normalize_v2_json(d) == d
    d["fgts"]["bases_historico_mensais"][0].update(valor_brl=700.0, automatico=False)
    d["historico_salarial"][0]["valor_brl"] = 1500.0
    assert _bases(d) == {"03/2020": 700.0, "01/2023": 500.0}


def test_bot_grava_base_e_recolhido():
    class Pagina(_Pagina):
        campo = "baseHistorico"
    pg = Pagina(["03/2020", "04/2020"], falha_saves=1)
    b = _bot(pg, [])
    b.previa.fgts.bases_historico_mensais = [type("B", (), {"competencia": "03/2020", "valor_brl": 566.67})()]
    assert b._aplicar_ocorrencias_fgts() is True
    assert pg.saves == 2 and pg.bean == {"03/2020": ("566,67", "Informado"), "04/2020": ("0,00", "Calculado")}


def test_conferencia_compara_a_base_do_mes_incompleto():
    previa = normalize_v2_json(_caso("15/03/2020", "30/04/2020", recolhidos_mensais=_rec()))

    def oc(m, b):
        return {"competencia": m, "base_historico": b, "base_verbas": 0.0, "base": b, "depositado": 0.0, "valor": 0.0}

    def pend(b):
        res = {"verbas": [], "historicos": [], "fgts": {"competencias": [oc("03/2020", b)], "total": {
            "base_historico": b, "base_verbas": 0.0, "base": b, "depositado": 0.0}}}
        return [(p["competencia"], p["esperado"], p["encontrado"])
                for p in pl.conferir_valores(previa, res)["pendencias"] if "incompleto" in p["campo"]]
    assert pend(566.67) == []
    assert pend(1000.0) == [("03/2020", 566.67, 1000.0)]


def test_prompt_deixa_o_ajuste_para_o_aplicativo():
    assert "`fgts.bases_historico_mensais` — NÃO emita esse campo" in SYSTEM_PROMPT_V2_EXTERNAL
