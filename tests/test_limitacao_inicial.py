"""Limitação aos valores da inicial: por pedido, nominal, só quando a prévia manda."""
import io
import zipfile

from modules import limitacao_inicial as lim


def _oc(devido, pago=0, mult="1.50000000", ativo="true"):
    return (f"<OcorrenciaDeVerba><multiplicador>{mult}</multiplicador><devido>{devido}</devido>"
            f"<pago>{pago}</pago><ativo>{ativo}</ativo></OcorrenciaDeVerba>")


def _parc(tag, nome, ocs, ativo="true"):
    return f"<{tag}><nome>{nome}</nome><ativo>{ativo}</ativo><ocorrencias><List>{''.join(ocs)}</List></ocorrencias></{tag}>"


def _pjc():
    xml = ("<Calculo>"
           + _parc("Calculada", "HORAS EXTRAS 50%", [_oc(6000), _oc(6000), _oc(3000, 0, ativo="false")])
           + _parc("Reflexo", "13º SALÁRIO SOBRE HORAS EXTRAS 50%", [_oc(1000, mult="1.00000000")])
           + _parc("Reflexo", "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%", [_oc(1200, mult="1.33333333")])
           + _parc("Informada", "INDENIZAÇÃO POR DANO MORAL", [_oc(5000, mult="null")])
           + _parc("Reflexo", "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%", [], ativo="false")
           + "</Calculo>")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("calc.xml", xml.encode("iso-8859-1"))
    return b.getvalue()


def _previa(pedidos, **extra):
    return {"limitacao_inicial": {"aplicar": True, "pedidos": pedidos, **extra},
            "verbas_principais": [
                {"nome_pjecalc": "HORAS EXTRAS 50%", "parametros": {"valor": "CALCULADO", "formula_calculado": {"multiplicador": 1.5}},
                 "reflexos": [{"expresso_reflex_alvo": "13º SALÁRIO SOBRE HORAS EXTRAS 50%"},
                              {"expresso_reflex_alvo": "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%"}]},
                {"nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL",
                 "parametros": {"valor": "INFORMADO", "valor_devido": {"valor_informado_brl": 5000.0}}, "reflexos": []}]}


def test_apurado_e_nominal_e_ignora_inativos():
    ap = lim.apurado_do_pjc(_pjc())
    assert ap["HORAS EXTRAS 50%"]["valor"] == 12000.0
    assert not any("AVISO" in k for k in ap)


def test_sem_determinacao_da_sentenca_nao_faz_nada():
    p = _previa([])
    p["limitacao_inicial"]["aplicar"] = False
    assert lim.calcular(p, _pjc()) is None
    assert lim.calcular({"verbas_principais": []}, _pjc()) is None


def test_por_pedido_principal_e_reflexo_individualmente():
    p = _previa([{"parcela": "HORAS EXTRAS 50%", "valor_brl": 9000},
                 {"parcela": "13º SALÁRIO SOBRE HORAS EXTRAS 50%", "valor_brl": 600},
                 {"parcela": "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%", "valor_brl": 5000},
                 {"parcela": "INDENIZAÇÃO POR DANO MORAL", "valor_brl": 4000}])
    res = lim.calcular(p, _pjc())
    f = {l["parcela"]: l["fator"] for l in res["linhas"]}
    assert f["HORAS EXTRAS 50%"] == 0.75
    # o reflexo já encolhe com a principal (1000 × 0,75 = 750) e ainda passa de 600
    assert f["13º SALÁRIO SOBRE HORAS EXTRAS 50%"] == 0.8
    assert f["FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%"] == 1.0
    assert f["INDENIZAÇÃO POR DANO MORAL"] == 0.8 and res["ha_reducao"]
    feitas = lim.aplicar_na_previa(p, res)
    he, dm = p["verbas_principais"]
    assert he["parametros"]["formula_calculado"]["multiplicador"] == 1.125
    assert he["parametros"]["comentarios"].startswith("LIMITACAO A INICIAL: apurado R$ 12000.00, pedido R$ 9000.00")
    assert he["reflexos"][0]["parametros_override"]["multiplicador_limitado"] == 0.8
    assert "parametros_override" not in he["reflexos"][1]
    assert dm["parametros"]["valor_devido"]["valor_informado_brl"] == 4000.0
    assert len(feitas) == 3 and p["limitacao_inicial"]["pedidos"][0]["fator_aplicado"] == 0.75


def test_dentro_do_limite_nada_muda_e_avisa_parcela_sem_valor():
    p = _previa([{"parcela": "HORAS EXTRAS 50%", "valor_brl": 12000.03}])
    res = lim.calcular(p, _pjc())
    assert not res["ha_reducao"] and lim.aplicar_na_previa(p, res) == []
    assert any("DANO MORAL" in a for a in res["avisos"])


