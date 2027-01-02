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
        self.page, self.abertos, self.recusas = page, set(), []
        page.on("response", lambda r: self.recusas.append(f"{r.status} em {r.url.split('/')[-1].split('?')[0][:40]}")
                if r.status >= 400 else None)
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


def _menu(page, li_id: str, troca: bool = True) -> bool:
    """Clique no item do menu lateral pelo script da página (o menu fica recolhido).

    Com `troca`, só devolve depois que o documento NOVO entrou (até 20 s). Sem isso, quando a
    página de destino é a mesma que já está aberta (Verbas duas vezes seguidas, no ajuste de
    reflexo), os elementos da página que está saindo satisfazem a espera seguinte e o próximo
    clique cai nela e se perde (defeito do registro 22, 01/01/2027; mesma classe do #80-DX).
    Devolve False se o documento não trocou: quem chama confere o destino."""
    ok = page.evaluate("""(id) => { const li = document.getElementById(id); const a = li && li.querySelector('a');
                           if (!a) return false; window.__retSai = true; a.click(); return true; }""", li_id)
    if not ok:
        raise FalhaNoPJECalc(f"item de menu {li_id} não apareceu: o cálculo não está aberto")
    if not troca:
        return True
    fim = time.time() + 20
    while time.time() < fim:
        page.wait_for_timeout(250)
        try:
            if not page.evaluate("() => window.__retSai === true"):
                return True
        except Exception:  # noqa: BLE001  (página trocando)
            continue
    return False


def _clique(page, id_elem: str) -> None:
    """Clique NATIVO (CLAUDE.md, Invariante 3): o clique por script nem sempre dispara o envio
    do link. Se o elemento estiver encoberto, cai para o clique por script."""
    try:
        page.locator(f"[id='{id_elem}']").first.click(force=True, timeout=10000)
    except Exception:  # noqa: BLE001
        page.evaluate("(id) => { const e = document.getElementById(id); if (e) e.click(); }", id_elem)


def _onde(page, env=None) -> str:
    """Onde a página ficou: endereço, mensagem da tela e a última resposta de erro do PJE-Calc."""
    recusa = f"; o PJE-Calc respondeu {env.recusas[-1]}" if env is not None and getattr(env, "recusas", None) else ""
    try:
        return f"{(page.url or '').split('/')[-1].split('?')[0][:50]}; {_mensagens(page)[:160] or 'sem mensagem'}{recusa}"
    except Exception:  # noqa: BLE001
        return "página sem resposta" + recusa


def _sem_aguarde(page, ms: int = 60000) -> None:
    """Espera sumir o aviso "Processando…" (`msgAguardeContainer`): com ele na tela o clique
    seguinte colide com a operação em curso (CLAUDE.md, #80-EE)."""
    try:
        page.wait_for_function("""() => { const e = document.getElementById('formulario:msgAguardeContainer');
            return !e || e.offsetParent === null || getComputedStyle(e).display === 'none'; }""", timeout=ms)
    except Exception:  # noqa: BLE001
        pass


def _abrir_verbas(page, env: _Envios, seletor: str) -> None:
    """Página Verbas recém-carregada, com `seletor` presente."""
    env.quieto(60000)
    _menu(page, "li_calculo_verbas")
    for _ in range(24):
        if "verba-calculo.jsf" in (page.url or ""):
            break
        page.wait_for_timeout(2500)
    page.wait_for_selector(seletor, state="attached", timeout=60000)
    _espera(page, 10000)
    env.quieto(30000)
    _sem_aguarde(page)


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


def _abrir_liquidacao(page, env: _Envios, log) -> None:
    """Abre Operações > Liquidar. O clique dado a partir de Dados do Cálculo (onde a
    importação deixa a página) pode não ter efeito: parte-se sempre da página Verbas,
    aberta por clique, como faz a automação do cálculo novo. Um clique por tentativa:
    repetir o clique enquanto a tela carrega trava o PJE-Calc."""
    for t in range(1, 4):
        env.quieto(60000)
        _menu(page, "li_calculo_verbas")
        for _ in range(24):
            if "verba-calculo.jsf" in (page.url or ""):
                break
            page.wait_for_timeout(2500)
        else:
            log(f"  tentativa {t}: a página Verbas não abriu ({(page.url or '')[-40:]})")
        _espera(page, 15000)
        env.quieto(60000)
        _menu(page, "li_operacoes_liquidar")
        for _ in range(36):                              # a tela demora em cálculo pesado
            if "liquidacao.jsf" in (page.url or ""):
                return
            page.wait_for_timeout(5000)
        log(f"  tentativa {t}: a tela de Liquidação não abriu em 3 minutos "
            f"({(page.url or '')[-40:]}; {_mensagens(page)[:200] or 'sem mensagem'})")
    raise FalhaNoPJECalc("a tela de Liquidação não abriu em três tentativas")


