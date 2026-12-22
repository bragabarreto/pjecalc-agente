"""Planilha do Cartão de Ponto (quantidades mensais importadas por CSV) — 22/12/2026."""
import copy
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from modules import planilha_cartao as P

RAIZ = Path(__file__).resolve().parent.parent


def _verba(nome, coluna, ini="08/01/2024", fim="17/10/2025", campo="quantidade"):
    return {"nome_pjecalc": nome, "parametros": {
        "periodo_inicio": ini, "periodo_fim": fim, "ocorrencia_pagamento": "MENSAL", "valor": "CALCULADO",
        "formula_calculado": {campo: {"tipo": "IMPORTADA_DO_CARTAO", "tipo_cartao_ponto": coluna}}}}


def _caso(**extra):
    d = {"parametros_calculo": {"data_admissao": "08/01/2024", "data_demissao": "17/10/2025",
                                "estado_uf": "CE", "municipio": "FORTALEZA"},
         "ferias": {"periodos": [{"situacao": "GOZADAS",
                                  "gozo_1": {"data_inicio": "01/07/2025", "data_fim": "30/07/2025"}}]},
         "verbas_principais": [_verba("HORAS EXTRAS 50%", "HE 50")],
         "planilha_cartao_ponto": {"colunas": [{"nome": "HE 50", "valores": [], "por_dia": [{"horas": 2}]}]}}
    d.update(extra)
    return d


def _vals(d, i=0):
    return {x["mes"]: x["quantidade"] for x in d["planilha_cartao_ponto"]["colunas"][i]["valores"]}


def test_por_dia_conta_dias_reais():
    d = _caso()
    P.normalizar(d)
    v = _vals(d)
    assert len(v) == 22
    assert v["01/2024"] == 36   # admissão dia 08: 18 dias úteis
    assert v["02/2024"] == 40   # 21 úteis menos a terça de Carnaval
    assert v["08/2024"] == 42   # 15/08, feriado de Fortaleza
    assert v["11/2024"] == 38   # 15 e 20/11 (Consciência Negra, desde 12/2023)
    assert v["07/2025"] == 2    # férias até 30/07: só o dia 31
    assert v["10/2025"] == 26   # até a dispensa, dia 17
    assert P.pendencias(d) == []


def test_faltas_descontam_e_regras_por_faixa():
    d = _caso(faltas=[{"data_inicio": "04/03/2024", "data_fim": "05/03/2024"}])
    d["planilha_cartao_ponto"]["colunas"][0]["por_dia"] = [
        {"horas": 2, "fim": "31/12/2024"}, {"horas": 1, "inicio": "01/01/2025"}]
    P.normalizar(d)
    v = _vals(d)
    assert v["03/2024"] == (18 - 2) * 2
    assert v["01/2025"] == 22


def test_domingos_e_feriados():
    d = _caso()
    d["planilha_cartao_ponto"]["colunas"][0]["por_dia"] = [
        {"horas": 5, "dias_semana": ["DOM"], "feriados": "INCLUIR"}]
    P.normalizar(d)
    assert _vals(d)["09/2024"] == 25          # 5 domingos
    d = _caso()
    d["planilha_cartao_ponto"]["colunas"][0]["por_dia"] = [{"horas": 8, "feriados": "SOMENTE"}]
    P.normalizar(d)
    assert _vals(d)["09/2024"] == 8           # 07/09, sábado
    assert _vals(d)["10/2024"] == 8


def test_revisao_prevalece_e_ferias_recalculam():
    d = _caso()
    P.normalizar(d)
    antes = copy.deepcopy(d)
    P.normalizar(d)
    assert d == antes                          # idempotente
    d["ferias"]["periodos"] = []               # revisor tirou o gozo: recalcula
    P.normalizar(d)
    assert _vals(d)["07/2025"] == 46
    d["planilha_cartao_ponto"]["colunas"][0]["valores"][0]["quantidade"] = 7.5
    d["faltas"] = [{"data_inicio": "02/09/2025", "data_fim": "30/09/2025"}]
    P.normalizar(d)
    assert _vals(d)["01/2024"] == 7.5 and _vals(d)["09/2025"] == 44   # editada: não recalcula


