"""Conector MCP do pjecalc-agente — fase 3 do projeto (06/12/2026).

Permite conduzir a liquidação de dentro de um assistente (Claude, ChatGPT,
Gemini, Grok…) usando a MESMA conta do site. O conector é só um cliente do
app: chama as mesmas funções das telas; nenhuma lógica de cálculo vive aqui.

Ligado apenas com `MCP_ENABLED=1` (webapp.py). Três partes:

1. AUTORIZAÇÃO (OAuth 2.1 com PKCE e registro dinâmico de cliente): o
   assistente se registra, abre no navegador `/mcp/oauth/authorize` — que
   exige o login do site — e a pessoa autoriza. O token fica amarrado à conta.
2. PROTOCOLO: `POST /mcp` com JSON-RPC (initialize, tools/list, tools/call),
   respostas em JSON simples, sem estado de sessão — o subconjunto do
   transporte HTTP do MCP que todos os clientes aceitam.
3. FERRAMENTAS — modo em que o APP extrai (a sentença é enviada e a IA do app
   faz o resumo e a prévia). A prévia continua sendo revisada e confirmada
   por uma pessoa, no site: o conector NÃO confirma prévia.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import time
import uuid
from datetime import datetime, timedelta
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

logger = logging.getLogger(__name__)

router_mcp = APIRouter()

VERSOES = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_TTL_ACESSO = timedelta(hours=1)
_TTL_RENOVACAO = timedelta(days=30)
_codigos: dict[str, dict] = {}        # código de autorização → dados (5 min, memória)


# ── utilidades ───────────────────────────────────────────────────────────────

def _base(request: Request) -> str:
    fixo = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    if fixo:
        return fixo
    h = request.headers
    proto = (h.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (h.get("x-forwarded-host") or h.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def _db():
    from infrastructure.database import SessionLocal
    return SessionLocal()


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _emitir(db, usuario_id: int, client_id: str) -> dict:
    from infrastructure.database import McpToken
    acesso, renov = secrets.token_urlsafe(40), secrets.token_urlsafe(40)
    agora = datetime.utcnow()
    db.add(McpToken(hash=_h(acesso), tipo="acesso", usuario_id=usuario_id,
                    client_id=client_id, expira_em=agora + _TTL_ACESSO))
    db.add(McpToken(hash=_h(renov), tipo="renovacao", usuario_id=usuario_id,
                    client_id=client_id, expira_em=agora + _TTL_RENOVACAO))
    db.commit()
    return {"access_token": acesso, "token_type": "Bearer",
            "expires_in": int(_TTL_ACESSO.total_seconds()),
            "refresh_token": renov, "scope": "pjecalc"}


def _conta(usuario_id: int) -> dict | None:
    """Conta do token — None se foi bloqueada/removida depois de autorizar."""
    from modules.acesso import ADMIN_PRINCIPAL
    if usuario_id == 0:
        return ADMIN_PRINCIPAL
    from infrastructure.database import Usuario
    db = _db()
    try:
        u = db.query(Usuario).filter_by(id=usuario_id).first()
        if u is None or u.status != "ativo":
            return None
        return {"id": u.id, "nome": u.nome, "login": u.login,
                "perfil": u.perfil or "usuario"}
    finally:
        db.close()


def _conta_do_bearer(request: Request) -> dict | None:
    aut = request.headers.get("authorization", "")
    if not aut.lower().startswith("bearer "):
        return None
    from infrastructure.database import McpToken
    db = _db()
    try:
        t = db.query(McpToken).filter_by(hash=_h(aut[7:].strip()), tipo="acesso").first()
        if t is None or t.expira_em < datetime.utcnow():
            return None
        return _conta(t.usuario_id)
    finally:
        db.close()


# ── descoberta (RFC 9728 / RFC 8414) ─────────────────────────────────────────

@router_mcp.get("/.well-known/oauth-protected-resource")
@router_mcp.get("/.well-known/oauth-protected-resource/mcp")
async def recurso_protegido(request: Request):
    b = _base(request)
    return {"resource": f"{b}/mcp", "authorization_servers": [b],
            "bearer_methods_supported": ["header"], "scopes_supported": ["pjecalc"]}


@router_mcp.get("/.well-known/oauth-authorization-server")
@router_mcp.get("/.well-known/oauth-authorization-server/mcp")
async def servidor_autorizacao(request: Request):
    b = _base(request)
    return {
        "issuer": b,
        "authorization_endpoint": f"{b}/mcp/oauth/authorize",
        "token_endpoint": f"{b}/mcp/oauth/token",
        "registration_endpoint": f"{b}/mcp/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["pjecalc"],
    }


# ── registro dinâmico de cliente (RFC 7591) ──────────────────────────────────

@router_mcp.post("/mcp/oauth/register")
async def registrar_cliente(request: Request):
    try:
        dados = await request.json()
    except Exception:
        dados = None
    uris = (dados or {}).get("redirect_uris")
    if (not isinstance(uris, list) or not uris or len(uris) > 10
            or not all(isinstance(u, str) and _uri_aceita(u) for u in uris)):
        return JSONResponse({"error": "invalid_redirect_uri",
                             "error_description": "redirect_uris https obrigatório"},
                            status_code=400)
    from infrastructure.database import McpCliente
    cid = "mcp_" + secrets.token_urlsafe(18)
    nome = str((dados or {}).get("client_name") or "Assistente")[:200]
    db = _db()
    try:
        db.add(McpCliente(client_id=cid, nome=nome, redirect_uris_json=json.dumps(uris)))
        db.commit()
    finally:
        db.close()
    return JSONResponse({
        "client_id": cid, "client_name": nome, "redirect_uris": uris,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "client_id_issued_at": int(time.time()),
    }, status_code=201)


def _uri_aceita(u: str) -> bool:
    return (u.startswith("https://") or u.startswith("http://localhost")
            or u.startswith("http://127.0.0.1")) and len(u) < 500


def _cliente(client_id: str):
    from infrastructure.database import McpCliente
    db = _db()
    try:
        return db.query(McpCliente).filter_by(client_id=client_id).first()
    finally:
        db.close()


# ── autorização (atrás do login do site) ─────────────────────────────────────

_PAGINA_AUT = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Autorizar conector — Agente PJE-Calc</title>
<body style="font-family:'Segoe UI',Arial,sans-serif;background:#f5f6fa;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0">
<form method="post" action="/mcp/oauth/authorize" style="background:#fff;padding:32px;
border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.1);width:400px">
<h2 style="color:#1a3a6b;margin:0 0 12px">Autorizar o conector</h2>
<p><strong>{cliente}</strong> quer usar o Agente PJE-Calc em nome da conta
<strong>{conta}</strong>.</p>
<p style="color:#6c757d;font-size:.9em">Ele poderá enviar sentenças para extração, ver os
resumos e as prévias desta conta, colocar na fila cálculos cuja prévia você já tenha
confirmado no site e consultar o resultado. Não poderá confirmar prévias.</p>
{campos}
<button name="decisao" value="permitir" style="width:100%;padding:10px;background:#1a3a6b;
color:#fff;border:0;border-radius:6px;font-weight:600;cursor:pointer">Autorizar</button>
<button name="decisao" value="negar" style="width:100%;padding:10px;margin-top:8px;
background:#fff;color:#1a3a6b;border:1px solid #1a3a6b;border-radius:6px;cursor:pointer">Negar</button>
</form></body></html>"""

