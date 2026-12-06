"""Fase 1 do conector MCP — fila única de execução (um cálculo por vez)."""
import threading
import time

import pytest


@pytest.fixture
def W(monkeypatch):
    import webapp
    webapp._fila_exec.clear()
    webapp._automacao_global_lock.clear()
    # o cleanup do runner fala com o banco e com o aprendizado: fora do escopo
    monkeypatch.setattr(webapp, "SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("sem db")))
    yield webapp
    webapp._fila_exec.clear()
    webapp._automacao_global_lock.clear()


def _gen(nome, marcas, soltar):
    marcas.append(f"inicio:{nome}")
    yield f"rodando {nome}"
    soltar.wait(30)
    marcas.append(f"fim:{nome}")
    yield "[FIM DA EXECUÇÃO]"


def _esperar(cond, t=5.0):
    fim = time.time() + t
    while time.time() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_segundo_calculo_espera_o_primeiro(W):
    marcas, solta_a, solta_b = [], threading.Event(), threading.Event()
    a, b = W._AutomacaoRunner("sess-a"), W._AutomacaoRunner("sess-b")
    a.start_thread(_gen("a", marcas, solta_a), na_fila=True)
    assert _esperar(lambda: "inicio:a" in marcas)
    b.start_thread(_gen("b", marcas, solta_b), na_fila=True)
    assert _esperar(lambda: any("outro cálculo em execução" in m for m in b.logs))
    assert W.posicao_na_fila("sess-a") == 0 and W.posicao_na_fila("sess-b") == 1
    assert "inicio:b" not in marcas                    # não abriu segundo navegador
    assert W._automacao_global_lock.get("sessao") == "sess-a"

    solta_a.set()
    assert _esperar(lambda: "inicio:b" in marcas, 10)
    assert marcas.index("fim:a") < marcas.index("inicio:b")
    assert any("Chegou a vez" in m for m in b.logs)
    assert W._automacao_global_lock.get("sessao") == "sess-b"
    solta_b.set()
    assert _esperar(lambda: b.done and W.posicao_na_fila("sess-b") is None)
    assert not W._automacao_global_lock


def test_cancelar_na_espera_sai_da_fila_sem_soltar_a_trava_alheia(W):
    marcas, solta_a = [], threading.Event()
    a, b = W._AutomacaoRunner("sess-a"), W._AutomacaoRunner("sess-b")
    a.start_thread(_gen("a", marcas, solta_a), na_fila=True)
    assert _esperar(lambda: "inicio:a" in marcas)
    b.start_thread(_gen("b", marcas, threading.Event()), na_fila=True)
    assert _esperar(lambda: W.posicao_na_fila("sess-b") == 1)
    b.stop()
    assert _esperar(lambda: W.posicao_na_fila("sess-b") is None, 8)
    assert "inicio:b" not in marcas
    assert W._automacao_global_lock.get("sessao") == "sess-a"   # a de A segue valendo
    solta_a.set()
    assert _esperar(lambda: a.done)


def test_fila_respeita_execucao_iniciada_por_outro_caminho(W):
    """v1/v3 usam só a trava global: a fila espera a trava ser liberada."""
    W._automacao_global_lock.update(ts=time.time(), sessao="sessao-v1")
    marcas, solta = [], threading.Event()
    solta.set()
    b = W._AutomacaoRunner("sess-b")
    b.start_thread(_gen("b", marcas, solta), na_fila=True)
    assert _esperar(lambda: any("outro cálculo em execução" in m for m in b.logs))
    assert "inicio:b" not in marcas
    W._automacao_global_lock.clear()
    assert _esperar(lambda: b.done, 10) and "fim:b" in marcas


def test_log_renova_a_trava_de_calculo_longo(W):
    r = W._AutomacaoRunner("sess-a")
    W._automacao_global_lock.update(ts=1.0, sessao="sess-a")
    r._append("linha")
    assert W._automacao_global_lock["ts"] > 1.0
    W._automacao_global_lock.update(ts=1.0, sessao="outra")
    r._append("linha")
    assert W._automacao_global_lock["ts"] == 1.0


def test_endpoint_v2_enfileira():
    src = open("webapp.py", encoding="utf-8").read()
    assert "runner.start_thread(gen, na_fila=True)" in src
