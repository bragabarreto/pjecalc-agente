"""Atualização das tabelas auxiliares do PJE-Calc (índices, juros, INSS, IR).

O banco do PJE-Calc do servidor é refeito do banco base a cada início do
container; as tabelas ficam na data em que a distribuição foi montada. Os TRTs
publicam tabelas novas duas vezes por mês. Esta rotina roda "Atualizar Online"
(Tabelas > Atualização de Tabelas e Índices) depois que o PJE-Calc sobe e, daí
em diante, uma vez por semana — sempre pela fila única de execução, para nunca
coincidir com um cálculo.

Falha não derruba nada: as tabelas ficam como estavam, o motivo vai para o
registro e para `data/calculations/.tabelas_pjecalc.json`, e a conferência do
relatório (`pjc_leitura.taxas_do_relatorio`) continua avisando quando a última
taxa fica atrás da liquidação.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

URL_PJECALC = "http://localhost:9257/pjecalc/pages/principal.jsf"
ARQUIVO_ESTADO = Path("data/calculations/.tabelas_pjecalc.json")
INTERVALO_OK_S = 7 * 24 * 3600      # tabelas saem duas vezes por mês
INTERVALO_FALHA_S = 6 * 3600        # Regional fora do ar: tenta de novo no mesmo dia
SESSAO_FILA = "__tabelas_pjecalc__"


def regional_padrao() -> str:
    return (os.environ.get("PJECALC_TABELAS_REGIONAL") or "TRT7").strip().upper()


def atualizar_online(regional: str | None = None, url: str = URL_PJECALC,
                     timeout_s: int = 600) -> dict:
    """Roda "Atualizar Online" e devolve {ok, regional, segundos, mensagem}."""
    from playwright.sync_api import sync_playwright

    regional = regional or regional_padrao()
    t0 = time.time()
    with sync_playwright() as pw:
        nav = pw.firefox.launch(headless=True)
        try:
            pag = nav.new_page()
            pag.set_default_timeout(60000)
            pag.goto(url)
            pag.wait_for_load_state("networkidle")
            # o item fica num submenu oculto: clique por script
            pag.evaluate("() => document.querySelector('li#li_tabelas_sincronizar a').click()")
            pag.wait_for_selector("select[id$='regional']", state="attached")
            opcoes = pag.evaluate(
                """() => [...document.querySelector("select[id$='regional']").options].map(o => o.value)""")
            if regional not in opcoes:
                return {"ok": False, "regional": regional, "segundos": round(time.time() - t0),
                        "mensagem": f"Regional {regional} não está na lista do PJE-Calc"}
            pag.locator("select[id$='regional']").select_option(value=regional)
            pag.locator("input[id$='atualizarOnline']").click(no_wait_after=True)
            # A resposta vem no painel de mensagens (rich-messages): sucesso,
            # erro, ou o alerta de que não há tabela mais nova que a instalada.
            painel = """() => {
                const e = [...document.querySelectorAll('.rich-messages')].find(x => x.offsetParent !== null);
                return e ? e.innerText.trim() : '';
            }"""
            try:
                pag.wait_for_function(painel, timeout=timeout_s * 1000)
            except Exception:
                pass
            return dict(interpretar_resposta(pag.evaluate(painel) or ""),
                        regional=regional, segundos=round(time.time() - t0))
        finally:
            nav.close()


def interpretar_resposta(texto: str) -> dict:
    """Lê a mensagem do PJE-Calc depois de "Atualizar Online"."""
    t = " ".join((texto or "").split())
    if "realizada com sucesso" in t:
        return {"ok": True, "atualizou": True, "mensagem": "Operação realizada com sucesso."}
    if "mais recentes" in t and "tabelas" in t.lower():
        # "Você já possui as tabelas auxiliares nacionais e regionais mais
        # recentes disponíveis" — nada a importar: é resultado bom
        return {"ok": True, "atualizou": False, "mensagem": t[:300]}
    return {"ok": False, "atualizou": False,
            "mensagem": (t or "o PJE-Calc não respondeu à atualização")[:300]}


def gravar_estado(resultado: dict, arquivo: Path = ARQUIVO_ESTADO) -> dict:
    estado = dict(resultado, quando=datetime.now().isoformat(timespec="seconds"))
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:  # o estado é só informativo
        logger.warning("tabelas do PJE-Calc: estado não gravado (%s)", e)
    return estado


def ler_estado(arquivo: Path = ARQUIVO_ESTADO) -> dict | None:
    try:
        return json.loads(arquivo.read_text(encoding="utf-8"))
    except Exception:
        return None


def proxima_espera_s(resultado: dict | None) -> int:
    return INTERVALO_OK_S if (resultado or {}).get("ok") else INTERVALO_FALHA_S


def rotina(pjecalc_no_ar, ocupar_fila, liberar_fila, dormir=time.sleep,
           atualizar=atualizar_online, voltas: int | None = None) -> None:
    """Laço da rotina (roda numa thread do aplicativo).

    `pjecalc_no_ar()` → bool; `ocupar_fila()` bloqueia até ser a vez na fila
    única e `liberar_fila()` devolve a vez. `voltas` limita o laço (testes).
    """
    n = 0
    while voltas is None or n < voltas:
        n += 1
        if not pjecalc_no_ar():
            dormir(60)
            continue
        ocupar_fila()
        try:
            try:
                res = atualizar()
            except Exception as e:
                res = {"ok": False, "regional": regional_padrao(), "segundos": 0,
                       "mensagem": f"{type(e).__name__}: {e}"[:300]}
        finally:
            liberar_fila()
        gravar_estado(res)
        if res.get("ok"):
            logger.info("Tabelas do PJE-Calc atualizadas (%s, %ss)", res.get("regional"), res.get("segundos"))
        else:
            logger.warning("Tabelas do PJE-Calc NÃO atualizadas (%s): %s", res.get("regional"), res.get("mensagem"))
        dormir(proxima_espera_s(res))
