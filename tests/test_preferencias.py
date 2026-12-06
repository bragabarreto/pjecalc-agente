"""Preferências do usuário: valem só onde a sentença é omissa."""
import copy

import pytest

from modules import preferencias as pref
from modules.json_normalizer import normalize_v2_json


@pytest.fixture
def loja(tmp_path, monkeypatch):
    import modules.webapp_v2 as w
    monkeypatch.setattr(w, "_STORE_DIR", tmp_path)
    return tmp_path


def test_padrao_gravar_e_recusar_valor_desconhecido(loja):
    assert pref.carregar(7) == {"consultar_simples_nacional": "consultar", "selic_tipo": "SELIC",
                                "dano_moral_sumula_439": "nao"}
    assert pref.definir(7, {"selic_tipo": "SELIC_FAZENDA"})["selic_tipo"] == "SELIC_FAZENDA"
    assert pref.carregar(7)["selic_tipo"] == "SELIC_FAZENDA" and pref.carregar(8)["selic_tipo"] == "SELIC"
    assert pref.definir(7, {"selic_tipo": "padrao"})["selic_tipo"] == "SELIC"
    for errado in ({"selic_tipo": "QUALQUER"}, {"inexistente": "x"}):
        with pytest.raises(ValueError):
            pref.definir(7, errado)


PREVIA = {
    "correcao_juros_multa": {"juros": "TRD_SIMPLES", "juros_combinacoes": [
        {"data_inicio": "10/01/2023", "tabela": "SELIC"}, {"data_inicio": "30/08/2024", "tabela": "TAXA_LEGAL"}]},
    "verbas_principais": [
        {"nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL", "parametros": {"juros_aplicar_sumula_439": False}},
        {"nome_pjecalc": "SALDO DE SALÁRIO", "parametros": {}}],
}
ESCOLHAS = {"consultar_simples_nacional": "consultar", "selic_tipo": "SELIC_FAZENDA", "dano_moral_sumula_439": "sim"}


def test_aplica_onde_a_sentenca_e_omissa_e_registra_na_previa():
    p = copy.deepcopy(PREVIA)
    feitas = pref.aplicar_na_previa(p, ESCOLHAS, "condeno em danos morais de R$ 5.000,00")
    assert len(feitas) == 2
    assert [f["tabela"] for f in p["correcao_juros_multa"]["juros_combinacoes"]] == ["SELIC_FAZENDA", "TAXA_LEGAL"]
    assert p["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] is True
    assert "juros_aplicar_sumula_439" not in p["verbas_principais"][1]["parametros"]
    assert p["meta"]["preferencias"] == {"selic_tipo": "SELIC_FAZENDA", "dano_moral_sumula_439": "sim"}


def test_a_sentenca_prevalece_e_o_padrao_nao_mexe_em_nada():
    p = copy.deepcopy(PREVIA)
    assert pref.aplicar_na_previa(p, ESCOLHAS, "juros pela SELIC composta; observe-se a Súmula nº 439 do TST") == []
    assert p["correcao_juros_multa"] == PREVIA["correcao_juros_multa"] and p["meta"]["preferencias"] == {}
    p = copy.deepcopy(PREVIA)
    assert pref.aplicar_na_previa(p, {"selic_tipo": "SELIC", "dano_moral_sumula_439": "nao"}, "") == []
    assert p["verbas_principais"] == PREVIA["verbas_principais"]


def test_renormalizacao_respeita_a_sumula_439_escolhida():
    """A confirmação e a execução re-normalizam: sem o registro em
    `meta.preferencias` o #80-AC desmarcaria de novo a Súmula 439."""
    from modules.json_normalizer import _norm_dano_moral_sumula_439_false
    p = copy.deepcopy(PREVIA)
    pref.aplicar_na_previa(p, ESCOLHAS, "")
    _norm_dano_moral_sumula_439_false(p)
    assert p["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] is True
    sem = copy.deepcopy(PREVIA)
    sem["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] = True
    _norm_dano_moral_sumula_439_false(sem)
    assert sem["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] is False


def test_pagina_e_ferramenta_do_conector(loja):
    from fastapi.testclient import TestClient
    import webapp
    cli = TestClient(webapp.app)
    r = cli.get("/preferencias")
    assert r.status_code == 200 and "SELIC Simples" in r.text
    r = cli.post("/preferencias", data={"selic_tipo": "SELIC_BACEN"}, follow_redirects=False)
    assert r.status_code == 303 and pref.carregar(0)["selic_tipo"] == "SELIC_BACEN"
    from modules.mcp_server import _t_preferencias
    txt = _t_preferencias({"acao": "definir", "preferencias": {"dano_moral_sumula_439": "sim"}}, "")
    assert "Escolha atual: sim" in txt and "Escolha atual: SELIC_BACEN" in txt