_PARAMS = ("client_id", "redirect_uri", "state", "code_challenge",
           "code_challenge_method", "scope", "resource", "response_type")


def _validar_pedido(p: dict):
    """Devolve (cliente, erro_html). Sem cliente/redirect válidos NUNCA se
    redireciona — o erro é mostrado aqui mesmo."""
    cli = _cliente(str(p.get("client_id") or ""))
    if cli is None:
        return None, "Aplicativo não registrado."
    if p.get("redirect_uri") not in json.loads(cli.redirect_uris_json or "[]"):
        return None, "Endereço de retorno não confere com o registrado."
    return cli, None


def _voltar(redirect_uri: str, **params) -> RedirectResponse:
    sep = "&" if "?" in redirect_uri else "?"
    q = urlencode({k: v for k, v in params.items() if v})
    return RedirectResponse(f"{redirect_uri}{sep}{q}", status_code=303)


@router_mcp.get("/mcp/oauth/authorize", response_class=HTMLResponse)
async def autorizar_form(request: Request):
    from modules.acesso import ADMIN_PRINCIPAL, usuario_atual
    p = dict(request.query_params)
    cli, erro = _validar_pedido(p)
    if erro:
        return HTMLResponse(f"<p>{escape(erro)}</p>", status_code=400)
    if p.get("response_type") != "code" or not p.get("code_challenge") \
            or p.get("code_challenge_method") != "S256":
        return _voltar(p["redirect_uri"], error="invalid_request",
                       error_description="PKCE S256 obrigatório", state=p.get("state"))
    u = usuario_atual() or ADMIN_PRINCIPAL
    campos = "".join(
        f'<input type="hidden" name="{k}" value="{escape(str(p.get(k, "")), quote=True)}">'
        for k in _PARAMS)
    return _PAGINA_AUT.format(cliente=escape(cli.nome or "Assistente"),
                              conta=escape(u.get("nome") or u.get("login") or ""),
                              campos=campos)


