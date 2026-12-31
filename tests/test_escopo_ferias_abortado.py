"""Caixa de melhorias, registro 18: a conferência do escopo das férias que
aborta (contagem de períodos ≠ linhas da grade) tem de chegar ao resultado,
e não ficar só no registro da execução."""
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def test_aborto_do_escopo_das_ferias_vira_pendencia_do_resultado():
    corpo = SRC.split("def _filtrar_ferias_por_periodo_aquisitivo")[1].split("\n    def ")[0]
    aborto = corpo[corpo.index("#80-CX abortado em"):]
    aborto = aborto[: aborto.index("fora = []")]
    assert "_pendencias_escopo.append" in aborto and "ABORTADA" in aborto
    assert aborto.rstrip().endswith("return")
    # e o resultado da conferência leva as pendências e deixa de dizer "ok"
    ver = SRC.split("def _verificar_escopo_deferido_pjc")[1]
    assert 'res["pendencias_aplicacao"] = pend' in ver and 'res["ok"] = False' in ver
