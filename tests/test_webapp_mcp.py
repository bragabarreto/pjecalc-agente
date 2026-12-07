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
    import modules.webapp_v2 as W2
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path / "previas")
    (tmp_path / "previas").mkdir()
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
    assert "CONFIRMADA PELO USUÁRIO" in ini["instructions"] and "Nunca confirme por iniciativa própria" in ini["instructions"]
    assert ia.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                   headers={"authorization": f"Bearer {tk['access_token']}"}).status_code == 202
    nomes = [t["name"] for t in _rpc(ia, tk["access_token"], "tools/list").json()["result"]["tools"]]
    assert "pjecalc_extrair_iniciar" in nomes and "pjecalc_executar" in nomes
    assert "pjecalc_confirmar_previa" in nomes      # só a pedido expresso do usuário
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


# ── conferência da prévia contra a sentença ──────────────────────────────────

def test_conferir_previa_devolve_previa_sentenca_e_roteiro(amb, monkeypatch):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    t = tk["access_token"]
    sid = "11111111-2222-3333-4444-555555555555"
    A.registrar_dono(sid, 0)
    gravada = {"meta": {"confirmada": False}, "processo": {"numero_processo": "0000001-00", "x": None},
               "verbas_principais": [{"nome_pjecalc": "AVISO PRÉVIO", "comentarios": ""}], "faltas": []}
    monkeypatch.setattr(M, "_previa", lambda s: gravada if s == sid else None)
    WE._sessao_dir(sid)
    WE._save_estado(sid, {"fase": "previa_pronta", "texto_colado": "CONDENO ao aviso prévio de 60 dias.",
                          "arquivos": [{"nome": "holerite.pdf", "contexto": "contracheques", "caminho": "/x"}],
                          "conversa": [{"role": "user", "texto_original": "o salário era 2.000"},
                                       {"role": "user", "texto_original": "explique", "auto": True},
                                       {"role": "user", "texto_original": "confirmar"}]})
    txt, erro = _chamar(ia, t, "pjecalc_conferir_previa", sessao=sid)
    assert not erro
    assert "DIVERGÊNCIA" in txt and "ainda não confirmada" in txt
    assert "CONDENO ao aviso prévio de 60 dias." in txt
    assert "- o salário era 2.000" in txt and "- explique" not in txt and "- confirmar" not in txt
    assert "holerite.pdf" in txt
    assert '"nome_pjecalc":"AVISO PRÉVIO"' in txt
    assert '"x"' not in txt and "comentarios" not in txt and '"faltas"' not in txt   # vazios omitidos
    assert gravada["processo"]["x"] is None                                        # só leitura
    # sem texto guardado: orienta a usar a sentença da conversa
    sid2 = "22222222-2222-3333-4444-555555555555"
    A.registrar_dono(sid2, 0)
    monkeypatch.setattr(M, "_previa", lambda s: gravada)
    txt, erro = _chamar(ia, t, "pjecalc_conferir_previa", sessao=sid2)
    assert not erro and "não tem o texto desta sentença" in txt
    monkeypatch.setattr(M, "_previa", lambda s: gravada if s == sid else None)
    # sessão de outra conta / sem prévia
    assert _chamar(ia, t, "pjecalc_conferir_previa", sessao="99999999-2222-3333-4444-555555555555")[1]


# ── alteração da prévia pela IA do usuário ───────────────────────────────────

def _amb_alterar(amb, monkeypatch, previa):
    """Prévia em memória + validação simulada (devolve o que recebeu)."""
    import types
    A, D, M, WE, app, _ = amb
    import modules.webapp_v2 as W2
    import webapp
    sid = "11111111-2222-3333-4444-555555555555"
    A.registrar_dono(sid, 0)
    loja = {sid: previa}
    monkeypatch.setattr(M, "_previa", lambda s: loja.get(s))
    monkeypatch.setattr(W2, "_save_previa", lambda s, d: loja.__setitem__(s, d))
    monkeypatch.setattr(webapp, "_automacao_runners", {})

    def validar(args):
        d = args["dados"]
        if d.get("invalida"):
            raise M.ErroFerramenta("A verba «X» está sem período.")
        return types.SimpleNamespace(
            meta=types.SimpleNamespace(validacao=types.SimpleNamespace(
                completude="OK", campos_faltantes=[], avisos=[])),
            model_dump=lambda: d)
    monkeypatch.setattr(M, "_normalizar_e_validar", validar)
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    return ia, tk["access_token"], sid, loja, webapp


