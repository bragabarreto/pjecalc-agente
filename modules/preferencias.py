"""Preferências do usuário: o que usar quando a sentença é OMISSA.

Lista fechada de escolhas, gravada por conta. São aplicadas na GERAÇÃO da
prévia (nunca pelo bot) e ficam registradas em `meta.preferencias`, para que a
re-normalização da confirmação e da execução as respeite. A sentença sempre
prevalece: cada preferência só age quando o texto da sentença não decide o
ponto.
"""
from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

router_preferencias = APIRouter()

# chave → pergunta, ajuda, opções [(valor, rótulo)]; a 1ª opção é o padrão do sistema
PERGUNTAS: dict[str, dict] = {
    "consultar_simples_nacional": {
        "pergunta": "Consultar na Receita se a reclamada é optante do Simples Nacional e qual a atividade econômica?",
        "ajuda": "Vale quando há CNPJ da reclamada e a sentença não trata do Simples nem do SAT/RAT. "
                 "No período do Simples não há cota patronal.",
        "opcoes": [("consultar", "Consultar sempre"), ("nao_consultar", "Não consultar")],
    },
    "selic_tipo": {
        "pergunta": "Qual tipo de SELIC usar nos juros, na fase da SELIC?",
        "ajuda": "Vale para ações ajuizadas antes de 30/08/2024, quando a sentença não especifica o tipo.",
        "opcoes": [("SELIC", "SELIC (Receita Federal)"), ("SELIC_FAZENDA", "SELIC Simples"),
                   ("SELIC_BACEN", "SELIC Composta")],
    },
    "dano_moral_sumula_439": {
        "pergunta": "Nos danos morais, marcar \"Juros — Aplicar Súmula nº 439 do TST\"?",
        "ajuda": "Marcada, os juros contam do ajuizamento e a correção, do arbitramento.",
        "opcoes": [("nao", "Não aplicar"), ("sim", "Aplicar")],
    },
}


def _padrao(chave: str) -> str:
    return PERGUNTAS[chave]["opcoes"][0][0]


def _arquivo(usuario_id: int) -> Path:
    from modules.webapp_v2 import _STORE_DIR
    pasta = Path(_STORE_DIR) / "preferencias"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta / f"{int(usuario_id)}.json"


