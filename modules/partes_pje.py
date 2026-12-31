"""CPF/CNPJ das partes vindos direto do conector de leitura do PJe (26/12/2026).

A sentença raramente traz esses números, e o conector do PJe não os mostra ao
assistente. O caminho é direto, de aplicativo para aplicativo:

1. o assistente pede um BILHETE para a sessão (`pjecalc_receber_partes`);
2. o conector do PJe, no computador do usuário, lê as partes no processo e as
   envia por HTTPS a `POST /mcp/partes/<bilhete>`;
3. a resposta diz só O QUE foi preenchido, nunca o número.

O bilhete é de uso único, vale 10 minutos, serve a UMA sessão e só escreve
`doc_fiscal` do reclamante e do reclamado: quem o tiver não lê nada com ele.
Fica só na memória. Nenhum número vai ao registro.
"""
from __future__ import annotations

import copy
import re
import secrets
import threading
import time
import unicodedata

from modules.previa_validator import _validar_cnpj, _validar_cpf

TTL = 10 * 60
MAX_CORPO = 64 * 1024
RE_BILHETE = re.compile(r"[A-Za-z0-9_-]{43}")
POLOS = (("reclamante", "ATIVO"), ("reclamado", "PASSIVO"))
OCULTO = "(informado; oculto na conversa)"

_bilhetes: dict[str, dict] = {}
_trava = threading.Lock()


def emitir(sid: str, reabrir: bool = False) -> str:
    """Bilhete novo para a sessão; o anterior dela, se houver, deixa de valer."""
    agora, codigo = time.time(), secrets.token_urlsafe(32)
    with _trava:
        for c in [c for c, b in _bilhetes.items() if b["sid"] == sid or b["expira"] < agora]:
            del _bilhetes[c]
        _bilhetes[codigo] = {"sid": sid, "expira": agora + TTL, "reabrir": bool(reabrir)}
    return codigo


def consumir(codigo: str) -> dict | None:
    """Uso único: qualquer tentativa o queima, mesmo a que depois é recusada."""
    if not RE_BILHETE.fullmatch(codigo or ""):
        return None
    with _trava:
        b = _bilhetes.pop(codigo, None)
    return b if b and b["expira"] > time.time() else None


