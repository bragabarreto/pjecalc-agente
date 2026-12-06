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
    (re.compile(r"^Fase 5 — Cartão"), 22, "Cartão de ponto"),
    (re.compile(r"^Fase 4 — Verbas"), 28, "Verbas"),
    (re.compile(r"^Fase 4 concluída"), 66, "Ajustes finais das verbas"),
    (re.compile(r"^Fase 8 —"), 75, "FGTS"),
    (re.compile(r"^Fase 9 —"), 79, "Contribuição social"),
    (re.compile(r"^Fase 10 —"), 81, "Imposto de renda"),
    (re.compile(r"^Fase 11b? —"), 83, "Honorários, multas e indenizações"),
    (re.compile(r"^Fase 12 —"), 86, "Custas"),
    (re.compile(r"^Fase 13 —"), 89, "Correção, juros e multa"),
    (re.compile(r"^Fase 14 —"), 92, "Liquidação"),
    (re.compile(r"^✓ PJC gerado"), 98, "Conferência do arquivo"),
    (re.compile(r"^PJC_GERADO:"), 100, "Concluído"),
]
_VERBAS_INI, _VERBAS_FIM = 28, 58
_RE_N_VERBAS = re.compile(r"Verbas:\s*(\d+)\s+principais")
_RE_VERBA_SALVA = re.compile(r"✓ Parâmetros '(.+?)' salvos")
_INICIO_EXECUCAO = "══ Automação v2 iniciada"


def calcular_progresso(linhas) -> dict:
    """{"pct": 0–100, "etapa": str} a partir das linhas do registro de UMA execução."""
    pct, etapa = 0, "Aguardando o início"
    n_verbas, salvas, em_verbas = 0, set(), False
    for ln in linhas:
        ln = str(ln)
        m = _RE_N_VERBAS.search(ln)
        if m:
            n_verbas = int(m.group(1))
        for rx, p, nome in _MARCOS:
            if rx.match(ln):
                if p >= pct:
                    pct, etapa = p, nome
                em_verbas = p == _VERBAS_INI
                break
        else:
            m = _RE_VERBA_SALVA.search(ln)
            if m and em_verbas and n_verbas:
                salvas.add(m.group(1))
                k = min(len(salvas), n_verbas)
                p = _VERBAS_INI + (_VERBAS_FIM - _VERBAS_INI) * k // n_verbas
                if p >= pct:
                    pct, etapa = p, f"Verbas ({k} de {n_verbas})"
    return {"pct": pct, "etapa": etapa}


def linhas_da_ultima_execucao(caminho_log: Path) -> list[str]:
    """Linhas do registro persistido a partir do último início de execução."""
    try:
        linhas = caminho_log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for i in range(len(linhas) - 1, -1, -1):
        if linhas[i].startswith(_INICIO_EXECUCAO):
            return linhas[i:]
    return linhas


def progresso_da_sessao(sessao_id: str) -> dict:
    """Andamento de uma sessão: {"pct", "etapa", "estado"}.

    estado: "fila" | "executando" | "concluido" | "erro" | "interrompido" | "sem_execucao".
    """
    import webapp
    from modules.webapp_v2 import _STORE_DIR

    runner = webapp._automacao_runners.get(sessao_id)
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
        return {**prog, "etapa": f"Parou em: {prog['etapa']}", "estado": "erro"}
    linhas = linhas_da_ultima_execucao(Path(_STORE_DIR) / "logs" / f"{sessao_id}_automation.log")
    if not linhas:
        return {"pct": 0, "etapa": "Automação ainda não iniciada", "estado": "sem_execucao"}
    prog = calcular_progresso(linhas)
    if prog["pct"] >= 100:
        return {**prog, "estado": "concluido"}
    return {**prog, "etapa": f"Interrompida em: {prog['etapa']}", "estado": "interrompido"}
