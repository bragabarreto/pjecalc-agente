"""Controle de acesso e origem das requisições (30/10/2026).

Motivo: o app ficou exposto em IP público sem autenticação; cálculos de
terceiros apareciam no rol sem que houvesse como saber quem os criou.

1. ORIGEM: o IP de cada requisição vai para um ContextVar; quem cria o
   `Calculo` grava `origem_ip` a partir dele (`ip_atual()`).
2. SENHA: toda rota exige o cookie emitido por /login. A senha fica em
   `acesso.json` (PBKDF2, volume persistente). Na 1ª execução nasce uma senha
   PROVISÓRIA (env `APP_PASSWORD`; sem ela, aleatória escrita no log) que obriga a
   troca em /senha; depois, /senha permite alterar quando quiser (e invalida
   as sessões antigas). `APP_AUTH=off` desliga a proteção.

A requisição de loopback sem cabeçalho de proxy (healthcheck do Docker,
chamadas internas) nunca é bloqueada.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from contextvars import ContextVar
from urllib.parse import quote

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse

logger = logging.getLogger(__name__)

_ip_ctx: ContextVar[str | None] = ContextVar("origem_ip", default=None)
_https_ctx: ContextVar[bool] = ContextVar("https", default=False)

COOKIE = "pjecalc_auth"
_ABERTAS = ("/login", "/logout", "/cadastro", "/static/")
_PROVISORIA_OK = ("/senha", "/login", "/logout", "/static/")
_LOOPBACK = {"127.0.0.1", "::1"}

# ── Contas (fase 0 do conector MCP, 06/12/2026) ──────────────────────────────
# A conta PRINCIPAL é a senha de `acesso.json` (id 0, administrador). As demais
# vivem na tabela `usuarios`: cadastram-se em /cadastro, nascem pendentes e só
# entram depois de liberadas em /admin/usuarios. Cada sessão de cálculo tem um
# dono (`sessao_dono`); conta comum só alcança as próprias.
ADMIN_PRINCIPAL = {"id": 0, "nome": "Administrador", "login": "admin", "perfil": "admin"}
_SO_ADMIN = ("/admin", "/api/logs", "/api/diag", "/api/screenshot", "/api/ps",
             "/api/aprendizado")
_MCP_ABERTAS = ("/mcp", "/mcp/", "/mcp/oauth/register", "/mcp/oauth/token")
_usuario_ctx: ContextVar[dict | None] = ContextVar("usuario", default=None)
_RE_SESSAO = __import__("re").compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_dono_cache: dict[str, int] = {}


def usuario_atual() -> dict | None:
    """Conta da requisição em curso. None fora de uma requisição (tarefas em
    background, scripts) — tratado como acesso interno, sem restrição."""
    return _usuario_ctx.get()


def eh_admin() -> bool:
    u = usuario_atual()
    return u is None or u.get("perfil") == "admin"


def _db():
    from infrastructure.database import SessionLocal
    return SessionLocal()


def dono_da_sessao(sessao_id: str) -> int | None:
    if sessao_id in _dono_cache:
        return _dono_cache[sessao_id]
    from infrastructure.database import SessaoDono
    db = _db()
    try:
        r = db.query(SessaoDono).filter_by(sessao_id=sessao_id).first()
        if r is not None:
            _dono_cache[sessao_id] = r.usuario_id
            return r.usuario_id
        return None
    finally:
        db.close()


def registrar_dono(sessao_id: str, usuario_id: int) -> int:
    """Grava o dono se a sessão ainda não tem um; devolve o dono vigente."""
    from infrastructure.database import SessaoDono
    db = _db()
    try:
        r = db.query(SessaoDono).filter_by(sessao_id=sessao_id).first()
        if r is None:
            db.add(SessaoDono(sessao_id=sessao_id, usuario_id=usuario_id))
            try:
                db.commit()
            except Exception:  # corrida: outra requisição gravou primeiro
                db.rollback()
                r = db.query(SessaoDono).filter_by(sessao_id=sessao_id).first()
                usuario_id = r.usuario_id if r is not None else usuario_id
        else:
            usuario_id = r.usuario_id
        _dono_cache[sessao_id] = usuario_id
        return usuario_id
    finally:
        db.close()


def sessoes_do_usuario(usuario_id: int) -> set[str]:
    from infrastructure.database import SessaoDono
    db = _db()
    try:
        return {r[0] for r in db.query(SessaoDono.sessao_id)
                .filter(SessaoDono.usuario_id == usuario_id).all()}
    finally:
        db.close()


def pode_ver(sessao_id: str) -> bool:
    u = usuario_atual()
    if u is None or u.get("perfil") == "admin":
        return True
    return dono_da_sessao(sessao_id) == u["id"]


def migrar_donos_iniciais() -> int:
    """Uma única vez: tudo o que existia antes das contas passa a pertencer à
    conta principal. Depois disso, sessão sem dono = sessão recém-criada, que
    fica com quem a abrir primeiro (o id é imprevisível e só o criador o tem)."""
    marca = _arquivo().with_name("donos_migrados")
    if marca.exists():
        return 0
    ids: set[str] = set()
    try:
        from infrastructure.database import Calculo
        db = _db()
        try:
            ids |= {r[0] for r in db.query(Calculo.sessao_id).all() if r[0]}
        finally:
            db.close()
    except Exception as e:
        logger.warning("migração de donos (calculos): %s", e)
    for modulo in ("modules.webapp_v2", "modules.webapp_extracao"):
        try:
            d = __import__(modulo, fromlist=["_STORE_DIR"])._STORE_DIR
            for p in Path(d).iterdir():
                nome = p.stem if p.is_file() else p.name
                if _RE_SESSAO.fullmatch(nome):
                    ids.add(nome)
        except Exception as e:
            logger.warning("migração de donos (%s): %s", modulo, e)
    for sid in ids:
        registrar_dono(sid, 0)
    marca.write_text(str(len(ids)))
    logger.info("acesso: %d sessão(ões) anteriores atribuídas à conta principal", len(ids))
    return len(ids)


def _token_usuario(u, cred: dict) -> str:
    """Amarrado ao hash da senha da conta: trocar a senha derruba a sessão."""
    mac = hmac.new(cred["segredo"].encode(), f"{u.id}:{u.senha_hash}".encode(),
                   hashlib.sha256).hexdigest()
    return f"u{u.id}.{mac}"


def _usuario_do_cookie(valor: str, cred: dict) -> dict | None:
    if not valor.startswith("u") or "." not in valor:
        return None
    try:
        uid = int(valor[1:].split(".", 1)[0])
    except ValueError:
        return None
    from infrastructure.database import Usuario
    db = _db()
    try:
        u = db.query(Usuario).filter_by(id=uid).first()
        if u is None or u.status != "ativo":
            return None
        if not hmac.compare_digest(valor, _token_usuario(u, cred)):
            return None
        return {"id": u.id, "nome": u.nome, "login": u.login,
                "perfil": u.perfil or "usuario"}
    finally:
        db.close()

router_acesso = APIRouter()


def ip_atual() -> str | None:
    """IP de origem da requisição em curso (None fora de uma requisição)."""
    return _ip_ctx.get()


MIN_SENHA = 10


def _arquivo() -> Path:
    """Credenciais num volume persistente (sobrevivem ao deploy)."""
    base = os.environ.get("ACESSO_DIR")
    if base:
        d = Path(base)
    else:
        d = next((Path(c) for c in ("/app/data/calculations", "data/calculations")
                  if Path(c).is_dir()), Path("data/calculations"))
    d.mkdir(parents=True, exist_ok=True)
    return d / "acesso.json"


def _hash(senha: str, sal: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, 200_000).hex()


def _gravar(senha: str, provisoria: bool, segredo: str | None = None) -> dict:
    sal = secrets.token_bytes(16)
    cred = {"sal": sal.hex(), "hash": _hash(senha, sal), "provisoria": provisoria,
            "segredo": segredo or secrets.token_hex(32)}
    arq = _arquivo()
    tmp = arq.with_suffix(".tmp")
    tmp.write_text(json.dumps(cred))
    os.chmod(tmp, 0o600)
    tmp.replace(arq)
    return cred


def _credenciais() -> dict | None:
    """None = proteção desligada (APP_AUTH=off). Cria a provisória no 1º uso."""
    if os.environ.get("APP_AUTH", "").lower() in ("off", "0", "false"):
        return None
    try:
        return json.loads(_arquivo().read_text())
    except Exception:
        inicial = os.environ.get("APP_PASSWORD")
        if inicial:
            logger.warning("acesso: senha PROVISÓRIA (APP_PASSWORD) criada — troque no 1º acesso")
        else:
            inicial = secrets.token_urlsafe(9)
            logger.warning("acesso: APP_PASSWORD ausente — senha PROVISÓRIA aleatória: %s "
                           "(troque no 1º acesso)", inicial)
        return _gravar(inicial, provisoria=True)


def _confere(senha: str, cred: dict) -> bool:
    return hmac.compare_digest(_hash(senha, bytes.fromhex(cred["sal"])), cred["hash"])


def _token(cred: dict) -> str:
    """Amarrado ao hash: trocar a senha invalida todas as sessões antigas."""
    return hmac.new(cred["segredo"].encode(), cred["hash"].encode(),
                    hashlib.sha256).hexdigest()


_falhas: dict[str, list[float]] = {}


def _bloqueado(ip: str) -> bool:
    agora = time.time()
    _falhas[ip] = [t for t in _falhas.get(ip, []) if agora - t < 300]
    return len(_falhas[ip]) >= 5


def _falhou(ip: str) -> None:
    _falhas.setdefault(ip, []).append(time.time())


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])}


def _ip_do_scope(h: dict[str, str], scope) -> str:
    # O último endereço do X-Forwarded-For é o que o proxy viu; os anteriores, e
    # os outros cabeçalhos, o visitante pode inventar (e furar o limite de
    # tentativas de senha trocando de "IP" a cada uma).
    for nome in ("x-forwarded-for", "cf-connecting-ip", "x-real-ip"):
        v = h.get(nome)
        if v:
            return v.split(",")[-1].strip()[:64]
    cli = scope.get("client")
    return (cli[0] if cli else "")[:64]


def _cookie(h: dict[str, str], nome: str) -> str:
    for parte in h.get("cookie", "").split(";"):
        k, _, v = parte.strip().partition("=")
        if k == nome:
            return v
    return ""


class AcessoMiddleware:
    """ASGI puro (não bufferiza o SSE como o BaseHTTPMiddleware)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        h = _headers(scope)
        ip = _ip_do_scope(h, scope)
        _ip_ctx.set(ip)
        # Atrás do Caddy o esquema real vem no cabeçalho: o cookie do login só
        # pode voltar por HTTPS quando foi emitido por HTTPS.
        _https_ctx.set("https" in (scope.get("scheme"),
                                   h.get("x-forwarded-proto", "").split(",")[-1].strip()))

        cred = _credenciais()
        path = scope.get("path", "")
        cli = (scope.get("client") or ("",))[0]
        interno = cli in _LOOPBACK and not any(
            x in h for x in ("x-forwarded-for", "cf-connecting-ip", "x-real-ip"))
        if not cred or interno:
            _usuario_ctx.set(ADMIN_PRINCIPAL)
            return await self.app(scope, receive, send)
        # Conector MCP: estas rotas têm autenticação PRÓPRIA (token do
        # conector) e são chamadas por aplicativos, sem o cookie do site. A
        # tela de autorização (/mcp/oauth/authorize) NÃO está aqui: exige login.
        # /mcp/envio/<código>: link pessoal de envio de arquivos (30 min) — o
        # código aleatório do link é a credencial.
        # /mcp/arquivo/<...>/<assinatura>: link de download do .PJC/PDF gerado
        # pelo conector para a conversa — a assinatura HMAC com validade é a
        # credencial (abre com um clique, sem o login do site).
        # /mcp/partes/<bilhete>: CPF/CNPJ das partes enviados pelo conector do
        # PJe — o bilhete de uso único (10 min) é a credencial, e só escreve.
        if path in _MCP_ABERTAS or path.startswith(("/.well-known/oauth-", "/mcp/envio/",
                                                     "/mcp/arquivo/", "/mcp/partes/")):
            return await self.app(scope, receive, send)
        ck = _cookie(h, COOKIE)
        if hmac.compare_digest(ck, _token(cred)):
            _usuario_ctx.set(ADMIN_PRINCIPAL)
            if path.startswith(_ABERTAS):
                return await self.app(scope, receive, send)
            if cred.get("provisoria") and not path.startswith(_PROVISORIA_OK):
                resp = RedirectResponse("/senha", status_code=303)
                return await resp(scope, receive, send)
            for sid in _RE_SESSAO.findall(path):
                if dono_da_sessao(sid) is None:
                    registrar_dono(sid, 0)
            return await self.app(scope, receive, send)
        usuario = _usuario_do_cookie(ck, cred) if ck else None
        if usuario is not None:
            _usuario_ctx.set(usuario)
            negado = None
            if usuario["perfil"] != "admin":
                if path.startswith(_SO_ADMIN):
                    negado = (403, "restrito ao administrador")
                else:
                    for sid in _RE_SESSAO.findall(path):
                        dono = dono_da_sessao(sid)
                        if dono is None:
                            dono = registrar_dono(sid, usuario["id"])
                        if dono != usuario["id"]:
                            negado = (404, "não encontrado")
            if negado:
                from fastapi.responses import JSONResponse
                logger.info("acesso negado (%s): %s %s usuario=%s", negado[1],
                            scope["method"], path, usuario["login"])
                resp = JSONResponse({"detail": negado[1]}, status_code=negado[0])
                return await resp(scope, receive, send)
            return await self.app(scope, receive, send)
        if path.startswith(_ABERTAS):
            return await self.app(scope, receive, send)

        if scope["method"] == "GET" and "text/html" in h.get("accept", ""):
            alvo = path + (("?" + scope["query_string"].decode()) if scope.get("query_string") else "")
            resp = RedirectResponse(f"/login?next={quote(alvo, safe='')}", status_code=303)
        else:
            from fastapi.responses import JSONResponse
            resp = JSONResponse({"detail": "autenticação necessária"}, status_code=401)
        logger.info("acesso negado (sem login): %s %s ip=%s", scope["method"], path, ip)
        return await resp(scope, receive, send)


