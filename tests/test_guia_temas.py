"""Fase 2 do conector MCP — temas do guia fatiados sem tocar no prompt."""
from modules import guia_temas as G
from modules.extraction_v2 import SYSTEM_PROMPT_V2


def test_temas_reproduzem_o_prompt_caractere_a_caractere():
    assert "".join(t["texto"] for t in G.temas().values()) == SYSTEM_PROMPT_V2


def test_todos_os_temas_existem_com_titulo_e_conteudo():
    t = G.temas()
    esperados = ["geral", "processo", "parametros", "historico_salarial", "verbas",
                 "verbas_estrategia", "verbas_incidencias", "verbas_valor", "reflexos",
                 "cartao_de_ponto", "faltas_ferias", "fgts_inss_ir_honorarios",
                 "opcionais", "checklist"]
    assert list(t) == esperados
    for k, v in t.items():
        assert v["titulo"] and len(v["texto"]) > 200, k
    # nenhum tema carrega mais que um terço do prompt (o objetivo é ler sob demanda)
    assert max(len(v["texto"]) for v in t.values()) < len(SYSTEM_PROMPT_V2) / 3


def test_cada_regra_cai_no_tema_certo():
    assert "SALDO DE SALÁRIO" in G.texto_do_tema("verbas_valor")
    assert "Súmula 340" in G.texto_do_tema("verbas_valor")
    assert "REFLEXOS" in G.texto_do_tema("reflexos")[:40]
    assert "programacao_semanal" in G.texto_do_tema("cartao_de_ponto")
    assert "HONORÁRIOS" in G.texto_do_tema("fgts_inss_ir_honorarios")
    assert G.texto_do_tema("inexistente") is None
    assert [i["tema"] for i in G.indice()][0] == "geral"
