"""Aprendizado alimentado pelo conector (10/12/2026): registros por etapa,
motivo das alterações, PJC definitivo pela conversa e contradições decididas
pelo usuário. Nenhuma chamada real a LLM."""
import io
import json
import zipfile

import pytest

from tests.test_webapp_mcp import SENHA, _amb_alterar, _autorizar, _chamar, _cli, amb  # noqa: F401

SID = "11111111-2222-3333-4444-555555555555"
CNJ = "0000408-54.2026.5.07.0003"
CNJ_LIMPO = "".join(c for c in CNJ if c.isdigit())


def _pjc(divisor="220", cnj=CNJ_LIMPO):
    xml = ("<Calculo><verbas><Set><Calculada><descricao>HORAS EXTRAS 50%</descricao>"
           f"<formula><FormulaCalculada><divisor><Divisor><outroValor>{divisor}</outroValor>"
           "</Divisor></divisor></FormulaCalculada></formula></Calculada></Set></verbas></Calculo>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"PROCESSO_{cnj}_CALCULO_1.PJC", xml.encode("iso-8859-1"))
    return buf.getvalue()


def test_motivo_da_alteracao_vira_registro_e_entra_na_analise_da_revisao(amb, monkeypatch):
    previa = {"meta": {"confirmada": False},
              "verbas_principais": [{"nome_pjecalc": "13º SALÁRIO",
                                     "parametros": {"periodo_inicio": "01/01/2021"}}]}
    ia, t, sid, loja, _ = _amb_alterar(amb, monkeypatch, previa)
    txt, erro = _chamar(ia, t, "pjecalc_alterar_previa", sessao=sid, alteracoes=[
        {"caminho": "verbas_principais[0].parametros.periodo_inicio", "valor": "01/01/2026",
         "motivo": "Dispositivo condena só o 13º proporcional de 2026"}])
    assert not erro, txt
    from learning import conector_aprendizado as CA
    obs = CA.observacoes(sid)
    assert len(obs) == 1 and obs[0]["etapa"] == "previa" and obs[0]["verba"] == "13º SALÁRIO"
    assert obs[0]["de"] == "01/01/2021" and obs[0]["para"] == "01/01/2026"
    bloco = CA.bloco_para_analise(sid, ("extracao", "previa"))
    assert "proporcional de 2026" in bloco and "aprovados pelo calculista" in bloco

    # a análise da revisão recebe o motivo no prompt
    import learning.revisao_aprendizado as RA
    import learning.pjc_aprendizado as PA
    monkeypatch.setattr(RA, "_REVISOES_DIR", CA._arquivo(sid).parent / "rev")
    visto = {}

    def llm(orq, tipo, prompt, system=None):
        visto["prompt"] = prompt
        return {"regras": [], "resumo": "ok"}, None, None
    monkeypatch.setattr(PA, "_chamar_llm", llm)
    monkeypatch.setattr(PA, "_persistir_regras", lambda *a, **k: (0, 0, 0))
    monkeypatch.setattr(PA, "_auditar_novas", lambda *a, **k: 0)
    out = RA.aprender_da_revisao(sid, db=None, orchestrator=object(),
                                 original=loja[sid], confirmada=loja[sid], estado_extracao={})
    assert out["linhas"] == 1 and "proporcional de 2026" in visto["prompt"]


def test_registrar_aprendizado_exige_confirmacao_do_usuario_e_etapa_valida(amb, monkeypatch):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    obs = [{"etapa": "automacao", "verba": "FÉRIAS + 1/3",
            "motivo": "Gozo do PA 2022/23 não fixou; usuário conferiu no PJE-Calc"}]
    txt, erro = _chamar(ia, t, "pjecalc_registrar_aprendizado", sessao=sid, observacoes=obs)
    assert erro and "usuario_confirmou" in txt
    txt, erro = _chamar(ia, t, "pjecalc_registrar_aprendizado", sessao=sid, usuario_confirmou=True,
                        observacoes=[{"etapa": "inventada", "motivo": "x"}])
    assert erro and "Nada foi registrado" in txt
    txt, erro = _chamar(ia, t, "pjecalc_registrar_aprendizado", sessao=sid,
                        usuario_confirmou=True, observacoes=obs)
    assert not erro and "1 observação" in txt
    txt, erro = _chamar(ia, t, "pjecalc_registrar_aprendizado", sessao=sid,
                        usuario_confirmou=True, observacoes=obs)      # repetição não duplica
    assert erro
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado", sessao=sid)
    assert not erro and "registros do assistente: 1" in txt and "Gozo do PA 2022/23" in txt
    assert "PJC definitivo: não enviado" in txt


def test_sinais_da_automacao_saem_da_ultima_execucao_e_do_relatorio(amb):
    from learning import conector_aprendizado as CA
    import modules.webapp_v2 as W2
    (W2._STORE_DIR / "logs").mkdir()
    (W2._STORE_DIR / "logs" / f"{SID}_automation.log").write_text(
        "===== RUN 1 =====\n🛑 antigo\n===== RUN 2 =====\nFase 7\n"
        "  🛑 #80-EL gozo NÃO fixou\n  🛑 LIMITAÇÃO À INICIAL: HE 0,9\n  ✓ ok\n", encoding="utf-8")
    (W2._STORE_DIR / f"{SID}.fidelidade.json").write_text(
        json.dumps({"reflexos_faltantes": ["RSR SOBRE HE"], "verbas_faltantes": []}), encoding="utf-8")
    sin = CA.sinais_automacao(SID)
    assert any("#80-EL" in s for s in sin) and any("RSR SOBRE HE" in s for s in sin)
    assert not any("antigo" in s or "LIMITAÇÃO" in s for s in sin)
    bloco = CA.bloco_para_analise(SID, com_sinais=True)
    assert "FALHA DA AUTOMAÇÃO" in bloco
    import learning.pjc_aprendizado as PA
    assert "#80-EL" in PA._registros_do_conector(SID)


def test_pjc_definitivo_chega_pelo_conector(amb, monkeypatch, tmp_path):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    import webapp
    import learning.pjc_aprendizado as PA
    monkeypatch.setattr(webapp, "_APRENDIZADO_PJC_DIR", tmp_path / "apr")
    monkeypatch.setattr(PA, "_APRENDIZADO_DIR", tmp_path / "apr")
    gerado = tmp_path / "gerado.pjc"
    gerado.write_bytes(_pjc("220"))

    class _Calc:
        id = 1
        arquivo_pjc = str(gerado)

        class processo:
            numero_processo = CNJ

    class _Repo:
        def __init__(self, db): pass
        def buscar_sessao(self, s): return _Calc()
    monkeypatch.setattr(webapp, "RepositorioCalculo", _Repo)

    txt, _ = _chamar(ia, t, "pjecalc_enviar_arquivo")
    codigo = txt.split("envio: ")[1].split()[0]
    txt, erro = _chamar(ia, t, "pjecalc_enviar_calculo_corrigido", sessao=sid, envio=codigo)
    assert erro and "Nenhum .PJC nem relatório" in txt
    r = _cli(amb[4]).post(f"/mcp/envio/{codigo}", files={
        "documentos": (f"PROCESSO_{CNJ_LIMPO}_CALCULO_9.PJC", _pjc("180"), "application/octet-stream")})
    assert r.status_code == 200
    txt, erro = _chamar(ia, t, "pjecalc_enviar_calculo_corrigido", sessao=sid, envio=codigo,
                        sentenca_alterada=True, sentenca_texto="Divisor 180 (12x36).")
    assert not erro, txt
    assert "PJC corrigido recebido" in txt and "pjecalc_aprendizado" in txt
    rel = json.loads((tmp_path / "apr" / f"{sid}_diff.json").read_text(encoding="utf-8"))
    assert rel["sentenca_definitiva"]["alterada"] is True
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado", sessao=sid)
    assert not erro and "PJC definitivo: recebido; análise em andamento" in txt


def test_calculo_usado_sem_correcao_conta_como_acerto(amb, monkeypatch, tmp_path):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    M = amb[2]
    import webapp
    import learning.pjc_aprendizado as PA
    from learning import conector_aprendizado as CA
    monkeypatch.setattr(webapp, "_APRENDIZADO_PJC_DIR", tmp_path / "apr")
    monkeypatch.setattr(PA, "_APRENDIZADO_DIR", tmp_path / "apr")
    # o nome do PJC gerado traz OUTRO número (processo corrigido na prévia): o
    # arquivo da própria sessão é aceito mesmo assim
    gerado = tmp_path / "PROCESSO_00001233820245070001_20261207_004956.pjc"

    class _Calc:
        id = 1
        arquivo_pjc = str(gerado)

        class processo:
            numero_processo = CNJ

    class _Repo:
        def __init__(self, db): pass
        def buscar_sessao(self, s): return _Calc()
    monkeypatch.setattr(webapp, "RepositorioCalculo", _Repo)

    class _R:
        def __init__(self, i, cond):
            self.id, self.condicao, self.acao = i, cond, "faz x"
    ciclos, visto = [], {}

    def _ciclo(db, s, rel, filtro=None, **k):      # 2 candidatas; o filtro decide
        ciclos.append(s)
        return sum(1 for v in filtro([_R(1, "sempre"), _R(2, "jornada 12x36")]).values() if v)
    monkeypatch.setattr(PA, "ciclo_confianca_pjc", _ciclo)
    monkeypatch.setattr(PA, "_chamar_llm", lambda o, tp, prompt, system=None: (
        visto.update(prompt=prompt) or {"regras": [
            {"id": 1, "aplicavel": True, "motivo": "geral"},
            {"id": 2, "aplicavel": False, "motivo": "o caso não tem jornada 12x36"},
            {"id": 99, "aplicavel": True}]}, None, None))
    ok = dict(sessao=sid, usuario_autorizou=True)

    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", sessao=sid, usuario_autorizou=False)
    assert erro and "Pergunte ao usuário" in txt
    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", **ok, sentenca_alterada=True)
    assert erro and "texto novo" in txt                    # sentença mudou: exige o texto
    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", **ok)
    assert erro and "não tem .PJC gerado" in txt           # automação ainda não exportou
    gerado.write_bytes(_pjc("220", cnj="00001233820245070001"))
    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", **ok, sentenca_alterada=True,
                        sentenca_texto="Dispositivo novo: mantida a condenação.",
                        particularidades="Empregado doméstico, sem cartão de ponto.")
    assert not erro, txt
    assert "1 regra(s) aprendida(s) ganharam" in txt and "não tem jornada 12x36" in txt and ciclos == [sid]
    assert "Empregado doméstico" in visto["prompt"] and "Dispositivo novo" in visto["prompt"]
    assert "jornada 12x36" in visto["prompt"]
    rel = json.loads((tmp_path / "apr" / f"{sid}_diff.json").read_text(encoding="utf-8"))
    assert rel["resumo"]["identicos"] and rel["sem_correcao"]["sentenca_alterada"] is True
    assert rel["sentenca_definitiva"]["alterada"] is True
    assert rel["aprendizado"]["acertos"] == 1
    assert [d["id"] for d in rel["aprendizado"]["condicoes"]] == [1, 2]      # id estranho descartado
    assert any("Empregado doméstico" in l for l in CA.linhas(sid))

    # repetir não conta duas vezes
    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", **ok)
    assert not erro and "já estava no aprendizado" in txt and ciclos == [sid]
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado", sessao=sid)
    assert not erro and "1 regra(s) confirmada(s) pelo acerto; 1 fora das condições" in txt
    assert "Sentença alterada" in txt

    # quem já devolveu cálculo corrigido não entra como "sem correção"
    rel.pop("sem_correcao")
    (tmp_path / "apr" / f"{sid}_diff.json").write_text(json.dumps(rel), encoding="utf-8")
    txt, erro = _chamar(ia, t, "pjecalc_confirmar_sem_correcao", **ok)
    assert erro and "já enviou um cálculo corrigido" in txt and ciclos == [sid]
    assert "Quer que este cálculo entre no aprendizado" in M._INSTRUCOES


