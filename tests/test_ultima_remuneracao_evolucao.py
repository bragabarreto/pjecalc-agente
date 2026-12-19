"""Evolução salarial não cabe no histórico default "ÚLTIMA REMUNERAÇÃO"
(0001713-73, 19/12/2026): o PJE-Calc trava o valor de cada mês desse histórico."""
import copy

from modules.json_normalizer import _norm_ultima_remuneracao_com_evolucao as norm


def _previa(evolucao):
    return {
        "historico_salarial": [{"nome": "ÚLTIMA REMUNERAÇÃO", "tipo_valor": "INFORMADO",
                                "valor_brl": 1621.0, "evolucao": evolucao}],
        "verbas_principais": [
            {"parametros": {"formula_calculado": {"base_calculo": {
                "tipo": "HISTORICO_SALARIAL", "historico_nome": "ULTIMA REMUNERACAO",
                "bases_compostas": [{"verba": "ÚLTIMA REMUNERAÇÃO"}, {"verba": "COMISSOES"}]}},
                "valor_pago": {"tipo": "CALCULADO", "base_historico_nome": "ÚLTIMA REMUNERAÇÃO"}}},
            {"parametros": {"formula_calculado": {"base_calculo": {"tipo": "MAIOR_REMUNERACAO"}}}},
        ],
    }


def test_historico_com_evolucao_ganha_nome_proprio_e_as_verbas_acompanham():
    d = _previa([{"competencia": "02/2025", "valor_brl": 1518.0},
                 {"competencia": "01/2026", "valor_brl": 1621.0}])
    norm(d)
    assert d["historico_salarial"][0]["nome"] == "SALÁRIO BASE"
    p = d["verbas_principais"][0]["parametros"]
    bc = p["formula_calculado"]["base_calculo"]
    assert bc["historico_nome"] == "SALÁRIO BASE"
    assert [x["verba"] for x in bc["bases_compostas"]] == ["SALÁRIO BASE", "COMISSOES"]
    assert p["valor_pago"]["base_historico_nome"] == "SALÁRIO BASE"
    depois = copy.deepcopy(d)
    norm(d)                                   # idempotente
    assert d == depois


def test_valor_unico_ou_sem_evolucao_fica_como_esta():
    for ev in (None, [], [{"competencia": "02/2025", "valor_brl": 1621.0},
                          {"competencia": "01/2026", "valor_brl": 1621.0}]):
        d = _previa(ev)
        antes = copy.deepcopy(d)
        norm(d)
        assert d == antes


def test_nome_ja_usado_escolhe_outro():
    d = _previa([{"competencia": "02/2025", "valor_brl": 1518.0},
                 {"competencia": "01/2026", "valor_brl": 1621.0}])
    d["historico_salarial"].append({"nome": "SALARIO BASE", "valor_brl": 900.0})
    norm(d)
    assert d["historico_salarial"][0]["nome"] == "SALÁRIO CONTRATUAL"


def test_prompt_e_bot_tratam_o_caso():
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert 'NUNCA "ÚLTIMA REMUNERAÇÃO"' in P and "SALÁRIO BASE" in P
    src = open("modules/playwright_v2.py", encoding="utf-8").read()
    assert "tem evolução salarial na prévia" in src
    nz = open("modules/json_normalizer.py", encoding="utf-8").read()
    assert nz.index("_norm_ultima_remuneracao_com_evolucao(data)\n") < nz.index(
        "_norm_historico_incidencias(data, sentenca_texto=sentenca_texto)")


def test_ferias_terco_exato():
    from modules.json_normalizer import _norm_ferias_terco_exato as nt
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    v = lambda nome, m: {"nome_pjecalc": nome, "parametros": {"formula_calculado": {"multiplicador": m}}}
    d = {"verbas_principais": [v("FÉRIAS + 1/3", 1.33), v("FÉRIAS + 1/3", 2.66), v("FÉRIAS + 1/3", 0.91),
                               v("13º SALÁRIO", 1.33), {"nome_pjecalc": "FÉRIAS + 1/3", "parametros": {}}]}
    nt(d)
    assert [x["parametros"].get("formula_calculado", {}).get("multiplicador")
            for x in d["verbas_principais"]] == [1.33333333, 2.66, 0.91, 1.33, None]
    assert "multiplicador = 1.33333333" in P and "multiplicador=1.33," not in P
    assert round(1621 / 12 * 10 * 1.33333333, 2) == 1801.11


def test_reflexos_de_ferias_tambem_usam_o_terco_exato():
    from modules.json_normalizer import _norm_ferias_terco_exato as nt
    r = lambda alvo, m: {"expresso_reflex_alvo": alvo, "parametros_override": {"outro_valor_multiplicador": m}}
    d = {"verbas_principais": [{"nome_pjecalc": "INDENIZAÇÃO ADICIONAL", "parametros": {}, "reflexos": [
        r("FÉRIAS + 1/3 SOBRE INDENIZAÇÃO ADICIONAL", 1.33), r("13º SALÁRIO SOBRE INDENIZAÇÃO ADICIONAL", 1.33),
        r("FÉRIAS + 1/3 SOBRE INDENIZAÇÃO ADICIONAL", 0.9), {"expresso_reflex_alvo": "FÉRIAS + 1/3 SOBRE X"}]}]}
    nt(d)
    rs = d["verbas_principais"][0]["reflexos"]
    assert [x.get("parametros_override", {}).get("outro_valor_multiplicador") for x in rs] == [1.33333333, 1.33, 0.9, None]
    src = open("modules/playwright_v2.py", encoding="utf-8").read()
    assert '"12", "1,33333333", "1", True' in src and '"12", "1,33", "1", True' not in src
