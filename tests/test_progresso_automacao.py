"""Andamento da automação (0–100%): cálculo pelo registro e ferramenta do conector."""
import sys
import types
import uuid

from modules.progresso_automacao import calcular_progresso, linhas_da_ultima_execucao

# Marcos reais do registro do 0001484-16 (06/12/2026), na ordem em que saem.
LOG = [
    "══ Automação v2 iniciada para sessão x ══",
    "  Verbas: 4 principais + 2 reflexos",
    "══ Iniciando automação v2 ══",
    "Fase 1 — Dados do Processo", "Fase 1 concluída",
    "Fase 2 — Parâmetros do Cálculo",
    "Fase 2b — Férias (11 período(s))",
    "Fase 3 — Histórico Salarial",
    "Fase 4 — Verbas Principais",
    "  ✓ Parâmetros 'COMISSÃO' salvos",
    "  ✓ Parâmetros 'COMISSÃO' salvos",          # retry da mesma verba não conta 2×
    "  ✓ Parâmetros 'FÉRIAS + 1/3' salvos",
    "  ✓ Parâmetros '13º SALÁRIO' salvos",
    "  ✓ Parâmetros 'AVISO PRÉVIO' salvos",
    "Fase 4 concluída",
    "Fase 8 — FGTS", "Fase 9 — Contribuição Social", "Fase 10 — IRPF",
    "Fase 11 — Honorários", "Fase 12 — Custas Judiciais",
    "Fase 13 — Correção, Juros e Multa",
    "Fase 14 — Liquidar + Exportar",
    "✓ PJC gerado: /x.pjc (46540 bytes)",
    "PJC_GERADO:/x.pjc",
]


def test_percentual_cresce_de_0_a_100_sem_voltar():
    assert calcular_progresso([]) == {"pct": 0, "etapa": "Aguardando o início"}
    pcts = [calcular_progresso(LOG[:i])["pct"] for i in range(len(LOG) + 1)]
    assert pcts == sorted(pcts) and pcts[0] == 0 and pcts[-1] == 100
    # todas as dezenas de 10 a 100 são alcançadas em algum momento
    assert {p // 10 for p in pcts} >= set(range(0, 11))


def test_verbas_avancam_por_verba_salva():
    i = LOG.index("Fase 4 — Verbas Principais")
    assert calcular_progresso(LOG[:i + 1]) == {"pct": 22, "etapa": "Verbas: preparando o lançamento"}
    assert calcular_progresso(LOG[:i + 3]) == {"pct": 35, "etapa": "Verbas (1 de 4)"}
    assert calcular_progresso(LOG[:i + 6]) == {"pct": 56, "etapa": "Verbas (4 de 4)"}


def test_retry_de_fase_nao_faz_a_barra_voltar():
    linhas = LOG[:LOG.index("Fase 8 — FGTS") + 1] + ["Fase 2b — Férias (11 período(s))"]
    assert calcular_progresso(linhas)["pct"] == 74
    # "Fase 2a"/"Fase 10a" não se confundem com "Fase 2"/"Fase 10"
    assert calcular_progresso(["Fase 2a — Faltas"])["pct"] == 10
    assert calcular_progresso(["Fase 10a — Salário-Família"])["pct"] == 0


def test_registro_persistido_usa_so_a_ultima_execucao(tmp_path):
    f = tmp_path / "s_automation.log"
    f.write_text("\n".join(LOG + LOG[:6]), encoding="utf-8")
    linhas = linhas_da_ultima_execucao(f)
    assert len(linhas) == 6 and calcular_progresso(linhas)["pct"] == 7
    assert linhas_da_ultima_execucao(tmp_path / "nao_existe.log") == []


def test_conector_acompanha_e_avisa_a_cada_dezena(amb_mcp, monkeypatch):
    A, M, app, ia, t = amb_mcp
    import modules.progresso_automacao as P
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    estados = iter([{"pct": 31, "etapa": "Verbas (1 de 7)", "estado": "executando"},
                    {"pct": 38, "etapa": "Verbas (2 de 7)", "estado": "executando"},
                    {"pct": 41, "etapa": "Verbas (3 de 7)", "estado": "executando"}])
    monkeypatch.setattr(P, "progresso_da_sessao", lambda s: next(estados))
    monkeypatch.setattr(M, "_ACOMPANHAR_PASSO_S", 0)
    txt, erro = _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=30)
    assert not erro and txt.startswith("Andamento: 40% — Verbas (3 de 7)") and "ja_informado=40" in txt
    # sem dezena nova dentro da espera: não há o que dizer ao usuário
    monkeypatch.setattr(P, "progresso_da_sessao",
                        lambda s: {"pct": 44, "etapa": "Verbas (3 de 7)", "estado": "executando"})
    monkeypatch.setattr(M, "_ACOMPANHAR_ESPERA_S", 0)
    txt, _ = _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=40)
    assert "Sem novidade" in txt and "ja_informado=40" in txt
    for est, trecho in (("concluido", "100%"), ("erro", "PAROU em 44%"), ("fila", "Ainda não começou")):
        monkeypatch.setattr(P, "progresso_da_sessao",
                            lambda s, e=est: {"pct": 100 if e == "concluido" else 44 if e == "erro" else 0,
                                              "etapa": "Na fila: 1 cálculo(s) na frente" if e == "fila" else "Verbas",
                                              "estado": e})
        assert trecho in _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=40)[0]
    # o status também traz o percentual
    monkeypatch.setattr(P, "progresso_da_sessao",
                        lambda s: {"pct": 44, "etapa": "Verbas (3 de 7)", "estado": "executando"})
    falso = types.SimpleNamespace(_automacao_runners={}, posicao_na_fila=lambda s: None)
    monkeypatch.setitem(sys.modules, "webapp", falso)
    monkeypatch.setattr(M, "_calculo", lambda s: {})
    assert "Andamento: 44% — Verbas (3 de 7)" in _chamar(ia, t, "pjecalc_status", sessao=sid)[0]