def test_alterar_previa_altera_acrescenta_remove_e_nao_confirma(amb, monkeypatch):
    previa = {"meta": {"confirmada": False},
              "parametros_calculo": {"data_demissao": "01/01/2026"},
              "verbas_principais": [{"nome_pjecalc": "A", "parametros": {"periodo_inicio": "01/01/2020"}},
                                    {"nome_pjecalc": "B"}],
              "fgts": None}
    ia, t, sid, loja, _ = _amb_alterar(amb, monkeypatch, previa)
    txt, erro = _chamar(ia, t, "pjecalc_alterar_previa", sessao=sid, alteracoes=[
        {"caminho": "verbas_principais[0].parametros.periodo_inicio", "valor": "01/06/2021"},
        {"caminho": "verbas_principais[+]", "valor": {"nome_pjecalc": "C"}},
        {"caminho": "verbas_principais[1]", "remover": True},
        {"caminho": "fgts.multa.ativa", "valor": True},
        {"caminho": "parametros_calculo.data_demissao", "remover": True}])
    assert not erro, txt
    g = loja[sid]
    assert g["verbas_principais"][0]["parametros"]["periodo_inicio"] == "01/06/2021"
    assert [v["nome_pjecalc"] for v in g["verbas_principais"]] == ["A", "C"]
    assert g["fgts"] == {"multa": {"ativa": True}} and g["parametros_calculo"]["data_demissao"] is None
    assert g["meta"]["confirmada"] is False
    assert "01/01/2020 → 01/06/2021" in txt and "NÃO confirmada" in txt
    assert previa["verbas_principais"][0]["parametros"]["periodo_inicio"] == "01/01/2020"  # original intacto


def test_alterar_previa_tudo_ou_nada_e_protecoes(amb, monkeypatch):
    previa = {"meta": {"confirmada": False}, "verbas_principais": [{"nome_pjecalc": "A"}]}
    ia, t, sid, loja, webapp = _amb_alterar(amb, monkeypatch, previa)
    alt = lambda **k: _chamar(ia, t, "pjecalc_alterar_previa", sessao=sid, **k)
    # caminho inexistente na 2ª alteração: a 1ª também não é gravada
    txt, erro = alt(alteracoes=[{"caminho": "verbas_principais[0].nome_pjecalc", "valor": "Z"},
                                {"caminho": "verbas_principais[7].nome_pjecalc", "valor": "Y"}])
    assert erro and "[7]" in txt and loja[sid] is previa
    # validação do sistema recusa: nada gravado, erro em linguagem natural
    txt, erro = alt(alteracoes=[{"caminho": "invalida", "valor": True}])
    assert erro and "Nada foi gravado" in txt and "sem período" in txt and loja[sid] is previa
    # meta (confirmação) não é alterável
    txt, erro = alt(alteracoes=[{"caminho": "meta.confirmada", "valor": True}])
    assert erro and loja[sid] is previa
    assert alt(alteracoes=[])[1] and alt(alteracoes=[{"caminho": "a..b[", "valor": 1}])[1]
    # prévia já confirmada: exige reabrir, e a confirmação é desfeita
    loja[sid] = {"meta": {"confirmada": True}, "verbas_principais": [{"nome_pjecalc": "A"}]}
    um = [{"caminho": "verbas_principais[0].nome_pjecalc", "valor": "Z"}]
    txt, erro = alt(alteracoes=um)
    assert erro and "reabrir=true" in txt and loja[sid]["meta"]["confirmada"] is True
    txt, erro = alt(alteracoes=um, reabrir=True)
    assert not erro and "DESFEITA" in txt
    assert loja[sid]["meta"]["confirmada"] is False and loja[sid]["verbas_principais"][0]["nome_pjecalc"] == "Z"
    # depois de alterada, não executa sem nova confirmação
    assert _chamar(ia, t, "pjecalc_executar", sessao=sid)[1]
    # em execução: não altera
    import types
    webapp._automacao_runners[sid] = types.SimpleNamespace(done=False)
    txt, erro = alt(alteracoes=um)
    assert erro and "execução" in txt


