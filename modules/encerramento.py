"""Encerramento do cálculo sob sigilo (fase 3, item 3.3): depois que o usuário
baixou os arquivos, nada do caso fica legível no servidor.

Ordem: (1) apaga a chave da sessão — a partir daí o que estava cifrado não se
recupera, ainda que algum arquivo sobreviva; (2) apaga os arquivos; (3) limpa
as colunas de conteúdo do banco e marca o cálculo como encerrado; (4) limpa a
memória. Só age em sessão marcada, e nunca com execução em curso.

O cálculo dentro do PJE-Calc (banco interno) é excluído em seguida, em segundo
plano, por modules/exclusao_pjecalc.py — só o que esta sessão criou.

Fica no banco, além da marca de encerrado, só o código de conferência (SHA-256)
de cada .PJC: serve para reconhecer o arquivo numa retificação posterior.

O que NÃO alcança: as regras de aprendizado já gravadas (sem nomes); o registro
geral do servidor; cópias de segurança do disco.
"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)
_SNAPSHOTS = ("data/calculations/_snapshots", "/app/data/calculations/_snapshots", "/tmp/pjecalc_snapshots")


class NaoPode(RuntimeError):
    pass


def _arquivos(sid: str) -> tuple[list[Path], list[Path]]:
    """(arquivos, pastas) do cálculo. Lido ANTES de apagar a chave: o registro da execução,
    que diz onde estão os .PJC, está cifrado."""
    from learning.pjc_aprendizado import _APRENDIZADO_DIR as A
    from learning.revisao_aprendizado import _REVISOES_DIR
    from modules import pjc_leitura
    from modules import webapp_extracao as WE
    from modules.webapp_v2 import _STORE_DIR as P
    log = P / "logs" / f"{sid}_automation.log"
    arqs = [P / f"{sid}.json", P / f"{sid}.extracao.json", P / f"{sid}.fidelidade.json",
            P / "originais" / f"{sid}.json", P / "sentencas" / f"{sid}.txt", log,
            P / "observacoes" / f"{sid}.json", P / "padroes_adotados" / f"{sid}.json",
            A / f"{sid}_relatorio.json", A / f"{sid}_diff.json", A / f"{sid}_definitivo.pjc",
            A / f"{sid}.sentenca_definitiva.txt", _REVISOES_DIR / f"{sid}.json"]
    for d in _SNAPSHOTS:
        d = Path(d)
        arqs += [d / f"{sid}_inicial.json", d / f"{sid}_final.json", d / f"{sid}_pendencia.png"]
        if d.is_dir():
            arqs += list(d.glob(f"diag_indenizacao_{sid}_*"))
    try:
        for e in pjc_leitura.execucoes_do_registro(log):
            arqs += [Path(e["pjc"]), Path(e["pjc"]).with_suffix(".pdf")]
            if e.get("pdf"):
                arqs.append(Path(e["pdf"]))
    except Exception as e:  # noqa: BLE001
        logger.warning("encerramento(%s): registro da execução não lido: %s", sid, e)
    return arqs, [WE._STORE_DIR / sid, P / "retificacoes" / sid]


def _no_pjecalc(sid: str) -> tuple[str, list[str]]:
    """(número do processo, números dos cálculos que esta sessão criou no PJE-Calc)."""
    from modules import cofre_sessao, exclusao_pjecalc
    from modules import webapp_v2 as W2
    processo, numeros = "", []
    try:
        processo = str(((W2._load_previa(sid) or {}).get("processo") or {}).get("numero_processo") or "").strip()
    except Exception as e:  # noqa: BLE001
        logger.warning("encerramento(%s): prévia não lida: %s", sid, e)
    try:
        log = W2._STORE_DIR / "logs" / f"{sid}_automation.log"
        if log.is_file():
            numeros = exclusao_pjecalc.numeros_do_registro(cofre_sessao.texto_de_linhas(log))
    except Exception as e:  # noqa: BLE001
        logger.warning("encerramento(%s): registro da execução não lido: %s", sid, e)
    try:
        from modules import retificacao
        numeros = list(dict.fromkeys(numeros + retificacao.calculos_deixados_no_pjecalc(sid)))
    except Exception as e:  # noqa: BLE001
        logger.warning("encerramento(%s): retificações não lidas: %s", sid, e)
    return processo, numeros


def encerrar(sid: str) -> dict:
    from infrastructure.database import Calculo, SessaoSigilo, SessionLocal
    from modules import cofre_sessao, sigilo_sessao
    from modules import webapp_extracao as WE
    from modules import webapp_v2 as W2
    if not sigilo_sessao.nivel(sid):
        raise NaoPode("este cálculo não está marcado como sigiloso: o encerramento com exclusão só vale para os marcados")
    import webapp
    if sid in webapp._sessoes_automacao or sid in webapp._sessoes_processando or sid in webapp._fila_exec:
        raise NaoPode("o cálculo está em execução ou na fila: espere terminar")
    from modules import retificacao
    if retificacao.em_curso(sid):
        raise NaoPode("há uma retificação deste cálculo em execução: espere terminar")
    arqs, pastas = _arquivos(sid)
    processo, numeros = _no_pjecalc(sid)                 # lido antes de a chave ser apagada
    db = SessionLocal()
    try:
        calc = db.query(Calculo).filter_by(sessao_id=sid).first()
        if calc is not None:
            for campo in ("arquivo_pjc", "relatorio_pdf"):
                v = getattr(calc, campo, None)
                if v:
                    arqs += [Path(v), Path(v).with_suffix(".pdf")]
        # Código de conferência de cada .PJC, para reconhecer o arquivo se o usuário o trouxer
        # de volta numa retificação. Só o código: nenhum conteúdo do processo fica.
        codigos = retificacao.codigos_para_o_encerramento(
            sid, [f for f in dict.fromkeys(arqs) if f.suffix.lower() == ".pjc"])
        cofre_sessao.esquecer(sid)                       # (1) daqui em diante o cifrado não se lê
        apagados = 0
        for f in dict.fromkeys(arqs):                    # (2)
            try:
                if f.is_file():
                    f.unlink()
                    apagados += 1
            except OSError as e:
                logger.warning("encerramento(%s): %s não apagado: %s", sid, f.name, e)
        for d in pastas:
            if d.is_dir():
                apagados += sum(1 for x in d.rglob("*") if x.is_file())
                shutil.rmtree(d, ignore_errors=True)
        if calc is not None:                             # (3)
            for campo in ("dados_json", "verbas_json", "previa_texto", "previa_html", "arquivo_pjc",
                          "relatorio_pdf", "arquivo_sentenca", "maior_remuneracao", "ultima_remuneracao"):
                setattr(calc, campo, None)
            calc.status = "encerrado"
        r = db.query(SessaoSigilo).filter_by(sessao_id=sid).first()
        if r is not None:
            r.encerrado_em = datetime.utcnow()
            r.codigos_pjc = json.dumps(codigos) if codigos else None
        db.commit()
    finally:
        db.close()
    W2._PREVIA_STORE.pop(sid, None)                      # (4)
    WE._SENT_TXT_CACHE.clear()
    webapp._automacao_runners.pop(sid, None)
    logger.info("encerramento: cálculo sob sigilo %s encerrado, %d arquivo(s) apagado(s)", sid, apagados)
    from modules import exclusao_pjecalc
    if not numeros:
        exclusao_pjecalc.sem_numero(sid, "o cálculo não chegou a ser criado no PJE-Calc por esta sessão, "
                                         "ou o número dele não ficou no registro da execução")
    elif not processo:
        exclusao_pjecalc.sem_numero(sid, "o número do processo não estava na prévia")
    else:
        exclusao_pjecalc.agendar(sid, processo, numeros)
    return {"arquivos_apagados": apagados}


def encerrada(sid: str) -> bool:
    from infrastructure.database import SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sid).first()
        return bool(r is not None and r.encerrado_em)
    finally:
        db.close()