def test_pagina_do_calculo_tem_a_barra_e_o_endpoint():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    assert '@router_v2.get("/api/progresso/v2/{sessao_id}")' in src
    assert 'id="andamento-barra"' in src and "/api/progresso/v2/{sessao_id}" in src
    assert "setInterval(atualizarAndamento" in src


# ── utilitários partilhados com tests/test_webapp_mcp.py ──
import pytest
from tests.test_webapp_mcp import _autorizar, _chamar, _cli, SENHA, amb  # noqa: E402,F401


@pytest.fixture
def amb_mcp(amb):
    A, D, M, WE, app, _ = amb
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    return A, M, app, ia, tk["access_token"]


def test_marcos_intermediarios_nao_deixam_o_andamento_parado():
    """Entre o início das verbas e a 1ª verba salva, e entre a última verba e o
    FGTS, o bot leva minutos: o lançamento, o início de cada verba, os reflexos
    e os ajustes finais também movem a barra."""
    base = ["Fase 4 — Verbas Principais", "  Verbas: 2 principais"]
    passos = [
        ("  → Lançamento Expresso BATCH (2 verba(s), single save)", 24),
        ("  ✓ Batch save concluído", 27),
        ("  → Ajustar parâmetros: A (busca: 'A')", 35),
        ("    ✓ Parâmetros 'A' salvos", 42),
        ("  → Ajustar parâmetros: B (busca: 'B')", 49),
        ("    ✓ Parâmetros 'B' salvos", 56),
        ("  → #80-ED Parâmetros do reflexo 'R1': aplicando override", 58),
        ("    ✓ #80-ED override do reflexo 'R1' salvo", 59),
        ("Fase 4 concluída", 63),
        ("  → Desmarcar incidências do default 'ÚLTIMA REMUNERAÇÃO'", 66),
        ("  → Fechar cálculo (pós-Correções)", 70),
        ("Fase 8 — FGTS", 74),
    ]
    linhas = list(base)
    for linha, pct in passos:
        linhas.append(linha)
        assert calcular_progresso(linhas)["pct"] == pct, linha


def test_parada_pelo_usuario_nao_e_dada_como_conclusao(amb_mcp, monkeypatch, tmp_path):
    """Depois de um 'parar', a situação diz quem parou e que o .PJC é de antes."""
    A, M, app, ia, t = amb_mcp
    import modules.progresso_automacao as P
    import modules.webapp_v2 as W2
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / f"{sid}_automation.log").write_text(
        "===== RUN x =====\nFase 1 — Dados do Processo\nFase 4 — Verbas Principais\n"
        "⏹ Automação interrompida pelo usuário.\n[FIM DA EXECUÇÃO]\n", encoding="utf-8")
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path)
    falso = types.SimpleNamespace(_automacao_runners={}, posicao_na_fila=lambda s: None)
    monkeypatch.setitem(sys.modules, "webapp", falso)
    prog = P.progresso_da_sessao(sid)
    assert prog["estado"] == "interrompido" and prog["etapa"].startswith("Interrompida pelo usuário em: ")
    # runner ainda em memória: mesma leitura, não "erro"
    falso._automacao_runners[sid] = types.SimpleNamespace(
        done=True, logs=["Fase 4 — Verbas Principais", "⏹ Automação interrompida pelo usuário.", "[FIM DA EXECUÇÃO]"])
    assert P.progresso_da_sessao(sid)["estado"] == "interrompido"
    falso._automacao_runners.clear()
    monkeypatch.setattr(M, "_calculo", lambda s: {"pjc": "/x/anterior.pjc"})
    txt = _chamar(ia, t, "pjecalc_status", sessao=sid)[0]
    assert "Interrompida pelo usuário" in txt and "ANTERIOR" in txt and "Concluído" not in txt
    assert "interrompida pelo usuário" in _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=0)[0]
    assert "ANTERIOR" in _chamar(ia, t, "pjecalc_resultado", sessao=sid)[0]


