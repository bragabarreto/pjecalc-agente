"""Caixa de melhorias, registro 14: a nova liquidação para o relatório espera
a tela de Liquidação como a liquidação normal, e não 30 segundos."""
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def test_nova_liquidacao_para_o_relatorio_espera_a_tela():
    corpo = SRC.split("def _liquidar_de_novo_para_imprimir")[1].split("\n    def ")[0]
    assert corpo.count('_navegar_menu_via_click("li_operacoes_liquidar")') == 1   # não clica de novo
    assert '"liquidacao.jsf" in (self._page.url or "")' in corpo and "range(18)" in corpo
    assert "timeout=30000" not in corpo and "timeout=90000" in corpo
    assert corpo.index("liquidacao.jsf") < corpo.index("dataDeLiquidacaoInputDate")
