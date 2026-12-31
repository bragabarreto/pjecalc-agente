"""Exclusão do cálculo de dentro do PJE-Calc (fase 3, item 3.4).

O encerramento do cálculo sob sigilo (modules/encerramento.py) apaga a chave,
os arquivos e o conteúdo do banco do aplicativo; o cálculo, porém, continua no
banco interno do PJE-Calc. Aqui ele é excluído pela própria tela do PJE-Calc:
Buscar pelo número do processo → Abrir a linha cujo número de cálculo é o que
ESTA sessão criou → Operações › Excluir → confirmar.

Regras:
- só se exclui cálculo cujo número foi registrado pela execução desta sessão
  ("NÚMERO DO CÁLCULO: N" no registro). Sem número, nada é excluído: outro
  cálculo do mesmo processo pode ser de outra sessão;
- a linha é escolhida pelo número EXATO na coluna "Cálculo" e pelo número do
  processo; aberto o cálculo, o processo é conferido de novo antes de excluir;
- roda na fila única do PJE-Calc (um navegador por vez), em segundo plano;
- o resultado fica em `sessao_sigilo.pjecalc` (JSON: estado, números, detalhe).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime

logger = logging.getLogger(__name__)

SESSAO_FILA = "__exclusao_pjecalc__"
PAGINA = 10                                   # linhas por página na listagem do Buscar
_RE_NUM = re.compile(r"NÚMERO DO CÁLCULO: (\d{1,8})")
_RE_CNJ = re.compile(r"^\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}$")
_em_curso: set[str] = set()
_trava = threading.Lock()

_JS_LINHAS = """() => [...document.querySelectorAll("table[id$=':listagem'] > tbody > tr")]
    .filter(tr => tr.cells && tr.cells.length >= 3)
    .map(tr => ({processo: (tr.cells[1].textContent || '').replace(/\\D/g, ''),
                 calculo: (tr.cells[2].textContent || '').trim()}))"""

_JS_ABRIR = """([proc, num]) => {
    for (const tr of document.querySelectorAll("table[id$=':listagem'] > tbody > tr")) {
        if (!tr.cells || tr.cells.length < 3) continue;
        if ((tr.cells[2].textContent || '').trim() !== num) continue;
        if (!(tr.cells[1].textContent || '').replace(/\\D/g, '').includes(proc)) continue;
        const a = tr.querySelector('a.linkSelecionar');
        if (!a) return 'sem link Abrir';
        a.click();
        return 'ok';
    }
    return 'linha não encontrada';
}"""

_JS_PROCESSO_ABERTO = """() => {
    const v = id => { const e = document.querySelector("[id='formulario:" + id + "']"); return e ? (e.value || '').trim() : null; };
    return {numero: v('numero'), digito: v('digito'), ano: v('ano')};
}"""


def numeros_do_registro(texto: str) -> list[str]:
    """Números de cálculo que a execução registrou, sem repetição, na ordem."""
    return list(dict.fromkeys(_RE_NUM.findall(texto or "")))


def _cnj(processo: str) -> dict:
    p = processo.replace("-", ".").split(".")
    return {"numero": p[0], "digito": p[1], "ano": p[2], "regiao": p[4], "vara": p[5]}


def _espera(page, ms: int = 10000) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:  # noqa: BLE001
        pass


def _clica_menu(page, li_id: str) -> None:
    """Clica no item do menu lateral pelo script da página.

    O menu do PJE-Calc fica recolhido: o link existe e não é visível, e o clique
    do Playwright espera a visibilidade até estourar o tempo (visto em produção,
    31/12/2026). A automação dos cálculos já clica assim.
    """
    ok = page.evaluate("""(id) => { const li = document.getElementById(id); const a = li && li.querySelector('a');
                           if (!a) return false; a.click(); return true; }""", li_id)
    if not ok:
        raise RuntimeError(f"item de menu {li_id} não encontrado")


def _buscar(page, base: str, processo: str) -> list[dict]:
    """Lista (primeira página) dos cálculos do processo no Buscar do PJE-Calc."""
    page.goto(f"{base}/pages/principal.jsf", wait_until="domcontentloaded", timeout=60000)
    _espera(page, 8000)
    _clica_menu(page, "li_calculo_buscar")
    page.wait_for_selector("[id='formulario:buscar']", timeout=20000)
    c = _cnj(processo)
    for campo, valor in (("numeroProcessoBusca", c["numero"]), ("digitoProcessoBusca", c["digito"]),
                         ("anoProcessoBusca", c["ano"]), ("regiaoBusca", c["regiao"]),
                         ("varaProcessoBusca", c["vara"])):
        loc = page.locator(f"[id='formulario:{campo}']")
        if loc.count():
            loc.first.fill(valor)
    page.locator("[id='formulario:buscar']").first.click()
    _espera(page, 15000)
    page.wait_for_timeout(1500)
    return page.evaluate(_JS_LINHAS)


def _excluir_um(page, base: str, processo: str, numero: str, log) -> str:
    """'excluido', 'ausente' ou o motivo da falha."""
    digitos = re.sub(r"\D", "", processo)
    linhas = _buscar(page, base, processo)
    if not any(l["calculo"] == numero and digitos in l["processo"] for l in linhas):
        if len(linhas) >= PAGINA:
            return "não está na primeira página da busca (há 10 ou mais cálculos do processo): exclua pelo PJE-Calc"
        return "ausente"
    r = page.evaluate(_JS_ABRIR, [digitos, numero])
    if r != "ok":
        return f"não abriu: {r}"
    try:
        page.wait_for_selector("#li_operacoes_excluir a", state="attached", timeout=30000)
    except Exception:  # noqa: BLE001
        return "o cálculo não abriu (menu Operações › Excluir não apareceu)"
    _espera(page, 10000)
    aberto = page.evaluate(_JS_PROCESSO_ABERTO)
    c = _cnj(processo)
    for k in ("numero", "digito", "ano"):
        if aberto.get(k) and aberto[k].lstrip("0") != c[k].lstrip("0"):
            return "o cálculo aberto é de outro processo: nada foi excluído"
    _clica_menu(page, "li_operacoes_excluir")
    try:
        page.wait_for_selector("#popup_ok", state="visible", timeout=10000)
        page.locator("#popup_ok").first.click(timeout=5000)
    except Exception:  # noqa: BLE001
        log(f"exclusão no PJE-Calc: cálculo {numero}: a confirmação não apareceu; conferindo pela busca")
    _espera(page, 20000)
    page.wait_for_timeout(2000)
    depois = _buscar(page, base, processo)
    if any(l["calculo"] == numero for l in depois):
        return "continua na busca depois de Excluir"
    return "excluido"


def excluir(processo: str, numeros: list[str], log_fn=None,
            pjecalc_url: str = "http://localhost:9257/pjecalc") -> dict:
    """Exclui do PJE-Calc os cálculos `numeros` do `processo`. Navegador próprio."""
    from playwright.sync_api import sync_playwright
    log = log_fn or logger.info
    out: dict = {"excluidos": [], "ausentes": [], "falhas": {}}
    if not _RE_CNJ.match(processo or ""):
        raise ValueError("número do processo fora do padrão CNJ")
    with sync_playwright() as pw:
        nav = pw.firefox.launch(headless=True)
        try:
            page = nav.new_context(viewport={"width": 1280, "height": 800}).new_page()
            page.on("dialog", lambda d: d.accept())
            for n in numeros:
                try:
                    r = _excluir_um(page, pjecalc_url, processo, str(n), log)
                except Exception as e:  # noqa: BLE001
                    r = f"{type(e).__name__}: {str(e)[:200]}"
                if r == "excluido":
                    out["excluidos"].append(str(n))
                elif r == "ausente":
                    out["ausentes"].append(str(n))
                else:
                    out["falhas"][str(n)] = r
                log(f"exclusão no PJE-Calc: cálculo {n}: {r}")
        finally:
            nav.close()
    return out


# ── fila única do PJE-Calc ───────────────────────────────────────────────────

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


# ── estado por sessão ────────────────────────────────────────────────────────

def _grava(sid: str, d: dict) -> None:
    from infrastructure.database import SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sid).first()
        if r is not None:
            r.pjecalc = json.dumps(dict(d, quando=datetime.utcnow().isoformat(timespec="seconds")), ensure_ascii=False)
            db.commit()
    finally:
        db.close()


def estado(sid: str) -> dict:
    from infrastructure.database import SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sid).first()
        try:
            return json.loads(r.pjecalc) if r is not None and r.pjecalc else {}
        except ValueError:
            return {}
    finally:
        db.close()


def em_curso(sid: str) -> bool:
    return sid in _em_curso


def _trabalho(sid: str, processo: str, numeros: list[str]) -> None:
    base = {"processo": processo, "numeros": numeros}
    try:
        _ocupar_fila()
        try:
            r = excluir(processo, numeros)
        finally:
            _liberar_fila()
        ok = not r["falhas"]
        _grava(sid, dict(base, estado="excluido" if ok else "falhou", **r))
    except Exception as e:  # noqa: BLE001
        logger.warning("exclusão no PJE-Calc (%s): %s", sid, e)
        _grava(sid, dict(base, estado="falhou", falhas={"geral": f"{type(e).__name__}: {str(e)[:200]}"}))
    finally:
        _em_curso.discard(sid)


def agendar(sid: str, processo: str, numeros: list[str]) -> bool:
    """Põe a exclusão para rodar em segundo plano. False se já está rodando."""
    with _trava:
        if sid in _em_curso:
            return False
        _em_curso.add(sid)
    _grava(sid, {"processo": processo, "numeros": numeros, "estado": "pendente"})
    threading.Thread(target=_trabalho, args=(sid, processo, numeros), daemon=True).start()
    return True


def sem_numero(sid: str, motivo: str) -> None:
    _grava(sid, {"estado": "nada", "detalhe": motivo})


def retomar(sid: str) -> bool:
    """Tenta de novo a exclusão que falhou ou ficou pendente (serviço reiniciado)."""
    e = estado(sid)
    if e.get("estado") in ("pendente", "falhou") and e.get("processo") and e.get("numeros"):
        faltam = [n for n in e["numeros"] if n not in (e.get("excluidos") or []) and n not in (e.get("ausentes") or [])]
        return bool(faltam) and agendar(sid, e["processo"], faltam)
    return False


def frase(sid: str) -> str:
    """O que dizer ao usuário sobre o cálculo dentro do PJE-Calc."""
    e = estado(sid)
    est = e.get("estado")
    if est == "excluido":
        if not e.get("excluidos"):
            return "O cálculo já não existia dentro do PJE-Calc do servidor (o serviço reiniciou depois da execução)."
        return "O cálculo também foi excluído de dentro do PJE-Calc do servidor."
    if est == "pendente":
        return ("A exclusão de dentro do PJE-Calc do servidor está em andamento (espera a vez na fila de execução). "
                "Chame esta ferramenta de novo em alguns minutos para saber o resultado.")
    if est == "falhou":
        motivos = "; ".join(f"cálculo {k}: {v}" for k, v in (e.get("falhas") or {}).items())
        return ("A exclusão de dentro do PJE-Calc do servidor FALHOU (" + motivos + "). "
                "Chamar esta ferramenta de novo tenta outra vez; o cálculo segue lá até o serviço reiniciar.")
    if est == "nada":
        return ("Nada foi excluído de dentro do PJE-Calc: " + (e.get("detalhe") or "número do cálculo não registrado") + ".")
    return "Limite: o cálculo ainda existe dentro do PJE-Calc do servidor até o serviço reiniciar."
