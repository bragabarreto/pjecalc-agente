"""Salário já pago por mês nas Ocorrências da Contribuição Social: define só a
alíquota e o teto do segurado (29/12/2026)."""
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json
from tests.test_fgts_recolhido_mensal import _previa, _rec, _valida

RAIZ = Path(__file__).resolve().parent.parent


def test_previa_sem_o_campo_fica_como_antes():
    d = normalize_v2_json(_previa({}))
    assert "salarios_pagos_cs" not in d
    p, falta = _valida(d)
    assert p.salarios_pagos_cs == [] and "Contribuição social" not in falta


def test_normalizer_preserva_e_nao_liga_inss_no_historico():
    d = _previa({})
    d["salarios_pagos_cs"] = _rec(("01/2024", 966.67), ("02/2024", 1000.0))
    out = normalize_v2_json(d)
    assert out["salarios_pagos_cs"] == _rec(("01/2024", 966.67), ("02/2024", 1000.0))
    assert out["historico_salarial"][0]["incidencias"]["cs_inss"] is False
    p, falta = _valida(out)
    assert "Contribuição social" not in falta and p.contribuicao_social is None


def test_mes_repetido_ou_fora_do_calculo_e_pendencia():
    d = _previa({})
    d["salarios_pagos_cs"] = _rec(("02/2024", 1000.0), ("02/2024", 900.0), ("12/2023", 1000.0), ("02/2025", 1000.0))
    _, falta = _valida(d)
    assert "repetido" in falta and "12/2023, 02/2025" in falta


class _Pagina:
    """Grade da CS: o Tipo só vira "Informado" se o valor digitado difere do
    ORIGINAL (gerado na criação da grade), como no PJE-Calc."""

    def __init__(self, linhas, falha_saves=0):
        self.bean = [dict(mes=m, valor=v, tipo="Calculado", decimo=d, original=o) for m, v, o, d in linhas]
        self.tela = [dict(x) for x in self.bean]
        self.falha, self.saves = falha_saves, 0

    def evaluate(self, js, arg=None):
        if arg is None:
            return [{"id": f"formulario:lista:{i}:baseHistoricoDevido", "valor": x["valor"], "mes": x["mes"],
                     "decimo": x["decimo"], "tipo": x["tipo"]} for i, x in enumerate(self.tela)]
        x = self.tela[int(re.search(r":(\d+):", arg[0])[1])]
        x["valor"] = arg[1]
        if arg[1] != x["original"]:
            x["tipo"] = "Informado"

    @contextmanager
    def expect_response(self, _pred, timeout=0):
        yield SimpleNamespace(value=SimpleNamespace(status=200))

    def wait_for_function(self, _js, arg=None, timeout=0):
        if self.tela[int(re.search(r":(\d+):", arg)[1])]["tipo"] != "Informado":
            raise TimeoutError

    def locator(self, _sel):
        def click(**_k):
            self.saves += 1
            if self.saves > self.falha:
                self.bean = [dict(x) for x in self.tela]
        return SimpleNamespace(first=SimpleNamespace(click=click))


def _bot(pagina, pagos):
    from modules.playwright_v2 import PlaywrightAutomatorV2
    b = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    b._page, b.logs = pagina, []
    b.log = b.logs.append
    b.previa = SimpleNamespace(salarios_pagos_cs=[SimpleNamespace(**x) for x in pagos])

    def abrir():
        pagina.tela = [dict(x) for x in pagina.bean]
        return True
    b._abrir_ocorrencias_cs = abrir
    b._fechar_e_reabrir_calculo = lambda **k: True
    b._aguardar_operacao_sucesso = lambda **k: True
    return b


def test_bot_grava_sem_tocar_no_13_e_forca_informado_quando_igual_ao_original():
    pg = _Pagina([("09/2026", "0,00", "2.600,00", False), ("10/2026", "0,00", "0,00", False),
                  ("10/2026", "0,00", "0,00", True)], falha_saves=1)
    b = _bot(pg, _rec(("09/2026", 2600.0), ("10/2026", 2253.33)))
    assert b._aplicar_salarios_pagos_cs() is True
    assert [(x["valor"], x["tipo"]) for x in pg.bean] == [
        ("2.600,00", "Informado"), ("2.253,33", "Informado"), ("0,00", "Calculado")]
    assert pg.saves == 2 and not getattr(b, "_pendencias_cs", [])


def test_bot_registra_mes_sem_linha_e_valor_que_nao_ficou():
    b = _bot(_Pagina([("09/2026", "0,00", "0,00", False)]), _rec(("09/2026", 2600.0), ("12/2026", 1.0)))
    assert b._aplicar_salarios_pagos_cs() is False and "12/2026" in b._pendencias_cs[0]
    b = _bot(_Pagina([("09/2026", "0,00", "0,00", False)], falha_saves=99), _rec(("09/2026", 2600.0)))
    assert b._aplicar_salarios_pagos_cs() is False and "09/2026" in b._pendencias_cs[0]


def test_fase_9_so_chama_com_o_campo_e_depois_da_pagina():
    from modules.playwright_v2 import PlaywrightAutomatorV2
    for pagos, esperado in (([], ["pagina"]), ([1], ["pagina", "salarios"])):
        b, ordem = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2), []
        b.log = lambda *_: None
        b.previa = SimpleNamespace(salarios_pagos_cs=pagos)
        b._fase_contribuicao_social_impl = lambda: ordem.append("pagina")
        b._aplicar_salarios_pagos_cs = lambda: ordem.append("salarios")
        b.fase_contribuicao_social()
        assert ordem == esperado


def test_conferencia_acusa_salario_pago_diferente():
    from modules import pjc_leitura as pl
    res = {"verbas": [], "historicos": [], "totais": {}, "contribuicao_social": {"competencias": [
        {"competencia": "09/2026", "salario_pago": 2600.0}, {"competencia": "10/2026"},
        {"competencia": "10/2026", "decimo_terceiro": True, "salario_pago": 1.0}]}}
    d = _previa({})
    d["salarios_pagos_cs"] = _rec(("09/2026", 2600.0), ("10/2026", 2253.33))
    achados = [(p["competencia"], p["esperado"], p["encontrado"]) for p in pl.conferir_valores(d, res)["pendencias"]
               if p["tipo"] == "cs_salario_pago"]
    assert achados == [("10/2026", 2253.33, 0.0)]


def test_prompt_e_tela_trazem_o_campo():
    assert "**`salarios_pagos_cs`" in SYSTEM_PROMPT_V2_EXTERNAL and "NÃO cobra INSS sobre o salário pago" in SYSTEM_PROMPT_V2_EXTERNAL
    html = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert 'id="lista-salarios-pagos-cs"' in html and "renderSalariosPagosCs();" in html