def test_confirmacao_e_execucao_normalizam_com_o_texto_da_sentenca(amb, monkeypatch, tmp_path):
    """0001484-16: a prévia nasce com o texto da sentença; confirmar/executar
    re-normalizavam SEM ele e desfaziam o FGTS do histórico em silêncio."""
    import inspect
    A, D, M, WE, app, _ = amb
    import modules.webapp_v2 as W2
    sid = "11111111-2222-3333-4444-555555555555"
    assert W2.texto_sentenca_da_sessao(sid) is None
    WE._sessao_dir(sid)
    WE._save_estado(sid, {"fase": "previa_pronta", "texto_colado": "CONDENO ao FGTS do contrato.",
                          "arquivos": [], "conversa": []})
    assert W2.texto_sentenca_da_sessao(sid) == "CONDENO ao FGTS do contrato."
    # a extração expira: o texto continua disponível junto da prévia
    import shutil
    shutil.rmtree(WE._STORE_DIR / sid)
    assert W2.texto_sentenca_da_sessao(sid) == "CONDENO ao FGTS do contrato."
    for fn in (W2.confirmar_previa_dados, W2.executar_v2_como_generator):
        assert "sentenca_texto=texto_sentenca_da_sessao(sessao_id)" in inspect.getsource(fn)


def test_confirmar_previa_so_a_pedido_do_usuario(amb, monkeypatch):
    from fastapi import HTTPException
    import modules.webapp_v2 as W2
    previa = {"meta": {"confirmada": False}, "verbas_principais": [{"nome_pjecalc": "A"}]}
    ia, t, sid, loja, webapp = _amb_alterar(amb, monkeypatch, previa)
    chamadas = []

    def confirmar(s, payload):
        chamadas.append(s)
        if payload.get("invalida"):
            raise HTTPException(status_code=422, detail={"humanizado": "A verba «A» está sem período."})
        loja[s] = {**payload, "meta": {"confirmada": True}}
        return {"status": "confirmada"}
    monkeypatch.setattr(W2, "confirmar_previa_dados", confirmar)
    conf = lambda **k: _chamar(ia, t, "pjecalc_confirmar_previa", sessao=sid, **k)
    # sem o pedido expresso do usuário: recusa e nada muda
    for k in ({}, {"usuario_pediu": False}, {"usuario_pediu": "sim"}):
        txt, erro = conf(**k)
        assert erro and "usuario_pediu=true" in txt
    assert not chamadas and loja[sid] is previa
    # prévia recusada pela validação: erro em linguagem natural, segue não confirmada
    loja[sid] = {"meta": {"confirmada": False}, "invalida": True}
    txt, erro = conf(usuario_pediu=True)
    assert erro and "NÃO foi confirmada" in txt and "sem período" in txt
    assert loja[sid]["meta"]["confirmada"] is False
    # a pedido: confirma pelo MESMO caminho do site e não inicia a automação
    loja[sid] = previa
    txt, erro = conf(usuario_pediu=True)
    assert not erro and "ainda NÃO começou" in txt and loja[sid]["meta"]["confirmada"] is True
    assert previa["meta"]["confirmada"] is False        # a prévia lida não é mutada
    n = len(chamadas)
    txt, erro = conf(usuario_pediu=True)                # já confirmada: não repete
    assert not erro and "já está confirmada" in txt and len(chamadas) == n
    # sessão de outra conta / em execução
    assert _chamar(ia, t, "pjecalc_confirmar_previa", sessao="99999999-2222-3333-4444-555555555555",
                   usuario_pediu=True)[1]


