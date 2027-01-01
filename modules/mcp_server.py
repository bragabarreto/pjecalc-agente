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
   faz o resumo e a prévia). A prévia é revisada e confirmada por uma pessoa:
   no site, ou no próprio chat (pjecalc_confirmar_previa), só a pedido
   expresso dela — o assistente nunca confirma por iniciativa própria.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from modules import partes_pje
from modules import cofre_sessao
from modules import sigilo_sessao


def _registrar_retificacao() -> None:
    """Liga "Retificar cálculo" à etapa que roda dentro do PJE-Calc.
    PJECALC_RETIFICAR=0 desliga: as ferramentas preparam e recusam a execução."""
    if os.environ.get("PJECALC_RETIFICAR", "1") == "0":
        return
    from modules import retificacao, retificacao_pjecalc
    retificacao.registrar_acionador(retificacao_pjecalc.acionar)


_registrar_retificacao()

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
resumos e as prévias desta conta, alterar dados das prévias, confirmar uma prévia quando você
pedir no chat, colocar o cálculo confirmado na fila e consultar o resultado.</p>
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
0. Se a sentença ou os documentos (contracheques, cartões de ponto, TRCT, CCT) estiverem em ARQUIVO anexado, você não consegue repassá-los: chame pjecalc_enviar_arquivo, mostre o link ao usuário e espere ele dizer "pronto". Não transcreva documentos longos à mão.
1. pjecalc_extrair_iniciar com o TEXTO INTEGRAL da sentença e/ou o envio do passo 0 → devolve a sessão.
2. pjecalc_extrair_estado até a fase "resumo_pronto" (a extração leva de 1 a 3 minutos; consulte no máximo a cada 20 segundos). Mostre o resumo INTEIRO ao usuário, sem resumir.
3. Se o usuário apontar erro ou trouxer documento novo, pjecalc_extrair_corrigir com as palavras dele (e o envio, se houver arquivo); volte ao passo 2. Quando ele aprovar, pjecalc_extrair_confirmar.
4. pjecalc_extrair_estado até a fase "previa_pronta" e entregue o link da prévia. A prévia é revisada e CONFIRMADA PELO USUÁRIO — você não confirma por conta própria, e não deve dizer que o cálculo está pronto antes disso.
4a. CPF/CNPJ das partes: a sentença quase nunca os traz. Se houver nesta conversa o conector de leitura do PJe com a ferramenta enviar_partes_ao_pjecalc, com a prévia pronta e ANTES da confirmação chame pjecalc_receber_partes e passe o bilhete àquela ferramenta: os números vão direto do PJe para a prévia, sem aparecer na conversa. Não os peça ao usuário nem os copie de peça do processo. Se a ferramenta não existir ou falhar, diga em uma frase que ficaram em branco e que podem ser digitados na tela da prévia (não mudam os valores).
4b. Com a prévia pronta (em qualquer dos modos), faça a conferência de conformidade: pjecalc_conferir_previa devolve a prévia, a sentença e o roteiro. Apresente os achados (divergência, falta, sobra, dúvida) com o trecho da sentença e o campo a corrigir; as correções podem ser feitas pelo usuário na tela da prévia ou por você, com pjecalc_alterar_previa, DEPOIS de ele aprovar cada uma. Confira de novo após alterar.
4c. Confirmação da prévia: é decisão do usuário. Ele pode confirmar no site ou pedir a você, aqui no chat. Antes de chamar pjecalc_confirmar_previa, mostre o que ficou em aberto na conferência (ou diga que não há pendências) e espere ele dizer, com as palavras dele, que confirma. Nunca confirme por iniciativa própria, nem por "ok" dado a outra pergunta.
5. Depois de confirmada a prévia (no site ou por pjecalc_confirmar_previa) e de o usuário mandar executar, pjecalc_executar. O cálculo entra numa fila (um por vez) e leva de 10 a 40 minutos.
6. Acompanhamento: logo após pjecalc_executar, chame pjecalc_acompanhar com ja_informado=0 e repita, sempre com o último percentual que você informou. A ferramenta espera até 40 segundos e devolve quando o andamento cruza a próxima dezena (10%, 20%… 100%): a cada dezena nova, escreva UMA linha ao usuário ("Andamento: 40% — Verbas (3 de 7)"); quando ela disser que não há novidade, não escreva nada e chame de novo. O conector não consegue mandar mensagens sozinho — o aviso só chega enquanto você estiver chamando. Se o usuário preferir não esperar, pare e diga que ele pode perguntar depois (pjecalc_status mostra o percentual e as últimas linhas do registro).
7. Em 100%, pjecalc_resultado: links do .PJC e do relatório para o usuário, e a conferência prévia × PJC com as pendências (inclusive de VALORES: esperado × encontrado).
7b. Conferência do cálculo pronto: você não precisa (nem consegue) baixar os links. Leia o cálculo com pjecalc_ler_pjc (modo resumo: ocorrências de cada verba, FGTS por competência, contribuição social, imposto de renda, honorários, custas e totais) e o relatório com pjecalc_ler_relatorio, e confira os NÚMEROS contra a sentença e os documentos. Erro que se corrige pela prévia: mostre ao usuário, aplique com pjecalc_alterar_previa o que ele aprovar e reexecute SÓ a pedido dele; depois compare as duas execuções com pjecalc_ler_pjc modo=comparar. Ajuste que só pode ser feito dentro do PJE-Calc: o usuário corrige lá e devolve o cálculo (pjecalc_enviar_arquivo → pjecalc_enviar_calculo_corrigido), e o aplicativo aprende com a diferença entre os dois arquivos.
8. Aprendizado (o aplicativo melhora com cada cálculo; nada disto altera o cálculo): ao corrigir a prévia com pjecalc_alterar_previa, preencha `motivo` em cada alteração (o trecho da sentença e o que o usuário disse). O que foi constatado na conversa e não virou alteração — erro de leitura da sentença corrigido no seu resumo (modo A), pendência da execução, divergência no .PJC ou no relatório — registre com pjecalc_registrar_aprendizado, só o que o usuário confirmou. Ao entregar o resultado, diga ao usuário que, se ele corrigir o cálculo no PJE-Calc, pode enviar o cálculo corrigido — o .PJC, o relatório em PDF, ou os dois — e dizer o que corrigiu, para o aplicativo aprender (pjecalc_enviar_arquivo → pjecalc_enviar_calculo_corrigido). Se ele não corrigiu nada, faça UMA pergunta — "Quer que este cálculo entre no aprendizado do aplicativo?" — e, com o sim, chame pjecalc_confirmar_sem_correcao; não presuma a resposta nem faça interrogatório. Leve junto o que você já sabe pela conversa: se o texto da sentença mudou depois do cálculo (`sentenca_alterada` + o texto novo) e o que o caso tem de próprio (`particularidades`) — o acerto só confirma as regras cuja condição este caso tem; nem tudo que se aprende vale para todos os casos. pjecalc_aprendizado mostra o que foi aprendido e as contradições que aguardam a decisão dele. Ao entregar o resultado, chame também pjecalc_lacunas: é a lista do que o cálculo precisou e a sentença não entregou pronto. Se houver nesta conversa o conector do Banco de sentenças do magistrado, o que a liquidação precisou e a sentença não fixou, e toda regra de cálculo que ele decidir aqui, confira com as orientações de liquidação de lá (orientacoes_de_revisao): havendo orientação que diga o contrário, mostre as duas e pergunte se a nova substitui a antiga ou vale para situação específica; o que faltou na sentença vira, com o sim dele, orientação de elaboração lá (registrar_orientacao).

RETIFICAR CÁLCULO (qualquer ajuste ou correção em cálculo já liquidado e juntado: decisão de embargos de declaração que muda um ponto dele, outra decisão, ou erro percebido depois): comece SEMPRE pela conferência do passo (b), que diz se o cálculo dos autos é o guardado no Agente. Ajuste em competência de verba ou de reflexo, salário pago no mês (INSS), FGTS, honorários, custas, Correção, Juros e Multa, imposto de renda, multas e indenizações e horários de trabalho de dias do cartão de ponto (quando o cálculo tem jornada diária e o dia está dentro do período de um cartão) são feitos direto no cálculo importado, sem refazer pela prévia. Os demais pontos (critérios do cartão de ponto, base, período, histórico salarial, faltas, férias, dados do processo e do cálculo, contribuição social, verba que faltou, dia fora do período dos cartões) são feitos pela prévia guardada, só se a conferência disser que o cálculo dos autos é o guardado: pjecalc_alterar_previa, conferência do usuário, reexecução e pjecalc_ler_pjc com modo=comparar; se o cálculo dos autos foi alterado à mão, diga ao usuário que esse ponto tem de ser ajustado no PJE-Calc sobre o .PJC dos autos. (a) Leia nos autos, pelo conector de leitura do PJe, a planilha juntada: número do cálculo, data (e hora, se houver) da liquidação e os totais. (b) pjecalc_retificar_preparar com esses dados em `autos` e os `ajustes`, cada um com a razão no `motivo` (o trecho da decisão que manda a mudança ou o erro que se corrige). Se a resposta pedir os arquivos, peça ao usuário o .PJC e o relatório em PDF juntados ao processo (pjecalc_enviar_arquivo) e repita com `envio`; em cálculo sigiloso já encerrado é sempre assim. (c) Mostre o plano INTEIRO ao usuário (de quanto para quanto) e espere o sim dele, com as palavras dele; nunca execute por iniciativa própria nem por "ok" dado a outra pergunta. (d) pjecalc_retificar_executar e depois pjecalc_retificar_resultado: apresente em separado o que mudou por índice novo e o que mudou pela correção. O cálculo original nunca é alterado.

DADOS DO CÁLCULO: a sentença raramente traz todos (gozo de férias, salários mês a mês, FGTS depositado, valores pagos, jornada). Busque-os no processo inteiro, nesta ordem: o que o usuário informou ou anexou; os autos, por acesso direto, se houver na conversa um conector que leia o processo pelo número (o conector de leitura do PJe ou o Apoia, por exemplo) — contestação, recibos e avisos de férias, folhas, CTPS, extrato do FGTS, TRCT; e a sentença, que prevalece quando fixa o dado. Diga de que peça saiu cada dado. Só o que não estiver em lugar nenhum vira pergunta; se o usuário autorizar, fica o padrão do PJE-Calc, e você avisa o efeito.

