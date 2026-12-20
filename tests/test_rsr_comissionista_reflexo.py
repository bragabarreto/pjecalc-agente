"""Integração de comissões: o repouso é reflexo da integração, não verba
autônoma (20/12/2026, 0001534-42).

A prévia trazia COMISSÃO - INTEGRAÇÃO (não compõe o principal) e a verba
REPOUSO SEMANAL REMUNERADO (COMISSIONISTA) com reflexos próprios em 13º,
férias e aviso — R$ 1.768,21 a maior no PJC.
"""
from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import _norm_rsr_comissionista_como_reflexo as f

RSR = "REPOUSO SEMANAL REMUNERADO (COMISSIONISTA)"


def _v(nome, alvo, hist, reflexos=(), compor=True):
    return {"id": "v-" + nome[:5], "nome_pjecalc": nome, "expresso_alvo": alvo,
            "parametros": {"compor_principal": compor, "formula_calculado": {
                "base_calculo": {"tipo": "HISTORICO_SALARIAL", "historico_nome": hist}}},
            "reflexos": [{"nome": r, "estrategia_reflexa": "checkbox_painel",
                          "expresso_reflex_alvo": r.upper()} for r in reflexos]}


def _caso():
    return {"verbas_principais": [
        _v(RSR, RSR, "COMISSÕES", ["13º Salário sobre Repouso Semanal Remunerado",
                                   "Férias + 1/3 sobre Repouso Semanal Remunerado",
                                   "Aviso Prévio sobre Repouso Semanal Remunerado"]),
        _v("COMISSÃO - INTEGRAÇÃO", "COMISSÃO", "COMISSÕES",
           ["13º Salário sobre Comissão - Integração", "Férias + 1/3 sobre Comissão - Integração"], compor=False),
        _v("AVISO PRÉVIO", "AVISO PRÉVIO", None),
    ]}


def test_verba_de_repouso_vira_reflexo_da_integracao():
    d = _caso()
    f(d)
    nomes = [v["nome_pjecalc"] for v in d["verbas_principais"]]
    assert nomes == ["COMISSÃO - INTEGRAÇÃO", "AVISO PRÉVIO"]
    alvos = [r["expresso_reflex_alvo"] for r in d["verbas_principais"][0]["reflexos"]]
    assert alvos[0] == "REPOUSO SEMANAL REMUNERADO SOBRE COMISSÃO - INTEGRAÇÃO"
    assert len(alvos) == 3, "os reflexos da verba de repouso (reflexo sobre reflexo) não migram"
    assert d["verbas_principais"][0]["parametros"]["compor_principal"] is False
    antes = [r["expresso_reflex_alvo"] for r in d["verbas_principais"][0]["reflexos"]]
    f(d)
    assert [r["expresso_reflex_alvo"] for r in d["verbas_principais"][0]["reflexos"]] == antes, "idempotente"


def test_reflexo_de_repouso_ja_existente_nao_duplica():
    d = _caso()
    d["verbas_principais"][1]["reflexos"].append(
        {"nome": "RSR sobre Comissão", "estrategia_reflexa": "checkbox_painel",
         "expresso_reflex_alvo": "REPOUSO SEMANAL REMUNERADO SOBRE COMISSÃO - INTEGRAÇÃO"})
    f(d)
    alvos = [r["expresso_reflex_alvo"] for r in d["verbas_principais"][0]["reflexos"]]
    assert sum("REPOUSO" in a for a in alvos) == 1


def test_condenacao_so_do_repouso_mantem_a_verba_autonoma():
    d = {"verbas_principais": [_v(RSR, RSR, "COMISSÕES"), _v("AVISO PRÉVIO", "AVISO PRÉVIO", None)]}
    f(d)
    assert [v["nome_pjecalc"] for v in d["verbas_principais"]] == [RSR, "AVISO PRÉVIO"]


def test_integracao_de_outro_historico_nao_absorve_o_repouso():
    d = {"verbas_principais": [_v(RSR, RSR, "COMISSÕES"),
                               _v("GORJETA", "GORJETA", "GORJETAS", compor=False)]}
    f(d)
    assert len(d["verbas_principais"]) == 2


def test_roda_no_pipeline_e_o_prompt_ensina():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "modules/json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_rsr_comissionista_como_reflexo(data)" in src.split("def normalize_v2_json(")[1]
    for trecho in ("o repouso é REFLEXO da integração — INVARIANTE PERMANENTE — NÃO REVERTER",
                   "REPOUSO SEMANAL REMUNERADO SOBRE <nome da verba>",
                   "Situação 1 — reconhecimento das comissões pagas SEM REGISTRO",
                   "Situação 2 — comissões pagas e REGISTRADAS, sem o repouso sobre elas"):
        assert trecho in SYSTEM_PROMPT_V2_EXTERNAL, trecho
