"""Correção e juros quando o devedor é a Fazenda Pública (22/12/2026).

O app só conhecia o regime geral (ADC 58 / Lei 14.905) e o normalizer o impunha
a qualquer cálculo que cruzasse 30/08/2024.
"""
import copy
import importlib.util
from pathlib import Path

import pytest

from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json

RAIZ = Path(__file__).resolve().parent.parent

BLOCO_FAZENDA = (
    "JUROS E CORREÇÃO MONETÁRIA: Por se tratar de condenação imposta à Fazenda Pública, a matéria possui "
    "regramento específico e vinculante. Período até 08 de dezembro de 2021: IPCA-E e juros da poupança. "
    "A partir de 09 de dezembro de 2021: taxa SELIC, conforme a Emenda Constitucional nº 113/2021.")
BLOCO_GERAL = "Aplicam-se as ADC's 58 e 59, combinadas com a Lei nº 14.905/2024."


def _norm(cjm=None, texto=None, inicio="10/03/2020", ajuizamento="10/03/2025"):
    d = {"parametros_calculo": {"data_admissao": "02/01/2018", "data_demissao": "31/01/2025",
                                "data_ajuizamento": ajuizamento, "data_inicio_calculo": inicio,
                                "data_termino_calculo": "31/01/2025"},
         "correcao_juros_multa": copy.deepcopy(cjm if cjm is not None else {"regime_fazenda_publica": "EC_113"})}
    return normalize_v2_json(d, sentenca_texto=texto)


def _fases(cjm):
    return [(f["tabela"], f["data_inicio"]) for f in cjm["juros_combinacoes"]]


def test_acao_posterior_a_ec_113():
    c = _norm()["correcao_juros_multa"]
    assert (c["indice_trabalhista"], c["indice_combinado"], c["data_inicio_combinacao"]) == \
        ("IPCAE", "SEM_CORRECAO", "09/12/2021")
    # SELIC desde o vencimento; sem juros antes do ajuizamento no período do IPCA-E
    assert c["juros"] == "SEM_JUROS" and _fases(c) == [("SELIC", "09/12/2021")]
    assert c["aplicar_juros_fase_pre_judicial"] is True


def test_acao_anterior_a_ec_113_tem_juros_da_poupanca_do_ajuizamento():
    c = _norm(ajuizamento="10/03/2021")["correcao_juros_multa"]
    assert _fases(c) == [("FAZENDA_PUBLICA", "10/03/2021"), ("SELIC", "09/12/2021")]


def test_calculo_todo_posterior_a_ec_113_so_tem_selic():
    c = _norm(inicio="01/02/2022")["correcao_juros_multa"]
    assert (c["indice_trabalhista"], c["combinar_outro_indice"], c["juros"], c["juros_combinacoes"]) == \
        ("SEM_CORRECAO", False, "SELIC", [])


def test_revisao_na_previa_nao_e_desfeita():
    n = _norm()
    n["correcao_juros_multa"]["indice_combinado"] = "SELIC"
    n["correcao_juros_multa"]["juros_combinacoes"] = []
    n2 = normalize_v2_json(n, sentenca_texto=BLOCO_FAZENDA)
    assert n2["correcao_juros_multa"] == n["correcao_juros_multa"]


def test_fases_fixadas_pela_sentenca_sao_preservadas():
    cjm = {"regime_fazenda_publica": "SENTENCA", "indice_trabalhista": "IPCAE", "combinar_outro_indice": True,
           "indice_combinado": "SEM_CORRECAO", "data_inicio_combinacao": "09/12/2021",
           "indices_adicionais": [{"data_inicio": "10/09/2025", "indice": "IPCA"}], "juros": "SEM_JUROS",
           "juros_combinacoes": [{"data_inicio": "09/12/2021", "tabela": "SELIC"},
                                 {"data_inicio": "10/09/2025", "tabela": "JUROS_DOIS_AA"}]}
    assert _norm(cjm)["correcao_juros_multa"] == cjm


GERAL = {"indice_trabalhista": "IPCA", "juros": "TAXA_LEGAL"}