Nunca invente dados da sentença, não altere o que o usuário escreveu nas correções e relate as pendências exatamente como vierem."""


def _ferramenta(nome: str, descricao: str, props: dict, obrig: list[str]) -> dict:
    return {"name": nome, "description": descricao,
            "inputSchema": {"type": "object", "properties": props, "required": obrig}}


_SESSAO = {"sessao": {"type": "string", "description": "Identificador da sessão devolvido por pjecalc_extrair_iniciar"}}
_ENVIO = {"envio": {"type": "string", "description": "Código devolvido por pjecalc_enviar_arquivo, depois que o usuário enviou os arquivos pelo link (opcional)"}}

_SIGILO = {"sigilo": {"type": "string", "enum": ["segredo", "documento"], "description": "Só quando o conector de leitura do PJe disser: 'segredo' se o processo corre em segredo de justiça; 'documento' se é processo público e o cálculo usa documento sigiloso. Omitir nos demais."}}

_SECOES_PJC = ("totais", "verbas", "historicos", "fgts", "contribuicao_social",
               "imposto_de_renda", "honorarios", "custas")

FERRAMENTAS = [
    _ferramenta("pjecalc_enviar_arquivo",
                "Use quando a sentença ou os documentos do processo (contracheques, cartões de "
                "ponto, TRCT, CCT) estão em ARQUIVO anexado ao chat: você não consegue repassar o "
                "arquivo, então esta ferramenta devolve um link pessoal (30 minutos) em que o "
                "próprio usuário escolhe os arquivos no navegador.",
                {**_SIGILO}, []),
    _ferramenta("pjecalc_extrair_iniciar",
                "Envia uma sentença trabalhista para extração: o texto integral, e/ou os arquivos "
                "que o usuário enviou pelo link de pjecalc_enviar_arquivo. "
                "Devolve a sessão; o resumo de validação fica pronto em 1 a 3 minutos.",
                {"texto_sentenca": {"type": "string", "description": "Texto integral da sentença (e de decisões de embargos, se houver). Dispensável se a sentença foi enviada em arquivo."},
                 **_ENVIO, **_SIGILO},
                []),
    _ferramenta("pjecalc_extrair_estado",
                "Consulta a extração: fase atual, resumo de validação, erro explicado ou link da prévia.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_extrair_corrigir",
                "Envia correções do usuário ao resumo de validação e/ou documentos novos "
                "(enviados pelo link de pjecalc_enviar_arquivo); a IA refaz o resumo.",
                {**_SESSAO, "correcoes": {"type": "string", "description": "Correções, nas palavras do usuário"},
                 **_ENVIO},
                ["sessao"]),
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
                 "texto_sentenca": {"type": "string", "description": "Texto da sentença (opcional)"},
                 **_SIGILO},
                ["dados"]),
    _ferramenta("pjecalc_conferir_previa",
                "Conferência de conformidade: devolve a prévia atual do cálculo, o texto da sentença "
                "e o roteiro para você verificar se a prévia é 100% fiel à condenação. Só leitura. "
                "Use sempre que a prévia ficar pronta, antes de o usuário confirmar, e quando ele pedir.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_alterar_previa",
                "Altera qualquer dado ou parâmetro da prévia do cálculo (é o que a automação vai "
                "seguir). Leia antes a prévia com pjecalc_conferir_previa e use os caminhos dela. "
                "As alterações de uma chamada são aplicadas em ordem e gravadas todas ou nenhuma; a "
                "prévia é validada pelas regras do sistema antes de gravar. Não confirma a prévia: "
                "depois de alterar, o usuário revisa e confirma (no site ou pedindo a você). Altere "
                "só o que o usuário aprovou. Verba dividida em 20/03/2023 pela regra da OJ 394 / Tema 9 "
                "do TST (a 2ª termina em \" - OJ 394\") que a sentença não mandou dividir: não apague a 2ª "
                "nem mexa nos períodos, que a regra divide de novo; defina `parametros.nao_dividir_oj_394` "
                "= true na 1ª, e as duas voltam a ser uma, de vez.",
                {**_SESSAO,
                 "alteracoes": {"type": "array", "description":
                     "Lista de alterações. Definir campo: {\"caminho\": \"verbas_principais[2].parametros.periodo_inicio\", "
                     "\"valor\": \"01/01/2026\"}. Acrescentar item a uma lista: caminho terminado em [+] "
                     "(ex.: \"verbas_principais[+]\") com o item completo em valor. Remover item ou limpar campo: "
                     "{\"caminho\": ..., \"remover\": true}. Índices começam em 0 e valem para o estado "
                     "após as alterações anteriores da mesma chamada (remova do maior índice para o menor).",
                     "items": {"type": "object", "properties": {
                         "caminho": {"type": "string"}, "valor": {}, "remover": {"type": "boolean"},
                         "motivo": {"type": "string", "description":
                             "Por que a prévia estava errada neste ponto: o trecho da sentença ou do "
                             "documento e o que o usuário disse. Alimenta o aprendizado do aplicativo."}},
                         "required": ["caminho"]}},
                 "reabrir": {"type": "boolean", "description": "Só a pedido expresso do usuário: alterar uma prévia que ele já confirmou (a confirmação é desfeita)"}},
                ["sessao", "alteracoes"]),
    _ferramenta("pjecalc_receber_partes",
                "Prepara a prévia para receber o CPF/CNPJ do reclamante e do reclamado direto do PJe. "
                "Devolve um bilhete de uso único (10 minutos) para a ferramenta enviar_partes_ao_pjecalc "
                "do conector de leitura do PJe, que envia os números de aplicativo para aplicativo: eles "
                "não aparecem na conversa. Só preenche o que estiver vazio e nada mais altera na prévia. "
                "Use com a prévia pronta, antes da confirmação, quando esses números faltarem.",
                {**_SESSAO,
                 "reabrir": {"type": "boolean", "description": "Só a pedido expresso do usuário: preencher uma prévia que ele já confirmou (a confirmação é desfeita)"}},
                ["sessao"]),
    _ferramenta("pjecalc_confirmar_previa",
                "Confirma a prévia do cálculo em nome do usuário, liberando a automação — o mesmo "
                "que o botão Confirmar do site. SOMENTE a pedido expresso do usuário nesta conversa, "
                "depois de ele ter visto a conferência (pjecalc_conferir_previa) e o que ficou em "
                "aberto. Nunca por iniciativa sua. Não inicia a automação: para isso, pjecalc_executar.",
                {**_SESSAO,
                 "usuario_pediu": {"type": "boolean", "description":
                     "true somente se o usuário pediu, com as palavras dele, para confirmar esta prévia"}},
                ["sessao", "usuario_pediu"]),
    _ferramenta("pjecalc_consultar_reclamada",
                "Consulta pelo CNPJ da reclamada, nos dados abertos da Receita Federal: (1) se ela é "
                "optante do Simples Nacional e em que período do contrato; (2) a atividade econômica, "
                "como consta na tabela do PJE-Calc, e o SAT/RAT correspondente. Use quando há "
                "contribuição social e a decisão não trata do Simples nem do SAT/RAT (o que a decisão "
                "diz prevalece). A extração do site já faz esta consulta sozinha ao gerar a prévia; "
                "use a ferramenta para conferir ou quando a prévia veio sem `empregador_cs`. Para "
                "gravar, use pjecalc_alterar_previa no caminho `empregador_cs` depois de o usuário aprovar.",
                {"sessao": {"type": "string", "description": "Sessão do cálculo: usa o CNPJ que está na prévia, que não aparece na conversa. No lugar de cnpj"},
                 "cnpj": {"type": "string", "description": "CNPJ da reclamada empregadora (devedora principal), com ou sem pontuação"},
                 "data_admissao": {"type": "string", "description": "DD/MM/AAAA (recorta o período do Simples ao contrato)"},
                 "data_demissao": {"type": "string", "description": "DD/MM/AAAA — use a data de término do cálculo (inclui a projeção do aviso)"}},
                []),
    _ferramenta("pjecalc_preferencias",
                "Mostra ou grava as PREFERÊNCIAS do usuário: o que usar quando a sentença é omissa "
                "(tipo de SELIC, Súmula 439 nos danos morais, consultar o Simples da reclamada). "
                "acao=\"ver\" devolve as perguntas, as opções e a escolha atual; acao=\"definir\" grava "
                "`preferencias` ({chave: valor}; \"padrao\" volta ao padrão do sistema). Use quando o "
                "usuário pedir para configurar como prefere os cálculos; apresente uma pergunta por vez "
                "e grave só o que ele escolher. Valem para as próximas prévias; a sentença sempre prevalece.",
                {"acao": {"type": "string", "enum": ["ver", "definir"]},
                 "preferencias": {"type": "object", "description": "Só com acao=definir: {chave: valor}"}},
                ["acao"]),
    _ferramenta("pjecalc_executar",
                "Coloca na fila a automação do PJE-Calc. Só funciona depois que a prévia foi "
                "confirmada (no site ou por pjecalc_confirmar_previa). Use reexecutar=true apenas a pedido expresso do usuário.",
                {**_SESSAO, "reexecutar": {"type": "boolean", "description": "Refazer um cálculo já executado ou interrompido"}},
                ["sessao"]),
    _ferramenta("pjecalc_status",
                "Situação da automação neste instante: percentual de andamento, etapa, posição na fila e últimas linhas do registro.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_acompanhar",
                "Acompanha a automação e avisa a cada 10% de andamento (0 a 100%). Espera até 40 "
                "segundos e devolve quando o andamento cruza a próxima dezena acima de ja_informado, "
                "com a linha a repassar ao usuário. Chame repetidamente após pjecalc_executar, "
                "passando sempre o último percentual que você informou.",
                {**_SESSAO, "ja_informado": {"type": "integer", "description": "Último percentual que você já informou ao usuário (0 na primeira chamada)"}},
                ["sessao"]),
    _ferramenta("pjecalc_resultado",
                "Resultado do cálculo: links do .PJC e do relatório (para o USUÁRIO baixar), "
                "execuções da sessão, conferência prévia × PJC — verbas, reflexos e VALORES "
                "(esperado × encontrado) — e pendências. Para você mesmo ler os arquivos, use "
                "pjecalc_ler_pjc e pjecalc_ler_relatorio.",
                _SESSAO, ["sessao"]),
    _ferramenta("pjecalc_ler_pjc",
                "Lê o .PJC gerado, no servidor, e devolve o CONTEÚDO (sem link — use esta ferramenta "
                "em vez de tentar baixar o arquivo). modo=\"resumo\" (padrão): por verba, cada "
                "ocorrência vigente (data, devido, pago, diferença); FGTS por competência (base do "
                "histórico, base das verbas, depositado, valor, multa); contribuição social e imposto "
                "de renda; honorários (base e valor), custas e totais da liquidação. modo=\"integral\": "
                "o XML em partes. modo=\"comparar\": só os valores que mudaram entre duas execuções "
                "(verba, competência, antes, depois). As respostas vêm em partes de ~30 mil "
                "caracteres: havendo next_offset, chame de novo com ele. Use para conferir o cálculo "
                "contra a sentença e os documentos antes de dizer que está correto.",
                {**_SESSAO,
                 "modo": {"type": "string", "enum": ["resumo", "integral", "comparar"]},
                 "execucao": {"type": "string", "description": "Qual execução: número de ordem (1, 2…) ou horário (ex.: \"16:13\"). Padrão: a última"},
                 "comparar_com": {"type": "string", "description": "Só no modo comparar: a execução ANTERIOR (número ou horário). Padrão: a que precede `execucao`"},
                 "secao": {"type": "string", "enum": list(_SECOES_PJC), "description": "Só no modo resumo: devolve apenas esta seção"},
                 "verba": {"type": "string", "description": "Só no modo resumo: apenas as verbas cujo nome contém este texto"},
                 "offset": {"type": "integer", "description": "next_offset da resposta anterior (0 na primeira)"}},
                ["sessao"]),
    _ferramenta("pjecalc_ler_relatorio",
                "Lê o relatório do cálculo em PDF (PJE-Calc > Operações > Imprimir), gerado ao fim de "
                "cada execução, e devolve o TEXTO extraído, página a página, em partes de ~30 mil "
                "caracteres (havendo next_offset, chame de novo com ele). Sem link.",
                {**_SESSAO,
                 "execucao": {"type": "string", "description": "Número de ordem ou horário da execução. Padrão: a última"},
                 "paginas": {"type": "string", "description": "Ex.: \"3\", \"2-5\", \"1,4-6\". Padrão: todas"},
                 "offset": {"type": "integer", "description": "next_offset da resposta anterior (0 na primeira)"}},
                ["sessao"]),
    _ferramenta("pjecalc_encerrar_sigiloso",
                "Encerra um cálculo marcado como sigiloso: apaga do servidor a prévia, a sentença, os anexos, "
                "o .PJC, o relatório e o registro da execução, e o cálculo deixa de abrir; em seguida exclui o cálculo "
                "de dentro do PJE-Calc do servidor (em segundo plano: chame de novo para saber o resultado). NÃO TEM VOLTA. "
                "Só chame quando o usuário pedir e disser que já baixou os arquivos; para retificar depois, "
                "será preciso enviar de novo o .PJC e o relatório juntados ao processo (fica guardado só um código "
                "de conferência de cada .PJC, sem conteúdo do processo).",
                {**_SESSAO,
                 "baixei_os_arquivos": {"type": "boolean", "description": "O usuário disse, nesta conversa, que já baixou o .PJC e o relatório"},
                 "confirmado_pelo_usuario": {"type": "boolean", "description": "O usuário pediu, nesta conversa, o encerramento deste cálculo"}},
                ["sessao", "baixei_os_arquivos", "confirmado_pelo_usuario"]),
    _ferramenta("pjecalc_retificar_preparar",
                "RETIFICAR CÁLCULO, passo 1 (só lê e compara; não altera nada): prepara a correção de um cálculo já "
                "liquidado, por qualquer razão: decisão de embargos de declaração, outra decisão ou erro percebido depois. Compara a planilha juntada "
                "aos autos (`autos`: o que o conector de leitura do PJe leu dela) com a guardada no Agente. Se tudo "
                "coincidir, usa o .PJC guardado; se algo diferir, se não houver cálculo guardado ou se o cálculo "
                "sigiloso já foi encerrado, responde pedindo o .PJC e o relatório em PDF juntados ao processo "
                "(pjecalc_enviar_arquivo → `envio`). Devolve o plano (antes → depois de cada ajuste) e o código do "
                "plano. Faz direto no cálculo importado: ajuste numa competência de verba ou de reflexo, salário já pago "
                "no mês (alíquota do INSS do reclamante) e os campos de Correção, Juros e Multa. Qualquer outro ponto "
                "do cálculo (jornada, base, período, FGTS, honorários, verba nova) entra pelo caminho geral: "
                "pjecalc_alterar_previa + reexecução + pjecalc_ler_pjc modo=comparar, depois de esta ferramenta "
                "confirmar que o cálculo dos autos é o guardado.",
                {"sessao": {"type": "string", "description": "Sessão do cálculo guardado no Agente. Omitir se não houver"},
                 "autos": {"type": "object", "description": "Da planilha juntada aos autos: numero_calculo, data_liquidacao (dd/mm/aaaa), hora_liquidacao (se o relatório trouxer) e totais {rótulo do relatório: valor}. Dispensado quando os arquivos vêm por `envio`"},
                 "ajustes": {"type": "array", "items": {"type": "object"},
                             "description": "Cada ajuste leva `motivo` (trecho da decisão, de embargos ou outra, ou o erro que se corrige) e um destes formatos. (1) Ocorrência de verba ou de reflexo: verba (nome no PJE-Calc; o reflexo pelo nome completo, '... SOBRE ...'), competencia (MM/AAAA), campo (quantidade | valor_devido | valor_pago | ativa), valor. (2) Salário já pago no mês, na Contribuição Social: campo=salario_pago, competencia, valor. (3) FGTS, Honorários, Custas e Correção, Juros e Multa: parametro (campo da prévia, ex.: honorarios.0.aliquota_pct, fgts.multa.ativa, correcao_juros_multa.aplicar_juros_fase_pre_judicial), valor. (4) Horários de trabalho (só em cálculo que tem jornada diária no Cartão de Ponto): jornada = lista dos dias alterados, cada um com data (DD/MM/AAAA) e horarios (entrada, saída, entrada, saída… em HH:MM; lista vazia = dia sem trabalho); todos os dias num único ajuste. Se mudou só a quantidade de horas de um mês, use o formato (1) com campo=quantidade"},
                 **_ENVIO, **_SIGILO},
                ["ajustes"]),
    _ferramenta("pjecalc_retificar_executar",
                "RETIFICAR CÁLCULO, passo 2: importa no PJE-Calc uma CÓPIA do .PJC, liquida sem alterar, aplica os "
                "ajustes do plano e liquida de novo. O cálculo original fica guardado, intacto. Só chame depois de "
                "mostrar o plano ao usuário e de ele dizer, com as palavras dele, que sim.",
                {**_SESSAO,
                 "retificacao": {"type": "string", "description": "Identificador devolvido por pjecalc_retificar_preparar"},
                 "codigo_do_plano": {"type": "string", "description": "Código do plano que o usuário viu"},
                 "confirmado_pelo_usuario": {"type": "boolean", "description": "O usuário viu o plano e disse, nesta conversa, que pode alterar e liquidar"}},
                ["sessao", "retificacao", "codigo_do_plano", "confirmado_pelo_usuario"]),
    _ferramenta("pjecalc_retificar_resultado",
                "RETIFICAR CÁLCULO, passo 3: situação e resultado da retificação — os totais antes e depois, com o "
                "efeito de índice novo (tabelas atualizadas desde a liquidação original) separado do efeito da correção.",
                {**_SESSAO,
                 "retificacao": {"type": "string", "description": "Identificador da retificação. Padrão: a última da sessão"}},
                ["sessao"]),
    _ferramenta("pjecalc_meus_calculos",
                "Lista os cálculos da conta, do mais recente para o mais antigo.",
                {"busca": {"type": "string", "description": "Número do processo ou nome da parte (opcional)"}},
                []),
    _ferramenta("pjecalc_registrar_aprendizado",
                "Registra, para o APRENDIZADO do aplicativo, o que você e o usuário constataram neste "
                "cálculo e o aplicativo não tem como ver sozinho: erro de leitura da sentença apontado "
                "na conversa (etapa extracao), campo da prévia corrigido e por quê (previa), o que a "
                "execução deixou pendente ou lançou diferente da prévia (automacao) e divergência "
                "vista no .PJC ou no relatório (arquivos). Só o que o usuário disse ou confirmou; "
                "nunca hipótese sua. Não cria regra na hora: os registros entram na análise feita "
                "quando a prévia é confirmada e quando o PJC definitivo é enviado. Alterações feitas "
                "com pjecalc_alterar_previa já são registradas pelo campo `motivo` — não repita aqui.",
                {**_SESSAO,
                 "observacoes": {"type": "array", "items": {"type": "object", "properties": {
                     "etapa": {"type": "string", "enum": ["extracao", "previa", "automacao", "arquivos"]},
                     "verba": {"type": "string", "description": "Verba, reflexo ou seção (ex.: FGTS, Honorários)"},
                     "campo": {"type": "string", "description": "Campo ou aspecto (ex.: periodo, base de cálculo, verba deferida)"},
                     "de": {"type": "string", "description": "Como estava"},
                     "para": {"type": "string", "description": "Como é o correto"},
                     "motivo": {"type": "string", "description": "Trecho da sentença ou do documento e o que o usuário disse"}},
                     "required": ["etapa", "motivo"]}},
                 "usuario_confirmou": {"type": "boolean", "description": "true somente se o usuário disse ou confirmou cada observação nesta conversa"}},
                ["sessao", "observacoes", "usuario_confirmou"]),
    _ferramenta("pjecalc_enviar_calculo_corrigido",
                "Recebe, para o APRENDIZADO do aplicativo, o cálculo que o usuário corrigiu no PJE-Calc "
                "depois de receber o resultado: o arquivo .PJC, o relatório em PDF, ou os dois, mais a "
                "explicação dele sobre o que corrigiu e por quê. Com o .PJC, o aplicativo compara "
                "parâmetro a parâmetro com o que a automação gerou; só com o PDF, compara os relatórios "
                "(valores) e depende da explicação para achar a causa — por isso `explicacao` é "
                "obrigatória quando não há .PJC. Não altera o cálculo. Antes, gere o link com "
                "pjecalc_enviar_arquivo e peça ao usuário para enviar os arquivos por ele (a sentença "
                "nova, se o texto mudou, vai no campo da sentença).",
                {**_SESSAO,
                 "envio": {"type": "string", "description": "Código do envio (pjecalc_enviar_arquivo) com o .PJC e/ou o PDF corrigidos"},
                 "explicacao": {"type": "string", "description": "O que o usuário corrigiu e por quê, com as palavras dele (obrigatória se só houver o PDF)"},
                 "sentenca_alterada": {"type": "boolean", "description": "true se o usuário disse que o texto da sentença mudou depois do cálculo gerado"},
                 "sentenca_texto": {"type": "string", "description": "Texto integral da sentença nova, se o usuário a colou na conversa (senão, o arquivo do envio)"}},
                ["sessao", "envio"]),
    _ferramenta("pjecalc_confirmar_sem_correcao",
                "Inclui no APRENDIZADO do aplicativo o cálculo como a automação o gerou, sem correção "
                "feita no PJE-Calc: conta como acerto. Chame só depois de UMA pergunta ao usuário — "
                "\"Quer que este cálculo entre no aprendizado do aplicativo?\" — e da resposta sim. "
                "Ganham confiança apenas as regras aprendidas cuja CONDIÇÃO está presente neste caso "
                "(o aplicativo confere uma a uma); as contradições pendentes que o cálculo toca "
                "recebem o caso como evidência. Passe em `particularidades` o que este caso tem de "
                "próprio e em `sentenca_alterada` se o texto da sentença mudou depois do cálculo — "
                "pelo que o usuário disse e pelo que você viu na conversa; não faça perguntas a mais "
                "por isso. Não altera o cálculo nem cria regra. Se o usuário corrigiu algo no "
                "PJE-Calc, o caminho é pjecalc_enviar_calculo_corrigido.",
                {**_SESSAO,
                 "usuario_autorizou": {"type": "boolean", "description": "true somente se o usuário respondeu sim, nesta conversa, à pergunta se o cálculo entra no aprendizado"},
                 "particularidades": {"type": "string", "description": "O que este caso tem de próprio (condições em que o cálculo vale), com as palavras do usuário ou constatado na conversa; vazio se nada"},
                 "sentenca_alterada": {"type": "boolean", "description": "true se o texto da sentença mudou depois do cálculo gerado (dito pelo usuário ou constatado na conversa)"},
                 "sentenca_texto": {"type": "string", "description": "Texto integral da sentença nova, se mudou e está na conversa"},
                 "envio": {"type": "string", "description": "Código do envio (pjecalc_enviar_arquivo) com o arquivo da sentença nova, se ela mudou e não está na conversa"}},
                ["sessao", "usuario_autorizou"]),
    _ferramenta("pjecalc_aprendizado",
                "O que o aplicativo aprendeu com um cálculo (registros, análise da revisão da prévia, "
                "análise do PJC definitivo) e, para o administrador, as contradições entre regras "
                "aprendidas que aguardam a decisão dele. Sem `sessao`, mostra só as contradições.",
                {"sessao": {"type": "string", "description": "Identificador do cálculo (opcional)"}},
                []),
    _ferramenta("pjecalc_lacunas",
                "O que este cálculo precisou e a sentença (ou a extração) não entregou pronto: "
                "campos que a validação deu por faltantes, valores que ficaram para informar na "
                "prévia, cada correção feita na extração e na prévia com o motivo, e o que a "
                "automação deixou pendente. Só lê; não altera o cálculo nem cria regra. Use ao "
                "entregar o resultado: serve para separar, COM O USUÁRIO, o que foi erro de "
                "leitura do aplicativo (fica no aprendizado daqui) do que a SENTENÇA deixou de "
                "fixar — e isto, se houver na conversa o conector do Banco de sentenças, vira "
                "orientação de elaboração lá, com o sim dele.",
                {**_SESSAO}, ["sessao"]),
    _ferramenta("pjecalc_decidir_contradicao",
                "Registra a decisão do usuário (administrador) sobre uma contradição do aprendizado: "
                "manter (vale a regra atual), alterar (vale a nova) ou particularidade (há algo que "
                "distingue os dois casos — passe a explicação com as palavras dele; o aplicativo pode "
                "devolver uma pergunta, que você repassa). Nunca decida por ele.",
                {"id": {"type": "string", "description": "id da contradição (de pjecalc_aprendizado)"},
                 "decisao": {"type": "string", "enum": ["manter", "alterar", "particularidade"]},
                 "explicacao": {"type": "string", "description": "Só com decisao=particularidade"},
                 "usuario_pediu": {"type": "boolean", "description": "true somente se o usuário escolheu nesta conversa"}},
                ["id", "decisao", "usuario_pediu"]),
]


class ErroFerramenta(Exception):
    """Mensagem para o usuário, em linguagem natural."""


# ── envio de arquivos (link pessoal, 30 min) ─────────────────────────────────
# O assistente não consegue repassar o arquivo anexado ao chat. Ele entrega ao
# usuário um link pessoal; o usuário escolhe os arquivos no navegador; a
# extração seguinte (ou a correção) os recebe pelo código do envio.

_TTL_ENVIO = 30 * 60
_RE_ENVIO = __import__("re").compile(r"[A-Za-z0-9_-]{30,60}")


def _envios_dir():
    from modules import webapp_extracao as WE
    d = WE._STORE_DIR.parent / "envios_mcp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _envio_ler(codigo: str) -> dict | None:
    """Envio existente e dentro da validade; senão None."""
    if not _RE_ENVIO.fullmatch(codigo or ""):
        return None
    f = _envios_dir() / codigo / "envio.json"
    if not f.exists():
        return None
    e = json.loads(f.read_text(encoding="utf-8"))
    return e if e.get("expira_ts", 0) > time.time() else None


def _envio_gravar(codigo: str, e: dict) -> None:
    (_envios_dir() / codigo / "envio.json").write_text(
        json.dumps(e, ensure_ascii=False), encoding="utf-8")


def _envio_limpar_vencidos() -> None:
    import shutil
    limite = time.time() - 86400
    for d in _envios_dir().iterdir():
        if d.is_dir() and d.stat().st_mtime < limite:
            shutil.rmtree(d, ignore_errors=True)


def _envio_consumir(args: dict, sid: str) -> list[dict]:
    """Move os arquivos do envio para a sessão de extração e devolve os metas.
    Sem `envio` nos argumentos devolve []."""
    import shutil
    from pathlib import Path

    from modules import webapp_extracao as WE
    from modules.acesso import usuario_atual
    codigo = str(args.get("envio") or "").strip()
    if not codigo:
        return []
    e = _envio_ler(codigo)
    if e is None or e.get("usuario_id") != (usuario_atual() or {"id": 0})["id"]:
        raise ErroFerramenta("Envio não encontrado ou vencido (o link vale 30 minutos). "
                             "Gere outro com pjecalc_enviar_arquivo.")
    if not e.get("arquivos"):
        raise ErroFerramenta("Nenhum arquivo chegou por esse link ainda. Peça ao usuário "
                             "para abrir o link, escolher os arquivos e clicar em Enviar.")
    destino = WE._sessao_dir(sid) / "files"
    n = sum(1 for _ in destino.iterdir())
    metas = []
    for i, m in enumerate(e["arquivos"]):
        origem = Path(m["caminho"])
        alvo = destino / f"m{n + i}_{origem.name}"
        shutil.move(str(origem), str(alvo))
        cofre_sessao.cifra_no_lugar(alvo, sid)      # o envio chega antes de existir sessão: cifra ao entrar nela
        metas.append({**m, "caminho": str(alvo)})
    shutil.rmtree(_envios_dir() / codigo, ignore_errors=True)
    return metas


_PAGINA_ENVIO = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Enviar arquivos — Agente PJE-Calc</title>
<body style="font-family:'Segoe UI',Arial,sans-serif;background:#f5f6fa;margin:0;padding:24px">
<form method="post" enctype="multipart/form-data" style="background:#fff;padding:28px;
border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.1);max-width:560px;margin:0 auto">
<h2 style="color:#1a3a6b;margin:0 0 8px">Enviar arquivos do processo</h2>
<p style="color:#6c757d;font-size:.9em;margin:0 0 16px">Este link é pessoal e vale 30 minutos.
Aceita PDF, DOCX, TXT, planilhas e fotos, até 15 MB por arquivo.</p>
{aviso}{ja}
<label style="font-weight:600">Sentença (e decisão de embargos, se houver)</label>
<input type="file" name="arquivo_sentenca" style="display:block;margin:6px 0 16px">
<label style="font-weight:600">Outros documentos (contracheques, cartões de ponto, TRCT, CCT…)</label>
<input type="file" name="documentos" multiple style="display:block;margin:6px 0 8px">
<input type="text" name="contexto" placeholder="O que são esses documentos (opcional)"
style="width:100%;box-sizing:border-box;padding:8px;border:1px solid #ced4da;border-radius:6px;margin-bottom:16px">
<button style="width:100%;padding:10px;background:#1a3a6b;color:#fff;border:0;
border-radius:6px;font-weight:600;cursor:pointer">Enviar</button>
</form></body></html>"""


