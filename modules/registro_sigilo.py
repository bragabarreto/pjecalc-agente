"""Registro geral sem os dados do cálculo sob sigilo (fase 3).

O normalizador escreve verba, datas e valores no registro geral do servidor
(saída do contêiner e o buffer de /api/logs/python). Na sessão marcada, essas
linhas não vão para lá. Quem lê as mensagens por conta própria (o coletor dos
padrões adotados) continua recebendo: o filtro fica nos destinos, não na origem.
Erros (ERROR) passam sempre: sem eles não há diagnóstico.
"""
from __future__ import annotations

import logging
import threading
import time

_fios: dict[int, float] = {}          # fio de execução -> até quando calar
_ORIGENS = ("modules.json_normalizer", "json_normalizer")
_PRAZO = 180


def entra(sessao_id: str) -> None:
    """Chame no fio que vai normalizar a prévia da sessão. Sem efeito na sessão comum."""
    from modules import sigilo_sessao
    try:
        marcada = bool(sigilo_sessao.nivel(sessao_id))
    except Exception:  # noqa: BLE001
        marcada = False
    if marcada:
        _fios[threading.get_ident()] = time.time() + _PRAZO


def sai() -> None:
    _fios.pop(threading.get_ident(), None)


class Filtro(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ate = _fios.get(record.thread)
        if not ate or record.levelno >= logging.ERROR or not record.name.startswith(_ORIGENS):
            return True
        if ate < time.time():          # o fio pode ser reaproveitado: a marca vence
            _fios.pop(record.thread, None)
            return True
        return False


def instalar() -> None:
    """Põe o filtro nos destinos do registro geral que já existem (idempotente)."""
    for h in logging.getLogger().handlers:
        if not any(isinstance(f, Filtro) for f in h.filters):
            h.addFilter(Filtro())