def liquidar(page, env: _Envios, data: str, log) -> dict:
    _abrir_liquidacao(page, env, log)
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


_JS_LINK_OCORRENCIAS = """(nome) => {
        const chave = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toUpperCase();
        const achados = [];
        for (const a of document.querySelectorAll('a.linkOcorrencias')) {
            if (a.id.includes(':listaReflexo:')) continue;
            const tr = a.closest('tr'); if (!tr) continue;
            if ([...tr.querySelectorAll('td')].some(td => chave(td.textContent) === chave(nome))) achados.push(a.id);
        }
        return achados; }"""


def _abrir_ocorrencias(page, env: _Envios, verba: str, log=None) -> list[dict]:
    """Verbas > Ocorrências da verba. Até 3 tentativas, cada uma a partir da página Verbas
    recarregada, com clique nativo no link (CLAUDE.md, Invariantes 3 e 5)."""
    motivo = ""
    for t in (1, 2, 3):
        try:
            _abrir_verbas(page, env, "a.linkOcorrencias")
            tid = page.evaluate(_JS_LINK_OCORRENCIAS, verba)
        except FalhaNoPJECalc:
            raise
        except Exception as e:  # noqa: BLE001
            motivo = f"a página Verbas não abriu ({str(e)[:100]}; {_onde(page, env)})"
            tid = None
        if tid is not None:
            if len(tid) != 1:
                raise FalhaNoPJECalc(f"a verba \"{verba}\" aparece {len(tid)} vez(es) na página Verbas do cálculo importado")
            _clique(page, tid[0])
            try:
                page.wait_for_url("**/parametrizar-ocorrencia.jsf**", timeout=45000)
                page.wait_for_selector('input[id*=":listagem:"][id$=":valorDevido"]', state="attached", timeout=60000)
                _espera(page, 10000)
                env.quieto(30000)
                return page.evaluate(_JS_GRADE)
            except FalhaNoPJECalc:
                raise
            except Exception:  # noqa: BLE001
                motivo = f"o clique em Ocorrências não abriu a grade ({_onde(page, env)})"
        if log:
            log(f"  Ocorrências de \"{verba}\", tentativa {t}/3: {motivo}")
        try:
            env.quieto(60000)
        except FalhaNoPJECalc:
            pass
    raise FalhaNoPJECalc(f"a grade de Ocorrências de \"{verba}\" não abriu em três tentativas: {motivo}")


_JS_GRADE_REFLEXO = """(nome) => {
    const chave = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toUpperCase();
    const secs = [];
    for (const painel of document.querySelectorAll('[id*=":reflexos:"][id$=":panelReflexo"]')) {
        const lab = painel.querySelector('label.labelOcorrencia');
        if (lab && chave(lab.textContent) === chave(nome)) secs.push(painel.id.replace(/:panelReflexo$/, ''));
    }
    if (secs.length !== 1) return {secoes: secs.length, linhas: []};
    const out = [];
    for (const inp of document.querySelectorAll('input[id^="' + secs[0] + ':listagem:"][id$=":valorDevidoReflexo"]')) {
        const pre = inp.id.replace(/:valorDevidoReflexo$/, '');
        const tr = inp.closest('tr');
        const txt = tr ? (tr.textContent + ' ' + [...tr.querySelectorAll('input')].map(x => x.value || '').join(' ')) : '';
        const d = txt.match(/\\d{2}\\/\\d{2}\\/\\d{4}/);
        const g = s => document.getElementById(pre + ':' + s);
        const cb = g('ativo'), q = g('termoQuantReflexo'), p = g('valorPagoReflexo');
        const trava = e => !e || e.disabled || e.readOnly;
        out.push({prefixo: pre, data: d ? d[0] : '', valorDevidoReflexo: (inp.value || '').trim(),
                  termoQuantReflexo: q ? (q.value || '').trim() : null, valorPagoReflexo: p ? (p.value || '').trim() : null,
                  ativo: cb ? cb.checked : null,
                  bloqueado: {valorDevidoReflexo: trava(inp), termoQuantReflexo: trava(q), valorPagoReflexo: trava(p)}});
    }
    return {secoes: 1, linhas: out};
}"""

_SUFIXO_REFLEXO = {"quantidade": "termoQuantReflexo", "valor_devido": "valorDevidoReflexo", "valor_pago": "valorPagoReflexo"}