def _pagina_envio(e: dict, aviso: str = "") -> str:
    ja = ""
    if e.get("arquivos"):
        itens = "".join(f"<li>{escape(m['nome'])}</li>" for m in e["arquivos"])
        ja = (f'<div style="background:#e8f5e9;border-radius:6px;padding:10px 14px;margin-bottom:16px">'
              f'<strong>Recebido:</strong><ul style="margin:6px 0 0 18px;padding:0">{itens}</ul>'
              f'<p style="margin:8px 0 0">Volte à conversa e responda <strong>pronto</strong>. '
              f'Se faltou algum arquivo, envie abaixo.</p></div>')
    if aviso:
        aviso = (f'<div style="background:#fdecea;border-radius:6px;padding:10px 14px;'
                 f'margin-bottom:16px">{escape(aviso)}</div>')
    return _PAGINA_ENVIO.format(aviso=aviso, ja=ja)


_ENVIO_INVALIDO = HTMLResponse(
    "<p style=\"font-family:sans-serif\">Este link não existe ou venceu (vale 30 minutos). "
    "Peça outro ao assistente.</p>", status_code=404)


@router_mcp.get("/mcp/envio/{codigo}", response_class=HTMLResponse)
async def envio_form(codigo: str):
    e = _envio_ler(codigo)
    return _pagina_envio(e) if e else _ENVIO_INVALIDO


@router_mcp.post("/mcp/envio/{codigo}", response_class=HTMLResponse)
async def envio_receber(codigo: str, request: Request):
    from modules import webapp_extracao as WE
    e = _envio_ler(codigo)
    if e is None:
        return _ENVIO_INVALIDO
    form = await request.form()
    sdir = _envios_dir() / codigo
    (sdir / "files").mkdir(exist_ok=True)
    ctx = str(form.get("contexto") or "").strip()[:200]
    ups = [(u, "sentença/decisão principal") for u in form.getlist("arquivo_sentenca")]
    ups += [(u, ctx) for u in form.getlist("documentos")]
    ups = [(u, c) for u, c in ups if hasattr(u, "filename") and u.filename]
    recusados = []
    for u, c in ups:
        if len(e["arquivos"]) >= WE._MAX_EXTRAS + 1:
            recusados.append(u.filename)
            continue
        meta = await WE._salvar_upload(u, sdir, len(e["arquivos"]), c, eh_imagem=False)
        if meta:
            e["arquivos"].append(meta)
        else:
            recusados.append(u.filename)
    _envio_gravar(codigo, e)
    aviso = ""
    if recusados:
        aviso = ("Não foi possível receber: " + ", ".join(recusados) +
                 f" (vazio, acima de 15 MB ou além do limite de {WE._MAX_EXTRAS + 1} arquivos).")
    elif not ups:
        aviso = "Escolha ao menos um arquivo."
    return _pagina_envio(e, aviso)


def _t_enviar_arquivo(args: dict, base: str) -> str:
    from modules.acesso import usuario_atual
    _envio_limpar_vencidos()
    codigo = secrets.token_urlsafe(32)
    (_envios_dir() / codigo / "files").mkdir(parents=True)
    _envio_gravar(codigo, {"usuario_id": (usuario_atual() or {"id": 0})["id"],
                           "expira_ts": time.time() + _TTL_ENVIO, "arquivos": [],
                           "sigilo": _sigilo_pedido(args)})
    return (f"Link pessoal para o usuário enviar os arquivos (vale 30 minutos):\n"
            f"{base}/mcp/envio/{codigo}\n\n"
            f"envio: {codigo}\n"
            "Mostre o link e peça para ele responder \"pronto\" depois de enviar. Então chame "
            "pjecalc_extrair_iniciar com este envio (sentença em arquivo e documentos) ou "
            "pjecalc_extrair_corrigir com sessao + envio (documentos novos numa extração em curso).")


# ── Download por link assinado (07/12/2026) ──────────────────────────────────
# O conector entrega o .PJC e o relatório PDF na conversa com um link que abre
# com UM clique, sem o login do site: a assinatura HMAC (segredo do acesso) e a
# validade embutidas no caminho são a credencial. Só o conector gera o link, e
# só para sessão da própria conta (`_exigir_sessao`).
_TTL_ARQUIVO = 24 * 3600
_TIPOS_ARQUIVO = ("pjc", "pdf")


def _segredo_links() -> bytes:
    from modules.acesso import _credenciais
    cred = _credenciais() or {}
    return (cred.get("segredo") or os.environ.get("APP_SECRET") or "pjecalc-local").encode()


def _assinar_arquivo(sid: str, tipo: str, exp: int) -> str:
    import hmac as _hmac
    msg = f"{sid}|{tipo}|{exp}".encode()
    return _hmac.new(_segredo_links(), msg, hashlib.sha256).hexdigest()[:40]


def link_arquivo(base: str, sid: str, tipo: str, agora: float | None = None) -> str:
    exp = int((agora if agora is not None else time.time()) + _TTL_ARQUIVO)
    return f"{base}/mcp/arquivo/{sid}/{tipo}/{exp}/{_assinar_arquivo(sid, tipo, exp)}"


def _arquivo_da_sessao(sid: str, tipo: str):
    """Path do .PJC (liquidado) ou do relatório PDF da sessão; None se não houver."""
    from pathlib import Path as _P
    calc = _calculo(sid) or {}
    if not calc.get("pjc"):
        return None
    pjc = _P(calc["pjc"])
    if tipo == "pjc":
        import webapp
        return pjc if webapp._validar_pjc_para_download(pjc)[0] else None
    pdf = pjc.with_suffix(".pdf")
    try:
        return pdf if pdf.exists() and cofre_sessao.bytes_de(pdf)[:4] == b"%PDF" else None
    except OSError:
        return None


_ARQUIVO_INVALIDO = HTMLResponse(
    "<p style=\"font-family:sans-serif\">Este link não existe ou venceu (vale 24 horas). "
    "Peça o resultado de novo ao assistente.</p>", status_code=404)


@router_mcp.get("/mcp/arquivo/{sid}/{tipo}/{exp}/{sig}")
async def arquivo_assinado(sid: str, tipo: str, exp: str, sig: str):
    import hmac as _hmac
    from fastapi.responses import FileResponse
    from modules.acesso import _RE_SESSAO
    if (tipo not in _TIPOS_ARQUIVO or not _RE_SESSAO.fullmatch(sid)
            or not exp.isdigit() or int(exp) < time.time()
            or not _hmac.compare_digest(sig, _assinar_arquivo(sid, tipo, int(exp)))):
        return _ARQUIVO_INVALIDO
    arq = await run_in_threadpool(_arquivo_da_sessao, sid, tipo)
    if arq is None:
        return _ARQUIVO_INVALIDO
    media = "application/pdf" if tipo == "pdf" else "application/zip"
    return cofre_sessao.resposta(arq, arq.name, media)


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
    tem_envio = bool(str(args.get("envio") or "").strip())
    if not tem_envio and len(texto) < 500:
        raise ErroFerramenta("O texto está curto demais para ser uma sentença. Envie o texto "
                             "integral da decisão — ou, se ela está em arquivo, use pjecalc_enviar_arquivo.")
    marca = _sigilo_pedido(args) or _sigilo_do_envio(args)
    sid = str(uuid.uuid4())
    registrar_dono(sid, (usuario_atual() or {"id": 0})["id"])
    sigilo_sessao.marcar(sid, marca, "mcp:extrair")      # antes da primeira gravação
    arquivos = _envio_consumir(args, sid)
    WE._sessao_dir(sid)
    WE._save_estado(sid, {
        "fase": "etapa1_processando",
        "criado_em": time.strftime("%Y-%m-%d %H:%M:%S"), "criado_ts": time.time(),
        "texto_colado": texto, "arquivos": arquivos, "conversa": [], "origem": "mcp",
    })
    WE._disparar(WE._worker_etapa1, sid)
    return (f"Extração iniciada{f' com {len(arquivos)} arquivo(s)' if arquivos else ''}. sessao: {sid}\n"
            + _linha_sigilo(sid) +
            "O resumo de validação fica pronto em 1 a 3 minutos — consulte com "
            "pjecalc_extrair_estado.\n"
            f"Acompanhar no site: {base}/resumo/ia/{sid}")


from modules.progresso_automacao import REINICIO as _REINICIO  # noqa: E402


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
    if not correcoes and not str(args.get("envio") or "").strip():
        raise ErroFerramenta("Descreva as correções ou informe o envio com os documentos novos.")
    arquivos = _envio_consumir(args, sid)
    texto = correcoes or "Seguem documentos adicionais do processo."
    if arquivos:
        texto += (f"\n\n(Anexei {len(arquivos)} documento(s) adicional(is) nesta mensagem. "
                  "Refaça a ETAPA 1 integrando as informações deles e as correções acima. "
                  "NÃO gere o JSON ainda.)")
    turno = {"role": "user", "texto": texto, "texto_original": correcoes}
    if arquivos:
        turno["arquivos"] = arquivos
    e.pop("correcao_pendente", None)
    e["fase"] = "etapa1_processando"
    for k in ("erro", "erro_tecnico", "erro_explicacao", "aviso", "aviso_recuperacao"):
        e.pop(k, None)
    WE._save_estado(sid, e)
    WE._disparar(WE._worker_correcao, sid, turno)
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
    marca = _sigilo_pedido(args)
    sid = str(uuid.uuid4())
    registrar_dono(sid, (usuario_atual() or {"id": 0})["id"])
    sigilo_sessao.marcar(sid, marca, "mcp:previa")       # antes da primeira gravação
    dump = previa.model_dump()
    from modules import preferencias as _pref
    _pref.aplicar_na_previa(dump, _pref.da_sessao(sid), str(args.get("texto_sentenca") or ""))
    _save_previa(sid, dump)
    salvar_previa_original(sid, dump)
    from modules.webapp_v2 import texto_sentenca_da_sessao
    texto_sentenca_da_sessao(sid, str(args.get("texto_sentenca") or ""))
    registrar_calculo_db(sid, dump, status="previa_gerada")
    return (f"Prévia gravada. sessao: {sid}\n{_linha_sigilo(sid)}{_avisos(previa)}\n"
            f"Revisão e confirmação NO SITE: {base}/previa/v2/{sid}\n"
            "O usuário revisa os campos e clica em Confirmar. Só depois use pjecalc_executar.")


def _previa(sid: str) -> dict | None:
    from modules.webapp_v2 import _load_previa
    return _load_previa(sid)


# ── conferência da prévia contra a sentença ──────────────────────────────────

