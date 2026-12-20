# tests/test_pjc_aprendizado.py — Plano 3 do Learning Engine (FATIAS 2 e 3)
#
# Valida a análise LLM do diff PJC gerado ↔ definitivo:
#   FATIA 2: regras persistidas em RegrasAprendidas (tipo_regra='pjc_definitivo'),
#     dedup por (verba,campo,para) com reconfirmação (+0.1), confiança inicial
#     0.6 (generalizável) / 0.4 (caso específico).
#   FATIA 3: ciclo de confiança (correção não repetida → acerto; piso arquiva)
#     + bloco de injeção (só regras ativas com confiança ≥ 0.6) no canal da
#     extração (Etapa 2, junto do Plano 2).
#
# O LLM é mockado (orchestrator fake) — sem chamadas de rede.

from __future__ import annotations

import json

import pytest

import learning.pjc_aprendizado as PA

from learning.pjc_aprendizado import (
    LIMIAR_INJECAO,
    analisar_diff,
    ciclo_confianca_pjc,
    montar_bloco_pjc_definitivo,
)


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from infrastructure.database import Base

    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(bind=eng)
    s = Session()
    yield s
    s.close()


class _FakeOrchestrator:
    def __init__(self, resposta):
        self.resposta = resposta
        self.prompts = []

    def complete(self, task_type, prompt, **kw):
        self.prompts.append(prompt)
        return self.resposta


def _rel_diff(sessao="s1", campos=None, identicos=False):
    """Relatório de diff mínimo no formato do pjc_diff."""
    alteradas = []
    if campos:
        alteradas = [{"nome": "HORAS EXTRAS 50%", "campos": campos}]
    return {
        "sessao_id": sessao,
        "resumo": {"campos_alterados": len(campos or []),
                   "entidades_adicionadas_removidas": 0,
                   "identicos": identicos},
        "parametros_calculo": [],
        "verbas": {"adicionadas": [], "removidas": [], "alteradas": alteradas},
        "reflexos": {"adicionadas": [], "removidas": [], "alteradas": []},
        "historicos": {"adicionadas": [], "removidas": [], "alteradas": []},
        "secoes": {},
    }


def _preparar_relatorio(tmp_path, monkeypatch, rel):
    """Persiste o relatório onde o módulo procura (dir monkeypatched)."""
    import learning.pjc_aprendizado as PA
    monkeypatch.setattr(PA, "_APRENDIZADO_DIR", tmp_path)
    (tmp_path / f"{rel['sessao_id']}_diff.json").write_text(
        json.dumps(rel, ensure_ascii=False), encoding="utf-8")


_REGRA_LLM = {
    "regras": [{
        "verba": "HORAS EXTRAS 50%",
        "campo": "formula.FormulaCalculada.divisor.Divisor.outroValor",
        "de": "220", "para": "180",
        "condicao": "quando a jornada apurada for 12x36 (carga mensal 180h)",
        "acao": "usar divisor 180 na verba HORAS EXTRAS 50%",
        "generalizavel": True,
        "justificativa": "divisor deve refletir a carga horária contratual",
    }],
    "resumo": "Divisor de HE deve seguir a carga da escala.",
}


def _regra_com_evidencia(db, monkeypatch, r, entidades="HORAS EXTRAS 50% 13º SALÁRIO"):
    """Condições para o acerto valer como evidência: a regra já foi injetada
    e a verba dela está no cálculo do novo PJC definitivo."""
    import learning.pjc_aprendizado as PA
    r.aplicacoes = 1
    db.commit()
    monkeypatch.setattr(PA, "_entidades_do_caso", lambda sid: entidades)


def _campos_divisor():
    return [{"campo": "formula.FormulaCalculada.divisor.Divisor.outroValor",
             "de": "220", "para": "180"}]


def test_fatia2_cria_regra_e_reconfirma_em_novo_calculo(db, tmp_path, monkeypatch):
    from infrastructure.database import RegrasAprendidas

    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    orch = _FakeOrchestrator(_REGRA_LLM)
    out = analisar_diff("s1", db, orchestrator=orch)
    assert out["regras_novas"] == 1
    # contexto do diff chegou ao LLM
    assert "divisor" in orch.prompts[0]

    r = db.query(RegrasAprendidas).filter_by(tipo_regra="pjc_definitivo").one()
    assert r.confianca == pytest.approx(0.6), "generalizável nasce injetável (0.6)"
    assert r.ativa and "180" in r.acao
    exs = json.loads(r.exemplos_json)
    assert exs[0]["sessao_id"] == "s1" and exs[0]["campo"].endswith("outroValor")

    # MESMA correção num 2º cálculo → reconfirmação (+0.1), não regra nova
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s2", _campos_divisor()))
    out2 = analisar_diff("s2", db, orchestrator=_FakeOrchestrator(_REGRA_LLM))
    assert out2["regras_novas"] == 0 and out2["regras_reconfirmadas"] == 1
    db.refresh(r)
    assert r.confianca == pytest.approx(0.7)
    assert len(json.loads(r.exemplos_json)) == 2


def test_fatia2_regra_caso_especifico_nasce_abaixo_do_limiar(db, tmp_path, monkeypatch):
    from infrastructure.database import RegrasAprendidas
    resposta = {"regras": [{**_REGRA_LLM["regras"][0], "generalizavel": False}],
                "resumo": ""}
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    analisar_diff("s1", db, orchestrator=_FakeOrchestrator(resposta))
    r = db.query(RegrasAprendidas).one()
    assert r.confianca == pytest.approx(0.4) and r.confianca < LIMIAR_INJECAO, (
        "regra de caso específico NÃO pode ser injetada até reincidir")


def test_fatia3_ciclo_confianca_acerto_e_arquivamento(db, tmp_path, monkeypatch):
    from infrastructure.database import RegrasAprendidas
    # regra existente de um cálculo anterior (s1)
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    analisar_diff("s1", db, orchestrator=_FakeOrchestrator(_REGRA_LLM))
    r = db.query(RegrasAprendidas).one()
    _regra_com_evidencia(db, monkeypatch, r)

    # novo PJC definitivo (s3) SEM a correção do divisor → a automação acertou
    acertos = ciclo_confianca_pjc(db, "s3", _rel_diff("s3", campos=None))
    assert acertos == 1
    db.refresh(r)
    assert r.acertos == 1 and r.confianca == pytest.approx(0.65)

    # diff idêntico via analisar_diff também registra acerto (sem LLM)
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s4", identicos=True))
    out = analisar_diff("s4", db, orchestrator=_FakeOrchestrator({"regras": []}))
    assert out["acertos"] == 1 and "idêntico" in out["resumo"]

    # piso: regra com confiança baixa é arquivada no ciclo
    r.confianca = 0.15
    db.commit()
    ciclo_confianca_pjc(db, "s5", _rel_diff("s5", campos=None))
    db.refresh(r)
    assert r.ativa is False, "confiança < 0.2 deve arquivar a regra"