def _principal_do_reflexo(page, env: _Envios, reflexo: str) -> str:
    """Nome da verba principal em cuja linha da página Verbas o reflexo está."""
    _abrir_verbas(page, env, "a.linkOcorrencias")
    donos = page.evaluate("""(nome) => {
        const chave = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toUpperCase();
        const donos = new Set();
        for (const e of document.querySelectorAll('[id*=":listaReflexo:"]')) {
            const m = e.id.match(/^(.*:listagem:\\d+):listaReflexo:\\d+:/); if (!m) continue;
            const linha = e.closest('tr') || e.parentElement;
            if (!linha || !chave(linha.textContent).includes(chave(nome))) continue;
            const a = document.getElementById(m[1] + ':linkOcorrencias') ||
                [...document.querySelectorAll('a.linkOcorrencias')].find(x => x.id.startsWith(m[1] + ':') && !x.id.includes(':listaReflexo:'));
            const tr = a && a.closest('tr'); if (!tr) continue;
            const tds = [...tr.children].filter(td => td.tagName === 'TD' && !td.querySelector('table'));
            const nomes = tds.map(td => td.textContent.replace(/\\s+/g, ' ').trim()).filter(t => t.length > 3 && !/^\\d/.test(t));
            if (nomes.length) donos.add(nomes[0]);
        }
        return [...donos]; }""", reflexo)
    if len(donos) != 1:
        raise FalhaNoPJECalc(f"não foi possível achar a verba principal do reflexo \"{reflexo}\" na página Verbas "
                             f"({len(donos)} candidata(s))")
    return donos[0]


def _abrir_ocorrencias_do_reflexo(page, env: _Envios, reflexo: str, principal: str, log=None) -> list[dict]:
    _abrir_ocorrencias(page, env, principal, log)
    g = page.evaluate(_JS_GRADE_REFLEXO, reflexo)
    if g["secoes"] != 1:
        raise FalhaNoPJECalc(f"o reflexo \"{reflexo}\" aparece {g['secoes']} vez(es) nas Ocorrências de \"{principal}\"")
    return g["linhas"]


def _linha_reflexo(grade: list[dict], item: dict) -> dict:
    """Linha do reflexo: pela data quando a tela a mostra; senão pela ordem, conferida pelo valor atual."""
    com_data = [g for g in grade if g["data"]]
    if len(com_data) == len(grade) and grade:
        ls = [g for g in grade if g["data"][3:] == item["competencia"]]
        if len(ls) == 1:
            return ls[0]
        raise FalhaNoPJECalc(f"\"{item['verba']}\", {item['competencia']}: {len(ls)} linha(s) na grade do reflexo")
    if len(grade) != item.get("n_ocorrencias") or item.get("ordem") is None:
        raise FalhaNoPJECalc(f"\"{item['verba']}\": a grade do reflexo tem {len(grade)} linha(s) e o .PJC, "
                             f"{item.get('n_ocorrencias')}")
    ln = grade[item["ordem"]]
    if item["campo"] != "ativa":
        lido = _num(ln[_SUFIXO_REFLEXO[item["campo"]]])
        if lido is None or all(abs(lido - float(x)) > 0.006 for x in (item["antes"], item["depois"])):
            raise FalhaNoPJECalc(f"\"{item['verba']}\", {item['competencia']}: a linha {item['ordem'] + 1} da grade do "
                                 f"reflexo traz {ln[_SUFIXO_REFLEXO[item['campo']]]}, e o .PJC, {item['antes']}")
    return ln


def _linha(grade: list[dict], competencia: str, verba: str) -> dict:
    ls = [g for g in grade if g["data"][3:] == competencia]
    if len(ls) != 1:
        raise FalhaNoPJECalc(f"\"{verba}\", {competencia}: {len(ls)} linha(s) na grade de Ocorrências")
    return ls[0]


def _confere(linha: dict, item: dict) -> bool:
    if item["campo"] == "ativa":
        return linha["ativo"] is bool(item["depois"])
    lido = _num(linha[(_SUFIXO_REFLEXO if item.get("reflexo") else _SUFIXO)[item["campo"]]])
    return lido is not None and abs(lido - float(item["depois"])) < 0.006