def test_ciclo_de_confianca_respeita_o_filtro_de_condicoes(monkeypatch):
    import learning.pjc_aprendizado as PA

    class _R:
        tipo_regra, ativa = "pjc_definitivo", True
        def __init__(self, i):
            self.id, self.confianca, self.aplicacoes, self.acertos = i, 0.6, 1, 0
            self.exemplos_json = json.dumps([{"sessao_id": "outra", "verba": "HORAS EXTRAS 50%", "campo": "divisor"}])
            self.atualizado_em = None

    class _Q:
        def __init__(self, rs): self.rs = rs
        def filter(self, *a): return self
        def all(self): return self.rs

    class _DB:
        def __init__(self, rs): self.rs = rs
        def query(self, m): return _Q(self.rs)
        def commit(self): pass
        def rollback(self): pass
    rs = [_R(1), _R(2)]
    n = PA.ciclo_confianca_pjc(_DB(rs), "s", {}, entidades="HORAS EXTRAS 50%", filtro=lambda c: {2: False})
    assert n == 1 and rs[0].acertos == 1 and rs[1].acertos == 0 and rs[1].confianca == 0.6
    # falha da IA (mapa vazio) → vale o critério da verba presente
    assert PA.ciclo_confianca_pjc(_DB(rs), "s", {}, entidades="HORAS EXTRAS 50%", filtro=lambda c: {}) == 2


