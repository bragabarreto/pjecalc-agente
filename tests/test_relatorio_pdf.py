"""Relatório do Cálculo em PDF (PJE-Calc > Operações > Imprimir) após a liquidação.

O relatório é gerado DEPOIS de o .PJC ser gravado (falha nunca derruba o PJC,
mas é sempre logada), salvo ao lado dele com extensão .pdf e servido em
/download/<sessao>/relatorio e no resultado do conector.
"""
import re
import types
from pathlib import Path

import pytest

from modules.playwright_v2 import PlaywrightAutomatorV2
from modules.progresso_automacao import calcular_progresso

SRC = Path("modules/playwright_v2.py").read_text(encoding="utf-8")


def _bot(logs):
    bot = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    bot.log = logs.append
    bot._relatorio_pdf_path = None
    bot._aguardar_servidor_ocioso = lambda **k: None
    bot._aguardar_ajax = lambda *a, **k: None
    bot._reabrir_calculo_via_recentes = lambda *a, **k: True
    bot._abrir_pagina_relatorio = lambda: True
    return bot


def test_relatorio_roda_depois_do_pjc_gravado_e_nao_derruba_o_pjc():
    i_grava = SRC.index("dest.write_bytes(pjc_bytes)")
    i_rel = SRC.index('self._gerar_relatorio_pdf(dest.with_suffix(".pdf"))')
    i_ret = SRC.index("return self._pjc_path", i_rel)
    assert i_grava < i_rel < i_ret
    trecho = SRC[i_rel - 200:i_ret]
    assert "except Exception" in trecho and "🛑 Relatório PDF não gerado" in trecho


def test_download_capturado_com_listener_antes_do_clique():
    corpo = SRC[SRC.index("def _capturar_pdf_relatorio"):SRC.index("def _gerar_relatorio_pdf")]
    assert re.search(r"with self\._page\.expect_download\(.*\) as _dl_info:\s*\n\s*btn\.click", corpo)
    assert "r.value === 'PDF'" in corpo  # FormatoRelatorioEnum.PDF (s:convertEnum)
    assert "tipoDeRelatorio" in corpo and "!cb.disabled" in corpo
    # página aberta por CLIQUE no menu, confirmada pelo DOM real
    abrir = SRC[SRC.index("def _abrir_pagina_relatorio"):SRC.index("def _capturar_pdf_relatorio")]
    assert "imprimirConsolidado" in abrir
    # id REAL do item do menu (auditoria do DOM): li_calculo_relatorios, ANTES do inferido
    assert abrir.index("'li_calculo_relatorios'") < abrir.index("'li_operacoes_imprimir'")
    assert "goto(" not in abrir


def test_pdf_valido_e_gravado(tmp_path):
    logs = []
    bot = _bot(logs)
    bot._capturar_pdf_relatorio = lambda: b"%PDF-1.4 relatorio"
    dest = tmp_path / "CALCULO.pdf"
    assert bot._gerar_relatorio_pdf(dest) == str(dest)
    assert dest.read_bytes().startswith(b"%PDF")
    assert bot.get_relatorio_pdf_path() == str(dest)
    assert any(l.startswith("RELATORIO_PDF_GERADO:") for l in logs)


def test_arquivo_que_nao_e_pdf_e_recusado_apos_3_tentativas(tmp_path):
    logs, chamadas = [], []
    bot = _bot(logs)
    bot._capturar_pdf_relatorio = lambda: chamadas.append(1) or b"<html>erro</html>"
    dest = tmp_path / "CALCULO.pdf"
    with pytest.raises(RuntimeError, match="não é PDF"):
        bot._gerar_relatorio_pdf(dest)
    assert len(chamadas) == 3 and not dest.exists()
    assert bot.get_relatorio_pdf_path() is None


def test_endpoint_localiza_pdf_ao_lado_do_pjc(tmp_path):
    import webapp
    pjc = tmp_path / "PROCESSO_X_CALCULO_1.PJC"
    pjc.write_bytes(b"PK..")
    calc = types.SimpleNamespace(arquivo_pjc=str(pjc))
    assert webapp.relatorio_pdf_da_sessao(calc) is None
    pjc.with_suffix(".pdf").write_bytes(b"<html>")
    assert webapp.relatorio_pdf_da_sessao(calc) is None  # não é PDF
    pjc.with_suffix(".pdf").write_bytes(b"%PDF-1.4")
    assert webapp.relatorio_pdf_da_sessao(calc) == pjc.with_suffix(".pdf")
    assert any(getattr(r, "path", "") == "/download/{sessao_id}/relatorio" for r in webapp.app.routes)


def test_progresso_mostra_a_etapa_do_relatorio():
    r = calcular_progresso(["Fase 14 — Liquidar + Exportar", "✓ PJC gerado: /x.pjc (1 bytes)",
                            "Fase 15 — Relatório do Cálculo (PDF)"])
    assert r == {"pct": 99, "etapa": "Relatório do cálculo em PDF"}


def test_pjecalc_pede_nova_liquidacao_o_bot_liquida_e_imprime(tmp_path):
    from modules.playwright_v2 import PrecisaLiquidarDeNovo
    logs, passos = [], []
    bot = _bot(logs)
    respostas = [PrecisaLiquidarDeNovo("liquidar de novo"), b"%PDF-1.4"]

    def captura():
        passos.append("imprimir")
        r = respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    bot._capturar_pdf_relatorio = captura
    bot._liquidar_de_novo_para_imprimir = lambda: passos.append("liquidar")
    bot._gerar_relatorio_pdf(tmp_path / "C.pdf")
    assert passos == ["imprimir", "liquidar", "imprimir"]


def test_sem_recusa_nao_liquida_de_novo(tmp_path):
    bot = _bot([])
    bot._capturar_pdf_relatorio = lambda: b"%PDF-1.4"
    bot._liquidar_de_novo_para_imprimir = lambda: pytest.fail("liquidou sem precisar")
    bot._gerar_relatorio_pdf(tmp_path / "C.pdf")