def _grava_campo(page, env: _Envios, linha: dict, item: dict) -> None:
    campo = item["campo"]
    if campo == "ativa":
        if linha["ativo"] is not bool(item["depois"]):
            page.evaluate("(id) => document.getElementById(id).click()", linha["prefixo"] + ":ativo")
            env.quieto(60000)
        return
    suf = (_SUFIXO_REFLEXO if item.get("reflexo") else _SUFIXO)[campo]
    if linha["bloqueado"].get(suf):
        raise FalhaNoPJECalc(f"\"{item['verba']}\", {item['competencia']}: o PJE-Calc não deixa alterar esse campo nesta verba")
    loc = page.locator(f"[id='{linha['prefixo']}:{suf}']").first
    loc.fill(_br(item["depois"], 4 if campo == "quantidade" else 2))
    env.quieto(60000, 200)
    page.evaluate("(id) => document.getElementById(id).blur()", f"{linha['prefixo']}:{suf}")
    env.quieto(60000)


_JS_GRADE_CS = """() => [...document.querySelectorAll("input[id$=':baseHistoricoDevido']")].map(el => {
    const p = el.id.slice(0, -'baseHistoricoDevido'.length);
    const o = document.getElementById(p + 'ocorrencia');
    return {id: el.id, valor: (el.value || '').trim(), mes: ((o && o.textContent) || '').trim(),
            decimo: !!(o && o.classList.contains('flag13Salario')), bloqueado: el.disabled || el.readOnly,
            tipo: ((document.getElementById(p + 'tipoDeBaseDevido') || {}).textContent || '').trim()};
})"""


def _abrir_ocorrencias_cs(page, env: _Envios) -> dict[str, dict]:
    """Contribuição Social > Ocorrências (Salários Devidos): {MM/AAAA: linha}, sem a linha do 13º."""
    motivo = ""
    for _ in (1, 2, 3):
        try:
            env.quieto(60000)
            _menu(page, "li_calculo_inss")
            page.wait_for_selector("input[id='formulario:ocorrencias']", state="attached", timeout=60000)
            _espera(page, 10000)
            env.quieto(30000)
            page.locator("input[id='formulario:ocorrencias']").first.click()
            page.wait_for_selector("input[id$=':baseHistoricoDevido']", state="attached", timeout=45000)
            _espera(page, 10000)
            env.quieto(30000)
            return {r["mes"]: r for r in page.evaluate(_JS_GRADE_CS) if not r["decimo"]}
        except Exception as e:  # noqa: BLE001
            motivo = f"{str(e)[:100]}; {_onde(page, env)}"
    raise FalhaNoPJECalc(f"as Ocorrências da Contribuição Social não abriram em três tentativas: {motivo}")


def _digita_cs(page, env: _Envios, id_campo: str, valor: float) -> None:
    page.evaluate("""([id, v]) => { const el = document.getElementById(id); el.focus(); el.value = v; el.blur(); }""",
                  [id_campo, _br(valor)])
    env.quieto(60000, 500)


def aplicar_cs(page, env: _Envios, itens: list[dict], log) -> None:
    """Salário pago no mês, nas Ocorrências da Contribuição Social. O valor só vale na liquidação
    com o Tipo "Informado", que o PJE-Calc põe ao sair do campo com valor diferente do que estava."""
    def ok(grade, it):
        ln = grade.get(it["competencia"])
        lido = _num(ln["valor"]) if ln else None
        return (lido is not None and abs(lido - float(it["depois"])) < 0.006
                and ln["tipo"].upper().startswith("INFORM"))
    for tentativa in (1, 2, 3):
        grade = _abrir_ocorrencias_cs(page, env)
        for it in itens:
            ln = grade.get(it["competencia"])
            if ln is None:
                raise FalhaNoPJECalc(f"Contribuição Social: não há ocorrência de {it['competencia']} no cálculo importado")
            if ln["bloqueado"]:
                raise FalhaNoPJECalc(f"Contribuição Social, {it['competencia']}: o PJE-Calc não deixa alterar o salário pago")
            if ok(grade, it):
                continue
            if abs((_num(ln["valor"]) or 0.0) - float(it["depois"])) < 0.006:
                _digita_cs(page, env, ln["id"], float(it["depois"]) + 0.01)   # força o Tipo "Informado"
            _digita_cs(page, env, ln["id"], float(it["depois"]))
        page.locator("input[id='formulario:salvar']").first.click()
        _espera(page, 30000)
        env.quieto(120000, 800)
        msg = _mensagens(page)
        relida = _abrir_ocorrencias_cs(page, env)
        faltam = [it for it in itens if not ok(relida, it)]
        if not faltam and "erro" not in msg.lower():
            log(f"Contribuição Social: salário pago de {len(itens)} mês(es) gravado e relido na tela")
            return
        log(f"Contribuição Social: {len(faltam)} mês(es) não ficaram gravados (tentativa {tentativa}/3) {msg[:160]}")
    raise FalhaNoPJECalc("o PJE-Calc não gravou o salário pago nas Ocorrências da Contribuição Social")