def test_fatia3_bloco_injecao_respeita_limiar(db, tmp_path, monkeypatch):
    from infrastructure.database import RegrasAprendidas
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    analisar_diff("s1", db, orchestrator=_FakeOrchestrator(_REGRA_LLM))

    bloco = montar_bloco_pjc_definitivo(db)
    assert bloco and "PJCs DEFINITIVOS" in bloco and "divisor 180" in bloco
    assert "sentença deste caso" in bloco, "guardrail: sentença sempre prevalece"
    # aplicação registrada (métrica)
    r = db.query(RegrasAprendidas).one()
    assert r.aplicacoes == 1

    # abaixo do limiar → no-op
    r.confianca = 0.4
    db.commit()
    assert montar_bloco_pjc_definitivo(db) is None

    # canal da extração (Etapa 2) chama o bloco do Plano 3
    src = open("modules/webapp_extracao.py", encoding="utf-8").read()
    assert "montar_bloco_pjc_definitivo" in src, (
        "REGRESSÃO Plano 3 FATIA 3: bloco de PJC definitivo fora do canal de injeção")


def test_fatia2_best_effort_nao_levanta(db, tmp_path, monkeypatch):
    # relatório ausente → retorna zeros, sem exceção
    import learning.pjc_aprendizado as PA
    monkeypatch.setattr(PA, "_APRENDIZADO_DIR", tmp_path)
    out = analisar_diff("inexistente", db, orchestrator=_FakeOrchestrator({}))
    assert out == {"regras_novas": 0, "regras_reconfirmadas": 0, "acertos": 0,
                   "conflitos_abertos": 0, "resumo": ""}

    # LLM retornando lixo → sem regra, sem exceção
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    out2 = analisar_diff("s1", db, orchestrator=_FakeOrchestrator("texto solto"))
    assert out2["regras_novas"] == 0


# ── #80-CF — SENTENÇA DEFINITIVA (texto alterado no ajuste manual) ───────────

def test_cf_sentenca_definitiva_entra_no_prompt(db, tmp_path, monkeypatch):
    """#80-CF (pedido do usuário, 28/07/2026): quando o calculista ALTERA o
    texto da sentença durante o ajuste manual, o texto DEFINITIVO deve entrar
    no contexto da análise — senão o LLM compara o PJC corrigido com o título
    ANTIGO e aprende correções que decorrem da mudança do texto."""
    rel = _rel_diff("scf1", _campos_divisor())
    sent = tmp_path / "scf1.sentenca_definitiva.txt"
    sent.write_text("DISPOSITIVO: horas extras com divisor 180 (jornada 12x36).",
                    encoding="utf-8")
    rel["sentenca_definitiva"] = {"alterada": True, "origem": "texto colado",
                                  "chars": 58, "arquivo": str(sent)}
    _preparar_relatorio(tmp_path, monkeypatch, rel)
    orq = _FakeOrchestrator(_REGRA_LLM)
    analisar_diff("scf1", db, orchestrator=orq)
    prompt = orq.prompts[0]
    assert "SENTENÇA DEFINITIVA" in prompt, "texto definitivo não chegou ao prompt"
    assert "divisor 180 (jornada 12x36)" in prompt, "conteúdo da sentença nova ausente"
    assert "título executivo REAL" in prompt, "instrução de avaliar contra o texto novo ausente"


def test_cf_sem_alteracao_nao_polui_o_prompt(db, tmp_path, monkeypatch):
    """Sem alteração de texto o prompt segue como antes (contexto da prévia)."""
    rel = _rel_diff("scf2", _campos_divisor())
    rel["sentenca_definitiva"] = {"alterada": False, "origem": "não informada", "chars": 0}
    _preparar_relatorio(tmp_path, monkeypatch, rel)
    orq = _FakeOrchestrator(_REGRA_LLM)
    analisar_diff("scf2", db, orchestrator=orq)
    assert "SENTENÇA DEFINITIVA" not in orq.prompts[0]


def test_cf_correcao_por_mudanca_da_sentenca_nao_generaliza(db, tmp_path, monkeypatch):
    """Correção que decorre APENAS da mudança do texto não é erro da automação
    — nasce como caso-específico (abaixo do limiar de injeção), nunca como
    regra generalizável."""
    from infrastructure.database import RegrasAprendidas

    rel = _rel_diff("scf3", _campos_divisor())
    rel["sentenca_definitiva"] = {"alterada": True, "origem": "texto colado", "chars": 10}
    _preparar_relatorio(tmp_path, monkeypatch, rel)
    resposta = json.loads(json.dumps(_REGRA_LLM))
    resposta["regras"][0]["decorre_de_mudanca_da_sentenca"] = True
    resposta["regras"][0]["generalizavel"] = True  # LLM pode se enganar
    analisar_diff("scf3", db, orchestrator=_FakeOrchestrator(resposta))
    regra = db.query(RegrasAprendidas).filter(
        RegrasAprendidas.tipo_regra == "pjc_definitivo").first()
    assert regra is not None
    assert regra.confianca < LIMIAR_INJECAO, (
        "correção decorrente da mudança do texto não pode nascer injetável")


# ── #80-DP — resposta do LLM inválida NUNCA é silenciosa ─────────────────────
#
# 0001156-86 (15/09/2026): a análise devolveu `regras_novas=0, resumo=""` com
# `analisado_em` preenchido e NENHUM motivo — a resposta (JSON truncado pelo
# teto de 4096 tokens) virou str, `analisar_diff` a tratou como "sem regras"
# e o log de warning não chegava ao docker logs.

class _FakeOrchestratorSeq:
    """Devolve respostas em sequência (1ª chamada, reemissão…) e guarda kwargs."""
    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.prompts, self.kwargs = [], []

    def complete(self, task_type, prompt, **kw):
        self.prompts.append(prompt)
        self.kwargs.append(kw)
        return self.respostas.pop(0) if self.respostas else self.respostas