def test_global_so_quando_a_previa_diz():
    p = _previa([], modo="GLOBAL", valor_global_brl=9600)
    res = lim.calcular(p, _pjc())  # total apurado 19.200
    assert res["total_apurado"] == 19200.0 and all(l["fator"] == 0.5 for l in res["linhas"])
    lim.aplicar_na_previa(p, res)
    assert p["verbas_principais"][0]["parametros"]["formula_calculado"]["multiplicador"] == 0.75


def test_prompt_e_esquema():
    import importlib
    from modules.extraction_v2 import SYSTEM_PROMPT_V2
    assert "LIMITAÇÃO AOS VALORES DA PETIÇÃO INICIAL" in SYSTEM_PROMPT_V2
    W = importlib.import_module("modules.webapp_v2")
    assert "limitacao_inicial" in W.PreviaCalculoV2.model_fields


def test_verba_dividida_pela_oj_394_responde_junta_pelo_pedido():
    xml = ("<Calculo>" + _parc("Calculada", "HORAS EXTRAS 50%", [_oc(6000)])
           + _parc("Calculada", "HORAS EXTRAS 50% - OJ 394", [_oc(6000)])
           + _parc("Reflexo", "REPOUSO SEMANAL REMUNERADO E FERIADO  SOBRE HORAS EXTRAS 50%", [_oc(1000, mult="1.00000000")])
           + _parc("Reflexo", "REPOUSO SEMANAL REMUNERADO E FERIADO  SOBRE HORAS EXTRAS 50% - OJ 394", [_oc(1000, mult="1.00000000")])
           + "</Calculo>")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("c.xml", xml.encode("iso-8859-1"))
    rsr = "REPOUSO SEMANAL REMUNERADO SOBRE HORAS EXTRAS 50%"
    p = {"limitacao_inicial": {"aplicar": True, "pedidos": [{"parcela": "HORAS EXTRAS 50%", "valor_brl": 9000},
                                                            {"parcela": rsr, "valor_brl": 1200}]},
         "verbas_principais": [
             {"nome_pjecalc": n, "parametros": {"valor": "CALCULADO", "formula_calculado": {"multiplicador": 1.5}},
              "reflexos": [{"expresso_reflex_alvo": rsr + suf}]}
             for n, suf in (("HORAS EXTRAS 50%", ""), ("HORAS EXTRAS 50% - OJ 394", " - OJ 394"))]}
    res = lim.calcular(p, b.getvalue())
    f = {l["parcela"]: (l["apurado"], l["fator"]) for l in res["linhas"]}
    assert f["HORAS EXTRAS 50%"] == (12000.0, 0.75)
    # repouso: 2000 × 0,75 = 1500 > 1200 → 0,8
    assert list(f.values())[1] == (1500.0, 0.8) and not res["avisos"]
    lim.aplicar_na_previa(p, res)
    assert [v["parametros"]["formula_calculado"]["multiplicador"] for v in p["verbas_principais"]] == [1.125, 1.125]
    assert [v["reflexos"][0]["parametros_override"]["multiplicador_limitado"] for v in p["verbas_principais"]] == [0.8, 0.8]


def test_reflexo_renomeado_pelo_repouso_na_base_e_o_mesmo_pedido():
    from modules import limitacao_inicial as L
    a = L._grupo("13º SALÁRIO SOBRE HORAS EXTRAS 50% - OJ 394 E REPOUSO SEMANAL REMUNERADO E FERIADO")
    assert a == L._grupo("13º SALÁRIO SOBRE HORAS EXTRAS 50%")
    assert L._grupo("REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS 50% - OJ 394") \
        == L._grupo("REPOUSO SEMANAL REMUNERADO SOBRE HORAS EXTRAS 50%")


def test_fator_entra_no_multiplicador_com_valor_em_enum():
    """A prévia em memória vem de model_dump(): `valor` é o enum, não a string."""
    import enum
    from modules import limitacao_inicial as L

    class TipoValor(str, enum.Enum):
        CALCULADO = "CALCULADO"

    previa = {"verbas_principais": [{"nome_pjecalc": "HORAS EXTRAS 50%", "parametros": {
        "valor": TipoValor.CALCULADO, "formula_calculado": {"multiplicador": 1.5}}}]}
    res = {"linhas": [{"parcela": "HORAS EXTRAS 50%", "fator": 0.5, "apurado": 100.0, "inicial": 50.0, "mult": {}}]}
    assert L.aplicar_na_previa(previa, res)
    assert previa["verbas_principais"][0]["parametros"]["formula_calculado"]["multiplicador"] == 0.75