def aplicar(page, env: _Envios, plano: list[dict], log) -> None:
    """Grava os ajustes na grade de Ocorrências de cada verba (ou reflexo), salva e relê."""
    verbas: dict[str, list[dict]] = {}
    for item in plano:
        if item.get("secao") not in ("contribuicao_social", "parametro", "jornada"):
            verbas.setdefault(item["verba"], []).append(item)
    cs = [item for item in plano if item.get("secao") == "contribuicao_social"]
    if cs:
        aplicar_cs(page, env, cs, log)
    for verba, itens in verbas.items():
        reflexo = bool(itens[0].get("reflexo"))
        principal = _principal_do_reflexo(page, env, verba) if reflexo else None

        def abrir():
            return _abrir_ocorrencias_do_reflexo(page, env, verba, principal, log) if reflexo \
                else _abrir_ocorrencias(page, env, verba, log)

        def achar(grade, item):
            return _linha_reflexo(grade, item) if reflexo else _linha(grade, item["competencia"], verba)

        def reler():
            return page.evaluate(_JS_GRADE_REFLEXO, verba)["linhas"] if reflexo else page.evaluate(_JS_GRADE)
        for tentativa in (1, 2, 3):
            grade = abrir()
            for item in itens:
                _grava_campo(page, env, achar(grade, item), item)
                grade = reler()                           # cada envio re-renderiza a linha
            page.locator("input[id$=':salvar']").first.click()
            _espera(page, 30000)
            env.quieto(120000, 800)
            msg = _mensagens(page)
            relida = abrir()
            faltam = [i for i in itens if not _confere(achar(relida, i), i)]
            if not faltam and "erro" not in msg.lower():
                onde = f"reflexo \"{verba}\" (em \"{principal}\")" if reflexo else f"\"{verba}\""
                log(f"Ocorrências de {onde}: {len(itens)} ajuste(s) gravado(s) e relido(s) na tela")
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
        _menu(page, "li_operacoes_excluir", troca=False)     # abre a confirmação, não troca de página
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

# ── Jornada: planilha de horários na Grade de Ocorrências do Cartão de Ponto ────────────────────────
# Medido em 01/01/2027 (PJE-Calc 2.16.0): a aba "Importar Jornada" aceita o CSV do modelo do próprio
# PJE-Calc; depois é preciso Excluir e Apurar (manual §10.3) e a apuração nova DESFAZ o vínculo das
# verbas com as colunas do cartão. Os vínculos são lidos antes e repostos depois, sem Regerar.

_JS_VINCULOS = """() => { const t = id => [...document.querySelectorAll("table[id$=':" + id + "'] tbody tr")]
        .map(r => [...r.querySelectorAll('td')].map(c => c.textContent.trim()).filter(Boolean).pop()).filter(Boolean);
    return {quantidade: t('listagemCartaoDePontoQuantidade'), divisor: t('listagemCartaoDePontoDivisor')}; }"""
_VINCULO = {"quantidade": "Quantidade", "divisor": "Divisor"}


def _abrir_parametros(page, env: _Envios, verba: str) -> None:
    motivo = ""
    for _ in (1, 2, 3):
        try:
            _abrir_verbas(page, env, "a.linkParametrizar")
            ids = page.evaluate(_JS_LINK_PARAMETROS, verba)
        except FalhaNoPJECalc:
            raise
        except Exception as e:  # noqa: BLE001
            motivo = f"a página Verbas não abriu ({str(e)[:100]}; {_onde(page, env)})"
            continue
        if len(ids) != 1:
            raise FalhaNoPJECalc(f"a verba \"{verba}\" aparece {len(ids)} vez(es) na página Verbas do cálculo importado")
        _clique(page, ids[0])
        try:
            page.wait_for_selector("input[id='formulario:salvar']", state="visible", timeout=45000)
            _espera(page, 10000)
            env.quieto(30000)
            return
        except FalhaNoPJECalc:
            raise
        except Exception:  # noqa: BLE001
            motivo = f"o clique em Parâmetros não abriu o formulário ({_onde(page, env)})"
    raise FalhaNoPJECalc(f"os Parâmetros de \"{verba}\" não abriram em três tentativas: {motivo}")