def test_valores_informados_nao_mudam_e_mes_faltante_acusa():
    d = _caso(planilha_cartao_ponto={"colunas": [{"nome": "HE 50", "valores": [{"mes": "01/2024", "quantidade": 10}]}]})
    P.normalizar(d)
    assert _vals(d) == {"01/2024": 10}
    p = P.pendencias(d)
    assert len(p) == 1 and "02/2024" in p[0]


def test_pendencias_de_coluna():
    d = _caso()
    d["verbas_principais"].append(_verba("HORAS EXTRAS 100%", "HE 100"))
    d["planilha_cartao_ponto"]["colunas"].append({"nome": "he 50", "valores": []})
    txt = " ".join(P.pendencias(d))
    assert "'HE 100' não existe" in txt and "duas colunas" in txt


def test_nome_da_coluna_sem_caractere_que_quebra_o_csv():
    d = _caso(verbas_principais=[_verba("HORAS EXTRAS 50%", 'HE; "50%"')])
    d["planilha_cartao_ponto"]["colunas"][0]["nome"] = 'HE; "50%"'
    P.normalizar(d)
    assert d["planilha_cartao_ponto"]["colunas"][0]["nome"] == "HE 50%"
    assert d["verbas_principais"][0]["parametros"]["formula_calculado"]["quantidade"]["tipo_cartao_ponto"] == "HE 50%"


def test_jornada_e_planilha_quantidades_vao_para_as_ocorrencias():
    """A importação apaga a jornada: com as duas, as quantidades vão por competência."""
    d = _caso(cartao_de_ponto={"data_inicial": "08/01/2024"})
    d["verbas_principais"][0]["ocorrencias_override"] = {
        "modo": "valores_mensais", "valores_mensais": [{"mes": "02/2024", "valor_devido": None, "valor_pago": 50.0}]}
    P.normalizar(d)
    v = d["verbas_principais"][0]
    q = v["parametros"]["formula_calculado"]["quantidade"]
    assert d["planilha_cartao_ponto"] is None and q["tipo"] == "INFORMADA" and q["valor"] > 0
    itens = {o["mes"]: o for o in v["ocorrencias_override"]["valores_mensais"]}
    assert len(itens) == 22 and itens["02/2024"]["quantidade"] == 40 and itens["02/2024"]["valor_pago"] == 50.0


def test_cartao_vazio_da_tela_nao_conta_como_jornada():
    d = _caso(cartao_de_ponto={"ocorrencias_override": []})
    P.normalizar(d)
    assert len(_vals(d)) == 22 and P.pendencias(d) == []


def test_csv_no_formato_do_pjecalc():
    csv = P.gerar_csv({"colunas": [{"nome": "SOBREAVISO À NOITE", "valores": [
        {"mes": "02/2024", "quantidade": 10.5}, {"mes": "01/2024", "quantidade": 1200}]}]})
    assert csv == "DATAS;SOBREAVISO À NOITE\r\n01/2024;1200,0000\r\n02/2024;10,5000\r\n".encode("latin-1")


def _pjc(colunas_da_verba):
    def cartao(i, nome, v):
        return (f"<CartaoDePonto><id>{i}</id><nome>{nome}</nome><ocorrencias><List><OcorrenciaDoCartaoDePonto>"
                f"<dataOcorrencia>1704078000000</dataOcorrencia><valor>{v}</valor>"
                "</OcorrenciaDoCartaoDePonto></List></ocorrencias></CartaoDePonto>")
    vinc = "".join(
        "<CartaoDePontoDaVerba><tipoVinculoCartao>QUANTIDADE</tipoVinculoCartao><verbaDeCalculo><Calculada>"
        f"<internalRef>9</internalRef></Calculada></verbaDeCalculo><cartaoDePonto><CartaoDePonto><internalRef>{i}"
        "</internalRef></CartaoDePonto></cartaoDePonto></CartaoDePontoDaVerba>" for i in colunas_da_verba)
    return ET.fromstring(f"<r>{cartao(1, 'HE 50', 36)}{cartao(2, 'HE 100', 3)}"
                         f"<Calculada><id>9</id><nome>HORAS EXTRAS 50%</nome></Calculada>{vinc}</r>")