@router_mcp.post("/mcp/oauth/authorize")
async def autorizar(request: Request):
    from modules.acesso import ADMIN_PRINCIPAL, usuario_atual
    form = await request.form()
    p = {k: str(form.get(k) or "") for k in _PARAMS}
    cli, erro = _validar_pedido(p)
    if erro:
        return HTMLResponse(f"<p>{escape(erro)}</p>", status_code=400)
    if form.get("decisao") != "permitir":
        return _voltar(p["redirect_uri"], error="access_denied", state=p["state"])
    if not p["code_challenge"] or p["code_challenge_method"] != "S256":
        return _voltar(p["redirect_uri"], error="invalid_request", state=p["state"])
    u = usuario_atual() or ADMIN_PRINCIPAL
    agora = time.time()
    for c in [c for c, d in _codigos.items() if d["exp"] < agora]:
        _codigos.pop(c, None)
    codigo = secrets.token_urlsafe(32)
    _codigos[codigo] = {"client_id": cli.client_id, "redirect_uri": p["redirect_uri"],
                        "challenge": p["code_challenge"], "usuario_id": u["id"],
                        "exp": agora + 300}
    logger.info("mcp: %s autorizou o conector %r", u.get("login"), cli.nome)
    return _voltar(p["redirect_uri"], code=codigo, state=p["state"])


@router_mcp.post("/mcp/oauth/token")
async def token(request: Request):
    form = await request.form()
    tipo = form.get("grant_type")

    def erro(cod: str, desc: str = ""):
        return JSONResponse({"error": cod, "error_description": desc}, status_code=400,
                            headers={"Cache-Control": "no-store"})

    db = _db()
    try:
        if tipo == "authorization_code":
            d = _codigos.pop(str(form.get("code") or ""), None)   # uso único
            if d is None or d["exp"] < time.time():
                return erro("invalid_grant", "código inválido ou expirado")
            if d["client_id"] != form.get("client_id") or d["redirect_uri"] != form.get("redirect_uri"):
                return erro("invalid_grant", "cliente ou retorno não conferem")
            verif = str(form.get("code_verifier") or "")
            desafio = base64.urlsafe_b64encode(
                hashlib.sha256(verif.encode()).digest()).rstrip(b"=").decode()
            if not verif or not secrets.compare_digest(desafio, d["challenge"]):
                return erro("invalid_grant", "PKCE não confere")
            return JSONResponse(_emitir(db, d["usuario_id"], d["client_id"]),
                                headers={"Cache-Control": "no-store"})
        if tipo == "refresh_token":
            from infrastructure.database import McpToken
            t = db.query(McpToken).filter_by(
                hash=_h(str(form.get("refresh_token") or "")), tipo="renovacao").first()
            if t is None or t.expira_em < datetime.utcnow() or _conta(t.usuario_id) is None:
                return erro("invalid_grant", "renovação inválida ou expirada")
            uid, cid = t.usuario_id, t.client_id
            db.delete(t)                                           # rotação
            db.query(McpToken).filter(McpToken.expira_em < datetime.utcnow()).delete()
            db.commit()
            return JSONResponse(_emitir(db, uid, cid), headers={"Cache-Control": "no-store"})
        return erro("unsupported_grant_type")
    finally:
        db.close()


# ── ferramentas ──────────────────────────────────────────────────────────────