def test_previa_confirmada_depois_da_execucao_nao_e_dada_como_concluida(amb_mcp, monkeypatch, tmp_path):
    """0001097-98 (20/12/2026): a prévia foi confirmada de novo, a reexecução não
    tinha começado (#80-DW exige o clique) e a barra e o conector respondiam
    "100% — Concluído" lendo o registro da execução anterior."""
    import os
    A, M, app, ia, t = amb_mcp
    import modules.progresso_automacao as P
    import modules.webapp_v2 as W2
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    (tmp_path / "logs").mkdir()
    log = tmp_path / "logs" / f"{sid}_automation.log"
    log.write_text("══ Automação v2 iniciada\nFase 1 — Dados do Processo\nPJC_GERADO:/x/a.pjc\n", encoding="utf-8")
    os.utime(log, (1000, 1000))
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path)
    falso = types.SimpleNamespace(_automacao_runners={}, posicao_na_fila=lambda s: None)
    monkeypatch.setitem(sys.modules, "webapp", falso)
    meta = {"confirmada": True, "confirmada_ts": 900}
    monkeypatch.setattr(W2, "_load_previa", lambda s: {"meta": meta})
    assert P.progresso_da_sessao(sid)["estado"] == "concluido"       # confirmada antes de executar
    meta["confirmada_ts"] = 2000                                      # confirmada de novo, depois
    prog = P.progresso_da_sessao(sid)
    assert prog == {"pct": 0, "estado": "aguardando_reexecucao", "etapa": prog["etapa"]}
    assert "Re-executar" in prog["etapa"]
    # runner da execução anterior ainda em memória: mesma leitura
    falso._automacao_runners[sid] = types.SimpleNamespace(done=True, logs=["PJC_GERADO:/x/a.pjc"])
    assert P.progresso_da_sessao(sid)["estado"] == "aguardando_reexecucao"
    # execução nova em curso prevalece
    falso._automacao_runners[sid] = types.SimpleNamespace(done=False, logs=["Fase 1 — Dados do Processo"])
    falso.posicao_na_fila = lambda s: 0
    assert P.progresso_da_sessao(sid)["estado"] == "executando"
    falso._automacao_runners.clear()
    # prévia reaberta (não confirmada) não pede reexecução
    meta["confirmada"] = False
    assert P.progresso_da_sessao(sid)["estado"] == "concluido"
    meta["confirmada"] = True
    monkeypatch.setattr(M, "_calculo", lambda s: {"pjc": "/x/a.pjc"})
    txt = _chamar(ia, t, "pjecalc_status", sessao=sid)[0]
    assert "NÃO começou" in txt and "ANTERIOR" in txt and "Concluído" not in txt and "100%" not in txt
    txt = _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=0)[0]
    assert "NÃO começou" in txt and "100%" not in txt
    # a confirmação grava a hora; a página conhece o estado
    fonte = open(W2.__file__, encoding="utf-8").read()
    assert 'data["meta"]["confirmada_ts"]' in fonte and "aguardando_reexecucao:" in fonte


def test_reinicio_do_servico_e_dito_como_motivo_da_parada(amb_mcp, monkeypatch, tmp_path):
    """Caixa de melhorias, registro 13: execução que parou porque o serviço
    reiniciou (publicação de versão) dizia só 'Interrompida em', sem o motivo."""
    A, M, app, ia, t = amb_mcp
    import modules.progresso_automacao as P
    import modules.webapp_v2 as W2
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / f"{sid}_automation.log").write_text(
        "===== RUN x =====\nFase 1 — Dados do Processo\nFase 4 — Verbas Principais\n", encoding="utf-8")
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path)
    falso = types.SimpleNamespace(_automacao_runners={}, posicao_na_fila=lambda s: None)
    monkeypatch.setitem(sys.modules, "webapp", falso)
    prog = P.progresso_da_sessao(sid)
    assert prog["estado"] == "interrompido" and prog["etapa"].startswith("Interrompida pelo reinício do serviço em: ")
    txt = _chamar(ia, t, "pjecalc_acompanhar", sessao=sid, ja_informado=0)[0]
    assert "o serviço do Agente PJE-Calc reiniciou" in txt and "Não houve erro no" in txt and "reexecutar=true" in txt