def test_bloco_da_sentenca_corrige_a_extracao():
    c = _norm(GERAL, BLOCO_FAZENDA)["correcao_juros_multa"]
    assert c["regime_fazenda_publica"] == "EC_113_APLICADO" and c["indice_combinado"] == "SEM_CORRECAO"


@pytest.mark.parametrize("texto", [
    None, BLOCO_GERAL,
    BLOCO_GERAL + " " + BLOCO_FAZENDA,  # empresa + ente público subsidiário: vale o devedor principal
    "Não se trata de condenação imposta à Fazenda Pública (EC nº 113/2021).",
    "Honorários contra a Fazenda Pública. Prerrogativas da Fazenda Pública deferidas.",
])
def test_regime_geral_continua_igual(texto):
    c = _norm(GERAL, texto)["correcao_juros_multa"]
    assert not c.get("regime_fazenda_publica")
    assert (c["indice_trabalhista"], c["indice_combinado"], c["juros"]) == ("IPCAE", "IPCA", "TRD_SIMPLES")


def test_schema_prompt_tela_e_bot():
    sp = importlib.util.spec_from_file_location("schema_v2_faz", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    c = m.CorrecaoJurosMulta.model_validate(_norm()["correcao_juros_multa"])
    assert c.regime_fazenda_publica == "EC_113_APLICADO"
    assert m.CorrecaoJurosMulta(juros="JUROS_DOIS_AA").juros == "JUROS_DOIS_AA"

    assert "Modelo FAZENDA PÚBLICA (INVARIANTE PERMANENTE — NÃO REVERTER)" in SYSTEM_PROMPT_V2_EXTERNAL
    assert "OJ 382" in SYSTEM_PROMPT_V2_EXTERNAL

    html = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    for v in ("JUROS_DOIS_AA", "JUROS_PRECATORIO_EC_136_2025"):
        assert html.count(f'value="{v}"') == 2
    assert 'id="fases-indice"' in html and 'id="fases-juros"' in html

    bot = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    assert '"SEM_CORRECAO": "Sem Correção"' in bot and '"SEM_JUROS": "Sem Juros"' in bot
    assert "indices_adicionais" in bot
    # values que nunca existiram em JurosEnum
    assert '"JUROS_PADRAO": "PADRAO"' not in bot and "SIMPLES_0_5_MES" not in bot


# ── regime geral: SELIC não soma com IPCA-E (Tema 1191 do STF) ───────────────
def _geral(ajuizamento, **extra):
    return _norm({"indice_trabalhista": "IPCA", "juros": "TAXA_LEGAL", **extra},
                 ajuizamento=ajuizamento)["correcao_juros_multa"]


def test_acao_anterior_a_lei_14905_nao_corrige_no_periodo_da_selic():
    c = _geral("10/03/2023")
    assert (c["indice_trabalhista"], c["indice_combinado"], c["data_inicio_combinacao"]) == \
        ("IPCAE", "SEM_CORRECAO", "10/03/2023")
    assert c["indices_adicionais"] == [{"data_inicio": "30/08/2024", "indice": "IPCA"}]
    assert _fases(c) == [("SELIC", "10/03/2023"), ("TAXA_LEGAL", "30/08/2024")]
    assert _norm(c, ajuizamento="10/03/2023")["correcao_juros_multa"] == c  # idempotente


def test_acao_posterior_a_lei_14905_nao_muda():
    c = _geral("10/03/2025")
    assert (c["indice_combinado"], c["data_inicio_combinacao"]) == ("IPCA", "30/08/2024")
    assert not c.get("indices_adicionais")


def test_indice_escolhido_na_revisao_e_preservado():
    cjm = {"indice_trabalhista": "TR", "combinar_outro_indice": True, "indice_combinado": "IPCA",
           "data_inicio_combinacao": "30/08/2024", "juros": "TRD_SIMPLES",
           "juros_combinacoes": [{"data_inicio": "10/03/2023", "tabela": "SELIC"},
                                 {"data_inicio": "30/08/2024", "tabela": "TAXA_LEGAL"}]}
    assert _norm(cjm, ajuizamento="10/03/2023")["correcao_juros_multa"] == cjm