_INSTRUCOES = """Conector do Agente PJE-Calc: liquidação de sentenças trabalhistas até o arquivo .PJC do PJE-Calc.

Há DOIS modos de extração. Use o modo B (o app extrai) por padrão; use o modo A (você extrai) quando o usuário pedir, ou quando a sentença já estiver na conversa e ele quiser que você mesmo monte o cálculo.

MODO A — você extrai:
A1. pjecalc_guia → índice dos temas e o fluxo. Leia o tema "geral" e TODOS os temas das seções que o caso tiver com pjecalc_regras, e o tema "aprendizado" passando as verbas do caso.
A2. Apresente ao usuário o resumo de validação (formato dado no guia) e espere a aprovação dele.
A3. Monte o JSON e chame pjecalc_validar; corrija o que for apontado e repita até validar.
A4. pjecalc_criar_previa → entregue o link da prévia. Daí em diante siga os passos 4 a 6 abaixo.

MODO B — o app extrai (sempre nesta ordem):
1. pjecalc_extrair_iniciar com o TEXTO INTEGRAL da sentença → devolve a sessão.
2. pjecalc_extrair_estado até a fase "resumo_pronto" (a extração leva de 1 a 3 minutos; consulte no máximo a cada 20 segundos). Mostre o resumo INTEIRO ao usuário, sem resumir.
3. Se o usuário apontar erro, pjecalc_extrair_corrigir com as palavras dele; volte ao passo 2. Quando ele aprovar, pjecalc_extrair_confirmar.
4. pjecalc_extrair_estado até a fase "previa_pronta" e entregue o link da prévia. A prévia é revisada e CONFIRMADA PELO USUÁRIO NO SITE — você não confirma, e não deve dizer que o cálculo está pronto antes disso.
5. Depois que o usuário disser que confirmou a prévia, pjecalc_executar. O cálculo entra numa fila (um por vez) e leva de 10 a 40 minutos.
6. pjecalc_status para acompanhar (no máximo a cada 60 segundos) e pjecalc_resultado para o link do .PJC e as pendências.

Nunca invente dados da sentença, não altere o que o usuário escreveu nas correções e relate as pendências exatamente como vierem."""


def _ferramenta(nome: str, descricao: str, props: dict, obrig: list[str]) -> dict:
    return {"name": nome, "description": descricao,
            "inputSchema": {"type": "object", "properties": props, "required": obrig}}


_SESSAO = {"sessao": {"type": "string", "description": "Identificador da sessão devolvido por pjecalc_extrair_iniciar"}}

FERRAMENTAS = [
    _ferramenta("pjecalc_extrair_iniciar",
                "Envia o texto integral de uma sentença trabalhista para extração. "
                "Devolve a sessão; o resumo de validação fica pronto em 1 a 3 minutos.",
                {"texto_sentenca": {"type": "string", "description": "Texto integral da sentença (e de decisões de embargos, se houver)"}},
                ["texto_sentenca"]),
    _ferramenta("pjecalc_extrair_estado",
                "Consulta a extração: fase atual, resumo de validação, erro explicado ou link da prévia.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_extrair_corrigir",
                "Envia correções do usuário ao resumo de validação; a IA refaz o resumo.",
                {**_SESSAO, "correcoes": {"type": "string", "description": "Correções, nas palavras do usuário"}},
                ["sessao", "correcoes"]),
    _ferramenta("pjecalc_extrair_confirmar",
                "O usuário aprovou o resumo: gera a prévia do cálculo (1 a 3 minutos).",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_guia",
                "Modo A (você extrai): índice dos temas das regras de montagem do cálculo e o "
                "fluxo a seguir. Chame antes de montar qualquer JSON.",
                {}, []),
    _ferramenta("pjecalc_regras",
                "Modo A: texto integral das regras de um tema do guia. O tema 'aprendizado' "
                "devolve as correções aprendidas com calculistas para as verbas do caso.",
                {"tema": {"type": "string", "description": "Id do tema, como listado em pjecalc_guia"},
                 "verbas_do_caso": {"type": "string", "description": "Só para o tema 'aprendizado': nomes das verbas e pontos do caso (ou o resumo de validação)"}},
                ["tema"]),
    _ferramenta("pjecalc_validar",
                "Modo A: confere o JSON do cálculo sem gravar nada. Devolve os erros em "
                "linguagem natural ou confirma que está válido. Pode ser chamada quantas vezes for preciso.",
                {"dados": {"type": "object", "description": "JSON completo do cálculo, conforme o guia"},
                 "texto_sentenca": {"type": "string", "description": "Texto da sentença (melhora a conferência; opcional)"}},
                ["dados"]),
    _ferramenta("pjecalc_criar_previa",
                "Modo A: grava a prévia do cálculo a partir do JSON validado e devolve o link "
                "para o usuário revisar e confirmar no site.",
                {"dados": {"type": "object", "description": "JSON completo do cálculo, já validado"},
                 "texto_sentenca": {"type": "string", "description": "Texto da sentença (opcional)"}},
                ["dados"]),
    _ferramenta("pjecalc_executar",
                "Coloca na fila a automação do PJE-Calc. Só funciona depois que o usuário "
                "confirmou a prévia no site. Use reexecutar=true apenas a pedido expresso do usuário.",
                {**_SESSAO, "reexecutar": {"type": "boolean", "description": "Refazer um cálculo já executado ou interrompido"}},
                ["sessao"]),
    _ferramenta("pjecalc_status",
                "Situação da automação: posição na fila, andamento e últimas linhas do registro.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_resultado",
                "Resultado do cálculo: link do .PJC, conferência prévia × PJC e pendências.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_meus_calculos",
                "Lista os cálculos da conta, do mais recente para o mais antigo.",
                {"busca": {"type": "string", "description": "Número do processo ou nome da parte (opcional)"}},
                []),
]