def test_dp_resposta_nao_json_persiste_erro_e_resposta_bruta(db, tmp_path, monkeypatch):
    from learning.pjc_aprendizado import MAX_TOKENS_ANALISE
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("sdk1", _campos_divisor()))
    truncado = '{"regras": [{"verba": "HORAS EXTRAS 50%", "campo": "x", "de": "220", "para": "18'
    orq = _FakeOrchestratorSeq(truncado, truncado)
    out = analisar_diff("sdk1", db, orchestrator=orq)
    assert out["regras_novas"] == 0
    assert "erro" in out and "regras" in out["erro"], out
    assert "truncamento" in out["erro"]
    assert out["resposta_bruta"].startswith('{"regras"')
    # UMA reemissão estrita, e o teto de saída ampliado nas duas chamadas
    # a 3ª chamada é a auditoria da regra nova contra as regras do sistema
    analise = [p for p in orq.prompts if "REGRAS DO SISTEMA" not in p]
    assert len(analise) == 2 and "Reemita SOMENTE" in orq.prompts[1]
    assert all(k.get("max_tokens") == MAX_TOKENS_ANALISE for k in orq.kwargs)
    assert MAX_TOKENS_ANALISE > 4096
    # persistido no relatório — o diagnóstico deixa de ser inferencial
    rel = json.loads((tmp_path / "sdk1_diff.json").read_text(encoding="utf-8"))
    assert rel["aprendizado"]["erro"] == out["erro"]
    assert rel["aprendizado"]["resposta_bruta"] == out["resposta_bruta"]
    assert rel["aprendizado"]["analisado_em"]


def test_dp_reemissao_recupera_resposta_valida(db, tmp_path, monkeypatch):
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("sdk2", _campos_divisor()))
    orq = _FakeOrchestratorSeq("texto solto", _REGRA_LLM)
    out = analisar_diff("sdk2", db, orchestrator=orq)
    assert out["regras_novas"] == 1 and "erro" not in out
    # +1: auditoria da regra nova contra as regras do sistema
    # fora da conta: auditoria contra o sistema e classificação da regra nova
    assert len([p for p in orq.prompts
                if "REGRAS DO SISTEMA" not in p and not p.startswith("## Regras\n")]) == 2


def test_dp_excecao_da_chamada_llm_fica_no_relatorio(db, tmp_path, monkeypatch):
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("sdk3", _campos_divisor()))

    class _Explode:
        def complete(self, *a, **kw):
            raise RuntimeError("Todos os modelos falharam: 529 overloaded")

    out = analisar_diff("sdk3", db, orchestrator=_Explode())
    assert out["regras_novas"] == 0 and "529 overloaded" in out["erro"]
    rel = json.loads((tmp_path / "sdk3_diff.json").read_text(encoding="utf-8"))
    assert "529 overloaded" in rel["aprendizado"]["erro"], "antes: relatório ficava SEM 'aprendizado'"


def test_dp_reexecucao_nao_bonifica_o_ciclo_duas_vezes(db, tmp_path, monkeypatch):
    """Reanálise do MESMO diff: o ciclo de confiança já rodou na 1ª execução
    (+0.05 nas regras ativas) e não é idempotente."""
    from infrastructure.database import RegrasAprendidas
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s1", _campos_divisor()))
    analisar_diff("s1", db, orchestrator=_FakeOrchestrator(_REGRA_LLM))
    r = db.query(RegrasAprendidas).one()
    _regra_com_evidencia(db, monkeypatch, r)

    # 1ª análise de OUTRO diff sem a correção → acerto (+0.05)
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("s9", campos=None))
    out1 = analisar_diff("s9", db, orchestrator=_FakeOrchestrator({"regras": []}))
    db.refresh(r)
    assert out1["acertos"] == 1 and r.confianca == pytest.approx(0.65)

    # reexecução do MESMO diff → NÃO soma outro acerto; relata o anterior
    out2 = analisar_diff("s9", db, orchestrator=_FakeOrchestrator({"regras": []}),
                         reexecucao=True)
    db.refresh(r)
    assert out2["acertos"] == 1 and r.confianca == pytest.approx(0.65)


def test_dp_logs_do_app_chegam_ao_stdout_do_container():
    """REGRESSÃO: só o _BufferHandler no root desliga o lastResort do Python e
    NENHUM log stdlib do app chega ao `docker logs` (só o access log do
    uvicorn). O webapp instala um StreamHandler p/ stdout no root."""
    src = open("webapp.py", encoding="utf-8").read()
    assert "_instalar_log_stdout()" in src
    assert "logging.StreamHandler(_sys.stdout)" in src
    # e a reanálise tem endpoint próprio (reprocessa o diff + LLM em background)
    assert '/api/pjc-definitivo/{sessao_id}/reanalisar' in src
    assert "reprocessar_relatorio" in src


def test_dp_orquestrador_aceita_max_tokens():
    """`complete()`/`_call_claude()` aceitam `max_tokens` (teto de saída por
    tarefa) e o warning do except não usa kwargs de structlog (TypeError)."""
    import inspect
    from core.llm_orchestrator import LLMOrchestrator
    assert "max_tokens" in inspect.signature(LLMOrchestrator.complete).parameters
    assert "max_tokens" in inspect.signature(LLMOrchestrator._call_claude).parameters
    src = open("core/llm_orchestrator.py", encoding="utf-8").read()
    assert 'model=model_name,' not in src, "logger.warning com kwargs livres levanta TypeError"
    assert "stop_reason" in src, "truncamento pelo teto de saída deve ser logado"


# ── Auditoria 06/12/2026 — relevância, evidência e ruído ─────────────────────

def _nova_regra(db, verba, acao, conf=0.6, sessoes=("a",), aplicacoes=0):
    from infrastructure.database import RegrasAprendidas
    exs = [{"chave": f"{verba}::campo::x", "sessao_id": s, "verba": verba,
            "campo": "campo", "para": "x"} for s in sessoes]
    r = RegrasAprendidas(tipo_regra="pjc_definitivo", condicao=f"quando houver {verba}",
                         acao=acao, exemplos_json=json.dumps(exs), confianca=conf,
                         ativa=True, aplicacoes=aplicacoes)
    db.add(r)
    db.commit()
    return r