_ROTEIRO_CONFERENCIA = """CONFERÊNCIA DE CONFORMIDADE — prévia × sentença

Objetivo: cálculo 100% fiel à condenação. Confira a PRÉVIA abaixo contra a SENTENÇA, capítulo por capítulo do dispositivo e da fundamentação. Você só LÊ: nada é alterado por esta ferramenta.

Percorra, nesta ordem:
1. Partes, número do processo, datas (admissão, dispensa, ajuizamento), início e término do cálculo, prescrição (inclusive marco fixado na sentença) e projeção do aviso.
2. Histórico salarial: valores e períodos que a sentença reconheceu ou que os documentos provam.
3. Cada parcela DEFERIDA: existe verba correspondente? Confira período (limites da condenação, não o contrato inteiro), base de cálculo, divisor, multiplicador, quantidade, valor informado, dedução de valores pagos e incidências (FGTS, INSS, IR).
4. Reflexos: só os que o dispositivo deferiu, na verba certa.
5. Férias: períodos aquisitivos, situação (gozadas/indenizadas), gozo, dobra, e quais estão marcados como deferidos.
6. Cartão de ponto e jornada, faltas, se a sentença os fixou.
7. FGTS (depositar ou pagar, multa de 40%, saldos a deduzir, recolhido mês a mês conforme o extrato), contribuição social (`salarios_pagos_cs`: salário já pago em cada mês com parcela da condenação, para a alíquota do reclamante), imposto de renda.
8. Honorários (devedor, percentual, base, justiça gratuita), custas, correção monetária e juros.
9. O que foi INDEFERIDO ou não pedido não pode estar na prévia.

Classifique cada achado:
- DIVERGÊNCIA — a prévia contraria a sentença (cite o trecho da sentença e o campo da prévia, com o valor atual e o correto).
- FALTA — parcela ou parâmetro deferido que não está na prévia.
- SOBRA — item na prévia sem amparo na condenação.
- DÚVIDA — a sentença é ambígua; diga as leituras possíveis e pergunte ao usuário.

Regras:
- Antes de apontar como erro uma escolha de MONTAGEM (estratégia, divisor, forma de lançar uma parcela), consulte pjecalc_regras do tema correspondente: várias escolhas são regras do sistema, não desvio da sentença. Aponte apenas o que altera o resultado da condenação.
- Não invente dados: o que não está na sentença nem nos documentos é DÚVIDA, não DIVERGÊNCIA.
- Se não houver achados, diga expressamente que a prévia está conforme, item por item do roteiro.
- Para cada achado diga o campo (caminho na prévia), o valor atual e o correto. O usuário decide: ele mesmo corrige na tela da prévia, ou você aplica com pjecalc_alterar_previa o que ele aprovar. Depois de corrigir, confira de novo."""


def _limpar(o):
    """Remove nulos e vazios (a prévia tem muitos campos sem uso)."""
    if isinstance(o, dict):
        r = {k: _limpar(v) for k, v in o.items()}
        return {k: v for k, v in r.items() if v not in (None, "", [], {})}
    if isinstance(o, list):
        return [_limpar(x) for x in o]
    return o


_MAX_SENTENCA = 150_000


def _t_conferir_previa(args: dict, base: str) -> str:
    from modules import webapp_extracao as WE
    sid = _exigir_sessao(args)
    previa = _previa(sid)
    if previa is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    confirmada = bool((previa.get("meta") or {}).get("confirmada"))
    partes = [_ROTEIRO_CONFERENCIA,
              f"Situação: prévia {'JÁ CONFIRMADA pelo usuário' if confirmada else 'ainda não confirmada'}. "
              f"Tela da prévia: {base}/previa/v2/{sid}"]
    estado = WE._load_estado(sid) or {}
    from modules.webapp_v2 import texto_sentenca_da_sessao
    sentenca = texto_sentenca_da_sessao(sid)
    if sentenca:
        if len(sentenca) > _MAX_SENTENCA:
            sentenca = sentenca[:_MAX_SENTENCA] + "\n[... texto cortado: use também a sentença que está na conversa ...]"
        partes.append("--- SENTENÇA (texto guardado na extração) ---\n" + sentenca)
    else:
        partes.append("--- SENTENÇA ---\nO app não tem o texto desta sentença (enviada como imagem, "
                      "extração expirada ou prévia criada por outro caminho). Use a sentença que está "
                      "na conversa; se não houver, peça ao usuário antes de conferir.")
    correcoes = [str(t.get("texto_original") or "").strip() for t in estado.get("conversa") or []
                 if t.get("role") == "user" and not t.get("auto")]
    correcoes = [c for c in correcoes if c and c.lower() not in ("confirmar", "ok")]
    if correcoes:
        partes.append("--- ORIENTAÇÕES DO USUÁRIO NA EXTRAÇÃO (valem como complemento da sentença) ---\n"
                      + "\n".join(f"- {c}" for c in correcoes))
    outros = [m.get("nome") for m in WE._todos_arquivos(estado)
              if "senten" not in str(m.get("contexto") or "").lower()] if estado else []
    if outros:
        partes.append("Documentos que o usuário enviou na extração (não reproduzidos aqui): "
                      + ", ".join(str(n) for n in outros))
    partes.append("--- PRÉVIA ATUAL (como está gravada, com as edições do usuário; campos vazios omitidos) ---\n"
                  + json.dumps(_limpar(partes_pje.ocultar_na_previa(previa)), ensure_ascii=False, separators=(",", ":")))
    return "\n\n".join(partes)


# ── alteração da prévia pela IA do usuário ───────────────────────────────────
# A prévia é o que a automação segue: a IA do usuário pode alterar QUALQUER
# dado dela. O que ela não pode é CONFIRMAR — toda alteração deixa a prévia
# como não confirmada, e a confirmação continua sendo do usuário, no site.

_RE_PASSO = __import__("re").compile(r"([^.\[\]]+)|\[(\d+|\+)\]")


def _passos(caminho: str) -> list:
    caminho = str(caminho or "").strip()
    passos, pos = [], 0
    for m in _RE_PASSO.finditer(caminho):
        if caminho[pos:m.start()].strip("."):
            raise ErroFerramenta(f"Caminho inválido: {caminho!r}")
        pos = m.end()
        passos.append(m.group(1) if m.group(1) is not None
                      else ("+" if m.group(2) == "+" else int(m.group(2))))
    if not passos or caminho[pos:].strip("."):
        raise ErroFerramenta(f"Caminho inválido: {caminho!r}. Exemplo: "
                             "verbas_principais[2].parametros.periodo_inicio")
    return passos


def _descer(obj, passos: list, caminho: str, criar: bool = False):
    for i, p in enumerate(passos):
        if isinstance(p, int):
            if not isinstance(obj, list) or p >= len(obj):
                raise ErroFerramenta(f"{caminho}: não existe o item [{p}] "
                                     f"(a lista tem {len(obj) if isinstance(obj, list) else 0}).")
            obj = obj[p]
        elif p == "+":
            raise ErroFerramenta(f"{caminho}: [+] só pode ser o último passo do caminho.")
        else:
            if not isinstance(obj, dict):
                raise ErroFerramenta(f"{caminho}: '{p}' não é um campo desse ponto da prévia.")
            if obj.get(p) is None:
                if not criar:
                    raise ErroFerramenta(f"{caminho}: o campo '{p}' não existe ou está vazio.")
                obj[p] = [] if (i + 1 < len(passos) and passos[i + 1] in ("+",)) else {}
            obj = obj[p]
    return obj


def _ler_caminho(obj, passos: list):
    for p in passos:
        try:
            obj = obj[p]
        except (KeyError, IndexError, TypeError):
            return None
    return obj


def _curto(v) -> str:
    t = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    return t if len(t) <= 160 else t[:157] + "…"


def _aplicar_alteracao(previa: dict, alt: dict) -> dict:
    """Aplica UMA alteração e devolve o registro {caminho, op, antes, pedido, passos}."""
    if not isinstance(alt, dict) or not alt.get("caminho"):
        raise ErroFerramenta("Cada alteração precisa de `caminho`.")
    caminho = str(alt["caminho"]).strip()
    passos = _passos(caminho)
    if passos[0] == "meta":
        raise ErroFerramenta("A seção `meta` (situação e confirmação da prévia) não é alterável pelo conector.")
    pai = _descer(previa, passos[:-1], caminho, criar=not alt.get("remover"))
    ult = passos[-1]
    if alt.get("remover"):
        if isinstance(ult, int) and isinstance(pai, list) and ult < len(pai):
            antes = pai.pop(ult)
        elif isinstance(ult, str) and isinstance(pai, dict) and ult in pai:
            antes, pai[ult] = pai[ult], None
        else:
            raise ErroFerramenta(f"{caminho}: nada a remover nesse caminho.")
        return {"caminho": caminho, "op": "removido", "antes": antes}
    if "valor" not in alt:
        raise ErroFerramenta(f"{caminho}: informe `valor` (ou `remover: true`).")
    valor = alt["valor"]
    if ult == "+":
        if not isinstance(pai, list):
            raise ErroFerramenta(f"{caminho}: [+] só acrescenta a listas.")
        pai.append(valor)
        return {"caminho": caminho, "op": "acrescentado", "pedido": valor}
    if isinstance(ult, int):
        if not isinstance(pai, list) or ult >= len(pai):
            raise ErroFerramenta(f"{caminho}: não existe o item [{ult}]. Para acrescentar use [+].")
        antes, pai[ult] = pai[ult], valor
    else:
        if not isinstance(pai, dict):
            raise ErroFerramenta(f"{caminho}: '{ult}' não é um campo desse ponto da prévia.")
        antes, pai[ult] = pai.get(ult), valor
    return {"caminho": caminho, "op": "alterado", "antes": antes, "pedido": valor, "passos": passos}


