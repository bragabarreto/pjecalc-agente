"""Roda "Atualizar Online" (Tabelas > Atualização de Tabelas e Índices) no
PJE-Calc local e informa a última competência de cada índice no relatório.

Uso (dentro do container):  python3 scripts/atualizar_tabelas_pjecalc.py [TRT7] [--so-listar]

⚠ 20/12/2026: com o PJE-Calc Cidadão 2.14.0 a atualização FALHA — o servidor
do Regional (2.15.x) envia a coluna RVLPARCELAFAIXAREDUCAO em
TBTABELAIMPOSTORENDA, que não existe no banco 2.14.0; a transação é desfeita e
as tabelas ficam como estavam. Só funciona depois de atualizar o `pjecalc-dist`.
⚠ O banco é restaurado de `.dados/pjecalc.h2.db.template` a cada início do
container (iniciarPjeCalc.sh): atualização feita aqui só permanece se o modelo
for regravado depois (ainda não automatizado nem validado).
Não rodar com automação em andamento.
"""
import sys
import time

from playwright.sync_api import sync_playwright

URL = "http://localhost:9257/pjecalc/pages/principal.jsf"


def main() -> int:
    regional = next((a for a in sys.argv[1:] if not a.startswith("--")), "TRT7")
    with sync_playwright() as pw:
        b = pw.firefox.launch(headless=True)
        p = b.new_page()
        p.set_default_timeout(60000)
        p.goto(URL)
        p.wait_for_load_state("networkidle")
        # o item fica num submenu oculto: clique por script
        p.evaluate("() => document.querySelector('li#li_tabelas_sincronizar a').click()")
        p.wait_for_selector("select[id$='regional']", state="attached")
        opcoes = p.evaluate(
            """() => [...document.querySelector("select[id$='regional']").options].map(o => o.value)""")
        if regional not in opcoes:
            print(f"Regional {regional} não está na lista: {opcoes}")
            return 2
        if "--so-listar" in sys.argv:
            print(opcoes)
            return 0
        p.locator("select[id$='regional']").select_option(value=regional)
        t0 = time.time()
        p.locator("input[id$='atualizarOnline']").click(no_wait_after=True)
        try:
            p.wait_for_function(
                """() => /realizada com sucesso|Erro|erro/.test(document.body.innerText)""", timeout=900000)
        except Exception:
            pass
        corpo = p.evaluate("() => document.body.innerText")
        ok = "realizada com sucesso" in corpo
        print(f"{'OK' if ok else 'FALHOU'} em {round(time.time() - t0)} s")
        if not ok:
            print(corpo[:800])
        b.close()
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