def _digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def documento(v) -> dict | None:
    """{tipo, numero} com pontuação, ou None se os dígitos não conferem."""
    if not isinstance(v, str) or len(v) > 30:
        return None
    d = _digitos(v)
    if _validar_cpf(d):
        return {"tipo": "CPF", "numero": f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"}
    if _validar_cnpj(d):
        return {"tipo": "CNPJ", "numero": f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"}
    return None


def _nome(s) -> str:
    n = unicodedata.normalize("NFKD", str(s or ""))
    n = "".join(c for c in n if not unicodedata.combining(c)).upper()
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", n).split())


def _escolher(nome_previa: str, partes) -> tuple[dict | None, str]:
    """A parte do polo que corresponde à da prévia. Com mais de uma no polo,
    só o nome igual decide: na dúvida não se escolhe. Quando a prévia junta as
    reclamadas num nome só ("A / B / C"), vale a primeira, a que a sentença põe
    à frente (o PJE-Calc aceita um número); e o usuário é chamado a conferir."""
    partes = [p for p in (partes if isinstance(partes, list) else []) if isinstance(p, dict)]
    if not partes:
        return None, "parte_nao_encontrada"
    iguais = [p for p in partes if _nome(p.get("nome")) == _nome(nome_previa)]
    if len(iguais) == 1:
        return iguais[0], ""
    if len(partes) == 1:
        return partes[0], "nome_diferente"
    nomes = [_nome(n) for n in re.split(r"\s+/\s+", str(nome_previa or "")) if _nome(n)]
    if len(nomes) > 1:
        achadas = [[p for p in partes if _nome(p.get("nome")) == n] for n in nomes]
        # Todos os nomes têm de estar no PJe, um a um: senão a junção é outra coisa.
        if all(len(a) == 1 for a in achadas):
            return achadas[0][0], "nome_diferente"
    # Reclamadas juntas no campo com outro separador ("A e B", "A; B", "A, B"):
    # vale a parte do polo cujo nome aparece PRIMEIRO dentro do nome da
    # prévia (caixa de melhorias, registro 9). Nome curto demais não decide.
    todo = _nome(nome_previa)
    dentro = sorted((todo.find(_nome(p.get("nome"))), i) for i, p in enumerate(partes)
                    if len(_nome(p.get("nome"))) >= 8 and _nome(p.get("nome")) in todo)
    # Com a barra, a regra de cima já decidiu (todos os nomes têm de estar no PJe).
    if len(nomes) <= 1 and dentro and (len(dentro) == 1 or dentro[0][0] < dentro[1][0]):
        return partes[dentro[0][1]], "nome_diferente"
    return None, "mais_de_uma_parte"


def aplicar(previa: dict, partes: dict) -> tuple[dict, dict]:
    """(prévia nova, situação de cada parte). Muda SÓ os dois `doc_fiscal`, e
    só quando vazios: número já posto na prévia não é sobrescrito."""
    nova, situacao = copy.deepcopy(previa), {}
    proc = nova.get("processo") or {}
    for lado, polo in POLOS:
        alvo = proc.get(lado)
        if not isinstance(alvo, dict):
            situacao[lado] = "parte_nao_encontrada"
            continue
        parte, nota = _escolher(alvo.get("nome"), (partes or {}).get(polo))
        if parte is None:
            situacao[lado] = nota
            continue
        doc = documento(parte.get("documento"))
        atual = _digitos((alvo.get("doc_fiscal") or {}).get("numero"))
        if doc is None:
            situacao[lado] = "sem_numero_valido_no_pje"
        elif atual:
            situacao[lado] = "ja_estava" if atual == _digitos(doc["numero"]) else "ja_havia_outro"
        else:
            alvo["doc_fiscal"] = doc
            situacao[lado] = "preenchido_nome_diferente" if nota else "preenchido"
    return nova, situacao


def aplicar_demais(previa: dict, partes) -> int:
    """As outras reclamadas do polo passivo vão para `processo.demais_reclamadas`,
    só com o NOME (caixa de melhorias, registro 9): o cálculo leva uma reclamada,
    e as demais se perdiam. A responsabilidade de cada uma vem da sentença, não
    do PJe: entra como NAO_INFORMADA. Sem documento, de propósito: a prévia só
    oculta os números do reclamante e do reclamado. Não repete a que já está lá
    nem a que identifica o cálculo; se esta não foi reconhecida no polo, nada é
    gravado. Muda `previa` no lugar e devolve quantas acrescentou."""
    proc = previa.get("processo")
    polo = [p for p in ((partes or {}).get("PASSIVO") or []) if isinstance(p, dict) and _nome(p.get("nome"))]
    if not isinstance(proc, dict) or len(polo) < 2 or not isinstance(proc.get("reclamado"), dict):
        return 0
    escolhida, _ = _escolher(proc["reclamado"].get("nome"), polo)
    if escolhida is None:
        return 0
    lista = proc.get("demais_reclamadas")
    if not isinstance(lista, list):
        lista = proc["demais_reclamadas"] = []
    tem = {_nome(x.get("nome")) for x in lista if isinstance(x, dict)} | {_nome(escolhida.get("nome"))}
    n = 0
    for p in polo:
        if _nome(p.get("nome")) not in tem:
            tem.add(_nome(p.get("nome")))
            lista.append({"nome": " ".join(str(p["nome"]).split())[:200], "responsabilidade": "NAO_INFORMADA"})
            n += 1
    return n


def aplicar_capa(previa: dict, capa) -> dict:
    """Valor da causa e data de autuação vindos da capa do PJe: a sentença
    quase nunca os traz, e a prévia saía sem eles. Preenche SÓ o que está
    vazio; devolve a situação de cada um. Muda `previa` no lugar."""
    situacao = {"valor_da_causa": "sem_dado", "data_autuacao": "sem_dado"}
    proc = previa.get("processo")
    if not isinstance(capa, dict) or not isinstance(proc, dict):
        return situacao
    try:
        valor = round(float(capa.get("valor")), 2)
    except (TypeError, ValueError):
        valor = 0.0
    if valor > 0:
        try:
            tem = float(proc.get("valor_da_causa_brl") or 0) > 0
        except (TypeError, ValueError):
            tem = False
        if tem:
            situacao["valor_da_causa"] = "ja_estava"
        else:
            proc["valor_da_causa_brl"] = valor
            situacao["valor_da_causa"] = "preenchido"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(capa.get("autuado") or "")) or None
    data = f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else None
    if data is None and re.fullmatch(r"\d{2}/\d{2}/\d{4}", str(capa.get("autuado") or "")):
        data = str(capa["autuado"])
    if data:
        if re.fullmatch(r"\d{2}/\d{2}/\d{4}", str(proc.get("data_autuacao") or "").strip()):
            situacao["data_autuacao"] = "ja_estava"
        else:
            proc["data_autuacao"] = data
            situacao["data_autuacao"] = "preenchido"
    return situacao


# ── o número também não volta à conversa ─────────────────────────────────────

_RE_DOC = re.compile(r"(?<![\d.])(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})(?!\d)")


# No XML do .PJC o número vai sem pontuação, e só a marca diz o que ele é.
_RE_DOC_XML = re.compile(r"(<(\w*(?:documento|doc)Fiscal\w*)>)[^<]*\d[^<]*(?=</\2>)", re.I)


def ocultar_no_texto(texto: str) -> str:
    return _RE_DOC.sub(OCULTO, _RE_DOC_XML.sub(lambda m: m.group(1) + OCULTO, texto))


def ocultar_na_previa(previa: dict) -> dict:
    """Cópia da prévia sem os números das partes (com ou sem pontuação)."""
    nova = copy.deepcopy(previa)
    for lado, _ in POLOS:
        doc = ((nova.get("processo") or {}).get(lado) or {}).get("doc_fiscal")
        if isinstance(doc, dict) and _digitos(doc.get("numero")):
            doc["numero"] = OCULTO
    return nova
