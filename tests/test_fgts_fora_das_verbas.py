"""FGTS e multa de 40% do contrato vão na página FGTS, nunca como verba
(20/12/2026, 0001723-20 e 0001713-73).

Nos dois cálculos a multa de 40% sobre depósitos já feitos foi lançada, numa
alteração da prévia pelo conector, como verba autônoma informada. Só a verba
pós-contratual (estabilidade) leva FGTS + 40% como parcela própria.
"""
import importlib.util
from pathlib import Path

from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json

RAIZ = Path(__file__).resolve().parent.parent


def _schema():
    sp = importlib.util.spec_from_file_location("schema_v2_fgts", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


def _verba(nome, inicio, fim, ocorrencia="DESLIGAMENTO", estrategia="manual", alvo=None):
    return {
        "id": "v-" + nome[:6], "nome_sentenca": nome, "nome_pjecalc": nome,
        "estrategia_preenchimento": estrategia, "expresso_alvo": alvo,
        "parametros": {
            "valor": "INFORMADO", "caracteristica": "COMUM", "ocorrencia_pagamento": ocorrencia,
            "periodo_inicio": inicio, "periodo_fim": fim,
            "incidencias": {"irpf": False, "cs_inss": False, "fgts": False},
            "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 145.38},
        },
        "reflexos": [],
    }


def _previa(*verbas):
    return {
        "processo": {"numero_processo": "0000123-45.2026.5.07.0003", "valor_da_causa_brl": 50000.0,
                     "data_autuacao": "20/11/2026",
                     "reclamante": {"nome": "FULANA DE TAL", "doc_fiscal": {"tipo": "CPF", "numero": ""}},
                     "reclamado": {"nome": "EMPRESA FICTICIA LTDA", "doc_fiscal": {"tipo": "CNPJ", "numero": ""}}},
        "parametros_calculo": {
            "estado_uf": "CE", "municipio": "FORTALEZA",
            "data_admissao": "16/07/2026", "data_demissao": "04/11/2026",
            "data_ajuizamento": "20/11/2026", "data_inicio_calculo": "16/07/2026",
            "data_termino_calculo": "29/09/2027", "valor_maior_remuneracao_brl": 2010.0,
            "valor_ultima_remuneracao_brl": 2010.0, "apuracao_aviso_previo": "APURACAO_CALCULADA",
        },
        "historico_salarial": [],
        "verbas_principais": list(verbas),
        "fgts": {"tipo_verba": "PAGAR", "multa": {"ativa": True, "tipo_valor": "CALCULADA",
                                                   "percentual": "QUARENTA_POR_CENTO"}},
    }


def _pendencias(previa):
    S = _schema()
    p = S.PreviaCalculoV2.model_validate(normalize_v2_json(previa))
    return [c for c in p.meta.validacao.campos_faltantes if "seção FGTS" in c], p.meta.validacao.completude


def test_nome_de_verba_de_fgts():
    eh = _schema().eh_verba_de_fgts
    for nome in ("MULTA DE 40% SOBRE DEPÓSITOS DO FGTS", "MULTA 40% FGTS - DEPÓSITOS DO EXTRATO",
                 "FGTS", "DEPOSITO DE FGTS - COMPETENCIAS AGO/2023 A FEV/2024",
                 "FGTS — DIFERENÇAS SOBRE SALÁRIO EXTRAFOLHA", "INDENIZAÇÃO COMPENSATÓRIA DE 40%",
                 "Fundo de Garantia do período"):
        assert eh(nome), nome
    for nome in ("ADICIONAL DE INSALUBRIDADE 40%", "MULTA DO ARTIGO 477 DA CLT", "HORAS EXTRAS 50%",
                 "MULTA DO ARTIGO 467 DA CLT SOBRE FGTS", "INDENIZAÇÃO POR DANO MORAL", None, ""):
        assert not eh(nome), nome


def test_multa_de_40_como_verba_no_contrato_bloqueia_a_previa():
    pend, comp = _pendencias(_previa(_verba("MULTA DE 40% SOBRE DEPÓSITOS DO FGTS", "01/11/2026", "04/11/2026")))
    assert comp == "INCOMPLETO" and len(pend) == 1
    assert "seção FGTS" in pend[0] and "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO" in pend[0]


def test_fgts_da_verba_pos_contratual_segue_permitido():
    v = _verba("FGTS + 40% INDENIZAÇÃO ESTABILIDADE", "05/12/2026", "29/09/2027", ocorrencia="MENSAL")
    pend, _ = _pendencias(_previa(v))
    assert pend == []
    # estabilidade contada do próprio dia da dispensa (0000632-89)
    v = _verba("FGTS DO PERIODO ESTABILITARIO + MULTA 40%", "04/11/2026", "29/09/2027", ocorrencia="MENSAL")
    assert _pendencias(_previa(v))[0] == []


def test_previa_sem_verba_de_fgts_nao_e_tocada():
    pend, _ = _pendencias(_previa(_verba("INDENIZAÇÃO POR DANO MORAL", "01/11/2026", "04/11/2026",
                                         estrategia="expresso_direto", alvo="INDENIZAÇÃO POR DANO MORAL")))
    assert pend == []


def test_saldo_na_base_da_multa_sem_deducao_e_preservado():
    p = _previa()
    p["fgts"].update({"incidencia": "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO", "deduzir_do_fgts": False,
                      "saldos_a_deduzir": [{"data": "04/11/2026", "valor_brl": 363.46}]})
    f = normalize_v2_json(p)["fgts"]
    assert f["deduzir_do_fgts"] is False and f["saldos_a_deduzir"][0]["valor_brl"] == 363.46
    assert f["incidencia"] == "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO"


def test_prompt_ensina_o_caminho_pela_secao_fgts():
    for trecho in ("FGTS e multa de 40% SEMPRE na seção FGTS — INVARIANTE PERMANENTE — NÃO REVERTER",
                   "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO", "Única exceção — verba PÓS-CONTRATUAL"):
        assert trecho in SYSTEM_PROMPT_V2_EXTERNAL, trecho
