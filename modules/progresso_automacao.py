"""Andamento da automação (0 a 100%) derivado do registro da execução.

O bot não é tocado: o percentual é lido das linhas que ele já escreve
("Fase N — …", "✓ Parâmetros 'X' salvos", "PJC_GERADO:"). É monotônico — um
retry de fase não faz a barra voltar.

Os pesos vêm da duração observada das fases (0001484-16, 06/12/2026): as
verbas tomam ~40% do tempo; liquidar + exportar, ~8%.
"""
from __future__ import annotations

import re
from pathlib import Path

# (padrão no início da linha, percentual ao ENTRAR na etapa, nome para o usuário)
_MARCOS: list[tuple[re.Pattern, int, str]] = [
    (re.compile(r"^══ Iniciando automação v2"), 2, "Abrindo o PJE-Calc"),
    (re.compile(r"^Fase 1 —"), 4, "Dados do processo"),
    (re.compile(r"^Fase 2 —"), 7, "Parâmetros do cálculo"),
    (re.compile(r"^Fase 2a —"), 10, "Faltas"),
    (re.compile(r"^Fase 2b —"), 11, "Férias"),
    (re.compile(r"^Fase 3 —"), 16, "Histórico salarial"),
    (re.compile(r"^Fase 5 — Cartão"), 20, "Cartão de ponto"),
    (re.compile(r"^Fase 4 — Verbas"), 22, "Verbas: preparando o lançamento"),
    (re.compile(r"^\s*→ Lançamento Expresso"), 24, "Verbas: lançando"),
    (re.compile(r"^\s*✓ Batch save concluído"), 27, "Verbas lançadas; ajustando os parâmetros"),
    (re.compile(r"^\s*→ #80-ED Parâmetros do reflexo"), 58, "Ajustando os reflexos"),
    (re.compile(r"^Fase 4 concluída"), 63, "Conferindo as verbas"),
    (re.compile(r"^\s*→ Desmarcar incidências do default"), 66, "Ajustes finais das verbas"),
    (re.compile(r"^\s*→ Fechar cálculo \(pós-Correções\)"), 70, "Ajustes finais das verbas"),
    (re.compile(r"^Fase 8 —"), 74, "FGTS"),
    (re.compile(r"^Fase 9 —"), 78, "Contribuição social"),
    (re.compile(r"^Fase 10 —"), 80, "Imposto de renda"),
    (re.compile(r"^Fase 11b? —"), 82, "Honorários, multas e indenizações"),
    (re.compile(r"^Fase 12 —"), 85, "Custas"),
    (re.compile(r"^Fase 13 —"), 88, "Correção, juros e multa"),
    (re.compile(r"^Fase 14 —"), 91, "Liquidação"),
    (re.compile(r"^\s*✓ Navegação Liquidar"), 93, "Liquidação"),
    (re.compile(r"^\s*→ Botão Exportar"), 96, "Exportando o arquivo"),
    (re.compile(r"^✓ PJC gerado"), 98, "Conferência do arquivo"),
    (re.compile(r"^Fase 15 —"), 99, "Relatório do cálculo em PDF"),
    (re.compile(r"^PJC_GERADO:"), 100, "Concluído"),
]
# Dentro das verbas o avanço é por verba: metade ao começar o ajuste dos
# parâmetros, inteira ao salvar. Os reflexos somam 1 ponto cada (até 62).
_VERBAS_INI, _VERBAS_FIM, _REFLEXOS_INI, _REFLEXOS_FIM = 28, 56, 58, 62
_RE_N_VERBAS = re.compile(r"Verbas:\s*(\d+)\s+principais")
_RE_VERBA_INICIO = re.compile(r"→ Ajustar parâmetros: (.+?) \(busca:")
_RE_VERBA_SALVA = re.compile(r"✓ Parâmetros '(.+?)' salvos")
_RE_REFLEXO_SALVO = re.compile(r"#80-ED override do reflexo '(.+?)' salvo")
_INICIO_EXECUCAO = "══ Automação v2 iniciada"


def calcular_progresso(linhas) -> dict:
    """{"pct": 0–100, "etapa": str} a partir das linhas do registro de UMA execução."""
    pct, etapa = 0, "Aguardando o início"
    n_verbas, iniciadas, salvas, reflexos, em_verbas = 0, set(), set(), set(), False

    def subir(p, nome):
        nonlocal pct, etapa
        if p >= pct:
            pct, etapa = p, nome

    for ln in linhas:
        ln = str(ln)
        m = _RE_N_VERBAS.search(ln)
        if m:
            n_verbas = int(m.group(1))
        for rx, p, nome in _MARCOS:
            if rx.match(ln):
                subir(p, nome)
                if ln.startswith("Fase 4 —"):
                    em_verbas = True
                elif ln.startswith("Fase 4 concluída"):
                    em_verbas = False
                break
        else:
            if not em_verbas:
                continue
            m = _RE_REFLEXO_SALVO.search(ln)
            if m:
                reflexos.add(m.group(1))
                subir(min(_REFLEXOS_INI + len(reflexos), _REFLEXOS_FIM), "Ajustando os reflexos")
                continue
            if not n_verbas:
                continue
            mi, ms = _RE_VERBA_INICIO.search(ln), _RE_VERBA_SALVA.search(ln)
            if mi:
                iniciadas.add(mi.group(1))
            elif ms:
                salvas.add(ms.group(1))
            else:
                continue
            k = min(len(salvas), n_verbas)
            em_curso = 1 if len(iniciadas) > len(salvas) and k < n_verbas else 0
            p = _VERBAS_INI + (_VERBAS_FIM - _VERBAS_INI) * (2 * k + em_curso) // (2 * n_verbas)
            subir(p, f"Verbas ({min(k + em_curso, n_verbas)} de {n_verbas})")
    return {"pct": pct, "etapa": etapa}