_JS_LINK_PARAMETROS = """(nome) => {
        const chave = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toUpperCase();
        return [...document.querySelectorAll('a.linkParametrizar')].filter(a => !a.id.includes(':listaReflexo:'))
            .filter(a => { const tr = a.closest('tr'); return tr && [...tr.querySelectorAll('td')].some(td => chave(td.textContent) === chave(nome)); })
            .map(a => a.id); }"""


def _fechar_parametros(page, env: _Envios) -> None:
    page.locator("input[id='formulario:cancelar']").first.click()
    page.wait_for_selector("a.linkParametrizar", state="attached", timeout=60000)
    _espera(page, 10000)
    env.quieto(30000)


def vinculos_do_cartao(page, env: _Envios, verbas: list[str]) -> dict[str, dict]:
    """{verba: {"quantidade": [colunas], "divisor": [colunas]}} das verbas ligadas ao Cartão de Ponto."""
    out = {}
    for v in verbas:
        _abrir_parametros(page, env, v)
        lido = page.evaluate(_JS_VINCULOS)
        _fechar_parametros(page, env)
        if lido["quantidade"] or lido["divisor"]:
            out[v] = lido
    return out


def importar_jornada(page, env: _Envios, csv: bytes, log) -> None:
    env.quieto(60000)
    _menu(page, "li_calculo_cartao_ponto")
    page.wait_for_selector("input[id='formulario:visualizarOcorrencias']", state="attached", timeout=60000)
    _espera(page, 10000)
    env.quieto(30000)
    page.locator("input[id='formulario:visualizarOcorrencias']").first.click()
    try:
        page.wait_for_selector("td[id$='tabImportar_lbl']", state="attached", timeout=60000)
    except Exception:  # noqa: BLE001
        raise FalhaNoPJECalc("a Grade de Ocorrências do Cartão de Ponto não tem jornada lançada neste cálculo")
    env.quieto(30000)
    page.locator("td[id$='tabImportar_lbl']").first.click()
    campo = page.locator("input[type=file]").first
    campo.wait_for(state="attached", timeout=15000)
    campo.set_input_files({"name": "jornada.csv", "mimeType": "text/csv", "buffer": csv})
    page.wait_for_function("() => /Feito/.test(document.body.textContent)", timeout=30000)
    env.quieto(30000)
    page.locator("input[id$=':confirmarImportacao']").first.click()
    _espera(page, 30000)
    env.quieto(120000, 500)
    msg = _mensagens(page)
    if "Sucesso" not in msg:
        raise FalhaNoPJECalc(f"o PJE-Calc não importou a planilha de horários: {msg[:300] or 'sem resposta'}")
    log("Planilha de horários importada na Grade de Ocorrências do Cartão de Ponto")


def reapurar_cartao(bot, env: _Envios, log) -> None:
    """Visualizar Cartão: Excluir a apuração e Apurar de novo (manual §10.3), com as rotinas do robô."""
    avisos: list[str] = []
    original = bot.log
    bot.log = lambda m: (avisos.append(str(m).strip()) if "🛑" in str(m) else None, original(m))[1]
    try:
        bot._capturar_conversation_id()
        motivo = bot._abrir_pagina_montar_cartao()
        if not motivo and bot._pagina_montar_tem_apuracao_anterior():
            if not bot._excluir_apuracao_anterior_cartao():
                motivo = "a apuração anterior não foi excluída"
            motivo = motivo or bot._abrir_pagina_montar_cartao()
        motivo = motivo or bot._clicar_apurar_e_verificar(None)
    finally:
        bot.log = original
    env.quieto(120000)
    if motivo or avisos:
        raise FalhaNoPJECalc("o Cartão de Ponto não foi apurado de novo: " + (motivo or " | ".join(avisos))[:300])
    log("Cartão de Ponto apurado de novo")


def repor_vinculos(page, env: _Envios, vinculos: dict[str, dict], log) -> None:
    for verba, cols in vinculos.items():
        _abrir_parametros(page, env, verba)
        for tipo, rot in _VINCULO.items():
            for col in cols.get(tipo) or []:
                if col in page.evaluate(_JS_VINCULOS)[tipo]:
                    continue
                sel = page.locator(f"select[id$=':tipoImportadadoDoCartaoDePonto{rot}']").first
                try:
                    sel.select_option(label=col, timeout=15000)
                except Exception:  # noqa: BLE001
                    raise FalhaNoPJECalc(f"a coluna \"{col}\" do cartão não apareceu para a verba \"{verba}\"")
                env.quieto(30000, 500)
                page.locator(f"a[id$=':incluirCartaoDePonto{rot}']").first.click()
                _espera(page, 15000)
                env.quieto(60000, 500)
                if col not in page.evaluate(_JS_VINCULOS)[tipo]:
                    raise FalhaNoPJECalc(f"o vínculo de \"{verba}\" com a coluna \"{col}\" não foi gravado")
        page.locator("input[id='formulario:salvar']").first.click()
        _espera(page, 30000)
        env.quieto(120000, 500)
        if "sucesso" not in _mensagens(page).lower():
            raise FalhaNoPJECalc(f"os Parâmetros de \"{verba}\" não foram salvos: {_mensagens(page)[:200]}")
        log(f"Vínculo com o cartão reposto: {verba} ({', '.join((cols.get('quantidade') or []) + (cols.get('divisor') or []))})")