def test_saldo_fgts_sem_deducao_so_quando_a_base_da_multa_usa_o_saldo():
    from modules.json_normalizer import _norm_fgts
    s = [{"data": "30/11/2026", "valor_brl": 100.0}]
    assert _norm_fgts({"saldos_a_deduzir": s, "deduzir_do_fgts": False,
                       "incidencia": "SOBRE_O_TOTAL_DEVIDO"})["deduzir_do_fgts"] is True
    assert _norm_fgts({"saldos_a_deduzir": s, "deduzir_do_fgts": False,
                       "incidencia": "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO"})["deduzir_do_fgts"] is False
    assert _norm_fgts({"saldos_a_deduzir": [], "deduzir_do_fgts": False})["deduzir_do_fgts"] is False


def test_pagina_do_conector_skill_e_instrucoes(amb):
    import io, zipfile
    A, D, M, WE, app, _ = amb
    anon = _cli(app)
    assert anon.get("/conector", follow_redirects=False).status_code in (302, 303, 307, 401)  # exige login
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    pag = nav.get("/conector")
    assert pag.status_code == 200 and "/mcp</code>" in pag.text and "skill.zip" in pag.text
    z = zipfile.ZipFile(io.BytesIO(nav.get("/conector/skill.zip").content))
    assert z.namelist() == ["liquidacao-pjecalc/SKILL.md"]
    skill = z.read("liquidacao-pjecalc/SKILL.md").decode()
    assert skill.startswith("---\nname: liquidacao-pjecalc\n") and "description:" in skill
    txt = nav.get("/conector/instrucoes.txt").text
    assert "name: liquidacao-pjecalc" not in txt and "Três regras que não cedem" in txt
    # a skill só cita ferramentas que o conector tem
    import re
    citadas = set(re.findall(r"pjecalc_[a-z_]+", skill)) - {"pjecalc_"}
    assert citadas and citadas <= set(M._EXEC), citadas - set(M._EXEC)
    for regra in ("pjecalc_conferir_previa", "pjecalc_confirmar_previa", "só o que o usuário aprovou"):
        assert regra in skill


def test_link_assinado_baixa_pjc_e_pdf_sem_login_e_vence(amb, monkeypatch, tmp_path):
    """O conector entrega .PJC e PDF por link assinado: um clique, sem login do
    site; assinatura adulterada, tipo trocado ou link vencido não abrem."""
    A, D, M, WE, app, _ = amb
    sid = str(uuid.uuid4())
    arqs = {"pjc": tmp_path / "CALC.PJC", "pdf": tmp_path / "CALC.pdf"}
    arqs["pjc"].write_bytes(b"PK zip"); arqs["pdf"].write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(M, "_arquivo_da_sessao", lambda s, t: arqs[t] if s == sid else None)
    c = _cli(app)  # sem cookie de login
    for tipo, ctype in (("pjc", "application/zip"), ("pdf", "application/pdf")):
        url = M.link_arquivo("https://calc.example", sid, tipo)
        caminho = url.replace("https://calc.example", "")
        r = c.get(caminho)
        assert r.status_code == 200 and r.headers["content-type"].startswith(ctype)
        assert r.content == arqs[tipo].read_bytes()
        assert c.get(caminho[:-1] + ("0" if caminho[-1] != "0" else "1")).status_code == 404
    # assinatura de um tipo não serve para o outro
    url_pjc = M.link_arquivo("", sid, "pjc")
    assert c.get(url_pjc.replace("/pjc/", "/pdf/")).status_code == 404
    # vencido
    velho = M.link_arquivo("", sid, "pjc", agora=0)
    assert c.get(velho).status_code == 404
    # as demais rotas continuam exigindo login
    assert c.get(f"/download/{sid}/pjc").status_code == 401