def test_so_o_pdf_corrigido_exige_explicacao_e_vai_para_analise(amb, monkeypatch, tmp_path):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    M = amb[2]
    import learning.pjc_aprendizado as PA
    import modules.ingestion as ING
    from learning import conector_aprendizado as CA
    monkeypatch.setattr(PA, "_APRENDIZADO_DIR", tmp_path / "apr")
    gerado = tmp_path / "gerado.pdf"
    gerado.write_bytes(b"%PDF-1.4 gerado")
    monkeypatch.setattr(M, "_arquivo_da_sessao", lambda s, tipo: gerado)
    monkeypatch.setattr(ING, "ler_documento", lambda p: {"texto": (
        "13o SALARIO 1.000,00\nFERIAS 500,00" if "gerado" in str(p) else "13o SALARIO 200,00\nFERIAS 500,00")})
    txt, _ = _chamar(ia, t, "pjecalc_enviar_arquivo")
    codigo = txt.split("envio: ")[1].split()[0]
    assert _cli(amb[4]).post(f"/mcp/envio/{codigo}", files={
        "documentos": ("relatorio_corrigido.pdf", b"%PDF-1.4 x", "application/pdf")}).status_code == 200
    txt, erro = _chamar(ia, t, "pjecalc_enviar_calculo_corrigido", sessao=sid, envio=codigo)
    assert erro and "explicacao" in txt                       # envio preservado para repetir
    txt, erro = _chamar(ia, t, "pjecalc_enviar_calculo_corrigido", sessao=sid, envio=codigo,
                        explicacao="O 13º era só o proporcional de 2026; tirei os anos anteriores.")
    assert not erro and "2 linha(s) diferem" in txt, txt
    reg = json.loads((tmp_path / "apr" / f"{sid}_relatorio.json").read_text(encoding="utf-8"))
    assert reg["diff"] == ["-13o SALARIO 1.000,00", "+13o SALARIO 200,00"]
    assert any("proporcional de 2026" in l for l in CA.linhas(sid))

    visto = {}
    monkeypatch.setattr(PA, "_chamar_llm", lambda o, tp, prompt, system=None: (
        visto.update(prompt=prompt, system=system) or {"regras": [{"verba": "13º"}], "resumo": "ok"}, None, None))
    monkeypatch.setattr(PA, "_persistir_regras", lambda db, s, regras, **k: (
        visto.update(origem=k.get("origem")) or (len(regras), 0, 0)))
    monkeypatch.setattr(PA, "_auditar_novas", lambda *a, **k: 0)
    out = CA.analisar_relatorio(sid, db=None, orchestrator=object())
    assert out["regras_novas"] == 1 and visto["origem"] == "relatorio_corrigido"
    assert "proporcional de 2026" in visto["prompt"] and "+13o SALARIO 200,00" in visto["prompt"]
    assert "SINTOMA" in visto["system"]
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado", sessao=sid)
    assert not erro and "relatório (PDF) corrigido: 1 regra(s) nova(s)" in txt


