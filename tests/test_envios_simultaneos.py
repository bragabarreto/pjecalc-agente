"""Datas de Dados do Cálculo: um envio A4J por vez (24/12/2026).

Página local com um campo que, como o `rich:calendar`, envia no `change` e no
`blur`; o servidor simulado demora a responder."""
import pytest

from modules.playwright_v2 import PlaywrightAutomatorV2

_HTML = """<input id="formulario:dataDemissaoInputDate"><script>
const e = document.querySelector('input'); window.voo = 0; window.max = 0; window.n = 0;
for (const t of ['change', 'blur']) e.addEventListener(t, async () => {
  window.n++; window.voo++; window.max = Math.max(window.max, window.voo);
  try { await fetch('/envio', {method: 'POST'}); } finally { window.voo--; }
});</script>"""


def test_data_nao_dispara_dois_envios_ao_mesmo_tempo():
    b = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    PlaywrightAutomatorV2.__init__(b, None, log_fn=lambda m: None, sessao_id="t")
    try:
        b.__enter__()
    except Exception as e:
        pytest.skip(f"Firefox do Playwright indisponível: {type(e).__name__}")
    try:
        def servidor(route):
            if route.request.method == "POST":
                b._page.wait_for_timeout(300)
            route.fulfill(status=200, content_type="text/html", body=_HTML)
        b._page.route("**/*", servidor)
        b._page.goto("http://teste.local/")
        b._preencher("dataDemissaoInputDate", "10/01/2023")
        assert b._page.evaluate("[window.n, window.max, window.voo]") == [2, 1, 0]
        assert b._page.evaluate("document.querySelector('input').value") == "10/01/2023"
        assert not b._envios_em_voo
    finally:
        b.__exit__(None, None, None)