def aplicar_jornada(bot, env: _Envios, plano: list[dict], log) -> None:
    itens = [it for it in plano if it.get("secao") == "jornada"]
    if not itens:
        return
    page = bot._page
    vinc = vinculos_do_cartao(page, env, itens[0]["verbas"])
    if not vinc:
        raise FalhaNoPJECalc("nenhuma verba deste cálculo importa quantidade ou divisor do Cartão de Ponto")
    log("Verbas ligadas ao cartão: " + "; ".join(vinc))
    importar_jornada(page, env, itens[0]["csv"].encode("latin-1"), log)
    reapurar_cartao(bot, env, log)
    repor_vinculos(page, env, vinc, log)
    regerar_verbas_do_cartao(bot, env, list(vinc), log)


def regerar_verbas_do_cartao(bot, env: _Envios, verbas: list[str], log) -> None:
    """Regerar Ocorrências (manual §9.9), opção Manter, SÓ das verbas ligadas ao cartão e dos
    reflexos delas: é o que leva as horas da apuração nova para as ocorrências. Cálculo reaberto e
    listagem aberta pela URL (CLAUDE.md, "Nenhuma ocorrência ATIVA fora do período da verba")."""
    avisos: list[str] = []
    original = bot.log
    bot.log = lambda m: (avisos.append(str(m).strip()) if "🛑" in str(m) else None, original(m))[1]
    try:
        bot._navegar_menu("li_calculo_verbas")
        ok = bot._regerar_com_modal_confirmacao(sobrescrever=False, somente=verbas)
    finally:
        bot.log = original
    env.quieto(120000)
    if not ok or avisos:
        raise FalhaNoPJECalc("o Regerar Ocorrências das verbas do cartão não foi confirmado"
                             + (": " + " | ".join(avisos)[:300] if avisos else ""))
    log("Ocorrências regeradas (Manter) só nas verbas do cartão: " + "; ".join(verbas))


def limpar_registros(page, env: _Envios, li_menu: str, log) -> int:
    """Exclui todos os registros da lista de uma página (Honorários): a rotina do robô clica "Novo"
    e, sem isto, duplicaria os que já existem. Confere que a lista ficou vazia."""
    js = "() => [...document.querySelectorAll(\"[id*=':listagem:'] a[title='Excluir'], [id*=':listagem:'] a\")]" \
         ".filter(a => (a.title || a.textContent || '').trim() === 'Excluir').map(a => a.id)"
    n = 0
    for _ in range(40):
        env.quieto(60000)
        _menu(page, li_menu)
        page.wait_for_selector("input[id$=':incluir']", state="attached", timeout=60000)
        _espera(page, 10000)
        ids = page.evaluate(js)
        if not ids:
            log(f"Registros anteriores da página excluídos ({n}); a prévia os recria")
            return n
        page.locator(f"[id='{ids[0]}']").first.click()          # abre o registro em modo de exclusão
        page.wait_for_selector("input[id='formulario:excluir']", state="visible", timeout=30000)
        env.quieto(30000)
        page.locator("input[id='formulario:excluir']").first.click()
        page.wait_for_selector("#popup_ok", state="visible", timeout=15000)
        page.locator("#popup_ok").first.click(timeout=5000)
        _espera(page, 15000)
        env.quieto(60000, 500)
        n += 1
    raise FalhaNoPJECalc("os registros anteriores da página não foram excluídos")


