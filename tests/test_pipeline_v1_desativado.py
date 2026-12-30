"""O caminho antigo de entrada (PDF/DOCX em /processar) e a rota antiga de
execução foram desativados em 30/12/2026, sem apagar o código. O JSON da
prévia continua entrando pela mesma rota."""
import io
import json

import pytest


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_AUTH", "off")
    monkeypatch.delenv("PIPELINE_V1_LIGADO", raising=False)
    import webapp
    import modules.webapp_v2 as W2
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path)
    disparos = []
    monkeypatch.setattr(webapp, "_tarefa_processar_sentenca",
                        lambda **k: disparos.append(k))
    from fastapi.testclient import TestClient
    return TestClient(webapp.app, follow_redirects=False), disparos, webapp


def test_pdf_direto_e_recusado_com_o_caminho_novo(cli):
    c, disparos, _ = cli
    r = c.post("/processar", files={"sentenca": ("sentenca.pdf", io.BytesIO(b"%PDF-1.4 x"), "application/pdf")})
    assert r.status_code == 410
    j = r.json()
    assert j["url"] == "/novo/ia" and "desativado" in j["erro"]
    assert disparos == []          # a extração antiga não foi disparada


def test_docx_e_json_que_nao_e_previa_tambem_sao_recusados(cli):
    c, disparos, _ = cli
    for nome, corpo in (("s.docx", b"PK\x03\x04"), ("x.json", b'{"qualquer": 1}'), ("y.json", b"nao e json")):
        r = c.post("/processar", files={"sentenca": (nome, io.BytesIO(corpo), "application/octet-stream")})
        assert r.status_code == 410, nome
    assert disparos == []


def test_rota_antiga_de_execucao_aponta_a_pagina_do_calculo(cli):
    c, _, _ = cli
    r = c.get("/api/executar/abc-123")
    assert r.status_code == 410 and r.json()["url"] == "/previa/v2/abc-123"


def test_chave_do_ambiente_religa_a_entrada_antiga(cli, monkeypatch):
    c, disparos, _ = cli
    monkeypatch.setenv("PIPELINE_V1_LIGADO", "1")
    r = c.post("/processar", files={"sentenca": ("sentenca.pdf", io.BytesIO(b"%PDF-1.4 x"), "application/pdf")})
    assert r.status_code == 200 and r.json()["status"] == "processando"
    assert len(disparos) == 1