def test_contradicao_so_e_decidida_a_pedido_do_usuario(amb, monkeypatch, tmp_path):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path / "conf")
    PC._gravar_pendencia({"id": "abc123", "tipo": "regras",
                          "regra_existente": {"acao": "divisor 220", "exemplo": {"verba": "HE", "campo": "divisor"}},
                          "nova_correcao": {"verba": "HE", "campo": "divisor", "acao_sugerida": "divisor 180"},
                          "pergunta_atual": "Qual vale?"})
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado")
    assert not erro and "abc123" in txt and "divisor 180" in txt and "Qual vale?" in txt
    txt, erro = _chamar(ia, t, "pjecalc_decidir_contradicao", id="abc123", decisao="manter",
                        usuario_pediu=False)
    assert erro and "decisão é do usuário" in txt
    chamadas = []
    monkeypatch.setattr(PC, "decidir_conflito",
                        lambda cid, d, db: chamadas.append((cid, d)) or {"status": "resolvido"})
    monkeypatch.setattr(PC, "responder_conflito",
                        lambda cid, e, db: {"status": "aguardando_explicacao", "pergunta": "Era 12x36?"})
    txt, erro = _chamar(ia, t, "pjecalc_decidir_contradicao", id="abc123", decisao="alterar",
                        usuario_pediu=True)
    assert not erro and chamadas == [("abc123", "alterar")]
    txt, erro = _chamar(ia, t, "pjecalc_decidir_contradicao", id="abc123",
                        decisao="particularidade", explicacao="jornada 12x36", usuario_pediu=True)
    assert not erro and "Era 12x36?" in txt