def test_conferencia_do_pjc():
    pl = {"colunas": [{"nome": "HE 50", "valores": [{"mes": "01/2024", "quantidade": 36}]},
                      {"nome": "HE 100", "valores": [{"mes": "01/2024", "quantidade": 3}]}]}
    vs = [N(nome_pjecalc="HORAS EXTRAS 50%", parametros=N(formula_calculado=N(
        quantidade=N(tipo="IMPORTADA_DO_CARTAO", tipo_cartao_ponto="HE 50"))))]
    assert P.conferir_pjc(pl, vs, _pjc([1])) == []
    assert "HE 100, HE 50" in P.conferir_pjc(pl, vs, _pjc([1, 2]))[0]["pjc"]   # o PJE-Calc somaria
    assert P.conferir_pjc(pl, vs, _pjc([]))[0]["pjc"] == "nenhuma coluna"
    pl["colunas"][0]["valores"][0]["quantidade"] = 40
    assert P.conferir_pjc(pl, vs, _pjc([1]))[0]["competencia"] == "01/2024"


def test_vinculo_da_quantidade_usa_a_coluna_escolhida_no_retry():
    """O retry reselecionava pela heurística e vinculava uma 2ª coluna (soma)."""
    src = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    corpo = src[src.index("def _vincular_cartao_ponto_quantidade"):src.index("def _vincular_cartao_ponto_divisor")]
    assert "s.options[s.selectedIndex].text" in corpo
    assert "preferir_label=(sel_label or preferir)" in corpo


def test_schema_aceita_planilha_sem_cartao():
    from modules.webapp_v2 import PreviaCalculoV2
    m = PreviaCalculoV2.model_fields
    assert "planilha_cartao_ponto" in m
    src = (RAIZ / "docs/schema-v2/99-pydantic-models.py").read_text(encoding="utf-8")
    assert "and not (self.planilha_cartao_ponto and self.planilha_cartao_ponto.colunas)" in src


def test_prompt_dias_reais_e_planilha():
    from modules.extraction_v2 import SYSTEM_PROMPT_V2 as s
    assert "QUANTIDADE POR DIA = DIAS REAIS" in s and "planilha_cartao_ponto" in s
    assert "| `X × 22` |" not in s


def test_tabela_de_feriados():
    f = P.feriados(P._data("01/01/2025"), P._data("31/12/2025"), uf="CE", municipio="Fortaleza")
    dias = {d.strftime("%d/%m") for d in f}
    assert {"04/03", "18/04", "19/06", "25/03", "19/03", "15/08", "20/11"} <= dias
    assert "15/08" not in {d.strftime("%d/%m") for d in P.feriados(
        P._data("01/01/2025"), P._data("31/12/2025"), uf="SP", municipio="São Paulo")}


def test_conferencia_acusa_grade_antiga_com_coluna_certa():
    """0001718-95: planilha e vínculo certos, Regerar sem efeito, quantidade 0."""
    pl = {"colunas": [{"nome": "HE 50", "valores": [{"mes": "01/2024", "quantidade": 36}]}]}
    vs = [N(nome_pjecalc="HORAS EXTRAS 50%", parametros=N(formula_calculado=N(
        quantidade=N(tipo="IMPORTADA_DO_CARTAO", tipo_cartao_ponto="HE 50"))))]
    r = _pjc([1])
    oc = ("<ocorrencias><List><OcorrenciaDaVerba><dataInicial>1704078000000</dataInicial>"
          "<quantidade>{}</quantidade><ativo>true</ativo></OcorrenciaDaVerba></List></ocorrencias>")
    r.find("Calculada").append(ET.fromstring(oc.format("0E-25")))
    d = P.conferir_pjc(pl, vs, r)
    assert len(d) == 1 and (d[0]["previa"], d[0]["pjc"]) == (36, 0)
    r.find("Calculada").remove(r.find("Calculada/ocorrencias"))
    r.find("Calculada").append(ET.fromstring(oc.format("36.0000")))
    assert P.conferir_pjc(pl, vs, r) == []