def carregar(usuario_id: int) -> dict[str, str]:
    """Preferências da conta, já com o padrão nas chaves não escolhidas."""
    try:
        gravadas = json.loads(_arquivo(usuario_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gravadas = {}
    validas = {c: {v for v, _ in p["opcoes"]} for c, p in PERGUNTAS.items()}
    return {c: gravadas[c] if gravadas.get(c) in validas[c] else _padrao(c) for c in PERGUNTAS}


def definir(usuario_id: int, escolhas: dict) -> dict[str, str]:
    """Grava as escolhas válidas; "padrao" volta ao padrão. Chave ou valor
    desconhecido levanta ValueError (nada é gravado)."""
    atuais = carregar(usuario_id)
    for chave, valor in (escolhas or {}).items():
        if chave not in PERGUNTAS:
            raise ValueError(f"preferência desconhecida: {chave}")
        valor = _padrao(chave) if valor == "padrao" else valor
        if valor not in {v for v, _ in PERGUNTAS[chave]["opcoes"]}:
            raise ValueError(f"valor inválido para {chave}: {valor}")
        atuais[chave] = valor
    _arquivo(usuario_id).write_text(json.dumps(atuais, ensure_ascii=False), encoding="utf-8")
    return atuais


def da_sessao(sessao_id: str) -> dict[str, str]:
    from modules.acesso import dono_da_sessao
    return carregar(dono_da_sessao(sessao_id) or 0)


_RE_SELIC_TIPO = re.compile(r"selic\s+(?:simples|composta|capitalizada|acumulada)|selic[^.]{0,40}receita\s+federal", re.I)
_RE_SUMULA_439 = re.compile(r"s[uú]mula\s*(?:n[ºo°.]*\s*)?439", re.I)


def aplicar_na_previa(payload: dict, prefs: dict[str, str], sentenca_texto: str = "") -> list[str]:
    """Aplica as preferências fora do padrão ao JSON da prévia, só onde a
    sentença é omissa. Registra em `meta.preferencias` e devolve o que fez."""
    texto, feitas = sentenca_texto or "", []
    registro = payload.setdefault("meta", {}).setdefault("preferencias", {})

    tipo = prefs.get("selic_tipo", "SELIC")
    if tipo != "SELIC" and not _RE_SELIC_TIPO.search(texto):
        cjm = payload.get("correcao_juros_multa") or {}
        trocou = False
        if cjm.get("juros") == "SELIC":
            cjm["juros"], trocou = tipo, True
        for fase in cjm.get("juros_combinacoes") or []:
            if isinstance(fase, dict) and fase.get("tabela") == "SELIC":
                fase["tabela"], trocou = tipo, True
        if trocou:
            registro["selic_tipo"] = tipo
            feitas.append(f"juros da fase SELIC = {tipo}")

    if prefs.get("dano_moral_sumula_439") == "sim" and not _RE_SUMULA_439.search(texto):
        for verba in payload.get("verbas_principais") or []:
            nomes = f"{verba.get('nome_pjecalc') or ''} {verba.get('expresso_alvo') or ''}".upper()
            if "DANO MORAL" in nomes and isinstance(verba.get("parametros"), dict):
                verba["parametros"]["juros_aplicar_sumula_439"] = True
                registro["dano_moral_sumula_439"] = "sim"
                feitas.append(f"Súmula 439 marcada em {verba.get('nome_pjecalc')}")
    return feitas


# ── página do site ───────────────────────────────────────────────────────────

def _usuario_id() -> int:
    from modules.acesso import usuario_atual
    return (usuario_atual() or {"id": 0})["id"]


@router_preferencias.get("/preferencias", response_class=HTMLResponse)
async def preferencias_pagina(salvo: bool = False):
    atuais = carregar(_usuario_id())
    blocos = []
    for chave, p in PERGUNTAS.items():
        opcoes = "".join(
            f'<label><input type="radio" name="{chave}" value="{v}"{" checked" if atuais[chave] == v else ""}> '
            f'{escape(rot)}{" (padrão)" if i == 0 else ""}</label>'
            for i, (v, rot) in enumerate(p["opcoes"]))
        blocos.append(f'<fieldset><legend>{escape(p["pergunta"])}</legend>'
                      f'<p class="ajuda">{escape(p["ajuda"])}</p>{opcoes}</fieldset>')
    aviso = '<p class="ok">Preferências gravadas.</p>' if salvo else ""
    return HTMLResponse(f"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Preferências — Agente PJE-Calc</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4f6f9;margin:0;color:#212529}}
main{{max-width:760px;margin:32px auto;padding:0 16px}}h1{{color:#1a3a6b}}
fieldset{{background:#fff;border:1px solid #dee2e6;border-radius:8px;padding:16px 20px;margin:0 0 16px}}
legend{{font-weight:600;padding:0 6px}}label{{display:block;margin:6px 0}}.ajuda{{color:#6c757d;font-size:.9rem;margin:4px 0 10px}}
button{{padding:10px 20px;background:#1a3a6b;color:#fff;border:0;border-radius:6px;font-size:1rem;cursor:pointer}}
.ok{{background:#d4edda;color:#155724;padding:10px 14px;border-radius:6px}}</style></head><body><main>
<p><a href="/">← início</a></p><h1>Preferências</h1>
<p>Valem para os próximos cálculos e só quando a sentença não decide o ponto: a sentença sempre prevalece.</p>
{aviso}<form method="post" action="/preferencias">{"".join(blocos)}<button type="submit">Gravar</button></form>
</main></body></html>""")


@router_preferencias.post("/preferencias")
async def preferencias_gravar(request: Request):
    form = await request.form()
    definir(_usuario_id(), {c: form.get(c) for c in PERGUNTAS if form.get(c)})
    return RedirectResponse("/preferencias?salvo=true", status_code=303)