def test_calculos_novos_viram_evidencia_da_contradicao_pendente(amb, monkeypatch, tmp_path):
    ia, t, sid, _, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    import learning.pjc_conflito as PC
    monkeypatch.setattr(PC, "_CONFLITOS_DIR", tmp_path / "conf")
    PC._gravar_pendencia({"id": "ev1", "tipo": "correcao", "sessao_id": "origem",
                          "regra_existente": {"id": 7, "acao": "divisor 220",
                                              "exemplo": {"verba": "HORAS EXTRAS 50%", "campo": "divisor", "para": "220"}},
                          "nova_correcao": {"verba": "HORAS EXTRAS 50%", "campo": "divisor", "para": "180"},
                          "pergunta_atual": "Qual vale?"})
    assert PC.anexar_evidencia("origem", "HORAS EXTRAS 50%", "divisor", "180") == 0   # o próprio caso não conta
    assert PC.anexar_evidencia("s2", "HORAS EXTRAS 60%", "formula.divisor", "180",
                               condicao="jornada 12x36", contexto="ctx") == 1
    assert PC.anexar_evidencia("s2", "HORAS EXTRAS 50%", "divisor", "180") == 0       # um por cálculo
    assert PC.anexar_evidencia("s3", "HORAS EXTRAS 50%", "divisor", "220") == 1
    assert PC.anexar_evidencia("s4", "ADICIONAL NOTURNO", "divisor", "180") == 0      # outro ponto
    # definitivo sem correção no ponto: a favor da regra vigente; correção explícita depois prevalece
    assert PC.evidencias_sem_correcao(sid, "HORAS EXTRAS 50% 13º SALÁRIO", {"13o salario::periodo"}) == 1
    assert PC.evidencias_sem_correcao("s5", "HORAS EXTRAS 50%", {"horas extras 50%::divisor"}) == 0
    assert PC.anexar_evidencia(sid, "HORAS EXTRAS 50%", "divisor", "200") == 1
    reg = PC.carregar_conflito("ev1")
    assert [(e["sessao_id"], e["lado"]) for e in reg["evidencias"]] == [
        ("s2", "novo"), ("s3", "atual"), (sid, "outro")]
    resumo = PC.resumo_evidencias(reg)
    assert "3 cálculo(s) novo(s)" in resumo and "jornada 12x36" in resumo
    assert "jornada 12x36" in PC._evidencias_para_dialogo(reg)
    assert reg["status"] == "aguardando_explicacao"                                   # nunca resolve sozinha
    txt, erro = _chamar(ia, t, "pjecalc_aprendizado", sessao=sid)
    assert not erro and "CONTRADIÇÕES QUE ESTE CÁLCULO TOCA (1)" in txt and "particularidade DESTE caso" in txt

    # com pendência do mesmo ponto, a correção nova não abre pendência duplicada
    import types
    import learning.pjc_aprendizado as PA
    consolidada = types.SimpleNamespace(
        id=7, ativa=True, confianca=0.9, condicao="c", acao="divisor 220",
        exemplos_json=json.dumps([{"chave": PA._chave_regra("HORAS EXTRAS 50%", "divisor", "220"),
                                   "verba": "HORAS EXTRAS 50%", "campo": "divisor", "para": "220"}]))
    db = types.SimpleNamespace(
        query=lambda m: types.SimpleNamespace(filter=lambda *a: types.SimpleNamespace(all=lambda: [consolidada])),
        add=lambda o: None, commit=lambda: None, rollback=lambda: None)
    abertos = []
    monkeypatch.setattr(PC, "abrir_conflito", lambda *a, **k: abertos.append(a))
    regra = {"verba": "HORAS EXTRAS 50%", "campo": "divisor", "para": "180", "acao": "usar 180"}
    assert PA._persistir_regras(db, "s9", [regra]) == (0, 0, 0) and not abertos
    assert ("s9", "novo") in [(e["sessao_id"], e["lado"]) for e in PC.carregar_conflito("ev1")["evidencias"]]


