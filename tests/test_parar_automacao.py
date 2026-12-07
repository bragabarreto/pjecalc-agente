"""'Parar' tem de encerrar o bot — não só o registro (07/12/2026).

A execução interrompida seguia viva em outra thread e mexia no mesmo cálculo
junto com a reexecução (caso fictício 0000123-38).
"""
import threading
import time
from types import SimpleNamespace

import pytest


@pytest.fixture
def execucao(tmp_path, monkeypatch):
    import modules.webapp_v2 as W2
    import modules.playwright_v2 as PV

    estado = {"fechado": threading.Event(), "linhas": 0}

    class BotFalso:
        def __init__(self, previa, log_fn=None, sessao_id=None):
            self.log = log_fn

        def __enter__(self):
            return self

        def __exit__(self, *a):
            estado["fechado"].set()

        def run(self):
            for _ in range(2000):
                try:
                    self.log("Fase N — trabalhando")
                except Exception:      # retries do bot não podem engolir a parada
                    pass
                estado["linhas"] += 1
                time.sleep(0.01)
            return None

    previa = SimpleNamespace(
        meta=SimpleNamespace(validacao=SimpleNamespace(completude="OK", campos_faltantes=[], avisos=[])),
        processo=SimpleNamespace(numero_processo="0000123-38.2024.5.07.0001",
                                 reclamante=SimpleNamespace(nome="FICTICIO")),
        verbas_principais=[],
    )
    monkeypatch.setattr(W2, "_load_previa", lambda s: {"x": 1})
    monkeypatch.setattr(W2, "_limpar_cartao_ponto_vazio", lambda d: d)
    monkeypatch.setattr(W2.PreviaCalculoV2, "model_validate", classmethod(lambda cls, d: previa))
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path)
    monkeypatch.setattr(PV, "PlaywrightAutomatorV2", BotFalso)
    return W2, estado


def test_parada_encerra_o_bot_e_fecha_o_navegador(execucao):
    W2, estado = execucao
    sid = "sessao-parar"
    assert W2.solicitar_parada(sid) is False          # nada em execução
    linhas = []
    for linha in W2.executar_v2_como_generator(sid):
        linhas.append(linha)
        if len(linhas) == 8:
            assert W2.solicitar_parada(sid) is True
    assert estado["fechado"].is_set()                 # __exit__ do bot rodou
    assert estado["linhas"] < 2000                    # não foi até o fim
    assert linhas[-2:] == ["⏹ Automação interrompida pelo usuário.", "[FIM DA EXECUÇÃO]"]
    assert sid not in W2._PARADAS
    log = (W2._STORE_DIR / "logs" / f"{sid}_automation.log").read_text(encoding="utf-8")
    assert "interrompida pelo usuário" in log


def test_generator_abandonado_tambem_para_o_bot(execucao):
    W2, estado = execucao
    gen = W2.executar_v2_como_generator("sessao-abandonada")
    for _ in range(6):
        next(gen)
    gen.close()
    assert estado["fechado"].wait(5)


def test_runner_stop_espera_o_bot_sair(execucao, monkeypatch):
    W2, estado = execucao
    import webapp
    sid = "sessao-runner"
    monkeypatch.setattr(webapp._AutomacaoRunner, "_cleanup", lambda self: None)
    runner = webapp._AutomacaoRunner(sid)
    runner.start_thread(W2.executar_v2_como_generator(sid))
    while len(runner.logs) < 8:
        time.sleep(0.01)
    runner.stop()
    assert runner.done and not runner._thread.is_alive()
    assert estado["fechado"].is_set()
    assert runner.logs[-2:] == ["⏹ Automação interrompida pelo usuário.", "[FIM DA EXECUÇÃO]"]
