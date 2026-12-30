"""Padrões que a normalização adotou porque a sentença não disse.

Não muda cálculo nenhum: só LÊ as mensagens que `modules/json_normalizer.py` já
emite ao normalizar a extração e guarda, por cálculo, as que indicam parâmetro
suprido no silêncio da sentença. É o que `pjecalc_lacunas` mostra, para a
elaboração das próximas sentenças passar a fixá-lo. A lista é escolhida à mão:
a maioria das mensagens do normalizador é conserto de formato, e não entra.
"""
from __future__ import annotations
from modules import cofre_sessao as _cofre

import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_LOGGER = "modules.json_normalizer"
_MAX = 60
_ESQUECIDA_S = 600

# (o que casa na mensagem, parâmetro que a sentença não fixou)
PADROES = [
    (re.compile(r"Súmula 340 NÃO determinada expressamente"),
     "Súmula 340 (horas extras sobre parcela variável): a sentença não a determinou expressamente"),
    (re.compile(r"juros_aplicar_sumula_439=False"),
     "marco dos juros do dano moral: sem preferência registrada, a Súmula 439 ficou desmarcada"),
    (re.compile(r"DANO MORAL .* com atualização desde o ajuizamento"),
     "data de ocorrência do dano moral: adotado o ajuizamento"),
    (re.compile(r"13º .* sem dezembro e contrato sem\s+dezembro"),
     "época de pagamento do 13º: adotado o desligamento"),
    (re.compile(r"GOZADAS sem gozo declarado"),
     "férias: período de gozo não informado; a situação passou a indenizadas"),
    (re.compile(r"aba Férias completada com \d+ período"),
     "férias: períodos aquisitivos do contrato que a condenação não declarou (ficaram como não deferidos)"),
    (re.compile(r"PA \S+ terminava em .* PA completo tem 1 ano"),
     "férias: período aquisitivo incompleto; adotado o período de um ano"),
    (re.compile(r"divisor IMPORTADA_DO_CARTAO"),
     "divisor da verba: não fixado; adotada a carga horária do cartão de ponto (ou 220)"),
    (re.compile(r"honorário do reclamante sobre improcedentes sem determinação"),
     "base dos honorários devidos pelo reclamante: não fixada; adotada base única"),
]

_trava = threading.Lock()
_abertos = [0, None]      # quantas coletas em curso; nível que o logger tinha


class _Coletor(logging.Handler):
    def __init__(self, fio: int):
        super().__init__(level=logging.INFO)
        self.fio, self.itens = fio, []

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.fio or len(self.itens) >= _MAX:
            return
        try:
            msg = re.sub(r"\s+", " ", record.getMessage())
        except Exception:  # noqa: BLE001
            return
        for padrao, parametro in PADROES:
            if padrao.search(msg):
                item = {"parametro": parametro, "detalhe": re.sub(r"^Normalizer[^:]*: ", "", msg)[:300]}
                if item not in self.itens:
                    self.itens.append(item)
                return


def inicia() -> _Coletor:
    """Começa a coleta nesta thread. Nunca levanta. Coleta esquecida (a
    normalização levantou antes de `encerra`) é retirada na seguinte."""
    log = logging.getLogger(_LOGGER)
    h = _Coletor(threading.get_ident())
    h.desde = time.time()
    try:
        for velho in [x for x in log.handlers if isinstance(x, _Coletor)
                      and (x.fio == h.fio or time.time() - x.desde > _ESQUECIDA_S)]:
            encerra(velho)
        with _trava:
            if _abertos[0] == 0:
                _abertos[1] = log.level
                if not log.isEnabledFor(logging.INFO):      # o aviso da Súmula 340 sai como info
                    log.setLevel(logging.INFO)
            _abertos[0] += 1
        log.addHandler(h)
    except Exception:  # noqa: BLE001
        pass
    return h


def encerra(h: _Coletor) -> list:
    """Termina a coleta e devolve o que ela achou. Nunca levanta."""
    log = logging.getLogger(_LOGGER)
    try:
        if h in log.handlers:
            log.removeHandler(h)
            with _trava:
                _abertos[0] = max(0, _abertos[0] - 1)
                if _abertos[0] == 0 and _abertos[1] is not None:
                    log.setLevel(_abertos[1])
    except Exception:  # noqa: BLE001
        pass
    return h.itens


@contextmanager
def coletando():
    """`with coletando() as itens: normalize_v2_json(...)`."""
    h = inicia()
    try:
        yield h.itens
    finally:
        encerra(h)


def _arquivo(sessao_id: str) -> Path:
    from modules.webapp_v2 import _STORE_DIR
    d = _STORE_DIR / "padroes_adotados"
    d.mkdir(exist_ok=True)
    return d / f"{sessao_id}.json"


def guardar(sessao_id: str, itens: list) -> None:
    """A normalização é idempotente: só a primeira passada sobre a extração diz
    o que foi suprido. Por isso lista vazia não apaga a guardada."""
    if not itens:
        return
    try:
        _cofre.grava(_arquivo(sessao_id), sessao_id, json.dumps(itens[:_MAX], ensure_ascii=False))
    except OSError:
        pass


def linhas(sessao_id: str) -> list[str]:
    try:
        itens = json.loads(_cofre.le(_arquivo(sessao_id)))
    except (OSError, json.JSONDecodeError):
        return []
    return [f"{i['parametro']} — {i['detalhe']}" for i in itens if isinstance(i, dict) and i.get("parametro")]