def test_skill_e_instrucoes_ensinam_o_aprendizado(amb):
    M = amb[2]
    assert "pjecalc_enviar_calculo_corrigido" in M._INSTRUCOES and "`motivo`" in M._INSTRUCOES
    skill = open("docs/conector/SKILL.md", encoding="utf-8").read()
    assert "## Aprendizado do aplicativo" in skill and "pjecalc_registrar_aprendizado" in skill


def test_registro_marca_a_alteracao_que_a_regra_do_sistema_desfez():
    """0001713-73: saldo alterado para INFORMADO voltou a CALCULADO (#80-CR); o
    registro dizia INFORMADO e a IA do aprendizado leu o cálculo errado."""
    import modules.mcp_server as M
    import learning.pjc_aprendizado as PA
    gravada = {"verbas_principais": [{"parametros": {
        "valor": "CALCULADO", "periodo_fim": "22/10/2026",
        "valor_devido": {"tipo": "CALCULADO", "valor_informado_brl": None, "proporcionalizar": False},
        "formula_calculado": {"divisor": {"valor": 1}}}}]}
    base = ["verbas_principais", 0, "parametros"]
    f = lambda op, campo, pedido=None: {"op": op, "passos": base + [campo], "pedido": pedido}
    assert "NÃO PREVALECEU" in M._nao_prevaleceu(f("alterado", "valor", "INFORMADO"), gravada)
    assert "CALCULADO" in M._nao_prevaleceu(f("alterado", "valor", "INFORMADO"), gravada)
    assert "NÃO PREVALECEU" in M._nao_prevaleceu(f("removido", "formula_calculado"), gravada)
    assert "NÃO PREVALECEU" in M._nao_prevaleceu(
        f("alterado", "valor_devido", {"tipo": "INFORMADO", "valor_informado_brl": 1188.73}), gravada)
    # o que prevaleceu não é marcado — nem objeto que só ganhou campos padrão
    assert M._nao_prevaleceu(f("alterado", "periodo_fim", "22/10/2026"), gravada) == ""
    assert M._nao_prevaleceu(f("alterado", "valor_devido", {"tipo": "CALCULADO"}), gravada) == ""
    assert M._nao_prevaleceu(f("removido", "exclusoes"), gravada) == ""
    assert "vale a prévia" in PA._SYSTEM_CONDICOES