class ErroFerramenta(Exception):
    """Mensagem para o usuário, em linguagem natural."""


def _exigir_sessao(args: dict) -> str:
    from modules.acesso import _RE_SESSAO, pode_ver
    sid = str(args.get("sessao") or "").strip()
    if not _RE_SESSAO.fullmatch(sid) or not pode_ver(sid):
        raise ErroFerramenta("Sessão não encontrada nesta conta.")
    return sid


_FASES = {
    "etapa1_processando": "A IA está lendo a sentença e montando o resumo. Consulte de novo em 20 segundos.",
    "resumo_pronto": "Resumo pronto para validação do usuário.",
    "etapa2_processando": "A IA está gerando a prévia do cálculo. Consulte de novo em 20 segundos.",
    "previa_pronta": "Prévia gerada.",
    "erro_etapa2": "A prévia não pôde ser gerada. Corrija o que falta e confirme de novo.",
    "erro": "A extração falhou.",
}


def _t_extrair_iniciar(args: dict, base: str) -> str:
    from modules import webapp_extracao as WE
    from modules.acesso import registrar_dono, usuario_atual
    texto = str(args.get("texto_sentenca") or "").strip()
    if len(texto) < 500:
        raise ErroFerramenta("O texto está curto demais para ser uma sentença. "
                             "Envie o texto integral da decisão.")
    sid = str(uuid.uuid4())
    WE._sessao_dir(sid)
    registrar_dono(sid, (usuario_atual() or {"id": 0})["id"])
    WE._save_estado(sid, {
        "fase": "etapa1_processando",
        "criado_em": time.strftime("%Y-%m-%d %H:%M:%S"), "criado_ts": time.time(),
        "texto_colado": texto, "arquivos": [], "conversa": [], "origem": "mcp",
    })
    WE._disparar(WE._worker_etapa1, sid)
    return (f"Extração iniciada. sessao: {sid}\n"
            "O resumo de validação fica pronto em 1 a 3 minutos — consulte com "
            "pjecalc_extrair_estado.\n"
            f"Acompanhar no site: {base}/resumo/ia/{sid}")


def _t_extrair_estado(args: dict, base: str) -> str:
    from modules import webapp_extracao as WE
    sid = _exigir_sessao(args)
    e = WE._load_estado(sid)
    if e is None:
        raise ErroFerramenta("Sessão de extração não encontrada (expiram em 7 dias).")
    fase = e.get("fase") or "?"
    partes = [f"fase: {fase} — {_FASES.get(fase, '')}".rstrip(" —")]
    if e.get("aviso"):
        partes.append(f"Aviso: {e['aviso']}")
    if fase == "resumo_pronto" and e.get("resumo_md"):
        partes.append("--- RESUMO DE VALIDAÇÃO (mostre inteiro ao usuário) ---\n" + e["resumo_md"])
    if fase in ("erro", "erro_etapa2"):
        partes.append("Erro: " + str(e.get("erro") or "sem detalhe"))
        if e.get("erro_explicacao"):
            partes.append(str(e["erro_explicacao"]))
    if e.get("url_previa"):
        partes.append(f"Prévia para revisão e confirmação NO SITE: {base}{e['url_previa']}\n"
                      "O usuário revisa os campos e clica em Confirmar. Só depois use pjecalc_executar.")
    return "\n\n".join(partes)


def _t_extrair_corrigir(args: dict, base: str) -> str:
    from modules import webapp_extracao as WE
    sid = _exigir_sessao(args)
    correcoes = str(args.get("correcoes") or "").strip()
    e = WE._load_estado(sid)
    if e is None:
        raise ErroFerramenta("Sessão de extração não encontrada.")
    if e.get("fase") not in ("resumo_pronto", "erro_etapa2"):
        raise ErroFerramenta(f"Não é possível corrigir agora ({_FASES.get(e.get('fase'), e.get('fase'))}).")
    if not correcoes:
        raise ErroFerramenta("Descreva as correções.")
    e.pop("correcao_pendente", None)
    e["fase"] = "etapa1_processando"
    for k in ("erro", "erro_tecnico", "erro_explicacao", "aviso", "aviso_recuperacao"):
        e.pop(k, None)
    WE._save_estado(sid, e)
    WE._disparar(WE._worker_correcao, sid,
                 {"role": "user", "texto": correcoes, "texto_original": correcoes})
    return "Correções enviadas. O resumo está sendo refeito — consulte pjecalc_extrair_estado em 20 segundos."