_PAGINA = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Entrar — Agente PJE-Calc</title>
<body style="font-family:'Segoe UI',Arial,sans-serif;background:#f5f6fa;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0">
<form method="post" action="/login" style="background:#fff;padding:32px;border-radius:8px;
box-shadow:0 2px 8px rgba(0,0,0,.1);width:320px">
<h2 style="color:#1a3a6b;margin:0 0 16px">Agente PJE-Calc</h2>
{erro}
<input type="hidden" name="next" value="{next}">
<input type="text" name="usuario" placeholder="E-mail (em branco: conta principal)" autocomplete="username"
style="width:100%;padding:10px;box-sizing:border-box;margin-bottom:12px;border:1px solid #ccc;border-radius:6px">
<input type="password" name="senha" placeholder="Senha de acesso" autofocus required
style="width:100%;padding:10px;box-sizing:border-box;margin-bottom:12px;border:1px solid #ccc;border-radius:6px">
<button style="width:100%;padding:10px;background:#1a3a6b;color:#fff;border:0;border-radius:6px;
font-weight:600;cursor:pointer">Entrar</button>
<p style="text-align:center;margin:14px 0 0;font-size:.9em">
<a href="/cadastro" style="color:#1a3a6b">Criar conta</a></p></form></body></html>"""


def _next_seguro(n: str) -> str:
    return n if n.startswith("/") and not n.startswith("//") else "/"


def _erro(msg: str) -> str:
    return (f'<p style="color:#721c24;background:#f8d7da;padding:8px;'
            f'border-radius:6px">{msg}</p>')


def _cookie_resp(resp, cred: dict):
    resp.set_cookie(COOKIE, _token(cred), max_age=30 * 86400,
                    httponly=True, samesite="lax", secure=_https_ctx.get())
    return resp


@router_acesso.get("/login", response_class=HTMLResponse)
async def login_form(next: str = "/"):
    from html import escape
    return _PAGINA.format(erro="", next=escape(_next_seguro(next), quote=True))


@router_acesso.post("/login")
async def login(senha: str = Form(""), next: str = Form("/"),
                usuario: str = Form("")):
    from html import escape
    cred = _credenciais()
    ip = ip_atual() or ""
    if cred is None:
        return RedirectResponse(_next_seguro(next), status_code=303)
    if _bloqueado(ip):
        return HTMLResponse(_PAGINA.format(
            erro=_erro("Muitas tentativas. Aguarde alguns minutos."),
            next=escape(_next_seguro(next), quote=True)), status_code=429)
    login_ = usuario.strip().lower()
    if login_ and login_ != "admin":
        from infrastructure.database import Usuario
        db = _db()
        try:
            u = db.query(Usuario).filter_by(login=login_).first()
            ok = u is not None and hmac.compare_digest(
                _hash(senha, bytes.fromhex(u.sal)), u.senha_hash)
            if ok and u.status == "ativo":
                _falhas.pop(ip, None)
                resp = RedirectResponse(_next_seguro(next), status_code=303)
                resp.set_cookie(COOKIE, _token_usuario(u, cred), max_age=30 * 86400,
                                httponly=True, samesite="lax", secure=_https_ctx.get())
                return resp
            if ok:
                msg = ("Sua conta ainda não foi liberada pelo administrador."
                       if u.status == "pendente" else "Conta bloqueada.")
                return HTMLResponse(_PAGINA.format(
                    erro=_erro(msg), next=escape(_next_seguro(next), quote=True)),
                    status_code=403)
        finally:
            db.close()
        _falhou(ip)
        return HTMLResponse(_PAGINA.format(
            erro=_erro("E-mail ou senha incorretos."),
            next=escape(_next_seguro(next), quote=True)), status_code=401)
    if _confere(senha, cred):
        _falhas.pop(ip, None)
        alvo = "/senha" if cred.get("provisoria") else _next_seguro(next)
        return _cookie_resp(RedirectResponse(alvo, status_code=303), cred)
    _falhou(ip)
    return HTMLResponse(_PAGINA.format(
        erro=_erro("Senha incorreta."),
        next=escape(_next_seguro(next), quote=True)), status_code=401)


@router_acesso.get("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


_PAGINA_SENHA = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Alterar senha — Agente PJE-Calc</title>
<body style="font-family:'Segoe UI',Arial,sans-serif;background:#f5f6fa;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0">
<form method="post" action="/senha" style="background:#fff;padding:32px;border-radius:8px;
box-shadow:0 2px 8px rgba(0,0,0,.1);width:340px">
<h2 style="color:#1a3a6b;margin:0 0 8px">Alterar senha</h2>
{aviso}{msg}
<style>input{{width:100%;padding:10px;box-sizing:border-box;margin-bottom:12px;
border:1px solid #ccc;border-radius:6px}}</style>
<input type="password" name="atual" placeholder="Senha atual" required autofocus>
<input type="password" name="nova" placeholder="Nova senha (mín. {minimo} caracteres)" required minlength="{minimo}">
<input type="password" name="confirmar" placeholder="Repita a nova senha" required>
<button style="width:100%;padding:10px;background:#1a3a6b;color:#fff;border:0;border-radius:6px;
font-weight:600;cursor:pointer">Salvar nova senha</button>
<p style="text-align:center;margin:14px 0 0;font-size:.9em">
{voltar}<a href="/logout" style="color:#1a3a6b">Sair</a></p></form></body></html>"""