def test_aud_bloco_seleciona_pela_verba_do_caso(db):
    """Com 30 regras antigas no teto, a regra NOVA da verba do caso tem de
    entrar — antes o top-25 por confiança a deixava de fora para sempre."""
    for i in range(30):
        _nova_regra(db, f"VERBA ANTIGA {i} PERICULOSIDADE", f"acao antiga {i}", conf=0.95)
    nova = _nova_regra(db, "ADICIONAL NOTURNO 20%", "ACAO-DA-VERBA-DO-CASO", conf=0.6)
    geral = _nova_regra(db, "fgts", "ACAO-GERAL-FGTS", conf=0.6)

    sem = montar_bloco_pjc_definitivo(db)
    assert "ACAO-DA-VERBA-DO-CASO" not in sem, "premissa: top-25 cego exclui a nova"

    bloco = montar_bloco_pjc_definitivo(
        db, contexto="Resumo: defere ADICIONAL NOTURNO 20% e FGTS + 40%.")
    assert "ACAO-DA-VERBA-DO-CASO" in bloco and "ACAO-GERAL-FGTS" in bloco
    assert "acao antiga" not in bloco, "regra de verba AUSENTE do caso não entra"
    db.refresh(nova)
    db.refresh(geral)
    assert nova.aplicacoes == 1 and geral.aplicacoes == 1


def test_aud_bloco_prioriza_evidencia_sobre_idade(db):
    fraca = _nova_regra(db, "HORAS EXTRAS 50%", "ACAO-UM-CASO", conf=0.95)
    forte = _nova_regra(db, "HORAS EXTRAS 50%", "ACAO-TRES-CASOS", conf=0.7,
                        sessoes=("a", "b", "c"))
    bloco = montar_bloco_pjc_definitivo(db, contexto="horas extras 50%", top_n=1)
    assert "ACAO-TRES-CASOS" in bloco and "ACAO-UM-CASO" not in bloco
    assert fraca.id and forte.id


def test_aud_bloco_sem_regra_relevante_e_noop(db):
    _nova_regra(db, "ADICIONAL DE INSALUBRIDADE", "x", conf=0.9)
    assert montar_bloco_pjc_definitivo(db, contexto="só saldo de salário") is None


def test_aud_ciclo_nao_bonifica_sem_evidencia(db, monkeypatch):
    """Regra nunca injetada, ou de verba ausente do cálculo, NÃO ganha
    confiança — era o que saturava 245 de 302 regras em 0,95."""
    import learning.pjc_aprendizado as PA
    nunca = _nova_regra(db, "HORAS EXTRAS 50%", "a", aplicacoes=0)
    ausente = _nova_regra(db, "ADICIONAL DE INSALUBRIDADE", "b", aplicacoes=5)
    presente = _nova_regra(db, "HORAS EXTRAS 50%", "c", aplicacoes=5)
    monkeypatch.setattr(PA, "_entidades_do_caso", lambda sid: "HORAS EXTRAS 50% SALARIO BASE")
    assert ciclo_confianca_pjc(db, "novo", _rel_diff("novo")) == 1
    for r in (nunca, ausente, presente):
        db.refresh(r)
    assert nunca.confianca == pytest.approx(0.6) and ausente.confianca == pytest.approx(0.6)
    assert presente.confianca == pytest.approx(0.65) and presente.acertos == 1

    # sem a prévia do caso não há como saber o que era aplicável → ninguém ganha
    monkeypatch.setattr(PA, "_entidades_do_caso", lambda sid: None)
    assert ciclo_confianca_pjc(db, "outro", _rel_diff("outro")) == 0


def test_aud_etapa2_passa_o_contexto_do_caso():
    src = open("modules/webapp_extracao.py", encoding="utf-8").read()
    assert "_bloco_aprendizado(_contexto_para_aprendizado(estado)," in src
    from modules.webapp_extracao import _contexto_para_aprendizado
    ctx = _contexto_para_aprendizado({
        "resumo_md": "Verbas: HORAS EXTRAS 50%",
        "conversa": [{"role": "user", "texto": "inclua adicional noturno"},
                     {"role": "user", "texto": "pergunta automática", "auto": True},
                     {"role": "assistant", "texto": "resposta"}]})
    assert "HORAS EXTRAS" in ctx and "adicional noturno" in ctx
    assert "automática" not in ctx and "resposta" not in ctx


# ── Aprendizado em todas as etapas + contradições (06/12/2026) ───────────────

def _regra_vcp(db, verba, campo, para, sessoes=("a",)):
    from infrastructure.database import RegrasAprendidas
    exs = [{"chave": f"{verba}::{campo}::{para}", "sessao_id": s, "verba": verba,
            "campo": campo, "para": para} for s in sessoes]
    r = RegrasAprendidas(tipo_regra="pjc_definitivo", condicao=f"quando houver {verba}",
                         acao=f"usar {para} em {campo}", exemplos_json=json.dumps(exs),
                         confianca=0.6, ativa=True, aplicacoes=0)
    db.add(r)
    db.commit()
    return r

def test_aud_aprendizado_injetado_em_todas_as_etapas(monkeypatch):
    """O bloco entra no resumo e nas correções; só a Etapa 2 conta aplicação."""
    import modules.webapp_extracao as WE
    chamadas = []
    monkeypatch.setattr(WE, "_bloco_aprendizado",
                        lambda ctx=None, registrar_aplicacao=True:
                        chamadas.append(registrar_aplicacao) or "REGRAS-APRENDIDAS")
    monkeypatch.setattr(WE, "_montar_conteudo_etapa1",
                        lambda estado: [{"type": "text", "text": "sentença"}])
    monkeypatch.setattr(WE, "_texto_sentenca_para_normalizer", lambda e: "horas extras")
    m1 = WE._montar_messages({"conversa": []})
    m2 = WE._montar_messages({"conversa": []}, incluir_aprendizado=True)
    for m in (m1, m2):
        assert m[0]["content"][-1]["text"] == "REGRAS-APRENDIDAS"
        assert "cache_control" in m[0]["content"][0]      # prefixo cacheado intacto
        assert "cache_control" not in m[0]["content"][-1]
    assert chamadas == [False, True]


def test_aud_bloco_nao_conta_aplicacao_fora_da_etapa2(db):
    r = _regra_vcp(db, "HORAS EXTRAS 50%", "divisor", "180")
    assert PA.montar_bloco_pjc_definitivo(db, contexto="horas extras 50%",
                                          registrar_aplicacao=False)
    db.refresh(r)
    assert (r.aplicacoes or 0) == 0
    PA.montar_bloco_pjc_definitivo(db, contexto="horas extras 50%")
    db.refresh(r)
    assert r.aplicacoes == 1


