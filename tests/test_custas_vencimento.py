"""Vencimento das custas: só o campo digitável que existe na página (24/12/2026)."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

from modules.playwright_v2 import PlaywrightAutomatorV2


def test_preenche_so_o_campo_de_data_que_existe():
    b = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    b.log = lambda m: None
    b._page = MagicMock()
    b._page.evaluate = lambda js, *a: ({"dataVencimentoCustasFixas": True, "dataVencimentoCustasFixasInputDate": True}
                                       if "dataVencimento" in js else 13)
    for m in ("_selecionar", "_marcar_radio", "_aguardar_ajax", "_clicar", "_aguardar_operacao_sucesso",
              "_navegar_menu_via_click", "_navegar_menu", "_capturar_conversation_id"):
        setattr(b, m, MagicMock())
    escritos = []
    b._preencher = lambda c, v, **k: escritos.append((c, v))
    b.previa = NS(custas_judiciais=MagicMock(), parametros_calculo=NS(data_ajuizamento="10/03/2023"))
    b.fase_custas_judiciais()
    assert escritos == [("dataVencimentoCustasFixasInputDate", "10/03/2023")]
    b._clicar.assert_called_with("salvar")