def test_registro_antigo_e_conferido_com_a_previa_final():
    import learning.conector_aprendizado as CA
    previa = {"verbas_principais": [{"nome_pjecalc": "SALDO DE SALÁRIO", "parametros": {
        "valor": "CALCULADO", "periodo_fim": "22/10/2026", "incidencias": {"fgts": True},
        "valor_devido": {"tipo": "CALCULADO", "valor_informado_brl": None},
        "formula_calculado": {"divisor": {"valor": 1}}}}], "fgts": {"saldos_a_deduzir": []}}
    r = lambda campo, para, verba="SALDO DE SALÁRIO": {"etapa": "previa", "verba": verba,
                                                       "campo": campo, "para": para, "motivo": "x"}
    b = "verbas_principais[0].parametros."
    assert "ficou CALCULADO" in CA._estado_final(r(b + "valor", "INFORMADO"), previa)
    assert "NÃO É O ESTADO FINAL" in CA._estado_final(r(b + "formula_calculado", "(removido)"), previa)
    assert "NÃO É O ESTADO FINAL" in CA._estado_final(
        r(b + "valor_devido", '{"tipo": "INFORMADO", "valor_informado_brl": 1188.73}'), previa)
    # o que ficou como registrado não é marcado; na dúvida, também não
    assert CA._estado_final(r(b + "periodo_fim", "22/10/2026"), previa) == ""
    assert CA._estado_final(r(b + "incidencias.fgts", "True"), previa) == ""
    assert CA._estado_final(r("fgts.saldos_a_deduzir", "(removido)", ""), previa) == ""
    assert CA._estado_final(r(b + "valor", "INFORMADO", "AVISO PRÉVIO"), previa) == ""   # outra verba no índice
    assert CA._estado_final(r("verbas_principais[+]", '{"a": 1}'), previa) == ""
    assert CA._estado_final(r(b + "valor_devido", '{"tipo": "INFORM'), previa) == ""     # registro cortado


def test_lacunas_reune_o_que_o_calculo_precisou_e_a_sentenca_nao_deu(amb, monkeypatch):
    previa = {"meta": {"confirmada": False, "validacao": {
                  "campos_faltantes": ["parametros_calculo.data_admissao"],
                  "avisos": ["gozo de férias não informado"]}},
              "honorarios": [{"tipo": "PERICIAIS", "comentarios": "⚠ VALOR A INFORMAR NA PRÉVIA (sentença não fixa valor)"}],
              "verbas_principais": [{"nome_pjecalc": "HORAS EXTRAS 50%",
                                     "parametros": {"divisor": "220"}}]}
    ia, t, sid, loja, _ = _amb_alterar(amb, monkeypatch, previa)
    txt, erro = _chamar(ia, t, "pjecalc_alterar_previa", sessao=sid, alteracoes=[
        {"caminho": "verbas_principais[0].parametros.divisor", "valor": "180",
         "motivo": "A sentença fixou jornada de seis horas e não disse o divisor"}])
    assert not erro, txt
    from learning import padroes_adotados as PA
    PA.guardar(sid, [{"parametro": "época de pagamento do 13º: adotado o desligamento", "detalhe": "13º sem dezembro"}])
    txt, erro = _chamar(ia, t, "pjecalc_lacunas", sessao=sid)
    assert not erro, txt
    assert "PADRÕES ADOTADOS PORQUE A SENTENÇA NÃO DISSE (1)" in txt and "adotado o desligamento" in txt
    assert "FALTOU PARA A VALIDAÇÃO (1)" in txt and "data_admissao" in txt
    assert "gozo de férias" in txt and "VALOR A INFORMAR" in txt
    assert "220 → 180" in txt and "não disse o divisor" in txt
    assert "registrar_orientacao" in txt and "Não presuma" in txt


def test_lacunas_sem_previa_recusa(amb, monkeypatch):
    ia, t, sid, loja, _ = _amb_alterar(amb, monkeypatch, {"meta": {}})
    loja.pop(sid, None)
    txt, erro = _chamar(ia, t, "pjecalc_lacunas", sessao=sid)
    assert erro and "prévia" in txt
