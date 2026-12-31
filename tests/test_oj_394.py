"""OJ 394 SDI-1: repouso majorado na base dos reflexos, só quando a sentença manda."""
import copy

from modules.json_normalizer import _menciona_oj_394, _norm_oj_394

RSR = "REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS 50%"


def _previa(ini, fim):
    return {"verbas_principais": [{
        "id": "v1", "nome_sentenca": "horas extras", "nome_pjecalc": "HORAS EXTRAS 50%",
        "expresso_alvo": "HORAS EXTRAS 50%", "estrategia_preenchimento": "expresso_direto",
        "parametros": {"periodo_inicio": ini, "periodo_fim": fim},
        "ocorrencias_override": {"modo": "valores_mensais", "valores_mensais": [
            {"mes": "02/2023", "quantidade": 10}, {"mes": "03/2023", "quantidade": 12}, {"mes": "04/2023", "quantidade": 8}]},
        "reflexos": [
            {"id": "r1", "expresso_reflex_alvo": RSR, "estrategia_reflexa": "checkbox_painel"},
            {"id": "r2", "expresso_reflex_alvo": "13º SALÁRIO SOBRE HORAS EXTRAS 50%", "estrategia_reflexa": "checkbox_painel"},
            {"id": "r3", "expresso_reflex_alvo": "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%", "estrategia_reflexa": "checkbox_painel"},
            {"id": "r4", "expresso_reflex_alvo": "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%", "estrategia_reflexa": "checkbox_painel"},
        ]}]}


SENT = "Defiro horas extras e reflexos, observada a OJ 394 da SDI-1 do TST em sua atual redação."


def test_gatilho_so_com_determinacao_da_sentenca():
    assert _menciona_oj_394(SENT)
    assert _menciona_oj_394("a majoração do valor do repouso semanal remunerado deve repercutir em férias e 13º")
    assert _menciona_oj_394("IncJulgRREmbRep 10169-57.2013.5.05.0024")
    assert _menciona_oj_394("observe-se a tese fixada no IRR 9 do TST")
    assert _menciona_oj_394("conforme o Tema Repetitivo nº 9, aplicável às horas a partir de 20.03.2023")
    assert _menciona_oj_394("A majoração do valor do repouso semanal remunerado, decorrente da integração das horas "
                            "extras habituais, deve repercutir no cálculo das demais parcelas, não se cogitando de bis in idem")
    assert not _menciona_oj_394("indevidos os reflexos do repouso majorado, sob pena de bis in idem (OJ 394 da SDI-1)")
    assert not _menciona_oj_394("consta do IRR 90 e do tema 9 da repercussão geral")
    assert not _menciona_oj_394("defiro horas extras com reflexos em RSR, 13º e férias")
    assert not _menciona_oj_394("não se aplica a OJ 394 da SDI-1, pois o período é anterior")
    d = _previa("01/01/2022", "30/06/2024")
    antes = copy.deepcopy(d)
    _norm_oj_394(d, "defiro horas extras com reflexos em RSR, 13º, férias e aviso")
    assert d == antes


def test_periodo_que_cruza_o_corte_vira_duas_verbas():
    d = _previa("01/01/2022", "30/06/2024")
    _norm_oj_394(d, SENT)
    a, b = d["verbas_principais"]
    assert a["parametros"]["periodo_fim"] == "19/03/2023" and b["parametros"]["periodo_inicio"] == "20/03/2023"
    assert b["nome_pjecalc"] == "HORAS EXTRAS 50% - OJ 394" and b["estrategia_preenchimento"] == "expresso_adaptado"
    assert all(not (r.get("parametros_override") or {}).get("bases_adicionais") for r in a["reflexos"])
    novo_rsr = "REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS 50% - OJ 394"
    assert [r.get("parametros_override", {}).get("bases_adicionais") for r in b["reflexos"]] == [None, [novo_rsr]] * 1 + [[novo_rsr], [novo_rsr]]
    assert [e["mes"] for e in a["ocorrencias_override"]["valores_mensais"]] == ["02/2023"]
    assert [e["mes"] for e in b["ocorrencias_override"]["valores_mensais"]] == ["03/2023", "04/2023"]
    depois = copy.deepcopy(d)
    _norm_oj_394(d, SENT)  # idempotente
    assert d == depois


def test_periodo_todo_depois_do_corte_so_ganha_a_base_e_antes_nada_muda():
    d = _previa("01/05/2023", "30/06/2024")
    _norm_oj_394(d, SENT)
    (v,) = d["verbas_principais"]
    assert v["reflexos"][1]["parametros_override"]["bases_adicionais"] == [RSR]
    d = _previa("01/01/2021", "31/12/2022")
    antes = copy.deepcopy(d)
    _norm_oj_394(d, SENT)
    assert d == antes


def test_esquema_tem_o_campo_e_prompt_ensina():
    import importlib
    W = importlib.import_module("modules.webapp_v2")
    R = W.PreviaCalculoV2.model_fields["verbas_principais"].annotation.__args__[0].model_fields["reflexos"].annotation.__args__[0]
    ov = [a for a in R.model_fields["parametros_override"].annotation.__args__ if a is not type(None)][0]
    assert "bases_adicionais" in ov.model_fields


