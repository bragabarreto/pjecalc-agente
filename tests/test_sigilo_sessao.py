"""Marca de sigilo da sessão de cálculo (fase 3): nasce antes da primeira gravação e só sobe."""
import re

import pytest

from modules import sigilo_sessao as S
from tests.test_partes_pje import NUM, PARTES, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401

SENTENCA = "SENTENÇA. " + "Condeno a reclamada ao pagamento de horas extras e reflexos. " * 20


@pytest.fixture(autouse=True)
def _limpa():
    S._cache.clear()
    yield
    S._cache.clear()


def _sid(txt):
    return re.search(r"sessao: ([0-9a-f-]{36})", txt)[1]


def test_so_sobe_e_recusa_valor_estranho(cen):
    assert S.nivel(cen.sid) == ""
    assert S.marcar(cen.sid, "documento", "t") == "documento"
    assert S.marcar(cen.sid, "segredo", "t") == "segredo"
    assert S.marcar(cen.sid, "documento", "t") == "segredo"      # não desce
    assert S.marcar(cen.sid, "", "t") == "segredo"               # ausência não apaga
    S._cache.clear()
    assert S.nivel(cen.sid) == "segredo"                          # está no banco, não só na memória
    with pytest.raises(ValueError):
        S.valida("publico")


def test_extracao_marca_antes_de_gravar(cen, monkeypatch):
    from modules import webapp_extracao as WE
    visto = {}
    monkeypatch.setattr(WE, "_disparar", lambda *a, **k: None)
    real = WE._save_estado
    monkeypatch.setattr(WE, "_save_estado", lambda sid, e: (visto.setdefault("n", S.nivel(sid)), real(sid, e))[1])
    txt, erro = cen.usa("pjecalc_extrair_iniciar", texto_sentenca=SENTENCA, sigilo="segredo")
    assert not erro, txt
    assert visto["n"] == "segredo"                 # a marca já existia na primeira gravação
    assert S.nivel(_sid(txt)) == "segredo" and "SIGILO: processo em segredo" in txt
    txt, erro = cen.usa("pjecalc_extrair_iniciar", texto_sentenca=SENTENCA)
    assert not erro and S.nivel(_sid(txt)) == "" and "SIGILO" not in txt
    txt, erro = cen.usa("pjecalc_extrair_iniciar", texto_sentenca=SENTENCA, sigilo="reservado")
    assert erro and "segredo" in txt


def test_marca_do_link_de_envio_acompanha_os_arquivos(cen, monkeypatch):
    txt, erro = cen.usa("pjecalc_enviar_arquivo", sigilo="documento")
    assert not erro, txt
    codigo = re.search(r"/mcp/envio/(\S+)", txt)[1]
    assert cen.M._envio_ler(codigo)["sigilo"] == "documento"
    assert cen.M._sigilo_do_envio({"envio": codigo}) == "documento"
    assert cen.M._sigilo_do_envio({}) == ""


def test_conector_do_pje_marca_pelo_bilhete(cen):
    r = cen.manda(cen.bilhete())
    assert r.status_code == 200 and r.json()["sigilo"] == "" and S.nivel(cen.sid) == ""
    r = cen.anon.post(f"/mcp/partes/{cen.bilhete(reabrir=True)}", json={"numero": NUM, "partes": PARTES, "sigilo": "segredo"})
    assert r.status_code == 200, r.text
    assert r.json()["sigilo"] == "segredo" and S.nivel(cen.sid) == "segredo"
    r = cen.anon.post(f"/mcp/partes/{cen.bilhete(reabrir=True)}", json={"numero": NUM, "partes": PARTES, "sigilo": "qualquer"})
    assert r.status_code == 400 and S.nivel(cen.sid) == "segredo"