def test_aud_diff_previa_casa_itens_pelo_nome():
    from learning.revisao_aprendizado import correcoes_do_resumo, diff_previa
    orig = {"meta": {"x": 1}, "verbas_principais": [
        {"nome_pjecalc": "13º SALÁRIO", "divisor": 1, "comentarios": "a"},
        {"nome_pjecalc": "MULTA 477", "valor": 10}]}
    conf = {"meta": {"x": 2}, "verbas_principais": [
        {"nome_pjecalc": "AVISO PRÉVIO", "divisor": 30},
        {"nome_pjecalc": "13º SALÁRIO", "divisor": 12, "comentarios": ""}]}
    linhas = diff_previa(orig, conf)
    assert "verbas_principais[13º SALÁRIO].divisor: 1 → 12" in linhas
    assert any("MULTA 477" in l and "REMOVIDO" in l for l in linhas)
    assert any("AVISO PRÉVIO" in l and "ADICIONADO" in l for l in linhas)
    assert not any("meta" in l or "comentarios" in l for l in linhas)
    estado = {"conversa": [
        {"role": "user", "texto": "o aviso é indenizado"},
        {"role": "user", "texto": "explique o erro", "auto": True},
        {"role": "assistant", "texto": "resumo"},
        {"role": "user", "texto": "confirmar"}]}
    assert correcoes_do_resumo(estado) == ["o aviso é indenizado"]


class _OrqRevisao:
    def __init__(self):
        self.prompts = []

    def complete(self, task, prompt, **kw):
        self.prompts.append((prompt, kw.get("system_override") or ""))
        if "audita o aprendizado" in (kw.get("system_override") or ""):
            return {"contradicoes": []}
        return {"regras": [{"verba": "13º SALÁRIO", "campo": "divisor", "de": "1",
                            "para": "12", "condicao": "13º deferido",
                            "acao": "usar divisor 12", "generalizavel": True}],
                "resumo": "divisor do 13º"}


def test_aud_revisao_da_previa_vira_regra_e_e_idempotente(db, monkeypatch, tmp_path):
    import learning.revisao_aprendizado as RA
    import learning.pjc_conflito as PC
    monkeypatch.setattr(RA, "_REVISOES_DIR", tmp_path / "rev")
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path / "conf")
    monkeypatch.setattr(PA, "_contexto_da_previa", lambda s: "ctx")
    orq = _OrqRevisao()
    orig = {"verbas_principais": [{"nome_pjecalc": "13º SALÁRIO", "divisor": 1}]}
    conf = {"verbas_principais": [{"nome_pjecalc": "13º SALÁRIO", "divisor": 12}]}
    estado = {"conversa": [{"role": "user", "texto": "o 13º é só de 2025"}]}
    out = RA.aprender_da_revisao("s-rev", db, orq, original=orig, confirmada=conf,
                                 estado_extracao=estado)
    assert out["regras_novas"] == 1 and not out.get("erro")
    assert "o 13º é só de 2025" in orq.prompts[0][0]
    assert "divisor: 1 → 12" in orq.prompts[0][0]
    from infrastructure.database import RegrasAprendidas
    r = db.query(RegrasAprendidas).filter_by(acao="usar divisor 12").one()
    assert json.loads(r.exemplos_json)[0]["origem"] == "revisao_previa"
    n = len(orq.prompts)
    again = RA.aprender_da_revisao("s-rev", db, orq, original=orig, confirmada=conf,
                                   estado_extracao=estado)
    assert again.get("repetida") and len(orq.prompts) == n
    # prévia confirmada sem mexer: nada a aprender, nenhuma chamada
    vazio = RA.aprender_da_revisao("s-2", db, orq, original=orig, confirmada=orig,
                                   estado_extracao={})
    assert vazio["linhas"] == 0 and len(orq.prompts) == n


def test_aud_contradicao_entre_regras_tres_saidas(db, monkeypatch, tmp_path):
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path)
    a = _regra_vcp(db, "SALDO DE SALÁRIO", "Calculada.divisor", "30", sessoes=("s1", "s2"))
    b = _regra_vcp(db, "SALDO DE SALARIO", "divisor", "1", sessoes=("s3",))
    _regra_vcp(db, "AVISO PRÉVIO", "divisor", "30", sessoes=("s4",))
    assert PC.auditar_estoque(db) == 1
    assert PC.auditar_estoque(db) == 0            # não reabre o mesmo par
    cf = PC.listar_conflitos()[0]
    assert cf["tipo"] == "regras"
    assert cf["regra_existente"]["id"] == a.id and cf["regra_nova_id"] == b.id
    # manter → a divergente sai
    assert PC.decidir_conflito(cf["id"], "manter", db)["status"] == "resolvido"
    db.refresh(a); db.refresh(b)
    assert a.ativa and not b.ativa
    assert PC.listar_conflitos() == []
    assert PC.auditar_estoque(db) == 0            # decidido não volta


def test_aud_contradicao_alterar_troca_o_lado(db, monkeypatch, tmp_path):
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path)
    a = _regra_vcp(db, "AVISO PRÉVIO", "divisor", "1", sessoes=("s1", "s2"))
    b = _regra_vcp(db, "AVISO PRÉVIO", "divisor", "30", sessoes=("s3",))
    PC.auditar_estoque(db)
    cf = PC.listar_conflitos()[0]
    PC.decidir_conflito(cf["id"], "alterar", db)
    db.refresh(a); db.refresh(b)
    assert not a.ativa and b.ativa


class _OrqAuditoria:
    def __init__(self, rid):
        self.rid, self.n = rid, 0

    def complete(self, task, prompt, **kw):
        self.n += 1
        sis = kw.get("system_override") or ""
        if "audita o aprendizado" in sis:
            assert "REGRAS DO SISTEMA" in prompt and f"#{self.rid} " in prompt
            return {"contradicoes": [{"regra_id": self.rid,
                                      "regra_do_sistema": "SALDO: divisor 1 + proporcionalizar",
                                      "explicacao": "o sistema manda divisor 1"}]}
        return {"compreendida": True, "refinamento": {
            "condicao_regra_existente": None,
            "nova_regra": {"condicao": "quando a sentença fixa o saldo em dias",
                           "acao": "usar divisor 30 e quantidade em dias"},
            "observacao": "vale só com dias fixados"}}