def _t_extrair_confirmar(args: dict, base: str) -> str:
    from modules import webapp_extracao as WE
    sid = _exigir_sessao(args)
    e = WE._load_estado(sid)
    if e is None:
        raise ErroFerramenta("Sessão de extração não encontrada.")
    if e.get("fase") not in ("resumo_pronto", "erro_etapa2"):
        raise ErroFerramenta(f"Não é possível confirmar agora ({_FASES.get(e.get('fase'), e.get('fase'))}).")
    e["fase"] = "etapa2_processando"
    for k in ("erro", "erro_tecnico", "erro_explicacao", "aviso", "aviso_recuperacao"):
        e.pop(k, None)
    WE._save_estado(sid, e)
    WE._disparar(WE._worker_etapa2, sid)
    return "Resumo confirmado. A prévia está sendo gerada — consulte pjecalc_extrair_estado em 20 segundos."


# ── modo A: a IA do usuário extrai ───────────────────────────────────────────

def _t_guia(args: dict, base: str) -> str:
    from modules import guia_temas as G
    from modules.extraction_v2 import _FLUXO_2_ETAPAS
    linhas = [f"- {i['tema']} — {i['titulo']} (~{i['caracteres'] // 4} tokens)" for i in G.indice()]
    return (
        "GUIA DE MONTAGEM DO CÁLCULO — leia os temas com pjecalc_regras(tema).\n\n"
        "Obrigatórios em todo cálculo: geral, processo, parametros, historico_salarial, "
        "verbas, verbas_estrategia, verbas_incidencias, verbas_valor, "
        "fgts_inss_ir_honorarios, checklist. Leia também reflexos, cartao_de_ponto, "
        "faltas_ferias e opcionais quando o caso tiver essas matérias. Por fim, "
        "pjecalc_regras(tema='aprendizado', verbas_do_caso=...) traz as correções que "
        "calculistas já fizeram em casos com as mesmas verbas.\n\n"
        "TEMAS\n" + "\n".join(linhas) + "\n- aprendizado — Correções aprendidas para as verbas do caso\n\n"
        "Não monte o JSON de memória: as regras mudam e só o texto dos temas vale.\n\n"
        "Ao final da Etapa 2, em vez de responder com o JSON, chame pjecalc_validar e, "
        "validado, pjecalc_criar_previa.\n\n" + _FLUXO_2_ETAPAS)


def _t_regras(args: dict, base: str) -> str:
    from modules import guia_temas as G
    tema = str(args.get("tema") or "").strip().lower()
    if tema == "aprendizado":
        from modules.webapp_extracao import _bloco_aprendizado
        ctx = str(args.get("verbas_do_caso") or "").strip()
        if not ctx:
            raise ErroFerramenta("Informe em verbas_do_caso as verbas e os pontos do caso.")
        return (_bloco_aprendizado(ctx, registrar_aplicacao=True)
                or "Não há correção aprendida para as verbas deste caso.")
    texto = G.texto_do_tema(tema)
    if texto is None:
        raise ErroFerramenta("Tema inexistente. Temas: "
                             + ", ".join(i["tema"] for i in G.indice()) + ", aprendizado.")
    return texto


def _normalizar_e_validar(args: dict):
    """Mesmo caminho do site: normalizer → validação. Devolve a prévia ou
    levanta ErroFerramenta com a explicação em linguagem natural."""
    from modules.json_normalizer import normalize_v2_json
    from modules.webapp_extracao import _explicacao_deterministica
    from modules.webapp_v2 import PreviaCalculoV2
    dados = args.get("dados")
    if isinstance(dados, str):
        try:
            dados = json.loads(dados)
        except json.JSONDecodeError as e:
            raise ErroFerramenta(f"`dados` não é JSON válido: {e}")
    if not isinstance(dados, dict):
        raise ErroFerramenta("`dados` deve ser o objeto JSON do cálculo.")
    sent = str(args.get("texto_sentenca") or "").strip() or None
    try:
        return PreviaCalculoV2.model_validate(normalize_v2_json(dados, sentenca_texto=sent))
    except Exception as e:  # noqa: BLE001
        raise ErroFerramenta(_explicacao_deterministica(e, dados))