def _pagina_senha(cred: dict, msg: str = "") -> str:
    prov = cred.get("provisoria")
    return _PAGINA_SENHA.format(
        aviso=('<p style="color:#856404;background:#fff3cd;padding:8px;border-radius:6px">'
               'Senha provisória: defina uma senha própria para continuar.</p>') if prov else "",
        msg=msg, minimo=MIN_SENHA,
        voltar="" if prov else '<a href="/" style="color:#1a3a6b">Voltar</a> · ')


@router_acesso.get("/senha", response_class=HTMLResponse)
async def senha_form():
    cred = _credenciais()
    if cred is None:
        return RedirectResponse("/", status_code=303)
    return _pagina_senha(cred)


@router_acesso.post("/senha")
async def senha_alterar(atual: str = Form(""), nova: str = Form(""),
                        confirmar: str = Form("")):
    cred = _credenciais()
    if cred is None:
        return RedirectResponse("/", status_code=303)
    ip = ip_atual() or ""

    def volta(msg: str, codigo: int = 400):
        return HTMLResponse(_pagina_senha(cred, _erro(msg)), status_code=codigo)

    if _bloqueado(ip):
        return volta("Muitas tentativas. Aguarde alguns minutos.", 429)
    eu = usuario_atual() or ADMIN_PRINCIPAL
    if eu["id"] != 0:   # conta comum: a senha vive na tabela `usuarios`
        from infrastructure.database import Usuario
        db = _db()
        try:
            u = db.query(Usuario).filter_by(id=eu["id"]).first()
            if u is None or not hmac.compare_digest(
                    _hash(atual, bytes.fromhex(u.sal)), u.senha_hash):
                _falhou(ip)
                return volta("Senha atual incorreta.")
            if len(nova) < MIN_SENHA:
                return volta(f"A nova senha precisa ter ao menos {MIN_SENHA} caracteres.")
            if nova != confirmar:
                return volta("A confirmação não confere com a nova senha.")
            sal = secrets.token_bytes(16)
            u.sal, u.senha_hash = sal.hex(), _hash(nova, sal)
            db.commit()
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(COOKIE, _token_usuario(u, cred), max_age=30 * 86400,
                            httponly=True, samesite="lax", secure=_https_ctx.get())
            logger.info("acesso: senha alterada usuario=%s ip=%s", u.login, ip)
            return resp
        finally:
            db.close()
    if not _confere(atual, cred):
        _falhou(ip)
        return volta("Senha atual incorreta.")
    if len(nova) < MIN_SENHA:
        return volta(f"A nova senha precisa ter ao menos {MIN_SENHA} caracteres.")
    if nova != confirmar:
        return volta("A confirmação não confere com a nova senha.")
    if nova == atual:
        return volta("Escolha uma senha diferente da atual.")
    novo = _gravar(nova, provisoria=False)  # novo segredo: derruba sessões antigas
    logger.info("acesso: senha alterada ip=%s", ip)
    return _cookie_resp(RedirectResponse("/", status_code=303), novo)