def test_aud_contradicao_com_o_sistema(db, monkeypatch, tmp_path):
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path)
    r = _regra_vcp(db, "SALDO DE SALÁRIO", "divisor", "30")
    orq = _OrqAuditoria(r.id)
    assert PC.auditar_contra_sistema(db, orq) == 1
    assert PC.auditar_contra_sistema(db, orq) == 0 and orq.n == 1   # já tratada: nem chama
    cf = PC.listar_conflitos()[0]
    assert cf["tipo"] == "sistema" and cf["regra_existente"]["id"] is None
    # alterar → a aprendida prevalece e isso aparece no bloco injetado
    PC.decidir_conflito(cf["id"], "alterar", db)
    db.refresh(r)
    assert r.ativa and json.loads(r.exemplos_json)[0]["prevalece_sobre_sistema"]
    assert PC.carregar_conflito(cf["id"])["revisao_sistema_pendente"]
    bloco = PA.montar_bloco_pjc_definitivo(db, contexto="saldo de salário",
                                           registrar_aplicacao=False)
    assert "prevalece sobre a" in bloco


def test_aud_contradicao_sistema_particularidade_delimita_a_regra(db, monkeypatch, tmp_path):
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path)
    r = _regra_vcp(db, "SALDO DE SALÁRIO", "divisor", "30")
    orq = _OrqAuditoria(r.id)
    PC.auditar_contra_sistema(db, orq)
    cf = PC.listar_conflitos()[0]
    res = PC.responder_conflito(cf["id"], "só quando a sentença fixa os dias", db, orq)
    assert res["status"] == "resolvido"
    from infrastructure.database import RegrasAprendidas
    db.refresh(r)
    assert r.ativa and r.condicao == "quando a sentença fixa o saldo em dias"
    # não nasce uma terceira regra
    assert db.query(RegrasAprendidas).count() == 1


def test_aud_manter_contra_sistema_desativa_a_aprendida(db, monkeypatch, tmp_path):
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path)
    r = _regra_vcp(db, "SALDO DE SALÁRIO", "divisor", "30")
    PC.auditar_contra_sistema(db, _OrqAuditoria(r.id))
    PC.decidir_conflito(PC.listar_conflitos()[0]["id"], "manter", db)
    db.refresh(r)
    assert not r.ativa


def test_pjc_definitivo_so_bonifica_regra_cuja_condicao_o_caso_tem(db, tmp_path, monkeypatch):
    """Upload pelo site (diff NÃO idêntico): ponto não corrigido só é acerto da
    regra se a condição dela está presente no caso — nem toda regra vale para
    todos os casos."""
    import learning.pjc_aprendizado as PA
    geral = _nova_regra(db, "HORAS EXTRAS 50%", "geral", aplicacoes=3)
    especifica = _nova_regra(db, "HORAS EXTRAS 50%", "so em 12x36", aplicacoes=3)
    monkeypatch.setattr(PA, "_entidades_do_caso", lambda sid: "HORAS EXTRAS 50%")
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("up1", campos=[
        {"campo": "outroCampo", "de": "a", "para": "b"}]))

    class _Orq:
        prompts = []

        def complete(self, task_type, prompt, **kw):
            self.prompts.append(prompt)
            if "## Regras candidatas" in prompt:
                return {"regras": [{"id": geral.id, "condicao_presente": True, "calculo_seguiu": True,
                                    "motivo": "geral"},
                                   {"id": especifica.id, "condicao_presente": False,
                                    "calculo_seguiu": False, "motivo": "o caso não tem escala 12x36"}]}
            return {"regras": [], "resumo": "nada"}
    out = analisar_diff("up1", db, orchestrator=_Orq())
    for r in (geral, especifica):
        db.refresh(r)
    assert out["acertos"] == 1 and out["candidatas"] == 2
    assert geral.acertos == 1 and geral.confianca == pytest.approx(0.65)
    assert not especifica.acertos and especifica.confianca == pytest.approx(0.6)
    assert "outroCampo" in _Orq.prompts[0]          # o que foi corrigido vai como contexto
    rel = json.loads((tmp_path / "up1_diff.json").read_text(encoding="utf-8"))
    assert [d["aplicavel"] for d in rel["aprendizado"]["condicoes"]] == [True, False]

    # IA sem resposta aproveitável → critério anterior (verba presente), com aviso
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("up2", campos=[
        {"campo": "outroCampo", "de": "a", "para": "b"}]))
    out = analisar_diff("up2", db, orchestrator=_FakeOrchestrator("texto solto"))
    assert out["acertos"] == 2 and "não puderam ser conferidas" in out["aviso"]


def test_sentenca_original_chega_as_duas_analises(db, tmp_path, monkeypatch):
    """A IA identifica as particularidades do caso pela sentença: o texto
    guardado junto da prévia vai à análise das correções e à conferência das
    condições. Prévia sem texto guardado (JSON colado) segue só com o resumo."""
    import learning.pjc_aprendizado as PA
    import modules.webapp_v2 as W
    textos = {"so1": "Reconheço a jornada 12x36 prevista na CCT 2024/2025."}
    monkeypatch.setattr(W, "texto_sentenca_da_sessao", lambda s, texto=None: textos.get(s))
    r = _nova_regra(db, "HORAS EXTRAS 50%", "x", aplicacoes=2)
    monkeypatch.setattr(PA, "_entidades_do_caso", lambda sid: "HORAS EXTRAS 50%")
    _preparar_relatorio(tmp_path, monkeypatch, _rel_diff("so1", campos=[
        {"campo": "outroCampo", "de": "a", "para": "b"}]))
    orq = _FakeOrchestrator({"regras": [{"id": r.id, "aplicavel": True}], "resumo": ""})
    analisar_diff("so1", db, orchestrator=orq)
    assert len(orq.prompts) == 2                      # condições + correções
    assert all("jornada 12x36 prevista na CCT" in p for p in orq.prompts)
    assert "PARTICULARIDADES DO CASO" in PA._SYSTEM_PROMPT
    assert PA._sentenca_original_txt("sem-texto") == ""


