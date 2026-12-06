"""Fase 3 do conector MCP — autorização pela conta do site e ferramentas."""
import base64
import hashlib
import json
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SENHA = "senha-do-admin-123"
EXT = {"x-forwarded-for": "9.9.9.9"}
RET = "https://assistente.example/callback"
SENTENCA = "SENTENÇA. " + "Condeno a reclamada ao pagamento de horas extras. " * 30


@pytest.fixture
def amb(monkeypatch, tmp_path):
    monkeypatch.setenv("ACESSO_DIR", str(tmp_path))
    monkeypatch.delenv("APP_AUTH", raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://calc.example")
    from infrastructure import database as D
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    D.Base.metadata.create_all(eng)
    monkeypatch.setattr(D.SessionLocal, "kw", {**D.SessionLocal.kw, "bind": eng})
    import modules.acesso as A
    import modules.mcp_server as M
    import modules.webapp_extracao as WE
    A._falhas.clear(); A._dono_cache.clear(); M._codigos.clear()
    A._gravar(SENHA, provisoria=False)
    monkeypatch.setattr(WE, "_STORE_DIR", tmp_path / "ext")
    (tmp_path / "ext").mkdir()
    disparos = []
    monkeypatch.setattr(WE, "_disparar", lambda w, *a: disparos.append((w.__name__, a)))
    app = FastAPI()
    app.add_middleware(A.AcessoMiddleware)
    app.include_router(A.router_acesso)
    app.include_router(M.router_mcp)
    return A, D, M, WE, app, disparos


def _cli(app):
    return TestClient(app, headers=EXT, follow_redirects=False)


def _pkce():
    v = "v" * 50
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def _autorizar(app, navegador):
    """Fluxo completo de um assistente: registro → autorização → token."""
    ia = _cli(app)
    cid = ia.post("/mcp/oauth/register",
                  json={"client_name": "Assistente X", "redirect_uris": [RET]}).json()["client_id"]
    v, desafio = _pkce()
    q = {"response_type": "code", "client_id": cid, "redirect_uri": RET, "state": "s1",
         "code_challenge": desafio, "code_challenge_method": "S256"}
    pag = navegador.get("/mcp/oauth/authorize", params=q)
    assert pag.status_code == 200 and "Assistente X" in pag.text
    r = navegador.post("/mcp/oauth/authorize", data={**q, "decisao": "permitir"})
    assert r.status_code == 303
    volta = parse_qs(urlparse(r.headers["location"]).query)
    assert volta["state"] == ["s1"]
    tk = ia.post("/mcp/oauth/token", data={
        "grant_type": "authorization_code", "code": volta["code"][0],
        "client_id": cid, "redirect_uri": RET, "code_verifier": v})
    assert tk.status_code == 200, tk.text
    return ia, cid, volta["code"][0], tk.json()


def _rpc(ia, token, metodo, params=None, mid=1):
    return ia.post("/mcp", json={"jsonrpc": "2.0", "id": mid, "method": metodo,
                                 "params": params or {}},
                   headers={"authorization": f"Bearer {token}"})


def _chamar(ia, token, nome, **args):
    r = _rpc(ia, token, "tools/call", {"name": nome, "arguments": args}).json()["result"]
    return r["content"][0]["text"], r["isError"]


def test_sem_token_aponta_para_a_autorizacao(amb):
    A, D, M, WE, app, _ = amb
    c = _cli(app)
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r.status_code == 401
    assert "calc.example/.well-known/oauth-protected-resource" in r.headers["www-authenticate"]
    meta = c.get("/.well-known/oauth-authorization-server").json()
    assert meta["authorization_endpoint"] == "https://calc.example/mcp/oauth/authorize"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert c.get("/.well-known/oauth-protected-resource").json()["resource"] == "https://calc.example/mcp"


def test_autorizacao_exige_login_do_site(amb):
    A, D, M, WE, app, _ = amb
    c = _cli(app)
    cid = c.post("/mcp/oauth/register", json={"redirect_uris": [RET]}).json()["client_id"]
    r = c.get("/mcp/oauth/authorize", params={"client_id": cid, "redirect_uri": RET},
              headers={"accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    # retorno não registrado nunca é seguido
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    r = nav.get("/mcp/oauth/authorize", params={"client_id": cid, "redirect_uri": "https://mal.example/x"})
    assert r.status_code == 400
    assert c.post("/mcp/oauth/register", json={"redirect_uris": ["http://mal.example/x"]}).status_code == 400


def test_fluxo_completo_token_e_protocolo(amb):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, cid, codigo, tk = _autorizar(app, nav)
    # código é de uso único; PKCE errado não passa
    again = ia.post("/mcp/oauth/token", data={"grant_type": "authorization_code", "code": codigo,
                                              "client_id": cid, "redirect_uri": RET,
                                              "code_verifier": "v" * 50})
    assert again.status_code == 400
    ini = _rpc(ia, tk["access_token"], "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert ini["protocolVersion"] == "2025-06-18" and "tools" in ini["capabilities"]
    assert "CONFIRMADA PELO USUÁRIO NO SITE" in ini["instructions"]
    assert ia.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                   headers={"authorization": f"Bearer {tk['access_token']}"}).status_code == 202
    nomes = [t["name"] for t in _rpc(ia, tk["access_token"], "tools/list").json()["result"]["tools"]]
    assert "pjecalc_extrair_iniciar" in nomes and "pjecalc_executar" in nomes
    assert not any("confirmar_previa" in n for n in nomes)      # conector não confirma prévia
    # renovação gira o token
    novo = ia.post("/mcp/oauth/token", data={"grant_type": "refresh_token",
                                             "refresh_token": tk["refresh_token"]})
    assert novo.status_code == 200 and novo.json()["access_token"] != tk["access_token"]
    assert ia.post("/mcp/oauth/token", data={"grant_type": "refresh_token",
                                             "refresh_token": tk["refresh_token"]}).status_code == 400


def test_extracao_pelo_conector_e_isolamento_entre_contas(amb):
    A, D, M, WE, app, disparos = amb
    adm = _cli(app); adm.post("/login", data={"senha": SENHA})
    # conta comum
    c = _cli(app)
    c.post("/cadastro", data={"nome": "Servidora", "email": "s@vara.jus.br",
                              "senha": "uma-senha-longa-1", "confirmar": "uma-senha-longa-1"})
    adm.post("/admin/usuarios/1/liberar")
    c.post("/login", data={"usuario": "s@vara.jus.br", "senha": "uma-senha-longa-1"})
    ia_u, _, _, tk_u = _autorizar(app, c)
    ia_a, _, _, tk_a = _autorizar(app, adm)
    tu, ta = tk_u["access_token"], tk_a["access_token"]

    txt, erro = _chamar(ia_u, tu, "pjecalc_extrair_iniciar", texto_sentenca="curto")
    assert erro and "curto" in txt
    txt, erro = _chamar(ia_u, tu, "pjecalc_extrair_iniciar", texto_sentenca=SENTENCA)
    assert not erro and disparos[-1][0] == "_worker_etapa1"
    sid = disparos[-1][1][0]
    assert sid in txt and A.dono_da_sessao(sid) == 1
    assert WE._load_estado(sid)["texto_colado"] == SENTENCA.strip()

    # resumo pronto → estado devolve o resumo; correção e confirmação disparam os workers
    e = WE._load_estado(sid); e.update(fase="resumo_pronto", resumo_md="## Verbas\n- HE 50%")
    WE._save_estado(sid, e)
    txt, erro = _chamar(ia_u, tu, "pjecalc_extrair_estado", sessao=sid)
    assert not erro and "HE 50%" in txt and "resumo_pronto" in txt
    txt, erro = _chamar(ia_u, tu, "pjecalc_extrair_corrigir", sessao=sid, correcoes="o adicional é 60%")
    assert not erro and disparos[-1][0] == "_worker_correcao"
    assert disparos[-1][1][1]["texto"] == "o adicional é 60%"
    e = WE._load_estado(sid); e["fase"] = "resumo_pronto"; WE._save_estado(sid, e)
    txt, erro = _chamar(ia_u, tu, "pjecalc_extrair_confirmar", sessao=sid)
    assert not erro and disparos[-1][0] == "_worker_etapa2"
    e = WE._load_estado(sid); e.update(fase="previa_pronta", url_previa=f"/previa/v2/{sid}")
    WE._save_estado(sid, e)
    txt, _ = _chamar(ia_u, tu, "pjecalc_extrair_estado", sessao=sid)
    assert f"https://calc.example/previa/v2/{sid}" in txt

    # outra conta comum não alcança; administrador alcança; sessão inventada não existe
    c2 = _cli(app)
    c2.post("/cadastro", data={"nome": "Outro", "email": "o@vara.jus.br",
                               "senha": "outra-senha-longa", "confirmar": "outra-senha-longa"})
    adm.post("/admin/usuarios/2/liberar")
    c2.post("/login", data={"usuario": "o@vara.jus.br", "senha": "outra-senha-longa"})
    ia_o, _, _, tk_o = _autorizar(app, c2)
    txt, erro = _chamar(ia_o, tk_o["access_token"], "pjecalc_extrair_estado", sessao=sid)
    assert erro and "não encontrada" in txt
    assert not _chamar(ia_a, ta, "pjecalc_extrair_estado", sessao=sid)[1]
    assert _chamar(ia_u, tu, "pjecalc_extrair_estado", sessao=str(uuid.uuid4()))[1]

    # conta bloqueada perde o conector na hora
    adm.post("/admin/usuarios/1/bloquear")
    assert _rpc(ia_u, tu, "tools/list").status_code == 401


def test_executar_exige_previa_confirmada_no_site(amb, monkeypatch):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    t = tk["access_token"]
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    previa = {"meta": {"confirmada": False}}
    monkeypatch.setattr(M, "_previa", lambda s: previa)
    import sys, types
    falso = types.SimpleNamespace(
        chamadas=[],
        iniciar_execucao_v2=lambda s, rerun=False: falso.chamadas.append((s, rerun))
        or {"situacao": "iniciada", "msg": "Cálculo colocado na fila de execução."})
    monkeypatch.setitem(sys.modules, "webapp", falso)
    txt, erro = _chamar(ia, t, "pjecalc_executar", sessao=sid)
    assert erro and "ainda não foi confirmada" in txt and falso.chamadas == []
    previa["meta"]["confirmada"] = True
    txt, erro = _chamar(ia, t, "pjecalc_executar", sessao=sid)
    assert not erro and "fila" in txt and falso.chamadas == [(sid, False)]


def test_conector_desligado_por_padrao():
    src = open("webapp.py", encoding="utf-8").read()
    assert 'os.environ.get("MCP_ENABLED", "")' in src
    assert "from modules.mcp_server import router_mcp" in src


# ── modo A: a IA do usuário extrai (fase 2 + ferramentas) ────────────────────

def test_modo_a_guia_e_regras_vem_do_prompt(amb, monkeypatch):
    A, D, M, WE, app, _ = amb
    from modules.extraction_v2 import SYSTEM_PROMPT_V2
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    t = tk["access_token"]
    guia, erro = _chamar(ia, t, "pjecalc_guia")
    assert not erro and "verbas_valor" in guia and "ETAPA 1" in guia
    txt, erro = _chamar(ia, t, "pjecalc_regras", tema="verbas_valor")
    assert not erro and txt in SYSTEM_PROMPT_V2 and "SALDO DE SALÁRIO" in txt
    assert _chamar(ia, t, "pjecalc_regras", tema="nao_existe")[1]
    # aprendizado: mesmo bloco que a extração do app usa, selecionado pelo caso
    vistos = []
    monkeypatch.setattr(WE, "_bloco_aprendizado",
                        lambda ctx=None, registrar_aplicacao=True: vistos.append(ctx) or "REGRA-APRENDIDA")
    txt, erro = _chamar(ia, t, "pjecalc_regras", tema="aprendizado", verbas_do_caso="horas extras 50%")
    assert not erro and txt == "REGRA-APRENDIDA" and vistos == ["horas extras 50%"]
    assert _chamar(ia, t, "pjecalc_regras", tema="aprendizado")[1]


def test_modo_a_validar_explica_o_erro_e_nao_grava(amb):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    ruim = {"processo": {}, "parametros_calculo": {}, "verbas_principais": [{
        "id": "v01", "nome_sentenca": "horas extras", "nome_pjecalc": "HORAS EXTRAS 50%",
        "estrategia_preenchimento": "expresso_direto", "parametros": {}}]}
    txt, erro = _chamar(ia, tk["access_token"], "pjecalc_validar", dados=ruim)
    assert erro and "Dados do processo" in txt and "obrigatória ausente" in txt
    assert "pydantic" not in txt.lower() and "Traceback" not in txt
    txt, erro = _chamar(ia, tk["access_token"], "pjecalc_criar_previa", dados=ruim)
    assert erro
    db = D.SessionLocal()
    assert db.query(D.SessaoDono).count() == 0      # nada foi criado
    db.close()


def test_modo_a_criar_previa_grava_com_dono_e_devolve_o_link(amb, monkeypatch):
    A, D, M, WE, app, _ = amb
    import types
    import modules.webapp_v2 as W2
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    previa = types.SimpleNamespace(
        meta=types.SimpleNamespace(validacao=types.SimpleNamespace(
            completude="OK", campos_faltantes=[], avisos=["conferir período"])),
        model_dump=lambda: {"processo": {"numero_processo": "0000001-00.2026.5.07.0003"}})
    monkeypatch.setattr(M, "_normalizar_e_validar", lambda args: previa)
    gravados = []
    monkeypatch.setattr(W2, "_save_previa", lambda sid, d: gravados.append(("previa", sid)))
    monkeypatch.setattr(W2, "salvar_previa_original", lambda sid, d: gravados.append(("original", sid)))
    monkeypatch.setattr(W2, "registrar_calculo_db",
                        lambda sid, d, status="x": gravados.append((status, sid)))
    txt, erro = _chamar(ia, tk["access_token"], "pjecalc_validar", dados={})
    assert not erro and "nada foi gravado" in txt and gravados == []
    txt, erro = _chamar(ia, tk["access_token"], "pjecalc_criar_previa", dados={})
    assert not erro and "conferir período" in txt
    sid = gravados[0][1]
    assert [g[0] for g in gravados] == ["previa", "original", "previa_gerada"]
    assert f"https://calc.example/previa/v2/{sid}" in txt and A.dono_da_sessao(sid) == 0


# ── envio de arquivos por link pessoal ───────────────────────────────────────

def _link_envio(txt):
    import re
    codigo = re.search(r"envio: (\S+)", txt).group(1)
    return codigo, f"/mcp/envio/{codigo}"


def test_envio_de_arquivos_chega_a_extracao(amb):
    A, D, M, WE, app, disparos = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    t = tk["access_token"]
    txt, erro = _chamar(ia, t, "pjecalc_enviar_arquivo")
    assert not erro and "https://calc.example/mcp/envio/" in txt
    codigo, url = _link_envio(txt)
    # antes de o usuário enviar: erro explicado, envio preservado
    txt, erro = _chamar(ia, t, "pjecalc_extrair_iniciar", envio=codigo)
    assert erro and "Nenhum arquivo" in txt
    # o link abre SEM login (o código é a credencial) e recebe os arquivos
    anon = _cli(app)
    assert anon.get(url).status_code == 200
    r = anon.post(url, files=[("arquivo_sentenca", ("sentenca.pdf", b"%PDF-1.4 x", "application/pdf")),
                              ("documentos", ("holerite.txt", b"salario 2000", "text/plain"))],
                  data={"contexto": "contracheques"})
    assert r.status_code == 200 and "sentenca.pdf" in r.text and "holerite.txt" in r.text
    txt, erro = _chamar(ia, t, "pjecalc_extrair_iniciar", envio=codigo)
    assert not erro and "2 arquivo(s)" in txt
    import re
    sid = re.search(r"sessao: (\S+)", txt).group(1)
    e = WE._load_estado(sid)
    assert [m["contexto"] for m in e["arquivos"]] == ["sentença/decisão principal", "contracheques"]
    from pathlib import Path
    assert all(Path(m["caminho"]).exists() and sid in m["caminho"] for m in e["arquivos"])
    assert disparos[-1] == ("_worker_etapa1", (sid,))
    # uso único: o link e o código deixam de valer
    assert anon.get(url).status_code == 404
    assert _chamar(ia, t, "pjecalc_extrair_iniciar", envio=codigo)[1]
    # documento novo numa correção, sem texto
    e["fase"] = "resumo_pronto"; WE._save_estado(sid, e)
    codigo2, url2 = _link_envio(_chamar(ia, t, "pjecalc_enviar_arquivo")[0])
    anon.post(url2, files=[("documentos", ("trct.txt", b"trct", "text/plain"))])
    txt, erro = _chamar(ia, t, "pjecalc_extrair_corrigir", sessao=sid, envio=codigo2)
    assert not erro
    nome, (s2, turno) = disparos[-1]
    assert nome == "_worker_correcao" and s2 == sid
    assert turno["arquivos"][0]["nome"] == "trct.txt" and "Anexei 1 documento" in turno["texto"]


def test_envio_vencido_ou_de_outra_conta_nao_vale(amb):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    t = tk["access_token"]
    anon = _cli(app)
    assert anon.get("/mcp/envio/" + "x" * 43).status_code == 404
    assert anon.get("/mcp/envio/..%2F..%2Fetc").status_code == 404
    codigo, url = _link_envio(_chamar(ia, t, "pjecalc_enviar_arquivo")[0])
    anon.post(url, files=[("documentos", ("a.txt", b"a", "text/plain"))])
    e = M._envio_ler(codigo)
    # de outra conta
    M._envio_gravar(codigo, {**e, "usuario_id": 99})
    assert _chamar(ia, t, "pjecalc_extrair_iniciar", envio=codigo)[1]
    # vencido
    M._envio_gravar(codigo, {**e, "expira_ts": 1})
    assert anon.get(url).status_code == 404
    assert anon.post(url, files=[("documentos", ("b.txt", b"b", "text/plain"))]).status_code == 404
    assert _chamar(ia, t, "pjecalc_extrair_iniciar", envio=codigo)[1]
    # texto curto sem envio continua recusado
    assert _chamar(ia, t, "pjecalc_extrair_iniciar", texto_sentenca="curto")[1]