# ── Cadastro e administração de contas ───────────────────────────────────────

_PAGINA_CADASTRO = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Criar conta — Agente PJE-Calc</title>
<body style="font-family:'Segoe UI',Arial,sans-serif;background:#f5f6fa;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0">
<form method="post" action="/cadastro" style="background:#fff;padding:32px;border-radius:8px;
box-shadow:0 2px 8px rgba(0,0,0,.1);width:340px">
<h2 style="color:#1a3a6b;margin:0 0 8px">Criar conta</h2>
{msg}
<style>input{{width:100%;padding:10px;box-sizing:border-box;margin-bottom:12px;
border:1px solid #ccc;border-radius:6px}}</style>
<input type="text" name="nome" placeholder="Nome completo" required autofocus maxlength="120">
<input type="email" name="email" placeholder="E-mail" required maxlength="120">
<input type="password" name="senha" placeholder="Senha (mín. {minimo} caracteres)" required minlength="{minimo}">
<input type="password" name="confirmar" placeholder="Repita a senha" required>
<button style="width:100%;padding:10px;background:#1a3a6b;color:#fff;border:0;border-radius:6px;
font-weight:600;cursor:pointer">Solicitar acesso</button>
<p style="font-size:.85em;color:#6c757d;margin:12px 0 0">O acesso só é liberado depois
da aprovação do administrador.</p>
<p style="text-align:center;margin:10px 0 0;font-size:.9em">
<a href="/login" style="color:#1a3a6b">Já tenho conta</a></p></form></body></html>"""


def _ok(msg: str) -> str:
    return (f'<p style="color:#155724;background:#d4edda;padding:8px;'
            f'border-radius:6px">{msg}</p>')


@router_acesso.get("/cadastro", response_class=HTMLResponse)
async def cadastro_form():
    return _PAGINA_CADASTRO.format(msg="", minimo=MIN_SENHA)


@router_acesso.post("/cadastro")
async def cadastro(nome: str = Form(""), email: str = Form(""),
                   senha: str = Form(""), confirmar: str = Form("")):
    import re
    ip = ip_atual() or ""

    def volta(msg: str, codigo: int = 400):
        return HTMLResponse(_PAGINA_CADASTRO.format(msg=msg, minimo=MIN_SENHA),
                            status_code=codigo)

    if _bloqueado(ip):
        return volta(_erro("Muitas tentativas. Aguarde alguns minutos."), 429)
    nome, email = nome.strip()[:120], email.strip().lower()[:120]
    if not nome or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or email == "admin":
        return volta(_erro("Informe nome e um e-mail válido."))
    if len(senha) < MIN_SENHA:
        return volta(_erro(f"A senha precisa ter ao menos {MIN_SENHA} caracteres."))
    if senha != confirmar:
        return volta(_erro("A confirmação não confere com a senha."))
    _falhou(ip)   # limita cadastros em série vindos do mesmo endereço
    from infrastructure.database import Usuario
    db = _db()
    try:
        # mesma resposta exista ou não a conta: não revela quem está cadastrado
        if db.query(Usuario).filter_by(login=email).first() is None:
            sal = secrets.token_bytes(16)
            db.add(Usuario(login=email, nome=nome, sal=sal.hex(),
                           senha_hash=_hash(senha, sal)))
            db.commit()
            logger.info("acesso: conta solicitada login=%s ip=%s", email, ip)
    finally:
        db.close()
    return volta(_ok("Pedido registrado. Você poderá entrar assim que o "
                     "administrador liberar a conta."), 200)


def contas_pendentes() -> int:
    try:
        from infrastructure.database import Usuario
        db = _db()
        try:
            return db.query(Usuario).filter_by(status="pendente").count()
        finally:
            db.close()
    except Exception:
        return 0


@router_acesso.get("/admin/usuarios", response_class=HTMLResponse)
async def admin_usuarios():
    from html import escape
    from infrastructure.database import SessaoDono, Usuario
    db = _db()
    try:
        linhas = []
        for u in db.query(Usuario).order_by(Usuario.status.desc(), Usuario.id).all():
            n = db.query(SessaoDono).filter_by(usuario_id=u.id).count()

            def botao(acao: str, rotulo: str) -> str:
                return (f'<form method="post" action="/admin/usuarios/{u.id}/{acao}" '
                        f'style="display:inline"><button style="padding:4px 10px;'
                        f'margin-right:4px;cursor:pointer">{rotulo}</button></form>')
            acoes = ""
            if u.status != "ativo":
                acoes += botao("liberar", "Liberar")
            if u.status != "bloqueado":
                acoes += botao("bloquear", "Bloquear")
            acoes += (botao("usuario", "Tirar administração") if u.perfil == "admin"
                      else botao("admin", "Tornar administrador"))
            linhas.append(
                f"<tr><td>{escape(u.nome)}</td><td>{escape(u.login)}</td>"
                f"<td>{escape(u.status)}</td><td>{escape(u.perfil or 'usuario')}</td>"
                f"<td>{n}</td><td>{acoes}</td></tr>")
    finally:
        db.close()
    corpo = "".join(linhas) or '<tr><td colspan="6">Nenhuma conta cadastrada além da principal.</td></tr>'
    return (
        '<!doctype html><html lang="pt-br"><meta charset="utf-8"><title>Contas — Agente PJE-Calc</title>'
        '<body style="font-family:\'Segoe UI\',Arial,sans-serif;background:#f5f6fa;margin:0;padding:24px">'
        '<div style="background:#fff;padding:24px;border-radius:8px;max-width:980px;margin:auto">'
        '<h2 style="color:#1a3a6b;margin-top:0">Contas de acesso</h2>'
        '<p style="color:#6c757d">Quem se cadastra em /cadastro aparece aqui como pendente e só '
        'entra depois de liberado. Cada conta vê apenas os próprios cálculos; administradores veem todos.</p>'
        '<table style="width:100%;border-collapse:collapse" border="1" cellpadding="6">'
        '<tr style="background:#eef1f7"><th>Nome</th><th>E-mail</th><th>Situação</th>'
        f'<th>Perfil</th><th>Cálculos</th><th>Ações</th></tr>{corpo}</table>'
        '<p><a href="/" style="color:#1a3a6b">Voltar</a></p></div></body></html>')


@router_acesso.post("/admin/usuarios/{usuario_id}/{acao}")
async def admin_usuario_acao(usuario_id: int, acao: str):
    from infrastructure.database import Usuario
    from datetime import datetime
    db = _db()
    try:
        u = db.query(Usuario).filter_by(id=usuario_id).first()
        if u is not None:
            if acao == "liberar":
                u.status, u.liberado_em = "ativo", datetime.utcnow()
            elif acao == "bloquear":
                u.status = "bloqueado"
            elif acao in ("admin", "usuario"):
                u.perfil = acao
            db.commit()
            logger.info("acesso: conta %s → %s (por %s)", u.login, acao,
                        (usuario_atual() or ADMIN_PRINCIPAL)["login"])
    finally:
        db.close()
    return RedirectResponse("/admin/usuarios", status_code=303)
