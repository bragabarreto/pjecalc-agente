"""Cálculo sob sigilo: o normalizador não escreve no registro geral; erro passa; sessão comum não muda."""
import logging

import pytest

from modules import registro_sigilo as R
from modules import sigilo_sessao as S
from tests.test_partes_pje import cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401


class _Destino(logging.Handler):
    def __init__(self):
        super().__init__()
        self.vistas = []

    def emit(self, record):
        self.vistas.append(record.getMessage())


@pytest.fixture
def destinos():
    S._cache.clear()
    geral, coletor = _Destino(), _Destino()
    geral.addFilter(R.Filtro())                      # como os destinos do registro geral
    raiz = logging.getLogger()
    raiz.addHandler(geral), raiz.addHandler(coletor)
    yield geral, coletor
    raiz.removeHandler(geral), raiz.removeHandler(coletor)
    R.sai()
    S._cache.clear()


def test_sessao_marcada_cala_o_normalizador_no_registro_geral(cen, destinos):
    geral, coletor = destinos
    norm, outro = logging.getLogger("modules.json_normalizer"), logging.getLogger("modules.outro")
    S.marcar(cen.sid, "segredo", "t")
    R.entra(cen.sid)
    norm.warning("Normalizer: data da dispensa 01/02/2026")
    norm.error("falha grave")
    outro.warning("aviso de outro módulo")
    assert geral.vistas == ["falha grave", "aviso de outro módulo"]
    assert "Normalizer: data da dispensa 01/02/2026" in coletor.vistas      # quem coleta continua lendo
    R.sai()
    norm.warning("depois de sair")
    assert "depois de sair" in geral.vistas


def test_sessao_comum_nao_muda(cen, destinos):
    geral, _ = destinos
    R.entra(cen.sid)
    logging.getLogger("modules.json_normalizer").warning("Normalizer: aviso comum")
    assert geral.vistas == ["Normalizer: aviso comum"]


def test_automacao_sob_sigilo_nao_fotografa(cen):
    from modules.playwright_v2 import PlaywrightAutomatorV2 as Bot
    bot = Bot.__new__(Bot)
    bot.sessao_id = cen.sid
    assert bot._sob_sigilo() is False
    S.marcar(cen.sid, "documento", "t")
    assert bot._sob_sigilo() is True
    bot._page = None
    bot._dump_dom_indenizacao("Multa", "antes")          # sai antes de tocar a página
