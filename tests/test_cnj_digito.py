"""O PJE-Calc recusa o cálculo com "Dígito não confere" e nada é gravado —
o bot para na Fase 1 em vez de rodar as fases seguintes no vazio."""
import inspect

from modules import playwright_v2 as pv


def test_digito_verificador_cnj():
    assert pv._cnj_digito_esperado(pv._split_cnj("0001484-16.2026.5.07.0003")) == "16"
    assert pv._cnj_digito_esperado(pv._split_cnj("0000123-45.2024.5.07.0001")) == "38"


def test_fase_processo_para_com_digito_invalido():
    src = inspect.getsource(pv.PlaywrightAutomatorV2.fase_processo)
    assert "_cnj_digito_esperado" in src and "raise RuntimeError" in src
    assert src.index("_cnj_digito_esperado") < src.index('self._preencher("numero"')