def test_contexto_detalhado_mostra_como_cada_verba_foi_lancada(monkeypatch):
    """0001713-73: sem os parâmetros, a IA afirmou 'saldo lançado como valor
    informado' com a prévia em CALCULADO e excluiu regras que se aplicavam."""
    import learning.pjc_aprendizado as PA
    import modules.webapp_v2 as W
    previa = {
        "parametros_calculo": {"data_admissao": "03/02/2025", "data_demissao": "22/10/2026",
                               "modalidade_rescisao": "sem_justa_causa"},
        "historico_salarial": [{"nome": "ÚLTIMA REMUNERAÇÃO", "tipo_valor": "INFORMADO", "parcela": "FIXA",
                                "incidencias": {"fgts": False, "cs_inss": False}}],
        "verbas_principais": [
            {"nome_pjecalc": "SALDO DE SALÁRIO", "estrategia_preenchimento": "expresso_direto",
             "parametros": {"valor": "CALCULADO", "periodo_inicio": "01/10/2026", "periodo_fim": "22/10/2026",
                            "ocorrencia_pagamento": "DESLIGAMENTO",
                            "incidencias": {"fgts": True, "cs_inss": True, "irpf": True},
                            "gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO",
                            "formula_calculado": {
                                "base_calculo": {"tipo": "HISTORICO_SALARIAL", "historico_nome": "ÚLTIMA REMUNERAÇÃO",
                                                 "proporcionaliza": "SIM"},
                                "divisor": {"tipo": "OUTRO_VALOR", "valor": 1.0}, "multiplicador": 1.0,
                                "quantidade": {"tipo": "INFORMADA", "valor": 1.0}}}},
            {"nome_pjecalc": "MULTA DO ARTIGO 477 DA CLT", "estrategia_preenchimento": "expresso_direto",
             "parametros": {"valor": "INFORMADO", "valor_devido": {"valor_informado_brl": 1621.0},
                            "incidencias": {}, "gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO"}}],
        "fgts": {"tipo_verba": "DEPOSITAR", "multa": {"ativa": True, "percentual": "QUARENTA_POR_CENTO"}},
    }
    monkeypatch.setattr(W, "_load_previa", lambda s: previa)
    det = PA._contexto_da_previa("x", detalhado=True)
    assert "SALDO DE SALÁRIO" in det and "valor=CALCULADO" in det
    assert "base=HISTORICO_SALARIAL/ÚLTIMA REMUNERAÇÃO (proporcionaliza=SIM)" in det
    assert "divisor=OUTRO_VALOR=1.0" in det and "incidencias=fgts+cs_inss+irpf" in det
    assert "valor=INFORMADO" in det and "valor_informado=1621.0" in det
    assert "histórico: ÚLTIMA REMUNERAÇÃO" in det and "fgts: DEPOSITAR" in det
    curto = PA._contexto_da_previa("x")                 # evidências: resumo, como antes
    assert "valor=CALCULADO" not in curto and "SALDO DE SALÁRIO" in curto
    assert "nunca suponha" in PA._SYSTEM_CONDICOES


def test_acerto_exige_condicao_presente_e_calculo_que_seguiu_a_regra():
    """0001713-73: a regra 56 (saldo calculado com divisor 30) tinha a condição
    presente, mas o cálculo aceito usou outro modelo — o aceite não a confirma."""
    import learning.pjc_aprendizado as PA

    class _R:
        def __init__(self, i):
            self.id, self.condicao, self.acao = i, "saldo com dias expressos", "divisor 30"

    class _Orq:
        def complete(self, task_type, prompt, **kw):
            return {"regras": [
                {"id": 1, "condicao_presente": True, "calculo_seguiu": True, "motivo": "a"},
                {"id": 2, "condicao_presente": True, "calculo_seguiu": False, "motivo": "divisor=1 na prévia"},
                {"id": 3, "condicao_presente": False, "calculo_seguiu": True, "motivo": "c"},
                {"id": 4, "aplicavel": True, "motivo": "resposta no formato antigo"}]}
    mapa, det = PA.regras_aplicaveis_ao_caso("x", {}, [_R(1), _R(2), _R(3), _R(4)], _Orq())
    assert mapa == {1: True, 2: False, 3: False, 4: True}
    assert det[1]["condicao_presente"] and not det[1]["calculo_seguiu"]
    assert "calculo_seguiu" in PA._SYSTEM_CONDICOES and "AÇÃO" in PA._SYSTEM_CONDICOES


# ── Classificação das regras (19/12/2026) ────────────────────────────────────

def _regra_cls(db, verba, classe=None, conf=0.7, cond="c", acao="a"):
    from infrastructure.database import RegrasAprendidas
    ex = {"verba": verba, "campo": "x", "para": "1", "sessao_id": "s0"}
    if classe:
        ex["classe"] = classe
    r = RegrasAprendidas(tipo_regra="pjc_definitivo", condicao=cond, acao=acao,
                         exemplos_json=json.dumps([ex]), confianca=conf, ativa=True, aplicacoes=0)
    db.add(r); db.commit()
    return r


def test_classificacao_leva_a_regra_da_familia_a_verba_de_outro_nome(db):
    import learning.classificacao as CL
    from learning.pjc_aprendizado import montar_bloco_pjc_definitivo as bloco
    fam = {"nivel": "familia", "familia": "diferencas_salariais", "periodicidade": "mensal"}
    _regra_cls(db, "DIFERENÇA SALARIAL - CCT 2023/2024", fam, acao="LICAO-FAMILIA")
    _regra_cls(db, "DIFERENÇA SALARIAL - CCT 2023/2024", None, acao="LICAO-SEM-CLASSE")
    _regra_cls(db, "KIT NATALINO", {"nivel": "verba", "familia": "beneficios_normativos",
                                    "verba_canonica": "KIT NATALINO"}, acao="LICAO-KIT")
    _regra_cls(db, "GLOBAL", {"nivel": "geral", "familia": "correcao_juros"}, acao="LICAO-GERAL")
    _regra_cls(db, "HORAS EXTRAS 50%", {"nivel": "familia", "familia": "duracao_do_trabalho"},
               acao="LICAO-HE")
    caso = "Sentença defere diferenças salariais por equiparação com o paradigma e reflexos."
    txt = bloco(db, contexto=caso, registrar_aplicacao=False)
    # a lição da família chega a uma diferença salarial de OUTRO nome; a regra
    # sem classe segue presa ao nome de origem; verba e família ausentes ficam fora
    assert "LICAO-FAMILIA" in txt and "LICAO-GERAL" in txt
    assert "LICAO-SEM-CLASSE" not in txt and "LICAO-KIT" not in txt and "LICAO-HE" not in txt
    assert txt.index("LICAO-FAMILIA") < txt.index("LICAO-GERAL")     # família antes de geral
    assert "duracao_do_trabalho" not in CL.familias_do_texto(caso)
    assert {"fgts", "correcao_juros", "diferencas_salariais"} <= CL.familias_do_texto(caso)


