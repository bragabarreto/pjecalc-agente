"""Três perdas silenciosas corrigidas em 22/12/2026: anexo recusado ou cortado
sem aviso, prazo do aviso prévio calculado fora da prévia e recolhimentos do
FGTS que sumiam quando já havia saldo."""
import copy
import importlib.util
import os
from pathlib import Path

import pytest

os.environ.setdefault("EXTRACAO_IA_DIR", "/tmp/pjecalc_test_extracao_ia")

import modules.webapp_extracao as wx
from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json

RAIZ = Path(__file__).resolve().parent.parent


def _schema():
    sp = importlib.util.spec_from_file_location("schema_v2_anx", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


# ── anexos ───────────────────────────────────────────────────────────────────
@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    chamados = []
    monkeypatch.setattr(wx, "_disparar", lambda fn, *a: chamados.append(fn.__name__))
    app = FastAPI()
    app.include_router(wx.router_extracao)
    c = TestClient(app)
    c.chamados = chamados
    return c


def test_arquivo_grande_interrompe_o_envio_e_diz_qual(client, monkeypatch):
    monkeypatch.setattr(wx, "_MAX_FILE_BYTES", 1024 * 1024)
    grande = b"x" * (1024 * 1024 + 1)
    r = client.post("/processar/ia", data={"texto_sentenca": "SENTENÇA"},
                    files={"doc_arquivo_0": ("cartoes.pdf", grande, "application/pdf")})
    assert r.status_code == 400
    assert "cartoes.pdf" in r.json()["erro"] and "1 MB" in r.json()["erro"]
    r = client.post("/processar/ia", data={"doc_texto_0": "outro documento"},
                    files={"arquivo_sentenca": ("sentenca.pdf", grande, "application/pdf")})
    assert r.status_code == 400 and "sentenca.pdf" in r.json()["erro"]
    assert "_worker_etapa1" not in client.chamados


def test_correcao_com_arquivo_recusado_nao_altera_a_sessao(client):
    sid = "teste-anexo-recusado"
    wx._sessao_dir(sid)
    estado = {"fase": "resumo_pronto", "arquivos": [], "conversa": [],
              "correcao_pendente": {"arquivos": [{"nome": "a.txt"}]}}
    wx._save_estado(sid, copy.deepcopy(estado))
    r = client.post(f"/api/ia/{sid}/corrigir", data={"correcoes": "x"},
                    files={"doc_arquivo_0": ("vazio.pdf", b"", "application/pdf")})
    assert r.status_code == 400 and "vazio.pdf" in r.json()["erro"]
    assert wx._load_estado(sid) == estado


def test_sentenca_longa_em_docx_chega_com_o_dispositivo(tmp_path):
    from docx import Document
    d = Document()
    for _ in range(120):
        d.add_paragraph("fundamentação " * 60)
    d.add_paragraph("DISPOSITIVO: condeno a reclamada.")
    f = tmp_path / "sentenca.docx"
    d.save(str(f))
    texto = wx._arquivo_para_bloco({"caminho": str(f), "tipo": "arquivo", "nome": f.name})[0]["text"]
    assert len(texto) > 90_000
    assert texto.endswith("DISPOSITIVO: condeno a reclamada.")


def test_corte_de_documento_e_dito_a_ia(tmp_path):
    f = tmp_path / "autos.txt"
    f.write_text("a" * (wx._MAX_CHARS_DOC + 7), encoding="utf-8")
    texto = wx._arquivo_para_bloco({"caminho": str(f), "tipo": "arquivo", "nome": f.name})[0]["text"]
    assert "DOCUMENTO CORTADO: faltam 7 caracteres" in texto

    from openpyxl import Workbook
    wb = Workbook()
    for i in range(12):
        wb.active.append([i])
    x = tmp_path / "ponto.xlsx"
    wb.save(str(x))
    assert "PLANILHA CORTADA" in wx._xlsx_para_markdown(x, max_linhas=10)
    assert "CORTADA" not in wx._xlsx_para_markdown(x)


# ── prévia ───────────────────────────────────────────────────────────────────
def _previa(pc=None, fgts=None):
    return {
        "processo": {"numero_processo": "0000123-45.2026.5.07.0003", "valor_da_causa_brl": 50000.0,
                     "data_autuacao": "20/11/2026",
                     "reclamante": {"nome": "FULANA DE TAL", "doc_fiscal": {"tipo": "CPF", "numero": ""}},
                     "reclamado": {"nome": "EMPRESA FICTICIA LTDA", "doc_fiscal": {"tipo": "CNPJ", "numero": ""}}},
        "parametros_calculo": {
            "estado_uf": "CE", "municipio": "FORTALEZA",
            "data_admissao": "10/03/2020", "data_demissao": "10/03/2026",
            "data_ajuizamento": "20/11/2026", "data_inicio_calculo": "20/11/2021",
            "data_termino_calculo": "10/05/2026", "valor_maior_remuneracao_brl": 2010.0,
            "valor_ultima_remuneracao_brl": 2010.0, "apuracao_aviso_previo": "APURACAO_INFORMADA",
            **(pc or {})},
        "historico_salarial": [], "verbas_principais": [],
        "fgts": {"tipo_verba": "PAGAR", "multa": {"ativa": True, "tipo_valor": "CALCULADA",
                                                  "percentual": "QUARENTA_POR_CENTO"}, **(fgts or {})},
    }


def _pendencias(previa):
    p = _schema().PreviaCalculoV2.model_validate(previa)
    return "\n".join(p.meta.validacao.campos_faltantes)


@pytest.mark.parametrize("adm,dem,dias", [
    ("10/03/2020", "10/03/2026", 48),   # 6 anos exatos
    ("10/03/2020", "09/03/2026", 45),   # um dia antes de completar o 6º
    ("10/03/2025", "10/03/2026", 33),   # 1 ano exato (365 dias)
    ("01/09/2025", "10/03/2026", 30),
    ("10/03/1990", "10/03/2026", 90),   # teto
    ("10/03/2000", "12/10/2011", 30),   # antes da Lei 12.506
])
def test_prazo_do_aviso_aparece_na_previa(adm, dem, dias):
    n = normalize_v2_json(_previa({"data_admissao": adm, "data_demissao": dem}))
    assert n["parametros_calculo"]["prazo_aviso_previo_dias"] == dias


def test_prazo_do_aviso_informado_prevalece_e_ausencia_e_pendencia():
    n = normalize_v2_json(_previa({"prazo_aviso_previo_dias": 60}))
    assert n["parametros_calculo"]["prazo_aviso_previo_dias"] == 60
    assert "quantidade de dias" not in _pendencias(n)
    assert "quantidade de dias" in _pendencias(_previa())
    n = normalize_v2_json(_previa({"apuracao_aviso_previo": "APURACAO_CALCULADA"}))
    assert not n["parametros_calculo"].get("prazo_aviso_previo_dias")
    assert "quantidade de dias" not in _pendencias(n)


def test_prazo_do_aviso_no_prompt_na_tela_e_no_bot():
    assert "prazo_aviso_previo_dias" in SYSTEM_PROMPT_V2_EXTERNAL
    html = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert 'data-campo="parametros_calculo.prazo_aviso_previo_dias"' in html
    bot = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    assert "anos_completos" not in bot  # a conta é do normalizer, antes da prévia


REC = [{"tipo": "DEPOSITO_REGULAR", "competencia_inicio": "01/2025", "competencia_fim": "03/2025",
        "valor_total_depositado_brl": 480.0}]


def test_recolhimentos_viram_saldo_uma_unica_vez():
    n = normalize_v2_json(_previa(fgts={"recolhimentos_existentes": copy.deepcopy(REC)}))
    esperado = [{"data": "10/03/2026", "valor_brl": 480.0}]
    assert n["fgts"]["saldos_a_deduzir"] == esperado and n["fgts"]["deduzir_do_fgts"] is True
    assert n["fgts"]["recolhimentos_existentes"] == []
    assert normalize_v2_json(n)["fgts"]["saldos_a_deduzir"] == esperado  # idempotente


def test_recolhimentos_iguais_ao_saldo_saem_e_diferentes_viram_pendencia():
    saldo = {"saldos_a_deduzir": [{"data": "10/03/2026", "valor_brl": 480.0}], "deduzir_do_fgts": True}
    n = normalize_v2_json(_previa(fgts={**saldo, "recolhimentos_existentes": copy.deepcopy(REC)}))
    assert n["fgts"]["recolhimentos_existentes"] == []
    assert "recolhimentos" not in _pendencias(n)

    saldo["saldos_a_deduzir"][0]["valor_brl"] = 2000.0
    n = normalize_v2_json(_previa(fgts={**saldo, "recolhimentos_existentes": copy.deepcopy(REC)}))
    assert len(n["fgts"]["recolhimentos_existentes"]) == 1
    assert "recolhimentos (R$ 480,00) além do Saldo" in _pendencias(n)
