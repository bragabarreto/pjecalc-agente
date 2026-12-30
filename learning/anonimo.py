"""Aprendizado sem nomes nem dados pessoais nas sessões sob sigilo (fase 3, item 3.4).

Decisão do magistrado (30/12/2026): o aprendizado continua nos processos em
sigilo, com o conteúdo inteiro da regra; saem os nomes e os dados pessoais.
O número do processo fica: é público.

Só age na sessão marcada (modules/sigilo_sessao.py). Na sessão comum todas as
funções devolvem o que receberam.

Limite: os nomes conhecidos são os da prévia (partes, advogados, credores). Nome
de terceiro só sai quando vem depois de um papel ou tratamento (testemunha, Sr.,
perito…); nome solto de terceiro, sem isso, não é reconhecido.
"""
from __future__ import annotations

import contextvars
import functools
import re
import unicodedata

PARTE, PESSOA = "[parte]", "[pessoa]"
_sessao: contextvars.ContextVar = contextvars.ContextVar("anonimo_sessao", default=None)
_SUFIXOS = re.compile(r"[\s,.-]+(ltda|s\.?\s?a|eireli|me|epp|s/a|ss|cia)\.?\s*$", re.I)
_PAPEL = (r"(?:Sr|Sra|Dr|Dra|Srta)\.?|[Tt]estemunha|[Pp]erit[oa]|[Pp]repost[oa]|[Aa]dvogad[oa]|[Pp]aradigma|"
          r"[Rr]eclamante|[Aa]utor[a]?|[Ee]xequente|[Ii]nformante|[Dd]epoente")
_NOME = r"[A-ZÀ-Ý][a-zà-ÿ]+(?:\s+(?:d[aeo]s?\s+)?[A-ZÀ-Ý][a-zà-ÿ]+){1,5}"
_RE_TERCEIRO = re.compile(r"\b(%s)(\s+)(%s)" % (_PAPEL, _NOME))
_RE_TERCEIRO_CAIXA = re.compile(r"\b(%s)(\s+)([A-ZÀ-Ý]{2,}(?:\s+(?:D[AEO]S?\s+)?[A-ZÀ-Ý]{2,}){1,5})\b" % _PAPEL)


def _marcada(sid) -> bool:
    if not sid:
        return False
    try:
        from modules import sigilo_sessao
        return bool(sigilo_sessao.nivel(str(sid)))
    except Exception:          # sem banco (script, teste isolado): trata como comum
        return False


def _solto(s: str) -> str:
    """Sem acento e em minúsculas, com o MESMO comprimento (as posições valem no original)."""
    return "".join(unicodedata.normalize("NFD", c)[0] for c in s).lower()


def _colhe(no, achados: set, dentro: bool = False) -> None:
    if isinstance(no, dict):
        for k, v in no.items():
            chave = str(k).lower()
            if isinstance(v, str):
                if dentro and (chave == "nome" or chave.startswith("nome_") or "credor" in chave or "advogad" in chave) \
                        and "processo" not in chave and "verba" not in chave:
                    achados.add(v.strip())
            else:
                _colhe(v, achados, dentro or chave in ("processo", "honorarios", "reclamante", "reclamado"))
    elif isinstance(no, list):
        for v in no:
            _colhe(v, achados, dentro)


def nomes(sid: str) -> list[str]:
    """Nomes de gente e de empresa que a prévia da sessão traz, do maior para o menor."""
    try:
        from modules.webapp_v2 import _load_previa
        previa = _load_previa(sid)
    except Exception:
        previa = None
    achados: set = set()
    _colhe(previa or {}, achados)
    for n in list(achados):
        achados.add(_SUFIXOS.sub("", n).strip())
    return sorted((n for n in achados if len(n) >= 5 and " " in n), key=len, reverse=True)


def _tira_nomes(texto: str, lista: list[str]) -> str:
    for n in lista:
        alvo = re.compile(r"(?<!\w)" + r"\s+".join(re.escape(p) for p in _solto(n).split()) + r"(?!\w)")
        base, partes, fim = _solto(texto), [], 0
        for m in alvo.finditer(base):
            partes += [texto[fim:m.start()], PARTE]
            fim = m.end()
        if partes:
            texto = "".join(partes) + texto[fim:]
    return texto


def limpa(sid, texto):
    """Texto da sessão marcada sem CPF/CNPJ, sem os nomes da prévia e sem nome após papel."""
    if not isinstance(texto, str) or not texto or not _marcada(sid):
        return texto
    from modules import partes_pje
    texto = _tira_nomes(partes_pje.ocultar_no_texto(texto), nomes(str(sid)))
    texto = _RE_TERCEIRO.sub(lambda m: m.group(1) + m.group(2) + PESSOA, texto)
    return _RE_TERCEIRO_CAIXA.sub(lambda m: m.group(1) + m.group(2) + PESSOA, texto)


def limpa_obj(sid, obj):
    """O mesmo, em todos os textos de um dicionário ou lista (cópia; não altera o original)."""
    if not _marcada(sid):
        return obj
    if isinstance(obj, str):
        return limpa(sid, obj)
    if isinstance(obj, dict):
        return {k: limpa_obj(sid, v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(limpa_obj(sid, v) for v in obj)
    return obj


def na_sessao(f):
    """Decorador: durante a função, o que for à IA pelo orquestrador passa por `limpa`.
    A sessão é o primeiro argumento (ou `sessao_id`)."""
    @functools.wraps(f)
    def g(*a, **k):
        ficha = _sessao.set(k.get("sessao_id") or (a[0] if a else None))
        try:
            return f(*a, **k)
        finally:
            _sessao.reset(ficha)
    return g


def limpa_ctx(texto):
    """Para o orquestrador, que não conhece a sessão: usa a que `na_sessao` anotou."""
    return limpa(_sessao.get(), texto)