def test_classe_invalida_nao_e_gravada_e_regra_nova_e_classificada(db):
    import learning.classificacao as CL
    r = _regra_cls(db, "PLR SEMESTRAL")
    assert CL.gravar_classe(r, {"nivel": "tudo", "familia": "x"}) is False
    assert CL.classe_da_regra(r) is None

    class _Orq:
        def complete(self, task_type, prompt, **kw):
            assert "PLR SEMESTRAL" in prompt and "NA DÚVIDA entre" in kw["system_override"]
            return {"regras": [{"id": r.id, "nivel": "familia", "familia": "beneficios_normativos",
                                "periodicidade": "semestral", "atributos": ["ocorrencias_mensais", "zzz"],
                                "dinamica": "mensal com valor só em junho e dezembro",
                                "assunto": "PLR semestral nas ocorrências"}]}
    assert CL.classificar_pendentes(db, _Orq()) == 1
    c = CL.classe_da_regra(r)
    assert c["periodicidade"] == "semestral" and c["atributos"] == ["ocorrencias_mensais"]
    assert CL.classificar_pendentes(db, _Orq()) == 0          # já classificada: não repete


def test_selecao_tira_familia_ausente_nao_repete_o_ponto_e_distribui_as_vagas(db):
    from learning.pjc_aprendizado import montar_bloco_pjc_definitivo as bloco
    he = lambda ass: {"nivel": "familia", "familia": "duracao_do_trabalho", "assunto": ass}
    for i in range(6):                                    # 6 regras de HE, 2 sobre o mesmo ponto
        _regra_cls(db, "HORAS EXTRAS 50%", he("divisor" if i < 2 else f"ponto {i}"),
                   conf=0.9, acao=f"HE-{i}")
    _regra_cls(db, "FGTS", {"nivel": "geral", "familia": "fgts", "assunto": "multa"}, conf=0.6, acao="FGTS-1")
    _regra_cls(db, "HONORÁRIOS", {"nivel": "geral", "familia": "honorarios_custas", "assunto": "aliq"},
               conf=0.6, acao="HON-1")
    # o nome casa com o texto ("férias"), mas a família da regra não está no caso
    _regra_cls(db, "HORAS EXTRAS 50%", {"nivel": "verba", "familia": "pos_contratuais",
                                        "verba_canonica": "HORAS EXTRAS 50%", "assunto": "z"},
               conf=0.95, acao="FAMILIA-AUSENTE")
    caso = "Condenação em horas extras 50% com reflexos; FGTS e honorários."
    txt = bloco(db, contexto=caso, top_n=4, registrar_aplicacao=False)
    assert "FAMILIA-AUSENTE" not in txt
    assert "FGTS-1" in txt and "HON-1" in txt             # as vagas não ficam todas com a HE
    assert sum(f"HE-{i}" in txt for i in range(6)) == 2
    assert not ("HE-0" in txt and "HE-1" in txt)          # mesmo ponto conta uma vez


def test_familia_so_conta_quando_a_verba_e_principal_nao_destino_de_reflexo():
    import learning.classificacao as CL
    t = ("a) horas extras excedentes da 8ª diária, com adicional de 50%, e reflexos em aviso-prévio, "
         "13º salário, férias + 1/3 e FGTS + 40%;\nb) indenização por danos morais de R$ 5.000,00.")
    pr, rf = CL.mencoes_do_texto(t)
    assert "duracao_do_trabalho" in pr and "indenizacoes_valor_fixo" in pr
    assert {"ferias", "decimo_terceiro", "rescisorias"} <= rf and not ({"ferias", "decimo_terceiro"} & pr)
    f = CL.familias_do_texto(t)
    assert "reflexos" in f and "ferias" not in f and "decimo_terceiro" not in f
    # condenação principal em férias e 13º: aí a família está no caso
    f2 = CL.familias_do_texto("Defiro férias proporcionais + 1/3 e 13º salário proporcional de 2026. "
                              "Horas extras com reflexos em férias.")
    assert {"ferias", "decimo_terceiro", "duracao_do_trabalho"} <= f2
    # nome de reflexo ("X sobre Y") não torna X verba principal do caso
    f3 = CL.familias_do_texto("FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%; HORAS EXTRAS 50%")
    assert "ferias" not in f3 and "duracao_do_trabalho" in f3 and "reflexos" in f3


def test_dentro_da_familia_vem_antes_a_regra_cuja_condicao_a_fundamentacao_menciona(db):
    from learning.pjc_aprendizado import montar_bloco_pjc_definitivo as bloco
    he = lambda ass: {"nivel": "familia", "familia": "duracao_do_trabalho", "assunto": ass}
    _regra_cls(db, "HORAS EXTRAS 50%", he("a"), conf=0.95, acao="MAIS-FORTE",
               cond="quando o empregado for comissionista puro remunerado por producao")
    _regra_cls(db, "HORAS EXTRAS 50%", he("b"), conf=0.6, acao="DA-FUNDAMENTACAO",
               cond="quando a jornada reconhecida for escala 12x36 com divisor 180")
    caso = ("Fundamentação: reconhecida a escala 12x36, divisor 180, jornada das 19h às 7h.\n"
            "DISPOSITIVO\ncondeno ao pagamento de horas extras 50% e reflexos em férias.")
    txt = bloco(db, contexto=caso, top_n=1, registrar_aplicacao=False)
    assert "DA-FUNDAMENTACAO" in txt and "MAIS-FORTE" not in txt
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "a **FUNDAMENTAÇÃO** diz COMO apurar" in P


def test_dispositivo_sem_titulo_e_achado_pela_formula_de_fecho():
    import learning.classificacao as CL
    fund = ("Das horas extras. Ante o exposto, defiro as horas extras. As férias foram gozadas e o 13º "
            "salário foi pago, conforme recibos.\n")
    for fecho in ("Isto posto, decide a 3ª Vara do Trabalho de Fortaleza condenar a reclamada a pagar",
                  "ISSO POSTO, julgo procedentes em parte os pedidos para condenar a reclamada a pagar",
                  "Decide o Juízo da 3ª Vara do Trabalho condenar a reclamada a pagar",
                  "Ante o exposto, julgo PROCEDENTES EM PARTE os pedidos para condenar a pagar"):
        t = fund + fecho + ": horas extras 50% e reflexos em férias + 1/3 e 13º salário."
        d = CL.trecho_decisorio(t)
        assert "condenar" in d and "foram gozadas" not in d, fecho
        f = CL.familias_do_texto(t)
        assert "duracao_do_trabalho" in f and "ferias" not in f and "decimo_terceiro" not in f, fecho
    assert CL.trecho_decisorio("texto sem fecho algum") == "texto sem fecho algum"
