"""Caixa de melhorias, registro 6: a jornada de um dia é lançada na linha
DAQUELE dia da Grade de Ocorrências, e não na primeira linha da página."""
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SRC = (RAIZ / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def test_nao_ha_mais_escolha_de_linha_pelo_texto_da_pagina():
    assert "tr:has(td:has-text(" not in SRC
    corpo = SRC.split("def _aplicar_ocorrencias_override")[1].split("\n    def ")[0]
    assert corpo.count("self._linha_do_dia_na_grade(") == 2      # escrita e releitura


def test_linha_do_dia_casa_a_celula_da_data_por_texto_exato():
    f = SRC.split("def _linha_do_dia_na_grade")[1].split("\n    def ")[0]
    assert "tabOcorrencias" in f and ":ocorrencia" in f and "t === data" in f
    assert "len(ids) != 1" in f and "raise RuntimeError" in f
    xhtml = (RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/pages/cartaodeponto/apuracao-cartaodeponto.xhtml").read_text(errors="replace")
    assert 'id="tabOcorrencias"' in xhtml and 'id="ocorrencia"' in xhtml and 'id="entrada1"' in xhtml


def test_dia_que_falha_nao_deixa_o_mes_como_confirmado():
    corpo = SRC.split("def _aplicar_ocorrencias_override")[1].split("\n    def ")[0]
    assert "dias_falhos.append(data)" in corpo
    assert corpo.index("if dias_falhos:") < corpo.index('self._clicar("salvarEditavel")')