def _plano(o, pre=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _plano(v, f"{pre}.{k}" if pre else k)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _plano(v, f"{pre}[{i}]")
    else:
        yield pre, o


def _ajustes_do_sistema(pedida: dict, gravada: dict, limite: int = 15) -> list[str]:
    """Campos que a normalização mudou ALÉM do que foi pedido (transparência)."""
    a, b = dict(_plano(pedida)), dict(_plano(gravada))
    vazio = (None, "", [], {})
    difs = [k for k in sorted(set(a) | set(b))
            if not k.startswith("meta") and a.get(k) != b.get(k)
            and not (a.get(k) in vazio and b.get(k) in vazio)
            and str(a.get(k)) != str(b.get(k))]
    linhas = [f"- {k}: {_curto(a.get(k))} → {_curto(b.get(k))}" for k in difs[:limite]]
    if len(difs) > limite:
        linhas.append(f"- … e mais {len(difs) - limite} campo(s)")
    return linhas


def _t_alterar_previa(args: dict, base: str) -> str:
    import copy

    import webapp
    from modules.webapp_v2 import _save_previa
    sid = _exigir_sessao(args)
    atual = _previa(sid)
    if atual is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    alteracoes = args.get("alteracoes")
    if isinstance(alteracoes, str):
        try:
            alteracoes = json.loads(alteracoes)
        except json.JSONDecodeError as e:
            raise ErroFerramenta(f"`alteracoes` não é JSON válido: {e}")
    if not isinstance(alteracoes, list) or not alteracoes:
        raise ErroFerramenta("Informe `alteracoes`: lista de {caminho, valor} ou {caminho, remover: true}.")
    runner = webapp._automacao_runners.get(sid)
    if runner is not None and not runner.done:
        raise ErroFerramenta("Este cálculo está na fila ou em execução no PJE-Calc. "
                             "A prévia só pode ser alterada depois que a execução terminar.")
    estava_confirmada = bool((atual.get("meta") or {}).get("confirmada"))
    if estava_confirmada and not args.get("reabrir"):
        raise ErroFerramenta(
            "Esta prévia já foi CONFIRMADA pelo usuário. Alterá-la desfaz a confirmação: ele terá "
            "de revisar e confirmar de novo no site (e pedir a reexecução, se o cálculo já rodou). "
            "Se for isso que o usuário quer, repita a chamada com reabrir=true.")
    nova = copy.deepcopy(atual)
    feitas = [_aplicar_alteracao(nova, a) for a in alteracoes]      # tudo ou nada
    from modules.webapp_v2 import texto_sentenca_da_sessao
    try:
        previa = _normalizar_e_validar({"dados": copy.deepcopy(nova),
                                        "texto_sentenca": texto_sentenca_da_sessao(sid)})
    except ErroFerramenta as e:
        raise ErroFerramenta("Nada foi gravado: com essas alterações a prévia deixa de ser válida.\n\n"
                             + str(e))
    dump = previa.model_dump()
    dump.setdefault("meta", {})["confirmada"] = False
    _save_previa(sid, dump)
    linhas = []
    for f in feitas:
        if f["op"] == "removido":
            linhas.append(f"- {f['caminho']}: removido (era {_curto(f['antes'])})")
        elif f["op"] == "acrescentado":
            linhas.append(f"- {f['caminho']}: acrescentado {_curto(f['pedido'])}")
        else:
            linha = f"- {f['caminho']}: {_curto(f['antes'])} → {_curto(f['pedido'])}"
            gravado = _ler_caminho(dump, f["passos"])
            if not isinstance(f["pedido"], (dict, list)) and gravado != f["pedido"] \
                    and str(gravado) != str(f["pedido"]):
                linha += (f"\n  ⚠ ficou gravado {_curto(gravado)}: uma regra do sistema ajustou este "
                          "campo (ou a ordem da lista mudou). Confira com pjecalc_conferir_previa.")
            linhas.append(linha)
    outros = _ajustes_do_sistema(nova, dump)
    if outros:
        linhas.append("\nAo validar, as regras do sistema também ajustaram (confira se está de acordo "
                      "com a sentença):\n" + "\n".join(outros))
    _registrar_motivos(sid, atual, alteracoes, feitas, dump)
    logger.info("mcp: prévia %s alterada pelo conector (%d alteração(ões))", sid, len(feitas))
    return ("Prévia alterada e gravada.\n" + "\n".join(linhas) + "\n\n" + _avisos(previa) + "\n\n"
            + ("A confirmação anterior foi DESFEITA. " if estava_confirmada else "")
            + f"A prévia segue NÃO confirmada. O usuário revisa em {base}/previa/v2/{sid} e confirma "
              "lá, ou pede a você (pjecalc_confirmar_previa).")


# ── Encerramento do cálculo sob sigilo ──────────────────────────────────────

def _t_encerrar_sigiloso(args: dict, base: str) -> str:
    from modules import encerramento
    sid = _exigir_sessao(args)
    if args.get("confirmado_pelo_usuario") is not True or args.get("baixei_os_arquivos") is not True:
        raise ErroFerramenta("O encerramento apaga o cálculo do servidor e não tem volta. Só é feito quando o usuário pede "
                             "e confirma que já baixou o .PJC e o relatório. Pergunte a ele e chame de novo com "
                             "baixei_os_arquivos e confirmado_pelo_usuario verdadeiros.")
    from modules import exclusao_pjecalc
    if encerramento.encerrada(sid):                      # chamada repetida: só o que falta no PJE-Calc
        antes = exclusao_pjecalc.frase(sid)              # o resultado da tentativa anterior vem ANTES de tentar de novo
        falhou = exclusao_pjecalc.estado(sid).get("estado") == "falhou"
        if not exclusao_pjecalc.em_curso(sid) and exclusao_pjecalc.retomar(sid):
            if falhou:
                return "Este cálculo já estava encerrado. " + antes + " Nova tentativa posta para rodar agora."
            return ("Este cálculo já estava encerrado. A exclusão de dentro do PJE-Calc não estava rodando "
                    "(o serviço reiniciou antes de ela terminar) e foi posta para rodar de novo. "
                    "Chame esta ferramenta de novo em alguns minutos para saber o resultado.")
        return "Este cálculo já estava encerrado. " + antes
    try:
        r = encerramento.encerrar(sid)
    except encerramento.NaoPode as e:
        raise ErroFerramenta(str(e))
    return (f"Cálculo encerrado: {r['arquivos_apagados']} arquivo(s) apagado(s) do servidor e a chave descartada. "
            "A prévia, a sentença, os anexos, o .PJC e o relatório não abrem mais por aqui. "
            + exclusao_pjecalc.frase(sid) + " As regras de aprendizado já gravadas (sem nomes) permanecem.")


# ── Retificar cálculo (embargos de declaração) ──────────────────────────────

def _envio_do_calculo(args: dict):
    """(código, .PJC, PDF) do envio; (None, None, None) sem `envio`."""
    from pathlib import Path

    from modules.acesso import usuario_atual
    codigo = str(args.get("envio") or "").strip()
    if not codigo:
        return None, None, None
    e = _envio_ler(codigo)
    if e is None or e.get("usuario_id") != (usuario_atual() or {"id": 0})["id"]:
        raise ErroFerramenta("Envio não encontrado ou vencido (o link vale 30 minutos). Gere outro com pjecalc_enviar_arquivo.")
    pjc = pdf = None
    for m in e.get("arquivos") or []:
        suf = Path(m["nome"]).suffix.lower()
        if suf == ".pjc":
            pjc = pjc or m
        elif suf == ".pdf":
            pdf = pdf or m
    if pjc is None or pdf is None:
        raise ErroFerramenta("Para a retificação são precisos os DOIS arquivos juntados ao processo: o .PJC e o "
                             "relatório em PDF. Chegou " + ("só o .PJC." if pjc else "só o PDF." if pdf else "nenhum dos dois.")
                             + " Peça ao usuário o que falta, por um novo link de pjecalc_enviar_arquivo.")
    return codigo, pjc, pdf


def _previa_para_retificar(sid: str | None) -> dict | None:
    """Prévia guardada da sessão, para os ajustes de parâmetro (página reaplicada no cálculo importado)."""
    if not sid:
        return None
    try:
        from modules import webapp_v2
        p = webapp_v2._load_previa(sid)
        return p if isinstance(p, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _t_retificar_preparar(args: dict, base: str) -> str:
    import shutil
    from pathlib import Path

    from modules import encerramento
    from modules import retificacao as R
    from modules.acesso import registrar_dono, usuario_atual
    sid = _exigir_sessao(args) if str(args.get("sessao") or "").strip() else None
    marca = _sigilo_pedido(args) or _sigilo_do_envio(args) or (sigilo_sessao.nivel(sid) if sid else "")
    codigo, pjc, pdf = _envio_do_calculo(args)
    encerrada = bool(sid) and encerramento.encerrada(sid)
    execs = _execucoes(sid) if sid and not encerrada else []
    try:
        o = R.escolher_origem(sid, args.get("autos"), execs, encerrada, pjc is not None)
        if o["origem"] == "pedir":
            return ("NÃO dá para usar um cálculo guardado no Agente: " + o["motivo"] + ".\n"
                    + (R.texto_da_comparacao(o["comparacao"]) + "\n" if o.get("comparacao") else "")
                    + "Peça ao usuário o .PJC e o relatório em PDF que foram JUNTADOS AO PROCESSO: gere um link com "
                    "pjecalc_enviar_arquivo" + (" (com o mesmo `sigilo`)" if marca else "") + ", espere ele enviar os dois "
                    "e chame esta ferramenta de novo com `envio`. Nada foi alterado.")
        if o["origem"] == "banco":
            e, alvo = o["execucao"], sid
            p = R.preparar(sid, "banco", cofre_sessao.bytes_de(e["pjc"]), cofre_sessao.bytes_de(e["pdf"]),
                           args.get("ajustes"), comparacao=o["comparacao"], execucao=e["n"], arquivo_original=e["pjc"],
                           previa=_previa_para_retificar(sid))
            cab = (f"A planilha dos autos é a mesma guardada no Agente (execução {e['n']}): a retificação parte do "
                   ".PJC guardado" + (", na cópia cifrada." if marca else ".") + "\n" + R.texto_da_comparacao(o["comparacao"]))
        else:
            dados, dados_pdf = Path(pjc["caminho"]).read_bytes(), Path(pdf["caminho"]).read_bytes()
            R._ler_pjc(dados)
            previa = _previa_para_retificar(sid) if sid and not encerrada else None
            R.montar_plano(dados, args.get("ajustes"), previa)  # recusa antes de criar sessão ou consumir o envio
            alvo = sid
            if sid is None or encerrada:                        # sem cálculo guardado: sessão própria da retificação
                alvo = str(uuid.uuid4())
                registrar_dono(alvo, (usuario_atual() or {"id": 0})["id"])
            sigilo_sessao.marcar(alvo, marca, "mcp:retificar")  # antes da primeira gravação
            p = R.preparar(alvo, "arquivos", dados, dados_pdf, args.get("ajustes"),
                           sessao_de_origem=sid if alvo != sid else None, previa=previa)
            shutil.rmtree(_envios_dir() / codigo, ignore_errors=True)
            cab = "A retificação parte dos arquivos enviados pelo usuário (os juntados ao processo)."
            cc = p.get("conferencia_codigo")
            if cc:
                cab += ("\nCódigo de conferência: o .PJC enviado é o mesmo que o Agente gerou"
                        + (f" em {cc['gerado']}." if cc.get("gerado") else ".") if cc["confere"] else
                        "\nCódigo de conferência: o .PJC enviado NÃO é igual a nenhum dos que o Agente gerou para este "
                        "cálculo (pode ter sido alterado no PJE-Calc depois). Diga isso ao usuário antes de seguir.")
    except R.Recusa as ex:
        raise ErroFerramenta(str(ex))
    return (cab + "\n\n" + R.texto_do_plano(p) + "\n\nNADA FOI ALTERADO. Mostre o plano ao usuário e espere ele dizer, "
            "com as palavras dele, que pode alterar e liquidar. Só então chame pjecalc_retificar_executar com "
            f"sessao={alvo}, retificacao={p['id']}, codigo_do_plano={p['codigo']} e confirmado_pelo_usuario=true. "
            "O cálculo original não é modificado: a alteração é feita numa cópia."
            + ("\n\n" + _linha_sigilo(alvo)).rstrip())


def _t_retificar_executar(args: dict, base: str) -> str:
    from modules import retificacao as R
    sid = _exigir_sessao(args)
    _recusa_encerrado(sid)
    rid = str(args.get("retificacao") or "").strip()
    try:
        R.autorizar(sid, rid, args.get("codigo_do_plano"), args.get("confirmado_pelo_usuario"))
    except R.Recusa as ex:
        raise ErroFerramenta(str(ex))
    R._disparar(R.executar, sid, rid)
    return ("Retificação iniciada no PJE-Calc, sobre uma cópia do cálculo (duas liquidações: uma sem alteração e uma "
            "com os ajustes). Chame pjecalc_retificar_resultado em alguns minutos.")


def _t_retificar_resultado(args: dict, base: str) -> str:
    from modules import retificacao as R
    sid = _exigir_sessao(args)
    _recusa_encerrado(sid)
    rid = str(args.get("retificacao") or "").strip()
    try:
        if not rid:
            todas = R.listar(sid)
            if not todas:
                raise R.Recusa("Esta sessão não tem retificação preparada.")
            rid = todas[-1]["id"]
        p = R.ler(sid, rid)
    except R.Recusa as ex:
        raise ErroFerramenta(str(ex))
    arqs = R.texto_dos_arquivos(sid, base, rid) if p.get("estado") == "concluida" else ""
    return (R.texto_do_plano(p) + "\n\n" + R.texto_do_resultado(p) + ("\n\n" + arqs if arqs else "")
            + ("\n\n" + _linha_sigilo(sid)).rstrip())


# ── Marca de sigilo da sessão ───────────────────────────────────────────────

def _sigilo_pedido(args: dict) -> str:
    try:
        return sigilo_sessao.valida(args.get("sigilo"))
    except ValueError as e:
        raise ErroFerramenta(str(e))


def _sigilo_do_envio(args: dict) -> str:
    """A marca posta ao gerar o link de envio acompanha os arquivos até a sessão."""
    e = _envio_ler(str(args.get("envio") or "").strip())
    return str((e or {}).get("sigilo") or "")


def _linha_sigilo(sid: str) -> str:
    a = sigilo_sessao.aviso(sid)
    return a + "\n" if a else ""


# ── CPF/CNPJ das partes, direto do conector do PJe ───────────────────────────

def _impede_partes(sid: str, previa: dict | None, reabrir: bool) -> str:
    """Motivo para não mexer na prévia agora, ou ''."""
    import webapp
    if previa is None:
        return "Este cálculo ainda não tem prévia."
    runner = webapp._automacao_runners.get(sid)
    if runner is not None and not runner.done:
        return ("Este cálculo está na fila ou em execução no PJE-Calc. "
                "A prévia só pode ser alterada depois que a execução terminar.")
    if (previa.get("meta") or {}).get("confirmada") and not reabrir:
        return ("Esta prévia já foi CONFIRMADA pelo usuário. Preencher o CPF/CNPJ desfaz a confirmação: "
                "ele terá de confirmar de novo (e pedir a reexecução, para os números entrarem no .PJC). "
                "Se for isso que o usuário quer, chame pjecalc_receber_partes com reabrir=true.")
    return ""


def _t_receber_partes(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    previa, reabrir = _previa(sid), args.get("reabrir") is True
    motivo = _impede_partes(sid, previa, reabrir)
    if motivo:
        raise ErroFerramenta(motivo)
    numero = (previa.get("processo") or {}).get("numero_processo")
    return (f"bilhete: {partes_pje.emitir(sid, reabrir)}\nprocesso: {numero}\n"
            "Vale 10 minutos e uma tentativa. Chame enviar_partes_ao_pjecalc, do conector de leitura do "
            "PJe, com este número e este bilhete. Nada foi alterado ainda.")


def _gravar_partes(codigo: str, corpo: bytes) -> tuple[int, dict]:
    """(status, resposta) — a resposta nunca traz número de documento."""
    from modules.webapp_v2 import _save_previa
    b = partes_pje.consumir(codigo)
    if b is None:
        return 404, {"erro": "bilhete inexistente, vencido ou já usado"}
    try:
        d = json.loads(corpo)
        numero, partes = d["numero"], d["partes"]
        if not isinstance(numero, str) or not isinstance(partes, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return 400, {"erro": "pedido inválido"}
    sid = b["sid"]
    try:
        marca = sigilo_sessao.valida(d.get("sigilo"))
    except ValueError:
        return 400, {"erro": "pedido inválido"}
    previa = _previa(sid)
    motivo = _impede_partes(sid, previa, b["reabrir"])
    if motivo:
        return 409, {"erro": motivo}
    if numero != (previa.get("processo") or {}).get("numero_processo"):
        return 409, {"erro": "o processo enviado não é o deste cálculo; nada foi alterado"}
    # o conector do PJe é quem sabe do sigilo: a marca dele vale mesmo que o assistente a tenha omitido
    vigente = sigilo_sessao.marcar(sid, marca, "pje:partes")
    nova, situacao = partes_pje.aplicar(previa, partes)
    capa = partes_pje.aplicar_capa(nova, d.get("capa"))
    demais = partes_pje.aplicar_demais(nova, partes)
    gravou = any(s.startswith("preenchido") for s in list(situacao.values()) + list(capa.values()))
    desfeita = gravou and bool((previa.get("meta") or {}).get("confirmada"))
    if gravou:
        nova.setdefault("meta", {})["confirmada"] = False
    if gravou or demais:           # só as demais reclamadas não desfazem a confirmação: não entram no cálculo
        _save_previa(sid, nova)
    logger.info("mcp: partes da prévia %s recebidas do PJe: %s", sid, situacao)
    return 200, {"situacao": situacao, "capa": capa, "confirmacao_desfeita": desfeita,
                 "demais_reclamadas": demais,
                 "sem_empregador_cs": not previa.get("empregador_cs"), "sigilo": vigente}


@router_mcp.post("/mcp/partes/{codigo}")
async def partes_receber(codigo: str, request: Request):
    corpo = b""
    async for pedaco in request.stream():
        corpo += pedaco
        if len(corpo) > partes_pje.MAX_CORPO:
            return JSONResponse({"erro": "pedido grande demais"}, status_code=413)
    try:
        status, r = await run_in_threadpool(_gravar_partes, codigo, corpo)
    except Exception as e:  # noqa: BLE001
        # sem o traço da exceção: ele poderia levar o número ao registro
        logger.error("mcp: recebimento das partes falhou (%s)", type(e).__name__)
        status, r = 500, {"erro": "falha interna; confira a prévia antes de repetir"}
    return JSONResponse(r, status_code=status, headers={"Cache-Control": "no-store"})


def _contido(pedido, ficou) -> bool:
    """O que foi pedido está no que ficou gravado? (a validação acrescenta
    campos com valor padrão a objetos — isso não é divergência)"""
    if isinstance(pedido, dict):
        return isinstance(ficou, dict) and all(_contido(v, ficou.get(k)) for k, v in pedido.items())
    if isinstance(pedido, list):
        return (isinstance(ficou, list) and len(ficou) == len(pedido)
                and all(_contido(a, b) for a, b in zip(pedido, ficou)))
    if isinstance(pedido, (int, float)) and isinstance(ficou, (int, float)):
        return abs(float(pedido) - float(ficou)) < 1e-9
    return pedido == ficou or str(pedido) == str(ficou)


def _nao_prevaleceu(f: dict, gravada: dict | None) -> str:
    """Nota para o registro quando a alteração pedida NÃO ficou na prévia
    gravada (uma regra do sistema a ajustou ou desfez). 0001713-73: o saldo
    alterado para INFORMADO voltou a CALCULADO pelo #80-CR, o registro dizia
    INFORMADO e a IA do aprendizado leu o cálculo errado."""
    if not isinstance(gravada, dict):
        return ""
    try:
        ficou = _ler_caminho(gravada, f["passos"])
    except Exception:  # noqa: BLE001
        return ""
    if f["op"] == "removido":
        igual = ficou is None
    elif f["op"] == "acrescentado":
        return ""
    else:
        igual = _contido(f.get("pedido"), ficou)
    if igual:
        return ""
    return (f" [NÃO PREVALECEU: uma regra do sistema ajustou este campo; na prévia ficou "
            f"{_curto(ficou)}]")


def _registrar_motivos(sid: str, antes: dict, alteracoes: list, feitas: list,
                       gravada: dict | None = None) -> None:
    """Motivo informado em cada alteração vira registro de aprendizado (etapa
    prévia). Best-effort."""
    try:
        from learning.conector_aprendizado import registrar
        itens = []
        for a, f in zip(alteracoes, feitas):
            motivo = str((a or {}).get("motivo") or "").strip()
            if not motivo:
                continue
            verba = ""
            m = re.match(r"verbas_principais\[(\d+)\]", f["caminho"])
            if m:
                vs = antes.get("verbas_principais") or []
                i = int(m.group(1))
                if i < len(vs) and isinstance(vs[i], dict):
                    verba = str(vs[i].get("nome_pjecalc") or vs[i].get("nome_sentenca") or "")
            itens.append({"etapa": "previa", "verba": verba, "campo": f["caminho"],
                          "de": f.get("antes"),
                          "para": "(removido)" if f["op"] == "removido" else f.get("pedido"),
                          "motivo": motivo + _nao_prevaleceu(f, gravada)})
        if itens:
            registrar(sid, itens)
    except Exception as e:  # noqa: BLE001
        logger.warning("mcp: motivos da alteração não registrados: %s", e)


# ── aprendizado pelo conector (10/12/2026) ───────────────────────────────────

def _t_registrar_aprendizado(args: dict, base: str) -> str:
    from learning.conector_aprendizado import ETAPAS, registrar
    sid = _exigir_sessao(args)
    obs = args.get("observacoes")
    if isinstance(obs, str):
        try:
            obs = json.loads(obs)
        except json.JSONDecodeError as e:
            raise ErroFerramenta(f"`observacoes` não é JSON válido: {e}")
    if not isinstance(obs, list) or not obs:
        raise ErroFerramenta("Informe `observacoes`: lista de {etapa, verba, campo, de, para, motivo}.")
    if args.get("usuario_confirmou") is not True:
        raise ErroFerramenta("Registre só o que o usuário disse ou confirmou nesta conversa "
                             "(usuario_confirmou=true). Hipótese sua não é aprendizado.")
    n = registrar(sid, obs)
    if not n:
        raise ErroFerramenta("Nada foi registrado: cada observação precisa de `etapa` ("
                             + ", ".join(ETAPAS) + ") e de `motivo` ou `para`. Repetições são ignoradas.")
    return (f"{n} observação(ões) registrada(s). Elas entram na análise que o aplicativo faz quando a "
            "prévia é confirmada e quando o PJC definitivo é enviado; nenhuma regra é criada agora.")


def _t_enviar_calculo_corrigido(args: dict, base: str) -> str:
    """Cálculo que o usuário corrigiu depois de receber o resultado: o .PJC, o
    relatório em PDF, ou os dois, com a explicação dele."""
    import shutil
    import threading
    from pathlib import Path

    from fastapi import HTTPException
    from learning import conector_aprendizado as CA
    from modules.acesso import usuario_atual
    sid = _exigir_sessao(args)
    codigo = str(args.get("envio") or "").strip()
    e = _envio_ler(codigo)
    if e is None or e.get("usuario_id") != (usuario_atual() or {"id": 0})["id"]:
        raise ErroFerramenta("Envio não encontrado ou vencido. Gere um link com pjecalc_enviar_arquivo, "
                             "peça ao usuário para enviar por ele o cálculo corrigido e repita.")
    pjc = pdf = sent = None
    for m in e.get("arquivos") or []:
        suf = Path(m["nome"]).suffix.lower()
        if suf == ".pjc":
            pjc = pjc or m
        elif str(m.get("contexto") or "").startswith("sentença"):
            sent = sent or m
        elif suf == ".pdf":
            pdf = pdf or m
    if pjc is None and pdf is None:
        raise ErroFerramenta("Nenhum .PJC nem relatório em PDF chegou por esse link. Peça ao usuário o "
                             "arquivo exportado do PJE-Calc depois das correções dele (o .PJC é o melhor; "
                             "o PDF serve, com a explicação do que foi corrigido). Sentença nova, se "
                             "houver, vai no campo da sentença.")
    explicacao = str(args.get("explicacao") or "").strip()
    if pjc is None and not explicacao:
        raise ErroFerramenta("Só com o PDF o aplicativo vê os valores, não o parâmetro que mudou. Pergunte "
                             "ao usuário o que ele corrigiu e por quê, e repita com `explicacao` (as palavras dele).")
    if explicacao:
        CA.registrar(sid, [{"etapa": "arquivos", "campo": "cálculo corrigido pelo usuário",
                            "motivo": explicacao}], origem="usuario")
    from modules.ingestion import ler_documento
    alterada = bool(args.get("sentenca_alterada"))
    txt, origem = str(args.get("sentenca_texto") or "").strip(), "texto informado na conversa"
    if alterada and not txt and sent is not None:
        try:
            txt = (ler_documento(Path(sent["caminho"])).get("texto") or "").strip()
            origem = f"arquivo {sent['nome']}"
        except Exception as ex:  # noqa: BLE001
            origem = f"falha ao ler {sent['nome']}: {ex}"
    if not txt:
        origem = "não informada" if not alterada else origem
    partes = []
    em_teste = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if pjc is not None:
        import webapp
        from infrastructure.database import SessionLocal
        db = SessionLocal()
        try:
            res = webapp.registrar_pjc_definitivo(
                sid, Path(pjc["caminho"]).read_bytes(), pjc["nome"], db, alterada, txt, origem)
        except HTTPException as ex:
            raise ErroFerramenta("O PJC corrigido NÃO foi aceito: " + str(ex.detail))
        finally:
            db.close()
        if not em_teste:
            from learning.pjc_aprendizado import analisar_diff_em_background
            threading.Thread(target=analisar_diff_em_background, args=(sid,), daemon=True).start()
        r = res["resumo"]
        linhas = "\n".join(str(l) for l in (res.get("linhas") or [])[:60])
        partes.append("PJC corrigido recebido e comparado, parâmetro a parâmetro, com o que a automação gerou.\n"
                      + ("Os dois são idênticos nos parâmetros: a automação acertou este cálculo."
                         if r.get("identicos") else
                         f"{r.get('campos_alterados', 0)} campo(s) alterado(s) e "
                         f"{r.get('entidades_adicionadas_removidas', 0)} item(ns) acrescentado(s) ou "
                         "removido(s) pelo calculista.")
                      + ("\n" + linhas if linhas else ""))
        if pdf is not None:
            partes.append("O PDF também chegou; com o .PJC ele não é necessário (o .PJC traz os parâmetros).")
    else:
        try:
            corrigido = (ler_documento(Path(pdf["caminho"])).get("texto") or "").strip()
        except Exception as ex:  # noqa: BLE001
            raise ErroFerramenta(f"Não foi possível ler o PDF enviado ({ex}). Peça o arquivo de novo, ou o .PJC.")
        if not corrigido:
            raise ErroFerramenta("O PDF enviado não tem texto legível. Peça o relatório impresso pelo "
                                 "PJE-Calc (Operações > Imprimir), ou o .PJC.")
        gerado = ""
        arq = _arquivo_da_sessao(sid, "pdf")
        if arq is not None:
            try:
                gerado = (ler_documento(arq).get("texto") or "").strip()
            except Exception:  # noqa: BLE001
                gerado = ""
        reg = CA.guardar_relatorio_corrigido(sid, corrigido, gerado, explicacao)
        if not em_teste:
            threading.Thread(target=CA.analisar_relatorio_em_background, args=(sid,), daemon=True).start()
        partes.append("Relatório corrigido recebido. "
                      + (f"{len(reg['diff'])} linha(s) diferem do relatório que a automação gerou."
                         if reg["tem_relatorio_gerado"] else
                         "Este cálculo não tem relatório gerado para comparar: a análise usa o relatório "
                         "corrigido e a explicação do usuário.")
                      + "\nO PDF mostra valores, não parâmetros: só vira regra a correção cuja causa está "
                        "na explicação. Com o .PJC o aprendizado é mais completo — diga isso ao usuário.")
    shutil.rmtree(_envios_dir() / codigo, ignore_errors=True)
    partes.append("A análise que transforma as correções em regras roda agora, em segundo plano (1 a 3 "
                  "minutos). Consulte com pjecalc_aprendizado. O cálculo e os arquivos gerados não foram alterados.")
    return "\n\n".join(partes)


def _t_confirmar_sem_correcao(args: dict, base: str) -> str:
    """Cálculo usado sem correção = PJC definitivo IDÊNTICO ao gerado: mesmo
    núcleo do site, com o próprio arquivo gerado. O ciclo de confiança roda aqui
    mesmo, uma única vez, e só bonifica a regra cuja condição o caso tem."""
    from fastapi import HTTPException
    from learning import conector_aprendizado as CA
    from learning.pjc_aprendizado import _APRENDIZADO_DIR, analisar_diff
    from modules.acesso import usuario_atual
    sid = _exigir_sessao(args)
    if args.get("usuario_autorizou") is not True:
        raise ErroFerramenta("Pergunte ao usuário se ele quer que este cálculo entre no aprendizado "
                             "do aplicativo e só registre com a resposta sim (usuario_autorizou=true).")
    sit = CA.situacao(sid)
    pd = sit.get("pjc_definitivo")
    if pd and (pd.get("sem_correcao") or {}).get("confirmado_em"):
        return ("Este cálculo já estava no aprendizado, como usado sem correção, desde "
                f"{pd['sem_correcao']['confirmado_em']}. Nada foi contado de novo.")
    if pd or sit.get("relatorio_corrigido"):
        raise ErroFerramenta("O usuário já enviou um cálculo corrigido para este processo: é ele que "
                             "está no aprendizado. Nada foi registrado.")
    alterada = bool(args.get("sentenca_alterada"))
    txt, origem = str(args.get("sentenca_texto") or "").strip(), "texto informado na conversa"
    codigo = str(args.get("envio") or "").strip()
    if alterada and not txt and codigo:
        e = _envio_ler(codigo)
        if e is None or e.get("usuario_id") != (usuario_atual() or {"id": 0})["id"]:
            raise ErroFerramenta("Envio não encontrado ou vencido. Gere outro link com pjecalc_enviar_arquivo.")
        arqs = e.get("arquivos") or []
        m = next((a for a in arqs if str(a.get("contexto") or "").startswith("sentença")), arqs[0] if arqs else None)
        if m is not None:
            from modules.ingestion import ler_documento
            try:
                txt = (ler_documento(Path(m["caminho"])).get("texto") or "").strip()
                origem = f"arquivo {m['nome']}"
            except Exception as ex:  # noqa: BLE001
                raise ErroFerramenta(f"Não foi possível ler a sentença enviada ({ex}).")
    if alterada and not txt:
        raise ErroFerramenta("A sentença mudou depois do cálculo: o aprendizado precisa do texto novo "
                             "para saber contra qual título o cálculo acertou. Passe-o em `sentenca_texto` "
                             "ou peça o arquivo pelo link de pjecalc_enviar_arquivo e repita com `envio`.")
    part = str(args.get("particularidades") or "").strip()
    import webapp
    from infrastructure.database import SessionLocal
    db = SessionLocal()
    try:
        calc = webapp.RepositorioCalculo(db).buscar_sessao(sid)
        arq = Path(calc.arquivo_pjc) if calc and calc.arquivo_pjc else None
        if arq is None or not arq.exists():
            raise ErroFerramenta("Este cálculo ainda não tem .PJC gerado pela automação: não há o que incluir.")
        try:
            webapp.registrar_pjc_definitivo(sid, cofre_sessao.bytes_de(arq), arq.name, db, alterada, txt,
                                            origem if alterada else "não informada", part)
        except HTTPException as ex:
            raise ErroFerramenta("Não foi possível registrar: " + str(ex.detail))
        p = _APRENDIZADO_DIR / f"{sid}_diff.json"
        rel = json.loads(cofre_sessao.le(p))
        rel["sem_correcao"] = {"confirmado_em": datetime.utcnow().isoformat() + "Z", "origem": "conector",
                               "particularidades": part, "sentenca_alterada": alterada}
        cofre_sessao.grava(p, sid, json.dumps(rel, ensure_ascii=False, indent=2))
        out = analisar_diff(sid, db)
    finally:
        db.close()
    if codigo:
        import shutil
        shutil.rmtree(_envios_dir() / codigo, ignore_errors=True)
    n, cand = int(out.get("acertos") or 0), int(out.get("candidatas") or 0)
    fora = [d for d in out.get("condicoes") or [] if not d.get("aplicavel")]
    linhas = ["O cálculo entrou no aprendizado como usado sem correção."
              + (" A sentença nova ficou registrada: o acerto vale contra o texto definitivo." if alterada else "")]
    if n:
        linhas.append(f"{n} regra(s) aprendida(s) ganharam confiança: a condição de cada uma está "
                      "presente neste caso e o cálculo fez o que ela prescreve.")
    else:
        linhas.append("Nenhuma regra aprendida ganhou confiança: só conta a regra que foi aplicada na "
                      "extração, cuja verba está no cálculo, cuja condição o caso tem e que o cálculo seguiu.")
    if fora:
        nseg = sum(1 for d in fora if d.get("condicao_presente") and not d.get("calculo_seguiu"))
        linhas.append(f"{len(fora)} regra(s) ficaram de fora: {len(fora) - nseg} por não se aplicarem às "
                      f"condições deste caso e {nseg} porque o cálculo não fez o que elas prescrevem. Exemplos:\n"
                      + "\n".join(f"- {_curto(d.get('motivo'))}" for d in fora[:8]))
    ad = out.get("aceito_diferente") or {}
    if ad.get("abertas") or ad.get("evidencias"):
        linhas.append(
            f"ALERTA AO USUÁRIO: em {ad.get('abertas', 0)} ponto(s) o cálculo aceito fez diferente de uma "
            "regra aprendida que se aplicava"
            + (f" (e reforçou {ad['evidencias']} alerta(s) já aberto(s))" if ad.get("evidencias") else "")
            + ". Mostre-os com pjecalc_aprendizado e pergunte, para cada um: a forma nova passa a valer "
              "(a regra sai), a regra continua valendo, ou este caso tem uma particularidade? Registre a "
              "resposta com pjecalc_decidir_contradicao."
            + (f" Outros {ad['excedente']} ponto(s) ficaram para o próximo cálculo (limite por cálculo)."
               if ad.get("excedente") else ""))
    if out.get("aviso") and cand:
        linhas.append("Aviso: " + out["aviso"] + ".")
    linhas.append("Se o usuário corrigir o cálculo depois, use pjecalc_enviar_calculo_corrigido. "
                  "O cálculo e os arquivos gerados não foram alterados.")
    return "\n".join(linhas)


def _linha_conflito(c: dict) -> str:
    ex, nv = c.get("regra_existente") or {}, c.get("nova_correcao") or {}
    e0 = ex.get("exemplo") or {}
    return (f"- id {c.get('id')} — {nv.get('verba') or e0.get('verba') or '?'} / "
            f"{nv.get('campo') or e0.get('campo') or '?'}\n"
            f"  vale hoje: {_curto(ex.get('acao') or e0.get('para'))}\n"
            + (f"  o cálculo aceito fez: {_curto(nv.get('para'))}\n" if c.get("tipo") == "aceito" else
               f"  novo: {_curto(nv.get('acao_sugerida') or nv.get('para'))}\n") +
            f"  pergunta: {c.get('pergunta_atual') or ''}"
            + _evid(c))


def _evid(c: dict) -> str:
    from learning.pjc_conflito import resumo_evidencias
    r = resumo_evidencias(c)
    return ("\n  " + r) if r else ""


def _t_aprendizado(args: dict, base: str) -> str:
    from learning import conector_aprendizado as CA
    from modules.acesso import eh_admin
    partes = []
    if str(args.get("sessao") or "").strip():
        sid = _exigir_sessao(args)
        sit = CA.situacao(sid)
        partes.append(f"APRENDIZADO DESTE CÁLCULO\n- registros do assistente: {sit['observacoes']}"
                      f"\n- pendências registradas pela automação: {sit['sinais_automacao']}")
        rv = sit.get("revisao")
        partes.append("- revisão da prévia: " + (
            f"{rv.get('regras_novas', 0)} regra(s) nova(s), {rv.get('regras_reconfirmadas', 0)} "
            f"reconfirmada(s), {rv.get('conflitos_abertos', 0)} contradição(ões). {rv.get('resumo') or ''}"
            + (f" [falha: {rv['erro']}]" if rv.get("erro") else "")
            if rv else "ainda não analisada (acontece quando a prévia é confirmada)."))
        pd = sit.get("pjc_definitivo")
        if pd and pd.get("sem_correcao"):
            partes.append("- cálculo usado sem correção (confirmado pelo usuário em "
                          f"{pd['sem_correcao'].get('confirmado_em')}): "
                          f"{(pd.get('aprendizado') or {}).get('acertos', 0)} regra(s) confirmada(s) pelo acerto"
                          + (f"; {sum(1 for d in (pd.get('aprendizado') or {}).get('condicoes') or [] if not d.get('aplicavel'))} "
                             "fora das condições deste caso" if (pd.get('aprendizado') or {}).get('condicoes') else "")
                          + (f". Particularidades: {_curto(pd['sem_correcao'].get('particularidades'))}"
                             if pd['sem_correcao'].get('particularidades') else "")
                          + (". Sentença alterada depois do cálculo" if pd['sem_correcao'].get('sentenca_alterada') else "")
                          + ".")
        elif pd:
            ap = pd.get("aprendizado") or {}
            partes.append("- PJC definitivo: " + (
                f"{ap.get('regras_novas', 0)} regra(s) nova(s), {ap.get('regras_reconfirmadas', 0)} "
                f"reconfirmada(s), {ap.get('acertos', 0)} regra(s) confirmada(s) pelo acerto"
                + (f" ({sum(1 for d in ap['condicoes'] if not d.get('aplicavel'))} fora das condições deste caso)"
                   if ap.get("condicoes") else "")
                + f", {ap.get('conflitos_abertos', 0)} contradição(ões). {ap.get('resumo') or ''}"
                + (f" [falha: {ap['erro']}]" if ap.get("erro") else "")
                if ap else "recebido; análise em andamento."))
        else:
            partes.append("- PJC definitivo: não enviado. É o sinal mais forte de aprendizado: quando "
                          "o usuário corrigir o cálculo no PJE-Calc, ofereça pjecalc_enviar_calculo_corrigido; "
                          "se ele não corrigiu nada, pergunte se o cálculo entra no aprendizado (pjecalc_confirmar_sem_correcao).")
        rc = sit.get("relatorio_corrigido")
        if rc:
            ap = rc.get("aprendizado") or {}
            partes.append("- relatório (PDF) corrigido: " + (
                f"{ap.get('regras_novas', 0)} regra(s) nova(s), {ap.get('regras_reconfirmadas', 0)} "
                f"reconfirmada(s). {ap.get('resumo') or ''}"
                + (f" [falha: {ap['erro']}]" if ap.get("erro") else "")
                if ap else "recebido; análise em andamento."))
        obs = CA.linhas(sid)
        if obs:
            partes.append("Registros:\n" + "\n".join(f"- {l}" for l in obs[:40]))
    if eh_admin():
        from learning.pjc_conflito import conflitos_do_calculo, listar_conflitos
        pend = listar_conflitos()
        if str(args.get("sessao") or "").strip():
            deste = conflitos_do_calculo(sid)
            if deste:
                ids = {c.get("id") for c in deste}
                pend = [c for c in pend if c.get("id") not in ids]
                partes.append(
                    f"CONTRADIÇÕES QUE ESTE CÁLCULO TOCA ({len(deste)})\n"
                    + "\n".join(_linha_conflito(c) for c in deste[:10])
                    + "\n\nÉ o melhor momento para resolvê-las, com o caso à mão: pergunte ao "
                      "usuário se a diferença é uma particularidade DESTE caso (e qual) ou uma mudança "
                      "geral na forma de calcular, e registre a resposta dele com pjecalc_decidir_contradicao.")
        if pend:
            partes.append(f"OUTRAS CONTRADIÇÕES AGUARDANDO O USUÁRIO ({len(pend)}; mostrando até 10)\n"
                          + "\n".join(_linha_conflito(c) for c in pend[:10])
                          + "\n\nA decisão é dele: manter a regra atual, alterar para a nova, ou "
                            "explicar a particularidade que separa os dois casos "
                            "(pjecalc_decidir_contradicao).")
        elif not any("CONTRADIÇÕES QUE ESTE" in x for x in partes):
            partes.append("Não há contradições de aprendizado aguardando decisão.")
    else:
        partes.append("As contradições entre regras são decididas pelo administrador, no site.")
    return "\n".join(partes)


def _valores_a_informar(no, caminho="") -> list:
    """Campos da prévia marcados pelo normalizer como 'valor a informar'."""
    out = []
    if isinstance(no, dict):
        com = str(no.get("comentarios") or "")
        if "VALOR A INFORMAR" in com.upper():
            nome = no.get("nome_pjecalc") or no.get("nome") or no.get("tipo") or caminho
            out.append(f"{nome}: {_curto(com)}")
        for k, v in no.items():
            out += _valores_a_informar(v, f"{caminho}.{k}" if caminho else str(k))
    elif isinstance(no, list):
        for i, v in enumerate(no):
            out += _valores_a_informar(v, f"{caminho}[{i}]")
    return out


def _t_lacunas(args: dict, base: str) -> str:
    from learning import conector_aprendizado as CA
    from learning import padroes_adotados as PA
    sid = _exigir_sessao(args)
    previa = _previa(sid)
    if previa is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    val = ((previa.get("meta") or {}).get("validacao") or {})
    blocos = [
        ("FALTOU PARA A VALIDAÇÃO", [str(c) for c in val.get("campos_faltantes") or []]),
        ("AVISOS DA VALIDAÇÃO", [str(a) for a in val.get("avisos") or []]),
        ("VALORES QUE FICARAM PARA INFORMAR NA PRÉVIA", _valores_a_informar(previa)),
        ("PADRÕES ADOTADOS PORQUE A SENTENÇA NÃO DISSE", PA.linhas(sid)),
        ("CORREÇÕES NA EXTRAÇÃO E NA PRÉVIA (com o motivo)", CA.linhas(sid, ("extracao", "previa"))),
        ("PENDÊNCIAS DA AUTOMAÇÃO", CA.sinais_automacao(sid)),
    ]
    partes = [f"LACUNAS DESTE CÁLCULO — {sum(len(l) for _, l in blocos)} item(ns)"]
    for titulo, itens in blocos:
        if itens:
            partes.append(f"{titulo} ({len(itens)})\n" + "\n".join(f"- {_curto(i)}" for i in itens[:40]))
    if len(partes) == 1:
        partes.append("Nada registrado: a sentença e a extração entregaram o que o cálculo precisou, "
                      "ou as correções não foram registradas com motivo.")
        return "\n\n".join(partes)
    partes.append(
        "O QUE FAZER: mostre a lista ao usuário e pergunte, item a item ou por grupo, o que foi "
        "(a) erro de leitura do aplicativo — já está no aprendizado daqui; ou (b) parâmetro que a "
        "SENTENÇA não fixou e a liquidação teve de suprir. Para o grupo (b), se o conector do Banco "
        "de sentenças estiver nesta conversa, proponha a orientação de elaboração correspondente "
        "(registrar_orientacao, categoria liquidacao), em termos gerais, sem nome de parte nem "
        "número do processo, e só grave com o sim dele. Não presuma a classificação.")
    return "\n\n".join(partes)


def _t_decidir_contradicao(args: dict, base: str) -> str:
    from infrastructure.database import SessionLocal
    from learning import pjc_conflito as PC
    from modules.acesso import eh_admin
    if not eh_admin():
        raise ErroFerramenta("Só o administrador decide contradições do aprendizado.")
    if args.get("usuario_pediu") is not True:
        raise ErroFerramenta("A decisão é do usuário. Mostre a ele os dois lados e só chame com "
                             "usuario_pediu=true depois de ele escolher.")
    cid = str(args.get("id") or "").strip()
    decisao = str(args.get("decisao") or "").strip().lower()
    if PC.carregar_conflito(cid) is None:
        raise ErroFerramenta("Contradição não encontrada. Liste com pjecalc_aprendizado.")
    db = SessionLocal()
    try:
        if decisao in ("manter", "alterar"):
            res = PC.decidir_conflito(cid, decisao, db)
        elif decisao == "particularidade":
            exp = str(args.get("explicacao") or "").strip()
            if not exp:
                raise ErroFerramenta("Com decisao=particularidade, informe `explicacao` com as palavras do usuário.")
            res = PC.responder_conflito(cid, exp, db)
        else:
            raise ErroFerramenta("`decisao` deve ser manter, alterar ou particularidade.")
    finally:
        db.close()
    if res.get("status") == "erro":
        raise ErroFerramenta(str(res.get("observacao") or "Não foi possível registrar a decisão."))
    if res.get("status") == "resolvido":
        return ("Decisão registrada; contradição resolvida. " + str(res.get("observacao") or "")
                + " Se o conector do Banco de sentenças estiver nesta conversa, confira se há lá "
                  "orientação de liquidação sobre o mesmo parâmetro (orientacoes_de_revisao) e avise "
                  "o usuário se ela disser o contrário.")
    return ("A explicação ainda não bastou para separar os dois casos. Pergunte ao usuário, com estas "
            "palavras: " + str(res.get("pergunta") or ""))


def _t_confirmar_previa(args: dict, base: str) -> str:
    import copy

    import webapp
    from fastapi import HTTPException
    from modules.webapp_v2 import confirmar_previa_dados
    sid = _exigir_sessao(args)
    atual = _previa(sid)
    if atual is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    if args.get("usuario_pediu") is not True:
        raise ErroFerramenta("A confirmação é do usuário. Mostre a ele o que ficou em aberto na conferência e "
                             "só chame esta ferramenta, com usuario_pediu=true, depois de ele pedir a confirmação.")
    if (atual.get("meta") or {}).get("confirmada"):
        return "Esta prévia já está confirmada. Para rodar o cálculo, pjecalc_executar (quando o usuário mandar)."
    runner = webapp._automacao_runners.get(sid)
    if runner is not None and not runner.done:
        raise ErroFerramenta("Este cálculo está na fila ou em execução no PJE-Calc.")
    try:
        confirmar_previa_dados(sid, copy.deepcopy(atual))
    except HTTPException as e:
        d = e.detail if isinstance(e.detail, dict) else {"mensagem": str(e.detail)}
        h = d.get("humanizado")
        if isinstance(h, (dict, list)):
            h = json.dumps(h, ensure_ascii=False, indent=1)
        raise ErroFerramenta("A prévia NÃO foi confirmada: o sistema a recusou.\n\n"
                             + str(h or d.get("mensagem") or d)
                             + "\n\nCorrija com pjecalc_alterar_previa (com a aprovação do usuário) e tente de novo.")
    logger.info("mcp: prévia %s confirmada pelo conector, a pedido do usuário", sid)
    return ("Prévia confirmada a pedido do usuário. A automação ainda NÃO começou: quando ele mandar "
            f"executar, chame pjecalc_executar. Tela do cálculo: {base}/instrucoes/v2/{sid}")


def _t_executar(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    previa = _previa(sid)
    if previa is None:
        raise ErroFerramenta("Este cálculo ainda não tem prévia.")
    if not (previa.get("meta") or {}).get("confirmada"):
        raise ErroFerramenta(
            "A prévia ainda não foi confirmada. O usuário precisa revisá-la e confirmar — no site "
            f"({base}/previa/v2/{sid}) ou pedindo a você (pjecalc_confirmar_previa).")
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


def _t_preferencias(args: dict, base: str) -> str:
    from modules import preferencias as pref
    from modules.acesso import usuario_atual
    uid = (usuario_atual() or {"id": 0})["id"]
    if args.get("acao") == "definir":
        try:
            pref.definir(uid, args.get("preferencias") or {})
        except ValueError as e:
            raise ErroFerramenta(f"Nada foi gravado: {e}. Veja as chaves e os valores com acao=\"ver\".")
    atuais, linhas = pref.carregar(uid), []
    for chave, p in pref.PERGUNTAS.items():
        opcoes = "; ".join(f"{v} = {rot}" + (" (padrão)" if i == 0 else "") for i, (v, rot) in enumerate(p["opcoes"]))
        linhas.append(f"- {chave}: {p['pergunta']}\n  {p['ajuda']}\n  Opções: {opcoes}\n  Escolha atual: {atuais[chave]}")
    cab = "Preferências gravadas." if args.get("acao") == "definir" else "Preferências do usuário"
    return cab + " (valem para as próximas prévias; a sentença sempre prevalece):\n" + "\n".join(linhas)


def _t_consultar_reclamada(args: dict, base: str) -> str:
    from modules.consulta_reclamada import consultar_reclamada
    cnpj = str(args.get("cnpj") or "")
    if not cnpj and args.get("sessao"):
        proc = (_previa(_exigir_sessao(args)) or {}).get("processo") or {}
        cnpj = str(((proc.get("reclamado") or {}).get("doc_fiscal") or {}).get("numero") or "")
        if not cnpj:
            raise ErroFerramenta("A prévia ainda não tem o CNPJ da reclamada (pjecalc_receber_partes).")
    res = consultar_reclamada(cnpj, args.get("data_admissao"), args.get("data_demissao"))
    if not res["ok"]:
        return f"Não foi possível consultar: {res['erro']}. Siga sem a consulta e diga isso ao usuário em uma frase."
    simples, linhas = res["simples"], []
    periodo = simples["periodo_no_contrato"]
    if periodo:
        linhas.append(f"Simples Nacional: optante no contrato de {periodo['inicio']} a {periodo['fim']}. "
                      "Nesse período não há cota patronal (Empresa, SAT, Terceiros). Pergunte ao usuário se inclui.")
    else:
        linhas.append("Simples Nacional: não consta opção no período do contrato"
                      + (" (é optante hoje)." if simples["optante_hoje"] else "."))
    if simples["aviso"]:
        linhas.append("Atenção: " + simples["aviso"])
    if res["atividade"]:
        linhas.append(f"Atividade econômica (tabela do PJE-Calc): {res['atividade']} — SAT/RAT {res['rat_pct']:g}%.")
    else:
        linhas.append(f"Atividade principal na Receita: {res['cnae_descricao'] or 'não informada'} — "
                      "sem correspondência única na tabela do PJE-Calc; o usuário escolhe a atividade na prévia.")
    valor = {"atividade_economica": res["atividade"], "periodos_simples": [periodo] if periodo else []}
    linhas.append("Para gravar (com a aprovação do usuário): pjecalc_alterar_previa, caminho `empregador_cs`, valor "
                  + json.dumps(valor, ensure_ascii=False))
    return "\n".join(linhas)


def _t_status(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    import webapp
    runner = webapp._automacao_runners.get(sid)
    calc = _calculo(sid) or {}
    linhas = []
    pos = webapp.posicao_na_fila(sid)
    from modules.progresso_automacao import progresso_da_sessao
    prog = progresso_da_sessao(sid)
    if prog["estado"] != "sem_execucao":
        linhas.append(f"Andamento: {prog['pct']}% — {prog['etapa']}")
    if runner is not None and not runner.done:
        linhas.append("Em execução no PJE-Calc." if pos == 0 else
                      f"Na fila de execução: {pos} cálculo(s) na frente." if pos else
                      "Aguardando a vez.")
        ult = [m for m in runner.logs if not m.startswith("PROGRESS:")][-8:]
        if ult:
            linhas.append("Últimas linhas do registro:\n" + "\n".join(ult))
    elif prog["estado"] == "aguardando_reexecucao":
        linhas.append("A prévia foi confirmada depois da última execução e a reexecução NÃO começou: "
                      "ela exige o clique em ▶ Re-executar na página do cálculo, ou pjecalc_executar com "
                      "reexecutar=true a pedido do usuário. O .PJC em pjecalc_resultado é o da execução ANTERIOR.")
    elif calc.get("pjc") and prog["estado"] in ("erro", "interrompido"):
        linhas.append("A última execução não chegou ao fim e não gerou .PJC. O arquivo disponível "
                      "em pjecalc_resultado é o de uma execução ANTERIOR. Reexecute só a pedido do usuário.")
    elif calc.get("pjc"):
        linhas.append("Concluído: o .PJC foi gerado. Use pjecalc_resultado.")
    elif runner is not None:
        linhas.append("A automação terminou SEM gerar o .PJC. Use pjecalc_resultado para ver o motivo.")
    else:
        linhas.append(f"Nenhuma automação em andamento (situação do cálculo: {calc.get('status') or 'sem execução'}).")
    return "\n\n".join(linhas)


_ACOMPANHAR_ESPERA_S = 40     # abaixo do tempo-limite de chamada dos assistentes
_ACOMPANHAR_PASSO_S = 2


def _t_acompanhar(args: dict, base: str) -> str:
    """Espera (até ~40s) a automação cruzar a próxima dezena de percentual acima
    de `ja_informado` e devolve a mensagem a repassar ao usuário. O conector não
    consegue enviar mensagens por conta própria: o assistente chama de novo."""
    sid = _exigir_sessao(args)
    from modules.progresso_automacao import progresso_da_sessao
    try:
        ja = max(0, min(100, int(args.get("ja_informado") or 0)))
    except (TypeError, ValueError):
        ja = 0
    alvo = (ja // 10 + 1) * 10
    fim = time.monotonic() + _ACOMPANHAR_ESPERA_S
    while True:
        prog = progresso_da_sessao(sid)
        if prog["estado"] in ("concluido", "erro", "interrompido", "sem_execucao",
                              "aguardando_reexecucao"):
            break
        if prog["pct"] >= alvo or time.monotonic() >= fim:
            break
        time.sleep(_ACOMPANHAR_PASSO_S)
    pct, etapa, estado = prog["pct"], prog["etapa"], prog["estado"]
    if estado == "concluido":
        return ("Andamento: 100% — automação concluída. Diga isso ao usuário e chame "
                "pjecalc_resultado para o link do .PJC e as pendências.")
    if etapa.startswith("Interrompida pelo usuário"):
        return (f"A automação foi interrompida pelo usuário em {pct}% ({etapa}); esta execução não "
                "gerou .PJC. Diga isso ao usuário; reexecute só a pedido dele.")
    if etapa.startswith(_REINICIO):
        return (f"A execução foi interrompida em {pct}% porque o serviço do Agente PJE-Calc reiniciou no "
                "meio do cálculo (atualização do aplicativo ou queda do servidor). Não houve erro no "
                "cálculo e nenhum .PJC foi gerado nesta execução. Diga isso ao usuário e, a pedido dele, "
                "refaça com pjecalc_executar (reexecutar=true).")
    if estado in ("erro", "interrompido"):
        return (f"A automação PAROU em {pct}% ({etapa}) sem gerar o .PJC. Diga isso ao usuário "
                "e chame pjecalc_resultado para ver o motivo.")
    if estado == "aguardando_reexecucao":
        return ("A reexecução NÃO começou: a prévia foi confirmada depois da última execução e "
                "refazer o cálculo exige o clique em ▶ Re-executar na página do cálculo (ou "
                "pjecalc_executar com reexecutar=true, a pedido do usuário). Diga isso ao usuário; "
                "o .PJC disponível é o da execução anterior.")
    if estado == "sem_execucao":
        return "Nenhuma automação em andamento nesta sessão."
    if estado == "fila":
        return (f"{etapa}. Ainda não começou (0%). Avise o usuário uma vez e chame "
                f"pjecalc_acompanhar de novo com ja_informado={ja}.")
    dezena = pct // 10 * 10
    if dezena > ja:
        return (f"Andamento: {dezena}% — {etapa}.\nDiga isso ao usuário em uma linha e chame "
                f"pjecalc_acompanhar de novo com ja_informado={dezena}.")
    return (f"Sem novidade a informar: segue em {pct}% — {etapa}. Não escreva nada ao usuário; "
            f"chame pjecalc_acompanhar de novo com ja_informado={ja}.")


def _t_resultado(args: dict, base: str) -> str:
    sid = _exigir_sessao(args)
    import webapp
    from modules.webapp_v2 import _STORE_DIR
    calc = _calculo(sid) or {}
    partes = []
    if calc.get("pjc"):
        partes.append("Arquivo .PJC pronto. Mostre ao usuário como link clicável (baixa com um "
                      "clique, sem login no site; vale 24 horas): "
                      + link_arquivo(base, sid, "pjc"))
        if _arquivo_da_sessao(sid, "pdf") is not None:
            partes.append("Relatório do cálculo em PDF (mesmo tipo de link): "
                          + link_arquivo(base, sid, "pdf"))
        else:
            partes.append("Relatório em PDF: não gerado nesta execução "
                          "(pode ser impresso no PJE-Calc em Operações > Imprimir).")
        try:
            from modules.progresso_automacao import progresso_da_sessao
            _prog = progresso_da_sessao(sid)
            if _prog["estado"] in ("erro", "interrompido"):
                partes.append(f"Atenção: a última execução não chegou ao fim ({_prog['etapa']}). "
                              "Este arquivo é o de uma execução ANTERIOR.")
        except Exception:
            pass
    else:
        _recusa_encerrado(sid)
        partes.append("O .PJC ainda não foi gerado.")
        try:
            from modules.progresso_automacao import progresso_da_sessao as _pds
            _pg = _pds(sid)
            if str(_pg.get("etapa") or "").startswith(_REINICIO):
                partes.append(f"Motivo: a execução parou em {_pg['pct']}% porque o serviço reiniciou no meio do "
                              "cálculo (atualização do aplicativo ou queda do servidor); não foi erro do "
                              "cálculo. Refaça com pjecalc_executar (reexecutar=true), a pedido do usuário.")
        except Exception:
            pass
        runner = webapp._automacao_runners.get(sid)
        if runner is not None and runner.done:
            erros = [m for m in runner.logs if "ERRO" in m.upper() or "🛑" in m][-8:]
            if erros:
                partes.append("Registro do que impediu:\n" + "\n".join(erros))
    fid = {}
    try:
        fid = json.loads(cofre_sessao.le(_STORE_DIR / f"{sid}.fidelidade.json"))
    except Exception:
        pass
    cv = fid.pop("conferencia_valores", None)
    if fid:
        partes.append("Conferência prévia × PJC (repasse ao usuário como está):\n"
                      + json.dumps(fid, ensure_ascii=False, indent=1)[:6000])
    try:
        execs = _execucoes(sid)
        if execs:
            partes.append("Execuções desta sessão (para ler: pjecalc_ler_pjc / pjecalc_ler_relatorio; "
                          "para ver o que mudou: pjecalc_ler_pjc com modo=comparar):\n"
                          + "\n".join(_linha_execucao(x) for x in execs))
            if cv is None or (fid.get("pjc") and fid.get("pjc") != execs[-1]["pjc"]):
                from modules import pjc_leitura as L
                cv = L.conferir_valores(_limpar(_previa(sid) or {}),
                                        L.resumo(cofre_sessao.bytes_de(execs[-1]["pjc"])))
                cv["nota"] = "calculada agora, com a prévia como está neste momento"
    except Exception:
        logger.exception("mcp: conferência de valores falhou")
    if cv:
        partes.append(_texto_conferencia_valores(cv)
                      + (f"\n({cv['nota']})" if cv.get("nota") else ""))
    partes.append(f"Página do cálculo: {base}/instrucoes/v2/{sid}")
    try:
        from modules import retificacao as _R
        _arqs = _R.texto_dos_arquivos(sid, base)
        if _arqs:
            partes.append(_arqs)
    except Exception:
        pass
    return "\n\n".join(partes)


# ── leitura do .PJC e do relatório no servidor (11/12/2026) ──────────────────
# O assistente na nuvem não baixa o link assinado (a rede dele bloqueia). Estas
# ferramentas devolvem o CONTEÚDO, lido aqui, só de sessão da própria conta
# (`_exigir_sessao`) e só dos arquivos que o registro DESSA sessão aponta.
# Nenhuma cria link.
_PARTE = 30000


def _pagina(texto: str, offset: int) -> tuple[str, int | None]:
    """Fatia `texto` a partir de `offset`, cortando em fim de linha quando há."""
    offset = max(0, min(int(offset or 0), len(texto)))
    fim = min(offset + _PARTE, len(texto))
    if fim < len(texto):
        nl = texto.rfind("\n", offset, fim)
        if nl > offset:
            fim = nl + 1
    return texto[offset:fim], (fim if fim < len(texto) else None)


def _rodape(prox: int | None, total: int) -> str:
    if prox is None:
        return "\n\n[fim]"
    return (f"\n\n[continua: {prox} de {total} caracteres — chame de novo com offset={prox} "
            "e os mesmos argumentos]")


def _execucoes(sid: str) -> list[dict]:
    from modules import pjc_leitura as L
    return L.execucoes_da_sessao(sid, (_calculo(sid) or {}).get("pjc"))


def _recusa_encerrado(sid: str) -> None:
    from modules import encerramento
    if encerramento.encerrada(sid):
        raise ErroFerramenta("Este cálculo foi ENCERRADO (sigiloso): os arquivos foram apagados do servidor e a chave "
                             "descartada. Não há mais .PJC nem relatório para ler ou baixar por aqui.")


def _linha_execucao(e: dict) -> str:
    return (f"{e['n']}. .PJC gravado em {e.get('gerado') or '?'} (horário de Brasília)"
            + (f" (execução iniciada em {e['inicio']})" if e.get("inicio") else "")
            + (" · com relatório PDF" if e.get("pdf") else " · sem relatório PDF"))


def _execucao_pedida(sid: str, qual, execs: list[dict] | None = None) -> tuple[dict, list[dict]]:
    from modules import pjc_leitura as L
    execs = _execucoes(sid) if execs is None else execs
    if not execs:
        _recusa_encerrado(sid)
        raise ErroFerramenta("Esta sessão ainda não tem .PJC gerado. Veja pjecalc_status.")
    e = L.escolher_execucao(execs, qual)
    if e is None:
        raise ErroFerramenta(f"Execução \"{qual}\" não encontrada. Execuções desta sessão:\n"
                             + "\n".join(_linha_execucao(x) for x in execs))
    return e, execs


def _texto_resumo(r: dict, secao: str, verba: str) -> str:
    """Resumo em JSON com UMA verba / UMA seção por linha (as partes cortam em linha)."""
    def j(o):
        return json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    linhas = []
    for k in ("arquivo", "calculo") + _SECOES_PJC:
        if secao and k != secao:
            continue
        v = r.get(k)
        if k in ("verbas", "historicos"):
            itens = [x for x in v or [] if not (k == "verbas" and verba)
                     or verba.lower() in x["nome"].lower()]
            linhas.append(f'"{k}": [')
            linhas.extend(j(x) + "," for x in itens)
            linhas.append("]")
        elif k in ("fgts", "contribuicao_social") and isinstance(v, dict):
            comps = v.get("competencias") or []
            linhas.append(f'"{k}": ' + j({a: b for a, b in v.items() if a != "competencias"}))
            linhas.append(f'"{k}.competencias": [')
            linhas.extend(j(x) + "," for x in comps)
            linhas.append("]")
        else:
            linhas.append(f'"{k}": ' + j(v))
    return "\n".join(linhas)


def _t_ler_pjc(args: dict, base: str) -> str:
    from modules import pjc_leitura as L
    sid = _exigir_sessao(args)
    modo = str(args.get("modo") or "resumo").strip().lower()
    if modo not in ("resumo", "integral", "comparar"):
        raise ErroFerramenta('modo deve ser "resumo", "integral" ou "comparar".')
    e, execs = _execucao_pedida(sid, args.get("execucao"))
    cab = f"Execução {e['n']} de {len(execs)} — " + _linha_execucao(e)[3:]
    dados = cofre_sessao.bytes_de(e["pjc"])
    if modo == "comparar":
        if args.get("comparar_com"):
            ant, _ = _execucao_pedida(sid, args["comparar_com"], execs)
        else:
            ant = next((x for x in reversed(execs) if x["n"] < e["n"]), None)
            if ant is None:
                raise ErroFerramenta("Não há execução anterior para comparar. Execuções desta sessão:\n"
                                     + "\n".join(_linha_execucao(x) for x in execs))
        if ant["n"] == e["n"]:
            raise ErroFerramenta("As duas execuções são a mesma.")
        difs = L.comparar(L.resumo(cofre_sessao.bytes_de(ant["pjc"])), L.resumo(dados))
        cab = (f"ANTES: execução {ant['n']} ({ant.get('gerado')}) · DEPOIS: execução {e['n']} "
               f"({e.get('gerado')}) — {len(difs)} valor(es) mudaram. Valores nominais do .PJC; "
               "null = não existe ou ocorrência inativa.")
        corpo = "\n".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) for d in difs) \
            or "Nenhum valor mudou entre as duas execuções."
    elif modo == "integral":
        nome, corpo = L.xml_do_pjc(dados)
        corpo = partes_pje.ocultar_no_texto(corpo)  # antes de dividir em partes: a marca não pode ser cortada
        cab += f"\nArquivo: {nome} — XML integral (ISO-8859-1 convertido), {len(corpo)} caracteres."
    else:
        secao = str(args.get("secao") or "").strip().lower()
        if secao and secao not in _SECOES_PJC:
            raise ErroFerramenta("secao deve ser uma de: " + ", ".join(_SECOES_PJC))
        corpo = _texto_resumo(L.resumo(dados), secao, str(args.get("verba") or "").strip())
        cab += ("\nValores NOMINAIS gravados no .PJC (sem correção nem juros, salvo totais, honorários e "
                "custas, que são os da liquidação). Ocorrências: só a versão vigente; inativa vem com "
                "\"ativa\":false. Datas DD/MM/AAAA.")
        if len(execs) > 1:
            cab += "\nExecuções desta sessão:\n" + "\n".join(_linha_execucao(x) for x in execs)
    parte, prox = _pagina(corpo, args.get("offset") or 0)
    return cab + "\n\n" + parte + _rodape(prox, len(corpo))


def _t_ler_relatorio(args: dict, base: str) -> str:
    from modules import pjc_leitura as L
    sid = _exigir_sessao(args)
    e, execs = _execucao_pedida(sid, args.get("execucao"))
    if not e.get("pdf"):
        com = [str(x["n"]) for x in execs if x.get("pdf")]
        raise ErroFerramenta(
            f"A execução {e['n']} ({e.get('gerado')}) não tem relatório em PDF: ele não foi gerado "
            "naquela execução (o registro traz o motivo na linha \"Relatório PDF não gerado\"). "
            + (f"Execuções com relatório: {', '.join(com)}. " if com else "")
            + "Os números do cálculo estão em pjecalc_ler_pjc; o relatório passa a ser gerado na "
            "próxima execução, que só o usuário pode pedir.")
    try:
        paginas = L.texto_do_pdf(Path(e["pdf"]))
    except Exception as ex:  # noqa: BLE001
        logger.exception("mcp: leitura do relatório PDF falhou")
        raise ErroFerramenta(f"Não foi possível extrair o texto do relatório ({type(ex).__name__}).")
    idx = L.faixa_de_paginas(args.get("paginas"), len(paginas)) if args.get("paginas") \
        else list(range(len(paginas)))
    if not idx:
        raise ErroFerramenta(f"Páginas fora do relatório, que tem {len(paginas)} página(s).")
    corpo = "\n\n".join(f"===== página {i + 1} de {len(paginas)} =====\n{paginas[i]}" for i in idx)
    parte, prox = _pagina(corpo, args.get("offset") or 0)
    return (f"Relatório do cálculo — execução {e['n']} de {len(execs)} ({e.get('gerado')}), "
            f"{len(paginas)} página(s), {Path(e['pdf']).name}\n\n" + parte + _rodape(prox, len(corpo)))


def _texto_conferencia_valores(cv: dict) -> str:
    pend = cv.get("pendencias") or []
    linhas = []
    if pend:
        linhas.append(f"CONFERÊNCIA DE VALORES prévia × PJC: {len(pend)} divergência(s) — "
                      "esperado (prévia) × encontrado (.PJC):")
        for p in pend[:80]:
            linhas.append(f"- {p['item']}" + (f" · {p['competencia']}" if p.get("competencia") else "")
                          + f" · {p['campo']}: esperado {p['esperado']} × encontrado {p['encontrado']}")
        if len(pend) > 80:
            linhas.append(f"(+{len(pend) - 80} divergência(s); veja pjecalc_ler_pjc)")
    else:
        linhas.append("CONFERÊNCIA DE VALORES prévia × PJC: sem divergência nos pontos conferidos "
                      "(devido e pago por competência, incidências de FGTS/CS/IR, base do FGTS, "
                      "honorários, multas e indenizações e custas).")
    linhas.append("Números conferidos:\n" + json.dumps(cv.get("numeros") or {}, ensure_ascii=False, indent=1))
    linhas.append("Esta conferência compara a PRÉVIA com o .PJC; não diz se a prévia está conforme a "
                  "sentença — isso é a sua leitura (pjecalc_ler_pjc × sentença e documentos).")
    return "\n".join(linhas)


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
    "pjecalc_enviar_arquivo": _t_enviar_arquivo,
    "pjecalc_extrair_iniciar": _t_extrair_iniciar,
    "pjecalc_extrair_estado": _t_extrair_estado,
    "pjecalc_extrair_corrigir": _t_extrair_corrigir,
    "pjecalc_extrair_confirmar": _t_extrair_confirmar,
    "pjecalc_guia": _t_guia,
    "pjecalc_regras": _t_regras,
    "pjecalc_validar": _t_validar,
    "pjecalc_criar_previa": _t_criar_previa,
    "pjecalc_conferir_previa": _t_conferir_previa,
    "pjecalc_alterar_previa": _t_alterar_previa,
    "pjecalc_receber_partes": _t_receber_partes,
    "pjecalc_confirmar_previa": _t_confirmar_previa,
    "pjecalc_consultar_reclamada": _t_consultar_reclamada,
    "pjecalc_preferencias": _t_preferencias,
    "pjecalc_executar": _t_executar,
    "pjecalc_status": _t_status,
    "pjecalc_acompanhar": _t_acompanhar,
    "pjecalc_resultado": _t_resultado,
    "pjecalc_ler_pjc": _t_ler_pjc,
    "pjecalc_ler_relatorio": _t_ler_relatorio,
    "pjecalc_meus_calculos": _t_meus_calculos,
    "pjecalc_encerrar_sigiloso": _t_encerrar_sigiloso,
    "pjecalc_retificar_preparar": _t_retificar_preparar,
    "pjecalc_retificar_executar": _t_retificar_executar,
    "pjecalc_retificar_resultado": _t_retificar_resultado,
    "pjecalc_registrar_aprendizado": _t_registrar_aprendizado,
    "pjecalc_enviar_calculo_corrigido": _t_enviar_calculo_corrigido,
    "pjecalc_confirmar_sem_correcao": _t_confirmar_sem_correcao,
    "pjecalc_aprendizado": _t_aprendizado,
    "pjecalc_lacunas": _t_lacunas,
    "pjecalc_decidir_contradicao": _t_decidir_contradicao,
}


# O que foi lançado volta por estas: o CPF/CNPJ das partes não acompanha.
_OCULTAM_DOCUMENTO = {"pjecalc_alterar_previa", "pjecalc_status", "pjecalc_acompanhar",
                      "pjecalc_resultado", "pjecalc_ler_pjc", "pjecalc_ler_relatorio",
                      "pjecalc_retificar_preparar", "pjecalc_retificar_resultado"}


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
        if nome in _OCULTAM_DOCUMENTO:
            texto = partes_pje.ocultar_no_texto(texto)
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
        respostas = [r for r in [await run_in_threadpool(_responder, m, base)
                                 for m in corpo if isinstance(m, dict)] if r]
        return JSONResponse(respostas) if respostas else Response(status_code=202)
    if not isinstance(corpo, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "pedido inválido"}},
                            status_code=400)
    # Em thread: pjecalc_acompanhar espera dezenas de segundos e não pode
    # travar o servidor (o contexto da conta é copiado para a thread).
    r = await run_in_threadpool(_responder, corpo, base)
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


# ── página do conector: endereço, skill e instruções para outros assistentes ──
# Fonte única: docs/conector/SKILL.md. A skill do Claude é esse arquivo num
# .zip; as instruções para ChatGPT, Gemini e outros são o MESMO texto, sem o
# cabeçalho de skill.

def _skill_md() -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / "docs" / "conector" / "SKILL.md").read_text(encoding="utf-8")


def instrucoes_outros_assistentes() -> str:
    corpo = _skill_md().split("\n---\n", 1)[1].lstrip()
    return ("INSTRUÇÕES PARA O ASSISTENTE — conector do Agente PJE-Calc\n"
            "(cole este texto nas instruções personalizadas do projeto, GPT ou gem que usa o conector)\n\n"
            + corpo)


@router_mcp.get("/conector/skill.zip")
async def conector_skill_zip():
    import io
    import zipfile
    from fastapi.responses import Response
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("liquidacao-pjecalc/SKILL.md", _skill_md())
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="liquidacao-pjecalc.zip"'})


@router_mcp.get("/conector/instrucoes.txt")
async def conector_instrucoes():
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(instrucoes_outros_assistentes())


@router_mcp.get("/conector")
async def conector_pagina(request: Request):
    import html as _html
    from fastapi.responses import HTMLResponse
    url = _base(request) + "/mcp"
    txt = _html.escape(instrucoes_outros_assistentes())
    return HTMLResponse(f"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Conector — Agente PJE-Calc</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4f6f9;margin:0;color:#212529}}
main{{max-width:820px;margin:32px auto;padding:0 16px}}section{{background:#fff;border-radius:8px;
box-shadow:0 2px 8px rgba(0,0,0,.08);padding:24px;margin-bottom:20px}}h1,h2{{color:#1a3a6b;margin-top:0}}
code,textarea{{font-family:ui-monospace,monospace;font-size:.9em}}code{{background:#eef1f5;padding:3px 6px;border-radius:4px}}
textarea{{width:100%;height:260px;box-sizing:border-box;padding:10px;border:1px solid #ced4da;border-radius:6px}}
a.b,button{{display:inline-block;padding:9px 16px;background:#1a3a6b;color:#fff;border:0;border-radius:6px;
font-weight:600;text-decoration:none;cursor:pointer;font-size:.95em}}li{{margin-bottom:6px}}</style></head><body><main>
<p><a href="/">← Voltar</a></p>
<h1>Usar o Agente PJE-Calc no seu assistente</h1>
<section><h2>1. Conectar</h2>
<p>Endereço do conector: <code id="u">{url}</code>
<button onclick="navigator.clipboard.writeText(document.getElementById('u').textContent)">Copiar</button></p>
<ul><li><strong>Claude:</strong> Configurações → Conectores → Adicionar conector personalizado → cole o endereço.</li>
<li><strong>ChatGPT e outros:</strong> adicione um conector (servidor MCP) personalizado com o mesmo endereço,
onde o aplicativo oferecer essa opção.</li></ul>
<p>Na primeira vez o assistente abre esta página de login e pede a sua autorização.</p></section>
<section><h2>2. Ensinar o assistente a conduzir o cálculo</h2>
<p><strong>Claude:</strong> baixe a skill e envie em Configurações → Capacidades → Skills.</p>
<p><a class="b" href="/conector/skill.zip">Baixar a skill (.zip)</a></p>
<p><strong>ChatGPT, Gemini e outros:</strong> copie o texto abaixo e cole nas instruções personalizadas
do projeto, GPT ou gem em que o conector está ligado.</p>
<textarea id="t" readonly>{txt}</textarea>
<p><button onclick="navigator.clipboard.writeText(document.getElementById('t').value)">Copiar as instruções</button>
&nbsp;<a href="/conector/instrucoes.txt">abrir como texto</a></p></section>
<section><h2>3. Pedir o cálculo</h2>
<p>Exemplo: <em>"Faça a liquidação desta sentença pelo PJE-Calc"</em>, com a sentença colada ou em anexo.
O assistente pede os documentos, mostra o resumo, confere a prévia com a sentença e só confirma e executa
quando você mandar.</p></section></main></body></html>""")