def linhas_da_ultima_execucao(caminho_log: Path) -> list[str]:
    """Linhas do registro persistido a partir do último início de execução."""
    try:
        from modules import cofre_sessao
        linhas = cofre_sessao.texto_de_linhas(caminho_log).splitlines()
    except OSError:
        return []
    for i in range(len(linhas) - 1, -1, -1):
        if linhas[i].startswith(_INICIO_EXECUCAO):
            return linhas[i:]
    return linhas


_PARADA_USUARIO = "⏹ Automação interrompida"
REINICIO = "Interrompida pelo reinício do serviço em"


def _rotulo_parada(linhas: list, etapa: str, padrao: str) -> str:
    """Parada pedida pelo usuário não é erro nem queda: diz-se quem parou."""
    if any(str(m).startswith(_PARADA_USUARIO) for m in linhas[-5:]):
        return f"Interrompida pelo usuário em: {etapa}"
    return f"{padrao}: {etapa}"


def _aguardando_reexecucao(sessao_id: str, store: Path) -> dict | None:
    """Prévia confirmada DEPOIS da última execução: o registro que existe é de
    um cálculo que já não corresponde à prévia. Sem isto a barra e o conector
    diziam "100% — Concluído" logo após a nova confirmação (0001097-98,
    20/12/2026) — e a reexecução, que exige o clique (#80-DW), não tinha começado."""
    log = store / "logs" / f"{sessao_id}_automation.log"
    try:
        fim_execucao = log.stat().st_mtime
        from modules.webapp_v2 import _load_previa
        meta = (_load_previa(sessao_id) or {}).get("meta") or {}
        confirmada_ts = float(meta.get("confirmada_ts") or 0)
    except (OSError, TypeError, ValueError):
        return None
    if not meta.get("confirmada") or confirmada_ts <= fim_execucao:
        return None
    return {"pct": 0, "estado": "aguardando_reexecucao",
            "etapa": "Prévia confirmada depois da última execução — clique em ▶ Re-executar"}


def progresso_da_sessao(sessao_id: str) -> dict:
    """Andamento de uma sessão: {"pct", "etapa", "estado"}.

    estado: "fila" | "executando" | "concluido" | "erro" | "interrompido" | "sem_execucao" |
    "aguardando_reexecucao".
    """
    import webapp
    from modules.webapp_v2 import _STORE_DIR

    runner = webapp._automacao_runners.get(sessao_id)
    if runner is None or runner.done:
        espera = _aguardando_reexecucao(sessao_id, Path(_STORE_DIR))
        if espera:
            return espera
    if runner is not None:
        prog = calcular_progresso(list(runner.logs))
        if not runner.done:
            pos = webapp.posicao_na_fila(sessao_id)
            if pos:
                return {"pct": 0, "etapa": f"Na fila: {pos} cálculo(s) na frente", "estado": "fila"}
            if prog["pct"] == 0:
                prog["etapa"] = "Aguardando o PJE-Calc iniciar"
            return {**prog, "estado": "executando"}
        if prog["pct"] >= 100:
            return {**prog, "estado": "concluido"}
        etapa = _rotulo_parada(runner.logs, prog["etapa"], "Parou em")
        return {**prog, "etapa": etapa,
                "estado": "interrompido" if etapa.startswith("Interrompida") else "erro"}
    linhas = linhas_da_ultima_execucao(Path(_STORE_DIR) / "logs" / f"{sessao_id}_automation.log")
    if not linhas:
        return {"pct": 0, "etapa": "Automação ainda não iniciada", "estado": "sem_execucao"}
    prog = calcular_progresso(linhas)
    if prog["pct"] >= 100:
        return {**prog, "estado": "concluido"}
    # Há registro de execução, ela não chegou ao fim e não há automação em
    # memória: o serviço reiniciou no meio do cálculo (atualização do
    # aplicativo ou queda do servidor). Caixa de melhorias, registro 13.
    return {**prog, "etapa": _rotulo_parada(linhas, prog["etapa"], REINICIO),
            "estado": "interrompido"}
