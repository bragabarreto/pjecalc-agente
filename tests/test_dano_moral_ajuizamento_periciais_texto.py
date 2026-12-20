"""Dano moral atualizado desde o ajuizamento e honorários periciais a cargo da
União lidos do texto da sentença (0001097-98, 20/12/2026)."""
import copy

from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import (_periciais_uniao_no_texto, normalize_v2_json)

SENTENCA = (
    "Condena-se a reclamada ao pagamento de indenização por danos morais de R$ 6.000,00. "
    "Esta Subseção, ao julgar o processo nº E-RR-202-65.2011.5.04.0030, fixou a SELIC desde a "
    "data do ajuizamento da ação, e não mais pelo critério cindido da Súmula 439 do TST. "
    "Custas pela reclamada. Honorários periciais, no importe de R$ 1.000,00, pela parte "
    "reclamante, sucumbente na pretensão objeto da perícia médica, nos termos do art. 790-B da "
    "CLT, os quais deverão ser arcados pela União Federal, face à gratuidade judiciária deferida."
)


def _previa(ocorrencia="DESLIGAMENTO", inicio="01/06/2026", fim="16/06/2026"):
    return {
        "parametros_calculo": {
            "data_admissao": "10/02/2026", "data_demissao": "16/06/2026",
            "data_ajuizamento": "13/07/2026", "data_inicio_calculo": "10/02/2026",
            "data_termino_calculo": "13/07/2026",
        },
        "verbas_principais": [{
            "id": "v01", "nome_sentenca": "Indenização por Danos Morais",
            "estrategia_preenchimento": "expresso_direto",
            "expresso_alvo": "INDENIZAÇÃO POR DANO MORAL",
            "nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL",
            "parametros": {
                "valor": "INFORMADO", "caracteristica": "COMUM",
                "ocorrencia_pagamento": ocorrencia,
                "periodo_inicio": inicio, "periodo_fim": fim,
                "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 6000.0},
            },
            "reflexos": [],
        }],
        "honorarios": [],
    }


def _dano(d):
    return d["verbas_principais"][0]["parametros"]


def test_dano_moral_vai_para_o_ajuizamento_quando_a_sentenca_cita_o_precedente():
    d = normalize_v2_json(_previa(), sentenca_texto=SENTENCA)
    p = _dano(d)
    assert p["ocorrencia_pagamento"] == "MENSAL"
    assert p["periodo_inicio"] == p["periodo_fim"] == "13/07/2026"
    assert p["juros_aplicar_sumula_439"] is False
    assert d["parametros_calculo"]["data_termino_calculo"] == "13/07/2026"
    # idempotente
    assert _dano(normalize_v2_json(copy.deepcopy(d), sentenca_texto=SENTENCA)) == p


def test_dano_moral_vai_para_o_ajuizamento_quando_a_extracao_ja_apontou_o_mes():
    d = normalize_v2_json(_previa(inicio="01/07/2026"))
    assert _dano(d)["ocorrencia_pagamento"] == "MENSAL"
    assert _dano(d)["periodo_inicio"] == "13/07/2026"


def test_dano_moral_fica_no_desligamento_sem_determinacao():
    d = normalize_v2_json(_previa(), sentenca_texto="Indenização por danos morais de R$ 6.000,00.")
    assert _dano(d)["ocorrencia_pagamento"] == "DESLIGAMENTO"
    # preferência do usuário pela Súmula 439: não mexe
    pr = _previa()
    pr["meta"] = {"preferencias": {"dano_moral_sumula_439": "sim"}}
    assert _dano(normalize_v2_json(pr, sentenca_texto=SENTENCA))["ocorrencia_pagamento"] == "DESLIGAMENTO"
    # ajuizamento antes da dispensa: não mexe
    pr = _previa()
    pr["parametros_calculo"]["data_ajuizamento"] = "01/06/2026"
    assert _dano(normalize_v2_json(pr, sentenca_texto=SENTENCA))["ocorrencia_pagamento"] == "DESLIGAMENTO"


def test_periciais_pela_uniao_lidos_do_texto():
    assert _periciais_uniao_no_texto(SENTENCA) == (True, 1000.0)
    assert _periciais_uniao_no_texto(
        "Honorários periciais, no importe de R$ 1.500,00, pela reclamada. Intime-se.") == (False, None)
    d = normalize_v2_json(_previa(), sentenca_texto=SENTENCA)
    c = d["parametros_calculo"]["comentarios_jg"]
    assert "Honorários periciais de R$ 1.000,00 a cargo da União" in c
    assert d["honorarios"] == []
    # idempotente; sem o texto nada é acrescentado
    d2 = normalize_v2_json(copy.deepcopy(d), sentenca_texto=SENTENCA)
    assert d2["parametros_calculo"]["comentarios_jg"] == c
    assert not (normalize_v2_json(_previa())["parametros_calculo"].get("comentarios_jg"))


def test_pericial_lancado_contra_o_reclamante_vira_comentario():
    pr = _previa()
    pr["honorarios"] = [{"tipo_honorario": "PERICIAIS_MEDICO", "tipo_devedor": "RECLAMANTE",
                         "tipo_valor": "INFORMADO", "valor_informado_brl": 1000.0,
                         "credor": {"nome": "DR. FULANO"}}]
    d = normalize_v2_json(pr, sentenca_texto=SENTENCA)
    assert d["honorarios"] == []
    assert "perito DR. FULANO" in d["parametros_calculo"]["comentarios_jg"]


def test_prompt_ensina_as_duas_regras():
    assert "DANO MORAL ATUALIZADO DESDE O AJUIZAMENTO" in SYSTEM_PROMPT_V2_EXTERNAL
    assert "periodo_inicio = periodo_fim = <data do ajuizamento>" in SYSTEM_PROMPT_V2_EXTERNAL
    assert "Leia o dispositivo até a última linha" in SYSTEM_PROMPT_V2_EXTERNAL