def _avisos(previa) -> str:
    v = previa.meta.validacao
    partes = [f"completude: {v.completude}"]
    if v.campos_faltantes:
        partes.append("Campos faltantes:\n" + "\n".join(f"- {c}" for c in v.campos_faltantes))
    if v.avisos:
        partes.append("Avisos:\n" + "\n".join(f"- {a}" for a in v.avisos))
    return "\n".join(partes)


def _t_validar(args: dict, base: str) -> str:
    previa = _normalizar_e_validar(args)
    return ("JSON válido — nada foi gravado.\n" + _avisos(previa)
            + "\nQuando o usuário aprovar, chame pjecalc_criar_previa com o mesmo JSON.")


def _t_criar_previa(args: dict, base: str) -> str:
    from modules.acesso import registrar_dono, usuario_atual
    from modules.webapp_v2 import _save_previa, registrar_calculo_db, salvar_previa_original
    previa = _normalizar_e_validar(args)
    sid = str(uuid.uuid4())
    registrar_dono(sid, (usuario_atual() or {"id": 0})["id"])
    dump = previa.model_dump()
    _save_previa(sid, dump)
    salvar_previa_original(sid, dump)
    registrar_calculo_db(sid, dump, status="previa_gerada")
    return (f"Prévia gravada. sessao: {sid}\n{_avisos(previa)}\n"
            f"Revisão e confirmação NO SITE: {base}/previa/v2/{sid}\n"
            "O usuário revisa os campos e clica em Confirmar. Só depois use pjecalc_executar.")


def _previa(sid: str) -> dict | None:
    from modules.webapp_v2 import _load_previa
    return _load_previa(sid)