def test_verba_que_nao_e_hora_extra_nao_e_dividida_pelo_texto():
    """Caixa de melhorias, registro 4: Tema 9 citado e diferença de
    remuneração variável com reflexo em repouso e em 13º."""
    d = _previa("01/01/2022", "30/06/2024")
    v = d["verbas_principais"][0]
    v.update(nome_sentenca="diferenças de remuneração variável", nome_pjecalc="DIFERENÇA DE REMUNERAÇÃO VARIÁVEL",
             expresso_alvo="DIFERENÇA SALARIAL")
    antes = copy.deepcopy(d)
    _norm_oj_394(d, SENT)
    assert d == antes
    # a que a extração marcou de propósito segue dividida
    v["reflexos"][1]["parametros_override"] = {"bases_adicionais": [RSR]}
    _norm_oj_394(d, SENT)
    assert len(d["verbas_principais"]) == 2
    # horas extras e a outra verba, juntas: só as horas extras se dividem
    d = _previa("01/01/2022", "30/06/2024")
    outra = copy.deepcopy(antes["verbas_principais"][0])
    outra["id"] = "v2"
    d["verbas_principais"].append(outra)
    _norm_oj_394(d, SENT)
    assert [x["nome_pjecalc"] for x in d["verbas_principais"]] == [
        "HORAS EXTRAS 50%", "HORAS EXTRAS 50% - OJ 394", "DIFERENÇA DE REMUNERAÇÃO VARIÁVEL"]


def test_divisao_desfeita_pelo_usuario_nao_volta():
    """Caixa de melhorias, registro 4: a regra roda a cada alteração e na
    confirmação; a marca na verba desfaz a divisão e a impede de voltar."""
    original = _previa("01/01/2022", "30/06/2024")
    d = copy.deepcopy(original)
    _norm_oj_394(d, SENT)
    assert len(d["verbas_principais"]) == 2
    for onde in (0, 1):                                   # a marca vale na 1ª ou na 2ª
        e = copy.deepcopy(d)
        e["verbas_principais"][onde]["parametros"]["nao_dividir_oj_394"] = True
        _norm_oj_394(e, SENT)
        (v,) = e["verbas_principais"]
        assert v["id"] == "v1" and v["nome_pjecalc"] == "HORAS EXTRAS 50%"
        assert (v["parametros"]["periodo_inicio"], v["parametros"]["periodo_fim"]) == ("01/01/2022", "30/06/2024")
        assert [m["mes"] for m in v["ocorrencias_override"]["valores_mensais"]] == ["02/2023", "03/2023", "04/2023"]
        assert [r["id"] for r in v["reflexos"]] == ["r1", "r2", "r3", "r4"]
        assert all(not (r.get("parametros_override") or {}).get("bases_adicionais") for r in v["reflexos"])
        depois = copy.deepcopy(e)
        _norm_oj_394(e, SENT)                             # e não volta
        assert e == depois
    # marcada antes de qualquer divisão: nunca é dividida, nem ganha o repouso na base
    e = copy.deepcopy(original)
    e["verbas_principais"][0]["parametros"]["nao_dividir_oj_394"] = True
    _norm_oj_394(e, SENT)
    assert len(e["verbas_principais"]) == 1 and e["verbas_principais"][0]["parametros"]["periodo_fim"] == "30/06/2024"
    e = _previa("01/05/2023", "30/06/2024")
    e["verbas_principais"][0]["parametros"]["nao_dividir_oj_394"] = True
    _norm_oj_394(e, SENT)
    assert all(not (r.get("parametros_override") or {}).get("bases_adicionais") for r in e["verbas_principais"][0]["reflexos"])
    # a outra verba de horas extras do mesmo cálculo, sem a marca, segue dividida
    e = copy.deepcopy(original)
    outra = copy.deepcopy(original["verbas_principais"][0])
    outra.update(id="v2", nome_pjecalc="HORAS EXTRAS 100%", expresso_alvo="HORAS EXTRAS 100%")
    e["verbas_principais"].append(outra)
    e["verbas_principais"][0]["parametros"]["nao_dividir_oj_394"] = True
    _norm_oj_394(e, SENT)
    assert [x["nome_pjecalc"] for x in e["verbas_principais"]] == ["HORAS EXTRAS 50%", "HORAS EXTRAS 100%", "HORAS EXTRAS 100% - OJ 394"]


def test_a_marca_sobrevive_ao_esquema_e_o_conector_ensina():
    import importlib
    W = importlib.import_module("modules.webapp_v2")
    V = W.PreviaCalculoV2.model_fields["verbas_principais"].annotation.__args__[0]
    P = [a for a in (getattr(V.model_fields["parametros"].annotation, "__args__", None) or [V.model_fields["parametros"].annotation]) if a is not type(None)][0]
    assert P(nao_dividir_oj_394=True).model_dump()["nao_dividir_oj_394"] is True
    from modules import mcp_server
    desc = next(f["description"] for f in mcp_server.FERRAMENTAS if f["name"] == "pjecalc_alterar_previa")
    assert "nao_dividir_oj_394" in desc


def test_pelo_normalizador_inteiro_a_divisao_desfeita_nao_volta():
    """O caminho do site e do conector: a regra roda em toda gravação da prévia."""
    from modules.json_normalizer import normalize_v2_json
    d = _previa("01/01/2022", "30/06/2024")
    d["parametros_calculo"] = {"data_admissao": "01/01/2020", "data_demissao": "30/06/2024"}
    d = normalize_v2_json(d, sentenca_texto=SENT)
    assert [v["nome_pjecalc"] for v in d["verbas_principais"]] == ["HORAS EXTRAS 50%", "HORAS EXTRAS 50% - OJ 394"]
    d["verbas_principais"][0]["parametros"]["nao_dividir_oj_394"] = True
    for _ in range(3):                                    # alteração, nova alteração, confirmação
        d = normalize_v2_json(copy.deepcopy(d), sentenca_texto=SENT)
        assert [v["nome_pjecalc"] for v in d["verbas_principais"]] == ["HORAS EXTRAS 50%"]
        assert d["verbas_principais"][0]["parametros"]["periodo_fim"] == "30/06/2024"

