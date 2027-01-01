"""Etapa da retificação que roda DENTRO do PJE-Calc (modules/retificacao.py).

Nada aqui monta ou edita o arquivo .PJC: a cópia é IMPORTADA pela página
Cálculo › Importar do próprio PJE-Calc, liquidada, alterada pela tela de
Ocorrências da verba e exportada de novo. Sequência (medida no PJE-Calc 2.16.0
fora do servidor, com caso fictício, em 01/01/2027):

1. Importar a cópia (`importacao.jsf`: `formulario:arquivo:file` +
   `confirmarImportacao`). O PJE-Calc cria um cálculo NOVO, com número próprio,
   e o abre em Dados do Cálculo. A tela não mostra esse número: ele sai da
   lista de Recentes, lida em outra aba antes e depois de importar. Se não
   houver exatamente um cálculo novo, a retificação para.
2. Liquidar na data de liquidação do original, sem alterar nada → exportar e
   imprimir = "base" (mostra o efeito de índice novo).
3. Verbas › Ocorrências da verba: gravar cada ajuste do plano, salvar e reler.
4. Liquidar na mesma data → exportar e imprimir = "retificado".
5. Excluir do PJE-Calc o cálculo importado (Operações › Excluir): a cópia não
   fica no banco interno. Se a exclusão falhar, o número vai no resultado.

Um envio ao servidor por vez: cada campo da grade tem envio A4J próprio e dois
em voo derrubam a página (mesma classe do #80-ES).
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)

SESSAO_FILA = "__retificacao_pjecalc__"
URL = "http://localhost:9257/pjecalc"
_SUFIXO = {"quantidade": "termoQuant", "valor_devido": "valorDevido", "valor_pago": "valorPago"}


class FalhaNoPJECalc(RuntimeError):
    """Passo que o PJE-Calc não confirmou. A mensagem vai ao usuário."""
    calculos_no_pjecalc: list | None = None


# ── utilidades de página ─────────────────────────────────────────────────────

class _Envios:
    """Conta os POST sem resposta, para nunca sobrepor dois envios."""

    def __init__(self, page):
        self.page, self.abertos = page, set()
        page.on("request", lambda r: self.abertos.add(r) if r.method == "POST" else None)
        for ev in ("requestfinished", "requestfailed"):
            page.on(ev, lambda r: self.abertos.discard(r))

    def quieto(self, ms: int = 30000, folga: int = 350) -> None:
        fim = time.time() + ms / 1000
        while time.time() < fim:
            if not self.abertos:
                self.page.wait_for_timeout(folga)
                if not self.abertos:
                    return
            else:
                self.page.wait_for_timeout(150)
        raise FalhaNoPJECalc("o PJE-Calc não respondeu a um envio a tempo")


def _espera(page, ms: int = 10000) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:  # noqa: BLE001
        pass


def _menu(page, li_id: str) -> None:
    """Clique no item do menu lateral pelo script da página (o menu fica recolhido)."""
    ok = page.evaluate("""(id) => { const li = document.getElementById(id); const a = li && li.querySelector('a');
                           if (!a) return false; a.click(); return true; }""", li_id)
    if not ok:
        raise FalhaNoPJECalc(f"item de menu {li_id} não apareceu: o cálculo não está aberto")


def _mensagens(page) -> str:
    return page.evaluate("""() => [...document.querySelectorAll('.rich-messages')]
        .map(e => (e.textContent || '').replace(/\\s+/g, ' ').trim()).filter(Boolean).join(' | ')""") or ""


def _br(x, casas: int = 2) -> str:
    s = f"{float(x):,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if casas > 2:
        s = re.sub(r"(,\d{2}\d*?)0+$", r"\1", s)
    return s


def _num(s) -> float | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        return float(s.replace(".", "").replace(",", "."))
    except ValueError:
        return None


# ── passos ───────────────────────────────────────────────────────────────────

_JS_IDENT = """() => {
    const v = id => { const e = document.querySelector("[id='formulario:" + id + "']"); return e ? (e.value || '').trim() : ''; };
    return {numero: v('numero'), digito: v('digito'), ano: v('ano'), vara: v('vara')};
}"""


def _recentes(page) -> list[str]:
    """Números dos cálculos na lista de Recentes da página inicial ("N / processo / parte").
    Lida em OUTRA aba: a do cálculo aberto não sai do lugar."""
    aba = page.context.new_page()
    try:
        aba.goto(f"{URL}/pages/principal.jsf", wait_until="domcontentloaded", timeout=60000)
        _espera(aba, 8000)
        aba.wait_for_timeout(1000)
        return aba.evaluate("""() => [...document.querySelectorAll('select option')]
            .map(o => ((o.textContent || '').trim().match(/^(\\d{1,8}) \\/ /) || [])[1]).filter(Boolean)""")
    finally:
        aba.close()


def importar(page, env: _Envios, arquivo: Path, log) -> dict:
    """A tela do cálculo importado não mostra o número dele: quem o dá é a lista de
    Recentes, lida antes e depois da importação."""
    antes = _recentes(page)
    page.goto(f"{URL}/pages/principal.jsf", wait_until="domcontentloaded", timeout=60000)
    _espera(page, 8000)
    _menu(page, "li_calculo_importar")
    page.wait_for_selector("input[type=file][id$='arquivo:file']", state="attached", timeout=30000)
    page.locator("input[type=file][id$='arquivo:file']").first.set_input_files(str(arquivo))
    env.quieto(120000, 800)
    page.wait_for_function(
        """() => /Feito/.test((document.querySelector("[id$='pnlFileUpload']") || {}).innerText || '')""",
        timeout=120000)
    page.locator("[id$='confirmarImportacao']").first.click()
    try:
        page.wait_for_url("**/calculo/calculo.jsf**", timeout=300000)
    except Exception:  # noqa: BLE001
        raise FalhaNoPJECalc(f"o PJE-Calc não importou o arquivo: {_mensagens(page)[:300] or 'sem resposta'}")
    _espera(page, 15000)
    if "sucesso" not in _mensagens(page).lower():
        raise FalhaNoPJECalc(f"a importação não foi confirmada: {_mensagens(page)[:300]}")
    ident = page.evaluate(_JS_IDENT)
    if not ident.get("numero"):
        raise FalhaNoPJECalc("o cálculo importado não abriu em Dados do Cálculo")
    ident["antes"] = antes
    novos = sobras(page, ident)
    if len(novos) != 1:
        e = FalhaNoPJECalc("não foi possível identificar o número do cálculo importado no PJE-Calc "
                           f"({len(novos)} cálculo(s) novo(s) nos Recentes); a retificação parou antes de alterar algo")
        e.calculos_no_pjecalc = novos
        raise e
    ident["calculo"] = novos[0]
    log(f"Importado pelo PJE-Calc como cálculo nº {novos[0]} (cópia; o original não muda)")
    return ident


def sobras(page, ident: dict) -> list[str]:
    """Cálculos que apareceram nos Recentes desde a importação (a cópia, se não foi excluída)."""
    return [n for n in _recentes(page) if n not in ident["antes"]]


_JS_LIQ = """() => {
    const n = s => { const e = document.querySelector('input[id$="' + s + '"]'); return e ? (parseInt(e.value, 10) || 0) : null; };
    const lista = c => [...new Set([...document.querySelectorAll(c)].map(e => (e.textContent || '').replace(/\\s+/g, ' ').trim())
        .filter(t => t && !/^(erro: impede|alerta: n[ãa]o impede)/i.test(t)))].slice(0, 20);
    return {erros: n('totalErros'), alertas: n('totalAlertas'), lista_erros: lista('.validacaoErro'),
            lista_alertas: lista('.validacaoAlerta'), ok: !!document.querySelector('.validacaoSucesso'),
            msgs: [...document.querySelectorAll('.rich-messages')].map(e => (e.textContent || '').replace(/\\s+/g, ' ').trim()).join(' | ')};
}"""


def liquidar(page, env: _Envios, data: str, log) -> dict:
    env.quieto(60000)
    _menu(page, "li_operacoes_liquidar")
    for _ in range(36):                                  # a tela demora em cálculo pesado
        if "liquidacao.jsf" in (page.url or ""):
            break
        page.wait_for_timeout(5000)
    else:
        raise FalhaNoPJECalc("a tela de Liquidação não abriu em 3 minutos")
    campo = page.locator("[id$='dataDeLiquidacaoInputDate']").first
    campo.wait_for(state="attached", timeout=90000)
    env.quieto(60000)
    campo.fill(data)
    page.keyboard.press("Tab")
    env.quieto(60000)
    if (campo.input_value() or "").strip() != data:
        raise FalhaNoPJECalc(f"a data de liquidação {data} não ficou gravada na tela")
    page.locator("input[id$=':liquidar']").first.click()
    fim = time.time() + 1800
    r: dict = {}
    while time.time() < fim:
        page.wait_for_timeout(2000)
        if env.abertos:
            continue
        try:
            r = page.evaluate(_JS_LIQ)
        except Exception:  # noqa: BLE001  (página trocando)
            continue
        if r.get("erros") or "sucesso" in (r.get("msgs") or "").lower() or r.get("ok"):
            break
    if r.get("erros"):
        raise FalhaNoPJECalc("o PJE-Calc recusou a liquidação: " + "; ".join(r.get("lista_erros") or [])[:600])
    if "sucesso" not in (r.get("msgs") or "").lower() and not r.get("ok"):
        raise FalhaNoPJECalc(f"a liquidação não foi confirmada: {(r.get('msgs') or 'sem resposta')[:300]}")
    log(f"Liquidado em {data}: nenhum erro, {r.get('alertas') or 0} alerta(s)")
    for a in (r.get("lista_alertas") or [])[:12]:
        log(f"  alerta do PJE-Calc: {a[:240]}")
    return r


def exportar(page, env: _Envios, destino: Path, log) -> Path:
    env.quieto(60000)
    _menu(page, "li_operacoes_exportar")
    btn = page.locator("input[id$=':exportar']").first
    btn.wait_for(state="visible", timeout=60000)
    env.quieto(30000)
    with page.expect_download(timeout=180000) as dl:
        btn.click()
    dados = Path(dl.value.path()).read_bytes()
    if dados[:2] != b"PK":
        raise FalhaNoPJECalc("o arquivo exportado pelo PJE-Calc não é um .PJC")
    destino.write_bytes(dados)
    log(f"Exportado pelo PJE-Calc: {destino.name} ({len(dados)} bytes)")
    return destino


def _pede_liquidar(page) -> bool:
    return bool(re.search(r"necess[aá]rio liquidar novamente", _mensagens(page), re.I))


def imprimir(page, env: _Envios, destino: Path, data: str, log) -> Path | None:
    """Relatório do Cálculo em PDF. Falha aqui não derruba a retificação: devolve None."""
    for tentativa in (1, 2):
        try:
            env.quieto(60000)
            _menu(page, "li_calculo_relatorios")
            page.wait_for_selector("[id$='imprimirConsolidado']", state="attached", timeout=60000)
            page.wait_for_selector("input[name$='formatoSaida']", state="attached", timeout=15000)
            env.quieto(30000)
            n = page.evaluate("""() => {
                const pdf = [...document.querySelectorAll("input[type=radio][name$='formatoSaida']")].find(r => r.value === 'PDF');
                if (!pdf) return -1;
                pdf.checked = true;
                let n = 0;
                for (const cb of document.querySelectorAll("input[type=checkbox][name$='tipoDeRelatorio']"))
                    if (!cb.disabled) { cb.checked = true; n++; }
                return n; }""")
            if n <= 0:
                raise FalhaNoPJECalc("a página Imprimir não ofereceu o formato PDF")
            recusa = False
            with page.expect_download(timeout=240000) as dl:
                page.locator("[id$='imprimirConsolidado']").first.click(force=True)
                while not dl.is_done():
                    if _pede_liquidar(page):
                        recusa = True
                        break
                    page.wait_for_timeout(500)
                if recusa:
                    raise _LiquidarAntes()
            dados = Path(dl.value.path()).read_bytes()
            if dados[:4] != b"%PDF":
                raise FalhaNoPJECalc("o relatório devolvido não é PDF")
            destino.write_bytes(dados)
            log(f"Relatório em PDF: {destino.name} ({len(dados)} bytes)")
            return destino
        except _LiquidarAntes:
            if tentativa == 2:
                break
            log("O PJE-Calc pede nova liquidação antes de imprimir (o .PJC exportado não muda)")
            liquidar(page, env, data, log)
        except Exception as e:  # noqa: BLE001
            log(f"Relatório em PDF não gerado: {str(e)[:200]}")
            if tentativa == 2:
                break
    return None


class _LiquidarAntes(Exception):
    pass


_JS_GRADE = """() => {
    const out = [];
    for (const inp of document.querySelectorAll('input[id*=":listagem:"][id$=":valorDevido"]')) {
        const m = inp.id.match(/^(.*:listagem:(\\d+)):valorDevido$/);
        if (!m) continue;
        const tr = inp.closest('tr');
        const datas = tr ? [...tr.querySelectorAll('input')].map(x => (x.value || '').trim())
            .filter(t => /^\\d{2}\\/\\d{2}\\/\\d{4}$/.test(t)) : [];
        const g = s => document.getElementById(m[1] + ':' + s);
        const cb = g('ativo'), q = g('termoQuant'), p = g('valorPago');
        out.push({prefixo: m[1], data: datas[0] || '', valorDevido: (inp.value || '').trim(),
                  termoQuant: q ? (q.value || '').trim() : null, valorPago: p ? (p.value || '').trim() : null,
                  ativo: cb ? cb.checked : null,
                  bloqueado: {valorDevido: inp.disabled || inp.readOnly, termoQuant: q ? (q.disabled || q.readOnly) : true,
                              valorPago: p ? (p.disabled || p.readOnly) : true}});
    }
    return out;
}"""


def _abrir_ocorrencias(page, env: _Envios, verba: str) -> list[dict]:
    env.quieto(60000)
    _menu(page, "li_calculo_verbas")
    page.wait_for_selector("a.linkOcorrencias", state="attached", timeout=60000)
    _espera(page, 10000)
    env.quieto(30000)
    tid = page.evaluate("""(nome) => {
        const chave = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toUpperCase();
        const achados = [];
        for (const a of document.querySelectorAll('a.linkOcorrencias')) {
            if (a.id.includes(':listaReflexo:')) continue;
            const tr = a.closest('tr'); if (!tr) continue;
            if ([...tr.querySelectorAll('td')].some(td => chave(td.textContent) === chave(nome))) achados.push(a.id);
        }
        return achados; }""", verba)
    if len(tid) != 1:
        raise FalhaNoPJECalc(f"a verba \"{verba}\" aparece {len(tid)} vez(es) na página Verbas do cálculo importado")
    page.evaluate("(id) => document.getElementById(id).click()", tid[0])
    try:
        page.wait_for_url("**/parametrizar-ocorrencia.jsf**", timeout=60000)
    except Exception:  # noqa: BLE001
        raise FalhaNoPJECalc(f"a grade de Ocorrências de \"{verba}\" não abriu")
    page.wait_for_selector('input[id*=":listagem:"][id$=":valorDevido"]', state="attached", timeout=60000)
    _espera(page, 10000)
    env.quieto(30000)
    return page.evaluate(_JS_GRADE)


def _linha(grade: list[dict], competencia: str, verba: str) -> dict:
    ls = [g for g in grade if g["data"][3:] == competencia]
    if len(ls) != 1:
        raise FalhaNoPJECalc(f"\"{verba}\", {competencia}: {len(ls)} linha(s) na grade de Ocorrências")
    return ls[0]


def _confere(linha: dict, item: dict) -> bool:
    if item["campo"] == "ativa":
        return linha["ativo"] is bool(item["depois"])
    lido = _num(linha[_SUFIXO[item["campo"]]])
    return lido is not None and abs(lido - float(item["depois"])) < 0.006


def _grava_campo(page, env: _Envios, linha: dict, item: dict) -> None:
    campo = item["campo"]
    if campo == "ativa":
        if linha["ativo"] is not bool(item["depois"]):
            page.evaluate("(id) => document.getElementById(id).click()", linha["prefixo"] + ":ativo")
            env.quieto(60000)
        return
    suf = _SUFIXO[campo]
    if linha["bloqueado"].get(suf):
        raise FalhaNoPJECalc(f"\"{item['verba']}\", {item['competencia']}: o PJE-Calc não deixa alterar esse campo nesta verba")
    loc = page.locator(f"[id='{linha['prefixo']}:{suf}']").first
    loc.fill(_br(item["depois"], 4 if campo == "quantidade" else 2))
    env.quieto(60000, 200)
    page.evaluate("(id) => document.getElementById(id).blur()", f"{linha['prefixo']}:{suf}")
    env.quieto(60000)


def aplicar(page, env: _Envios, plano: list[dict], log) -> None:
    """Grava os ajustes na grade de Ocorrências de cada verba, salva e relê."""
    verbas: dict[str, list[dict]] = {}
    for item in plano:
        verbas.setdefault(item["verba"], []).append(item)
    for verba, itens in verbas.items():
        for tentativa in (1, 2, 3):
            grade = _abrir_ocorrencias(page, env, verba)
            for item in itens:
                _grava_campo(page, env, _linha(grade, item["competencia"], verba), item)
                grade = page.evaluate(_JS_GRADE)          # cada envio re-renderiza a linha
            page.locator("input[id$=':salvar']").first.click()
            _espera(page, 30000)
            env.quieto(120000, 800)
            msg = _mensagens(page)
            relida = _abrir_ocorrencias(page, env, verba)
            faltam = [i for i in itens if not _confere(_linha(relida, i["competencia"], verba), i)]
            if not faltam and "erro" not in msg.lower():
                log(f"Ocorrências de \"{verba}\": {len(itens)} ajuste(s) gravado(s) e relido(s) na tela")
                break
            log(f"Ocorrências de \"{verba}\": {len(faltam)} ajuste(s) não ficaram gravados (tentativa {tentativa}/3) {msg[:160]}")
        else:
            raise FalhaNoPJECalc(f"o PJE-Calc não gravou os ajustes nas Ocorrências de \"{verba}\"")


def excluir_aberto(page, env: _Envios, ident: dict, log) -> bool:
    """Exclui o cálculo importado, que está aberto. Confere o número antes."""
    try:
        env.quieto(60000)
        _menu(page, "li_calculo_dados_do_calculo")
        page.wait_for_selector("[id='formulario:numero']", state="attached", timeout=60000)
        _espera(page, 10000)
        agora = page.evaluate(_JS_IDENT)
        if any(agora.get(k) != ident.get(k) for k in ("numero", "digito", "ano", "vara")):
            log("Exclusão da cópia: o cálculo aberto não é o importado; nada foi excluído")
            return False
        _menu(page, "li_operacoes_excluir")
        page.wait_for_selector("#popup_ok", state="visible", timeout=15000)
        page.locator("#popup_ok").first.click(timeout=5000)
        _espera(page, 30000)
        env.quieto(60000, 800)
        page.wait_for_timeout(1500)
    except Exception as e:  # noqa: BLE001
        log(f"Exclusão da cópia importada: {str(e)[:160]}")
    try:
        resto = sobras(page, ident)
    except Exception:  # noqa: BLE001
        log("Cópia importada: não foi possível conferir se saiu do PJE-Calc")
        return False
    log("Cópia importada excluída do PJE-Calc" if not resto
        else f"Cópia importada NÃO foi excluída do PJE-Calc (cálculo nº {', '.join(resto)})")
    ident["sobras"] = resto
    return not resto


# ── entrada ──────────────────────────────────────────────────────────────────

def retificar(copia: Path, plano: list[dict], data_liquidacao: str, pasta: Path, sid: str, log,
              pjecalc_url: str = URL) -> dict:
    """Contrato do acionador de modules/retificacao.py. Navegador próprio."""
    from playwright.sync_api import sync_playwright
    global URL
    URL = pjecalc_url
    pasta = Path(pasta)
    out: dict = {}
    with sync_playwright() as pw:
        nav = pw.firefox.launch(headless=True)
        try:
            page = nav.new_context(viewport={"width": 1366, "height": 900}, accept_downloads=True).new_page()
            page.on("dialog", lambda d: d.accept())
            env = _Envios(page)
            ident = importar(page, env, Path(copia), log)
            try:
                liquidar(page, env, data_liquidacao, log)
                out["base"] = {"pjc": str(exportar(page, env, pasta / "base.pjc", log))}
                pdf = imprimir(page, env, pasta / "base.pdf", data_liquidacao, log)
                out["base"]["pdf"] = str(pdf) if pdf else None
                aplicar(page, env, plano, log)
                liquidar(page, env, data_liquidacao, log)
                out["retificado"] = {"pjc": str(exportar(page, env, pasta / "retificado.pjc", log))}
                pdf = imprimir(page, env, pasta / "retificado.pdf", data_liquidacao, log)
                out["retificado"]["pdf"] = str(pdf) if pdf else None
            except Exception as e:  # noqa: BLE001
                if not excluir_aberto(page, env, ident, log):
                    e.calculos_no_pjecalc = ident.get("sobras") or [ident["calculo"]]
                raise
            out["copia_excluida"] = excluir_aberto(page, env, ident, log)
            if not out["copia_excluida"]:
                out["calculos_no_pjecalc"] = ident.get("sobras") or [ident["calculo"]]
        finally:
            nav.close()
    return out


def _ocupar_fila() -> None:
    import webapp
    with webapp._fila_cond:
        if SESSAO_FILA not in webapp._fila_exec:
            webapp._fila_exec.append(SESSAO_FILA)
    while True:
        with webapp._fila_cond:
            if webapp._fila_exec.index(SESSAO_FILA) == 0 and not webapp._lock_de_outro(SESSAO_FILA):
                webapp._automacao_global_lock["ts"] = time.time()
                webapp._automacao_global_lock["sessao"] = SESSAO_FILA
                return
            webapp._fila_cond.wait(timeout=5)


def _liberar_fila() -> None:
    import webapp
    if webapp._automacao_global_lock.get("sessao") in (SESSAO_FILA, None):
        webapp._automacao_global_lock.clear()
    with webapp._fila_cond:
        if SESSAO_FILA in webapp._fila_exec:
            webapp._fila_exec.remove(SESSAO_FILA)
        webapp._fila_cond.notify_all()


def acionar(copia, plano, data_liquidacao, pasta, sid, log) -> dict:
    """Acionador real: entra na fila única do PJE-Calc (um navegador por vez)."""
    _ocupar_fila()
    try:
        return retificar(Path(copia), plano, data_liquidacao, Path(pasta), sid, log)
    finally:
        _liberar_fila()
