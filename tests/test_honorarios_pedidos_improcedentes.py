"""Honorário do reclamante sobre os pedidos improcedentes (22/12/2026).

Regra do usuário: só se aplica se a SENTENÇA determinar; no silêncio, base única
(valor da condenação).
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from modules.json_normalizer import (
    _norm_honorarios_sobre_improcedentes as norm,
    _sentenca_manda_honorario_sobre_improcedentes as manda,
)
from modules.webapp_v2 import PreviaCalculoV2

RAIZ = Path(__file__).resolve().parent.parent

MANDA = [
    "Honorários: a autora pagará 10% sobre o valor atualizado dos pedidos julgados improcedentes à parte reclamada.",
    "Esta pagará honorários à reclamada apenas sobre o pedido em que restou totalmente sucumbente (multa do art. 467).",
    "Honorários sucumbenciais de 15%, sobre o valor atualizado da causa, a cargo da parte autora.",
    "Condena-se o autor em honorários de 5% sobre o valor dos pedidos rejeitados.",
]
NAO_MANDA = [
    "Honorários de 15% sobre o valor da condenação principal apurado em liquidação. A autora pagará 6%, observado o valor acima.",
    "Honorários de 10% sobre o valor da condenação. Custas de 2% sobre o valor da causa.",
    "Os honorários não incidem sobre os pedidos improcedentes, mas sobre a condenação.",
    "Julgo improcedentes os pedidos de horas extras e dano moral.",
]


def _dados(**hon):
    h = {"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMANTE", "tipo_valor": "INFORMADO",
         "aliquota_pct": 0.10, "valor_informado_brl": None,
         "pedidos_improcedentes": [{"pedido": "ACÚMULO DE FUNÇÃO", "valor_brl": 8500.0},
                                   {"pedido": "DANO MORAL", "valor_brl": 10000.0}]}
    h.update(hon)
    return {"processo": {"valor_da_causa_brl": 50000.0},
            "parametros_calculo": {"data_ajuizamento": "10/03/2025"},
            "correcao_juros_multa": {"indice_trabalhista": "IPCAE", "indice_combinado": "IPCA"},
            "honorarios": [h]}


@pytest.mark.parametrize("texto", MANDA)
def test_reconhece_ordem_da_sentenca(texto):
    assert manda(texto)


@pytest.mark.parametrize("texto", NAO_MANDA)
def test_sem_ordem_volta_a_base_unica(texto):
    assert not manda(texto)
    d = _dados()
    norm(d, texto)
    h = d["honorarios"][0]
    assert (h["tipo_valor"], h["base_para_apuracao"], h["valor_informado_brl"]) == ("CALCULADO", "BRUTO", None)
    assert h["pedidos_improcedentes"] == [] and h["aliquota_pct"] == 0.10


def test_com_ordem_calcula_sobre_a_inicial_e_e_idempotente():
    d = _dados()
    norm(d, MANDA[0])
    h = d["honorarios"][0]
    assert h["valor_informado_brl"] == 1850.0
    assert h["data_vencimento"] == "10/03/2025" and h["aplicar_juros"] is True
    assert h["correcao_monetaria"] == "UTILIZAR_INDICE_TRABALHISTA"
    antes = copy.deepcopy(d)
    norm(d, MANDA[0])
    assert d == antes


def test_decisao_da_revisao_prevalece():
    d = _dados(valor_informado_brl=999.0, data_vencimento="01/01/2026")
    norm(d, MANDA[0])
    assert d["honorarios"][0]["valor_informado_brl"] == 999.0
    assert d["honorarios"][0]["data_vencimento"] == "01/01/2026"
    d["honorarios"][0]["tipo_valor"] = "CALCULADO"
    norm(d, MANDA[0])
    assert d["honorarios"][0]["tipo_valor"] == "CALCULADO"
    assert d["honorarios"][0]["base_para_apuracao"] == "BRUTO"


def test_falta_valor_nao_inventa():
    d = _dados(pedidos_improcedentes=[{"pedido": "A", "valor_brl": 100.0}, {"pedido": "B", "valor_brl": None}])
    norm(d, MANDA[0])
    assert d["honorarios"][0]["valor_informado_brl"] is None


def test_mesma_atualizacao_do_credito_na_fase_da_selic():
    d = _dados()
    d["correcao_juros_multa"]["indice_combinado"] = "SEM_CORRECAO"
    norm(d, MANDA[0])
    h = d["honorarios"][0]
    assert (h["correcao_monetaria"], h.get("outro_indice_correcao"), h["aplicar_juros"]) == (
        "UTILIZAR_INDICE_TRABALHISTA", None, True)


def test_valor_da_causa_e_honorario_da_reclamada_intocado():
    d = _dados(tipo_valor="CALCULADO", base_para_apuracao="SOBRE_O_VALOR_DA_CAUSA", pedidos_improcedentes=[])
    recl = {"tipo_devedor": "RECLAMADO", "tipo_valor": "CALCULADO", "aliquota_pct": 0.05, "base_para_apuracao": "BRUTO"}
    d["honorarios"].append(dict(recl))
    norm(d, MANDA[2])
    assert d["honorarios"][0]["valor_informado_brl"] == 5000.0
    assert d["honorarios"][1] == recl


def _previa_minima(h):
    return {"processo": {"numero_processo": "0000111-47.2025.5.07.0003", "valor_da_causa_brl": 50000.0,
                         "data_autuacao": "10/03/2025",
                         "reclamante": {"nome": "A", "doc_fiscal": {"tipo": "CPF", "numero": ""}},
                         "reclamado": {"nome": "B", "doc_fiscal": {"tipo": "CNPJ", "numero": ""}}},
            "parametros_calculo": {"estado_uf": "CE", "municipio": "FORTALEZA", "data_admissao": "02/01/2022",
                                   "data_demissao": "31/01/2025",
                                   "apuracao_aviso_previo": "NAO_APURAR", "data_ajuizamento": "10/03/2025",
                                   "data_inicio_calculo": "02/01/2022", "data_termino_calculo": "31/01/2025",
                                   "valor_maior_remuneracao_brl": 1000.0, "valor_ultima_remuneracao_brl": 1000.0},
            "honorarios": [h]}


def test_previa_sem_valor_fica_incompleta_com_o_nome_do_pedido():
    h = _dados()["honorarios"][0]
    h["pedidos_improcedentes"][1]["valor_brl"] = None
    v = PreviaCalculoV2.model_validate(_previa_minima(h)).meta.validacao
    assert v.completude == "INCOMPLETO"
    assert any("DANO MORAL" in c and "improcedentes" in c for c in v.campos_faltantes)


def test_informado_sem_valor_e_sem_pedidos_continua_erro():
    h = _dados(pedidos_improcedentes=[])["honorarios"][0]
    with pytest.raises(ValueError):
        PreviaCalculoV2.model_validate(_previa_minima(h))


def test_camadas_presentes():
    prompt = (RAIZ / "modules/extraction_v2.py").read_text(encoding="utf-8")
    assert "SÓ SE A SENTENÇA DETERMINAR" in prompt and "pedidos_improcedentes" in prompt
    assert "base única" in re.sub(r"[*>\n]+ *", "", prompt)
    bot = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    assert "self._aplicar_correcao_juros_honorario(h)" in bot and "tipoDeIndiceDeCorrecao" in bot
    tela = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert ".data_vencimento=this.value" in tela and "].correcao_monetaria=this.value" in tela


def test_conferencia_do_pjc_acusa_vencimento_e_indice():
    from modules.pjc_leitura import conferir_valores
    d = _dados()
    norm(d, MANDA[0])
    h = {"descricao": "HON", "tipo": "SUCUMBENCIAIS", "devedor": "RECLAMANTE", "tipo_valor": "INFORMADO",
         "aliquota_pct": None, "base_para_apuracao": None, "base": None, "valor": 1850.0,
         "vencimento": "10/03/2025", "correcao_monetaria": "UTILIZAR_INDICE_TRABALHISTA",
         "outro_indice_correcao": None, "aplicar_juros": True}

    def pend(**k):
        res = conferir_valores(d, {"honorarios": [{**h, **k}]})
        return [p for p in res["pendencias"] if p["item"].startswith("HON")]
    assert pend() == []
    assert len(pend(vencimento="31/01/2025", aplicar_juros=False)) == 2
