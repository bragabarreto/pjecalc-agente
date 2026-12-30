"""Marca de sigilo da sessão de cálculo (fase 3 do plano de integração).

Dois níveis, os mesmos do conector do PJe:
  segredo   — o processo corre em segredo de justiça: a sessão inteira é reservada;
  documento — processo público em que o cálculo usou documento sigiloso.

A marca só sobe (documento → segredo); nunca é retirada por ferramenta. Fica em
tabela própria, fora da prévia: precisa existir antes da primeira gravação e
não pode estar dentro do dado que ela manda proteger.
"""
from __future__ import annotations

NIVEIS = ("documento", "segredo")          # em ordem crescente
_cache: dict[str, str] = {}


def _db():
    from infrastructure.database import SessionLocal
    return SessionLocal()


def valida(nivel) -> str:
    """'' para ausente; erro para valor desconhecido."""
    n = str(nivel or "").strip().lower()
    if n and n not in NIVEIS:
        raise ValueError("sigilo: use 'segredo' (processo em segredo de justiça) ou "
                         "'documento' (documento sigiloso em processo público)")
    return n


def nivel(sessao_id: str) -> str:
    if sessao_id in _cache:
        return _cache[sessao_id]
    from infrastructure.database import SessaoSigilo
    db = _db()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sessao_id).first()
        n = r.nivel if r is not None else ""
    finally:
        db.close()
    if n:
        _cache[sessao_id] = n
    return n


def marcar(sessao_id: str, nivel_novo, origem: str) -> str:
    """Grava a marca se ela for mais alta que a atual; devolve a vigente."""
    novo = valida(nivel_novo)
    atual = nivel(sessao_id)
    if not novo or (atual and NIVEIS.index(novo) <= NIVEIS.index(atual)):
        return atual
    from infrastructure.database import SessaoSigilo
    db = _db()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sessao_id).first()
        if r is None:
            db.add(SessaoSigilo(sessao_id=sessao_id, nivel=novo, origem=origem[:40]))
        else:
            r.nivel, r.origem = novo, origem[:40]
        db.commit()
    finally:
        db.close()
    _cache[sessao_id] = novo
    return novo


def aviso(sessao_id: str) -> str:
    """Linha para a resposta das ferramentas; '' se a sessão não é marcada."""
    n = nivel(sessao_id)
    if n == "segredo":
        return ("SIGILO: processo em segredo de justiça. Não leve nome de parte, dado pessoal nem conteúdo "
                "do processo a Trello, Minuta IA ou internet; no cartão do Trello vai só a página do cálculo "
                "e o que explica o cálculo.")
    if n == "documento":
        return ("SIGILO: este cálculo usou documento sigiloso de processo público. O que veio desse documento "
                "não vai a Trello, Minuta IA nem internet.")
    return ""