def _t_executar(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    previa = _previa(sid)
    if previa is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    if not (previa.get("meta") or {}).get("confirmada"):
        raise ErroFerramenta(
            "A prévia ainda não foi confirmada. O usuário precisa revisá-la e clicar em "
            f"Confirmar no site: {base}/previa/v2/{sid}")
    import webapp
    r = webapp.iniciar_execucao_v2(sid, rerun=bool(args.get("reexecutar")))
    return f"{r['msg']}\nAcompanhe com pjecalc_status ou em {base}/instrucoes/v2/{sid}"


def _calculo(sid: str):
    from infrastructure.database import Calculo
    db = _db()
    try:
        c = db.query(Calculo).filter_by(sessao_id=sid).first()
        if c is None:
            return None
        return {"status": c.status, "pjc": c.arquivo_pjc}
    finally:
        db.close()


def _t_status(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    import webapp
    runner = webapp._automacao_runners.get(sid)
    calc = _calculo(sid) or {}
    linhas = []
    pos = webapp.posicao_na_fila(sid)
    if runner is not None and not runner.done:
        linhas.append("Em execução no PJE-Calc." if pos == 0 else
                      f"Na fila de execução: {pos} cálculo(s) na frente." if pos else
                      "Aguardando a vez.")
        ult = [m for m in runner.logs if not m.startswith("PROGRESS:")][-8:]
        if ult:
            linhas.append("Últimas linhas do registro:\n" + "\n".join(ult))
    elif calc.get("pjc"):
        linhas.append("Concluído: o .PJC foi gerado. Use pjecalc_resultado.")
    elif runner is not None:
        linhas.append("A automação terminou SEM gerar o .PJC. Use pjecalc_resultado para ver o motivo.")
    else:
        linhas.append(f"Nenhuma automação em andamento (situação do cálculo: {calc.get('status') or 'sem execução'}).")
    return "\n\n".join(linhas)


def _t_resultado(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    import webapp
    from modules.webapp_v2 import _STORE_DIR
    calc = _calculo(sid) or {}
    partes = []
    if calc.get("pjc"):
        partes.append(f"Arquivo .PJC pronto. Download (exige estar logado no site): {base}/download/{sid}/pjc")
    else:
        partes.append("O .PJC ainda não foi gerado.")
        runner = webapp._automacao_runners.get(sid)
        if runner is not None and runner.done:
            erros = [m for m in runner.logs if "ERRO" in m.upper() or "🛑" in m][-8:]
            if erros:
                partes.append("Registro do que impediu:\n" + "\n".join(erros))
    try:
        fid = json.loads((_STORE_DIR / f"{sid}.fidelidade.json").read_text(encoding="utf-8"))
        partes.append("Conferência prévia × PJC (repasse ao usuário como está):\n"
                      + json.dumps(fid, ensure_ascii=False, indent=1)[:6000])
    except Exception:
        pass
    partes.append(f"Página do cálculo: {base}/instrucoes/v2/{sid}")
    return "\n\n".join(partes)


def _t_meus_calculos(args: dict, base: str) -> str:
    from infrastructure.database import Calculo, Processo
    busca = str(args.get("busca") or "").strip().lower()
    db = _db()
    try:
        q = (db.query(Calculo, Processo).join(Processo, Calculo.processo_id == Processo.id)
             .order_by(Calculo.id.desc()))
        linhas = []
        for c, p in q.limit(300).all():
            alvo = f"{p.numero_processo} {p.reclamante} {p.reclamado}".lower()
            if busca and busca not in alvo:
                continue
            linhas.append(f"- {p.numero_processo} · {p.reclamante or '—'} × {p.reclamado or '—'} · "
                          f"{c.status} · sessao {c.sessao_id}"
                          + (" · PJC pronto" if c.arquivo_pjc else ""))
            if len(linhas) >= 15:
                break
    finally:
        db.close()
    return "\n".join(linhas) or "Nenhum cálculo encontrado nesta conta."


_EXEC = {
    "pjecalc_extrair_iniciar": _t_extrair_iniciar,
    "pjecalc_extrair_estado": _t_extrair_estado,
    "pjecalc_extrair_corrigir": _t_extrair_corrigir,
    "pjecalc_extrair_confirmar": _t_extrair_confirmar,
    "pjecalc_guia": _t_guia,
    "pjecalc_regras": _t_regras,
    "pjecalc_validar": _t_validar,
    "pjecalc_criar_previa": _t_criar_previa,
    "pjecalc_executar": _t_executar,
    "pjecalc_status": _t_status,
    "pjecalc_resultado": _t_resultado,
    "pjecalc_meus_calculos": _t_meus_calculos,
}


# ── protocolo (JSON-RPC sobre HTTP) ──────────────────────────────────────────

def _responder(msg: dict, base: str) -> dict | None:
    """Trata UMA mensagem JSON-RPC. Notificações devolvem None."""
    mid, metodo = msg.get("id"), msg.get("method")
    params = msg.get("params") or {}
    if mid is None:
        return None

    def ok(resultado: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": resultado}

    if metodo == "initialize":
        pedida = str(params.get("protocolVersion") or "")
        return ok({"protocolVersion": pedida if pedida in VERSOES else VERSOES[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "pjecalc-agente", "title": "Agente PJE-Calc",
                                  "version": "1.0.0"},
                   "instructions": _INSTRUCOES})
    if metodo == "ping":
        return ok({})
    if metodo == "tools/list":
        return ok({"tools": FERRAMENTAS})
    if metodo == "tools/call":
        nome = params.get("name")
        fn = _EXEC.get(nome)
        if fn is None:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        try:
            texto, erro = fn(params.get("arguments") or {}, base), False
        except ErroFerramenta as e:
            texto, erro = str(e), True
        except Exception as e:  # noqa: BLE001
            logger.exception("mcp: ferramenta %s falhou", nome)
            texto, erro = f"Falha interna ao executar {nome}: {type(e).__name__}.", True
        return ok({"content": [{"type": "text", "text": texto}], "isError": erro})
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"método não suportado: {metodo}"}}


@router_mcp.post("/mcp")
@router_mcp.post("/mcp/")
async def mcp(request: Request):
    base = _base(request)
    conta = _conta_do_bearer(request)
    if conta is None:
        return JSONResponse(
            {"error": "invalid_token"}, status_code=401,
            headers={"WWW-Authenticate":
                     f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'})
    from modules.acesso import _usuario_ctx
    _usuario_ctx.set(conta)        # as ferramentas enxergam só o que é desta conta
    try:
        corpo = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "JSON inválido"}},
                            status_code=400)
    if isinstance(corpo, list):
        respostas = [r for r in (_responder(m, base) for m in corpo if isinstance(m, dict)) if r]
        return JSONResponse(respostas) if respostas else Response(status_code=202)
    if not isinstance(corpo, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "pedido inválido"}},
                            status_code=400)
    r = _responder(corpo, base)
    return JSONResponse(r) if r is not None else Response(status_code=202)


@router_mcp.get("/mcp")
@router_mcp.get("/mcp/")
async def mcp_get(request: Request):
    if _conta_do_bearer(request) is None:      # sondagem sem token: aponta a autorização
        return JSONResponse(
            {"error": "invalid_token"}, status_code=401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata='
                     f'"{_base(request)}/.well-known/oauth-protected-resource"'})
    # sem canal de eventos do servidor: o transporte permite responder 405
    return Response(status_code=405, headers={"Allow": "POST"})