def aplicar_paginas(bot, env: _Envios, plano: list[dict], log) -> None:
    """Reaplica, no cálculo importado, a página do PJE-Calc de cada parâmetro do plano, com a mesma
    rotina que monta o cálculo novo. Qualquer parada (🛑) ou campo que a rotina não achou é falha."""
    fases = []
    for it in plano:
        if it.get("secao") == "parametro" and it["fase"] not in fases:
            fases.append(it["fase"])
    for fase in fases:
        avisos: list[str] = []
        original = bot.log

        def ouvir(m, _orig=original, _av=avisos):
            if "🛑" in str(m):
                _av.append(str(m).strip())
            _orig(m)
        limpar = next((it.get("limpar") for it in plano if it.get("fase") == fase and it.get("limpar")), None)
        if limpar:
            limpar_registros(bot._page, env, limpar, log)
        bot.log = ouvir
        try:
            bot._capturar_conversation_id()
            getattr(bot, fase)()
        finally:
            bot.log = original
        env.quieto(60000)
        if avisos:
            raise FalhaNoPJECalc("a página não ficou como pedido: " + " | ".join(avisos)[:400])
        log(f"Página reaplicada no cálculo importado ({fase})")


PASSOS = ("importar a cópia no PJE-Calc",
          "liquidar a cópia sem alteração (efeito de índice novo)",
          "gravar os ajustes",
          "liquidar e exportar o cálculo retificado")


def _retificar_na_pagina(page, copia: Path, plano: list[dict], data_liquidacao: str, pasta: Path, log,
                         bot=None) -> dict:
    out: dict = {}
    env = _Envios(page)
    passo = [PASSOS[0]]

    def em(n: int) -> None:
        passo[0] = PASSOS[n]
        log(f"Passo {n + 1} de {len(PASSOS)}: {PASSOS[n]}")
    try:
        em(0)
        ident = importar(page, env, Path(copia), log)
    except Exception as e:  # noqa: BLE001
        e.passo = passo[0]
        raise
    try:
        em(1)
        liquidar(page, env, data_liquidacao, log)
        out["base"] = {"pjc": str(exportar(page, env, pasta / "base.pjc", log))}
        pdf = imprimir(page, env, pasta / "base.pdf", data_liquidacao, log)
        out["base"]["pdf"] = str(pdf) if pdf else None
        em(2)
        if bot is not None:
            aplicar_paginas(bot, env, plano, log)
            aplicar_jornada(bot, env, plano, log)
        aplicar(page, env, plano, log)
        em(3)
        liquidar(page, env, data_liquidacao, log)
        out["retificado"] = {"pjc": str(exportar(page, env, pasta / "retificado.pjc", log))}
        pdf = imprimir(page, env, pasta / "retificado.pdf", data_liquidacao, log)
        out["retificado"]["pdf"] = str(pdf) if pdf else None
    except Exception as e:  # noqa: BLE001
        e.passo = passo[0]
        if not excluir_aberto(page, env, ident, log):
            e.calculos_no_pjecalc = ident.get("sobras") or [ident["calculo"]]
        raise
    out["copia_excluida"] = excluir_aberto(page, env, ident, log)
    if not out["copia_excluida"]:
        out["calculos_no_pjecalc"] = ident.get("sobras") or [ident["calculo"]]
    return out


def retificar(copia: Path, plano: list[dict], data_liquidacao: str, pasta: Path, sid: str, log,
              pjecalc_url: str = URL) -> dict:
    """Contrato do acionador de modules/retificacao.py. Navegador próprio; havendo ajuste de
    parâmetro, o navegador é o do robô, com a prévia já alterada (`pasta/previa.json`)."""
    global URL
    URL = pjecalc_url
    pasta = Path(pasta)
    if any(it.get("secao") in ("parametro", "jornada") for it in plano):
        import json
        from modules import playwright_v2 as P
        arq = pasta / "previa.json"
        if arq.is_file():
            previa = P.PreviaCalculoV2.model_validate(json.loads(arq.read_text(encoding="utf-8")))
        elif any(it.get("secao") == "parametro" for it in plano):
            raise FalhaNoPJECalc("a prévia alterada não acompanhou a retificação")
        else:                       # só jornada: as rotinas do cartão não leem a prévia
            previa = P.PreviaCalculoV2.model_construct()
        base = pjecalc_url[:-len("/pages/principal.jsf")] if pjecalc_url.endswith("/pages/principal.jsf") else pjecalc_url
        with P.PlaywrightAutomatorV2(previa, log_fn=log, pjecalc_url=base, sessao_id=f"retificar-{sid}") as bot:
            bot._abrir_pjecalc()
            return _retificar_na_pagina(bot._page, copia, plano, data_liquidacao, pasta, log, bot=bot)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        nav = pw.firefox.launch(headless=True)
        try:
            page = nav.new_context(viewport={"width": 1366, "height": 900}, accept_downloads=True).new_page()
            page.on("dialog", lambda d: d.accept())
            return _retificar_na_pagina(page, copia, plano, data_liquidacao, pasta, log)
        finally:
            nav.close()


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
