"""Histórico salarial: "Proporcionalizar FGTS" desmarcado por padrão e visível
na prévia (23/12/2026)."""
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules import pjc_leitura as pl
from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json
from modules.playwright_v2 import PlaywrightAutomatorV2
from tests.test_fgts_recolhido_mensal import _previa, _schema

RAIZ = Path(__file__).resolve().parent.parent
FGTS = {"tipo_verba": "PAGAR", "multa": {"ativa": False}, "incide_sobre_historico_contrato": True}


@pytest.mark.parametrize("emitido,esperado", [(None, False), (True, True), (False, False)])
def test_padrao_desmarcado_e_escolha_sobrevive_ao_normalizer(emitido, esperado):
    d = _previa(dict(FGTS))
    if emitido is not None:
        d["historico_salarial"][0]["incidencias"]["proporcionalizar_fgts"] = emitido
    p = _schema().PreviaCalculoV2.model_validate(normalize_v2_json(d))
    assert p.historico_salarial[0].incidencias.fgts is True
    assert p.historico_salarial[0].incidencias.proporcionalizar_fgts is esperado


class _Pagina:
    """Checkbox do PJE-Calc: nasce marcado; `resiste` re-renderizações o restauram."""

    def __init__(self, marcado=True, resiste=0):
        self.marcado, self.resiste = marcado, resiste

    def wait_for_selector(self, *a, **k):
        pass

    def wait_for_timeout(self, *a):
        pass

    def locator(self, sel):
        return SimpleNamespace(first=SimpleNamespace(is_checked=lambda: self.marcado))


def _aplicar(desejado, **kw):
    pg, logs = _Pagina(**kw), []

    def marcar(_id, v):
        if pg.resiste:
            pg.resiste -= 1
        else:
            pg.marcado = v

    bot = SimpleNamespace(_page=pg, log=logs.append, _marcar_checkbox_se_diferente=marcar)
    h = SimpleNamespace(nome="SALARIO BASE", incidencias=SimpleNamespace(proporcionalizar_fgts=desejado))
    return PlaywrightAutomatorV2._aplicar_proporcionalizar_fgts(bot, h), pg.marcado, logs


def test_bot_desmarca_o_padrao_do_pjecalc_e_relê():
    assert _aplicar(False)[:2] == (True, False)
    assert _aplicar(True, marcado=False)[:2] == (True, True)
    assert _aplicar(False, resiste=1)[:2] == (True, False)


def test_bot_nao_silencia_quando_o_campo_nao_fixa():
    ok, _, logs = _aplicar(False, resiste=9)
    assert ok is False and any("🛑" in m for m in logs)


def test_bot_confere_de_novo_antes_de_salvar():
    src = inspect.getsource(PlaywrightAutomatorV2.fase_historico_salarial)
    assert src.count("self._aplicar_proporcionalizar_fgts(hist)") == 2
    assert src.rindex("_aplicar_proporcionalizar_fgts(hist)") < src.index('self._clicar("salvar")')


@pytest.mark.parametrize("no_pjc,pendente", [(False, False), (True, True), (None, False)])
def test_conferencia_compara_a_opcao(no_pjc, pendente):
    previa = normalize_v2_json(_previa(dict(FGTS)))
    res = {"verbas": [], "historicos": [{"nome": "SALARIO BASE", "ocorrencias": [],
                                         "incidencias": {"fgts": True, "proporcionalizar_fgts": no_pjc}}],
           "fgts": {"competencias": [], "total": {"base_historico": 0, "base_verbas": 0, "base": 0,
                                                  "depositado": 0}}}
    campos = [x["campo"] for x in pl.conferir_valores(previa, res)["pendencias"]]
    assert ("Proporcionalizar FGTS" in campos) is pendente


def test_previa_mostra_o_campo_e_prompt_ensina():
    html = (RAIZ / "templates/previa_v2.html").read_text()
    assert "<label>Proporcionalizar FGTS</label>" in html
    assert ".proporcionalizar_fgts=this.checked" in html
    assert "`proporcionalizar_fgts`: `false` por padrão" in SYSTEM_PROMPT_V2_EXTERNAL
