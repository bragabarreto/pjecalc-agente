"""Leitura do .PJC e do relatório pelo conector (11/12/2026).

O assistente na nuvem não baixa o link do .PJC: `pjecalc_ler_pjc` e
`pjecalc_ler_relatorio` devolvem o conteúdo lido no servidor; a conferência
prévia × PJC passa a checar NÚMEROS (esperado × encontrado).

O .PJC de teste reproduz os números do caso de aceitação (13º com devido e
pago por competência, base do FGTS = histórico + verbas, base dos honorários).
"""
import datetime as dt
import io
import json
import zipfile

import pytest

from modules import pjc_leitura as L
from tests.test_webapp_mcp import SENHA, _autorizar, _chamar, _cli, amb  # noqa: F401

BRT = dt.timezone(dt.timedelta(hours=-3))


@pytest.fixture(autouse=True)
def _servidor_em_utc(monkeypatch):
    """O container roda em UTC: o registro e o nome do .PJC trazem hora UTC, e
    as execuções são mostradas no horário de Brasília (17:54 UTC = 14:54)."""
    import time
    monkeypatch.setenv("TZ", "UTC"); time.tzset()
    yield
    monkeypatch.undo(); time.tzset()


def _ms(d: str) -> int:
    dia, mes, ano = (int(x) for x in d.split("/"))
    return int(dt.datetime(ano, mes, dia, tzinfo=BRT).timestamp() * 1000)


def _oc(i, data, devido, pago, ativo="true"):
    corpo = (f"<id>{i}</id><dataInicial>{_ms(data)}</dataInicial><dataFinal>{_ms(data)}</dataFinal>"
             f"<devido>{devido}</devido><pago>{pago}</pago><ativo>{ativo}</ativo>")
    # a cópia `ocorrenciaOriginal` tem OUTRO valor: só a versão vigente pode ser lida
    return (f"<OcorrenciaDeVerba>{corpo}<ocorrenciaOriginal><OcorrenciaDeVerba><id>{i + 5000}</id>"
            f"<dataInicial>{_ms(data)}</dataInicial><devido>9999.99</devido><pago>0</pago>"
            "<ativo>true</ativo></OcorrenciaDeVerba></ocorrenciaOriginal></OcorrenciaDeVerba>")


def _verba(tag, vid, nome, ocs, fgts="true", inss="true", irpf="true"):
    return (f"<{tag}><id>{vid}</id><nome>{nome}</nome><descricao>{nome}</descricao>"
            f"<incidenciaINSS>{inss}</incidenciaINSS><incidenciaIRPF>{irpf}</incidenciaIRPF>"
            f"<incidenciaFGTS>{fgts}</incidenciaFGTS><ocorrenciaDePagamento>DEZEMBRO</ocorrenciaDePagamento>"
            f"<gerarPrincipal>DIFERENCA</gerarPrincipal><periodoInicial>{_ms('01/01/2025')}</periodoInicial>"
            f"<periodoFinal>{_ms('09/09/2026')}</periodoFinal><ativo>true</ativo><comporPrincipal>SIM</comporPrincipal>"
            f"<ocorrencias><List>{''.join(ocs)}</List></ocorrencias></{tag}>")


def _pjc(hist_dez="12768.22", hist_ago="13212.85", base_hon="8452.89", custas="169.06",
         pago_13=("768.22", "1093.83"), fgts_13o="true") -> bytes:
    verbas = (
        _verba("Calculada", 1, "13º SALÁRIO", [
            _oc(11, "20/12/2025", "820.38", pago_13[0]), _oc(12, "09/09/2026", "1230.56", pago_13[1]),
            _oc(13, "20/12/2024", "0E-25", "0E-25", ativo="false")], fgts=fgts_13o)
        + _verba("Calculada", 2, "SALDO DE SALÁRIO", [_oc(21, "09/09/2026", "1804.82", "0E-25")])
        + _verba("Informada", 3, "INDENIZAÇÃO POR DANO MORAL", [_oc(31, "09/09/2026", "5000.00", "0")],
                 fgts="false", inss="false", irpf="false"))
    hist = "".join(
        f"<OcorrenciaDoHistoricoSalarial><id>{i}</id><dataOcorrencia>{_ms(d)}</dataOcorrencia><valor>{v}</valor>"
        "<incidenciaFGTS>true</incidenciaFGTS><incidenciaINSS>false</incidenciaINSS></OcorrenciaDoHistoricoSalarial>"
        for i, (d, v) in enumerate((("01/12/2025", hist_dez), ("01/08/2026", hist_ago)), 100))
    fg = "".join(
        f"<OcorrenciaDeFgts><id>{i}</id><ocorrencia>{_ms(d)}</ocorrencia><baseHistorico>{bh}</baseHistorico>"
        f"<baseVerba>{bv}</baseVerba><aliquotaDoFgtsEnum>OITO_POR_CENTO</aliquotaDoFgtsEnum>"
        "<depositado>0E-25</depositado></OcorrenciaDeFgts>"
        for i, (d, bh, bv) in enumerate((("01/12/2025", hist_dez, "52.16"), ("01/08/2026", hist_ago, "0E-25"),
                                         ("01/09/2026", "0E-25", "1941.55")), 200))
    xml = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<Calculo><gprec><liquidoExequente>{base_hon}</liquidoExequente><inssBeneficiario>0.00</inssBeneficiario>
<impostoRenda>0.00</impostoRenda><depositoFgts>2237.98</depositoFgts><custasJudiciais>{custas}</custasJudiciais></gprec>
<dadosEstruturados><valorPrincipal>{base_hon}</valorPrincipal><custasReclamado>{custas}</custasReclamado>
<honorarios><honorario><descricao>HONORÁRIOS LÍQUIDOS</descricao><valor>845.29</valor></honorario></honorarios></dadosEstruturados>
<id>7</id><hashCodeLiquidacao>ABC</hashCodeLiquidacao><dataAdmissao>{_ms('02/01/2025')}</dataAdmissao>
<dataDemissao>{_ms('09/09/2026')}</dataDemissao><dataDeLiquidacao>{_ms('11/12/2026')}</dataDeLiquidacao>
<verbas><Set>{verbas}</Set></verbas>
<historicosSalariais><Set><HistoricoSalarial><id>50</id><nome>SALÁRIO PAGO</nome><incidenciaFGTS>true</incidenciaFGTS>
<incidenciaINSS>false</incidenciaINSS><ocorrencias><List>{hist}</List></ocorrencias></HistoricoSalarial></Set></historicosSalariais>
<fgts><Fgts><destinoDoFgts>DEPOSITAR</destinoDoFgts><aliquota>OITO_POR_CENTO</aliquota><multa>true</multa>
<tipoDoValorDaMulta>CALCULADA</tipoDoValorDaMulta><multaDoFgts>QUARENTA_POR_CENTO</multaDoFgts>
<incidenciaDoFgts>SOBRE_O_TOTAL_DEVIDO</incidenciaDoFgts><ocorrencias><Set>{fg}</Set></ocorrencias></Fgts></fgts>
<honorarios><Set><Honorario><descricao>HONORÁRIOS DE SUCUMBÊNCIA</descricao><tipoHonorario>SUCUMBENCIAIS</tipoHonorario>
<tipoDeDevedor>RECLAMADO</tipoDeDevedor><tipoValor>CALCULADO</tipoValor><valor>{float(base_hon) / 10}</valor>
<aliquota>10.00</aliquota><baseParaApuracao>BRUTO</baseParaApuracao><baseHonorario>{base_hon}</baseHonorario></Honorario></Set></honorarios>
<custasJudiciais><CustasJudiciais><baseParaCustasCalculadas>BRUTO_DEVIDO_AO_RECLAMANTE</baseParaCustasCalculadas>
<tipoDeCustasDeConhecimentoDoReclamado>CALCULADA_2_POR_CENTO</tipoDeCustasDeConhecimentoDoReclamado>
<valorConhecimentoDoReclamado>{custas}</valorConhecimentoDoReclamado>
<valorBaseCustasCalculadas>{base_hon}</valorBaseCustasCalculadas></CustasJudiciais></custasJudiciais></Calculo>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("PROCESSO_X_CALCULO_7.PJC", xml.encode("iso-8859-1"))
    return buf.getvalue()


PREVIA = {
    "historico_salarial": [{"nome": "SALARIO PAGO", "incidencias": {"fgts": True, "cs_inss": False}}],
    "verbas_principais": [
        {"nome_pjecalc": "13º SALÁRIO",
         "parametros": {"incidencias": {"fgts": True, "cs_inss": True, "irpf": True}},
         "ocorrencias_override": {"modo": "valores_mensais", "valores_mensais": [
             {"mes": "12/2025", "valor_pago": 768.22}, {"mes": "09/2026", "valor_pago": 1093.83}]}},
        {"nome_pjecalc": "SALDO DE SALÁRIO",
         "parametros": {"incidencias": {"fgts": True, "cs_inss": True, "irpf": True}}},
        {"nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL",
         "parametros": {"incidencias": {"fgts": False, "cs_inss": False, "irpf": False}}}],
    "honorarios": [{"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMADO",
                    "tipo_valor": "CALCULADO", "aliquota_pct": 10, "base_para_apuracao": "BRUTO"}],
    "custas_judiciais": {"base_para_calculadas": "BRUTO_DEVIDO_AO_RECLAMANTE",
                         "custas_conhecimento_reclamado": "CALCULADA_2_POR_CENTO"},
}


def test_resumo_traz_ocorrencias_vigentes_fgts_por_competencia_e_honorarios():
    r = L.resumo(_pjc())
    d13 = next(v for v in r["verbas"] if v["nome"] == "13º SALÁRIO")
    ocs = {o["data"]: o for o in d13["ocorrencias"]}
    assert (ocs["20/12/2025"]["devido"], ocs["20/12/2025"]["pago"]) == (820.38, 768.22)
    assert (ocs["09/09/2026"]["devido"], ocs["09/09/2026"]["pago"]) == (1230.56, 1093.83)
    assert ocs["09/09/2026"]["diferenca"] == 136.73
    assert ocs["20/12/2024"]["ativa"] is False
    assert "9999.99" not in json.dumps(r)               # `ocorrenciaOriginal` não entra
    assert d13["total"] == {"devido": 2050.94, "pago": 1862.05, "diferenca": 188.89}  # só as ativas
    assert d13["incidencias"] == {"fgts": True, "cs_inss": True, "irpf": True}
    f = r["fgts"]
    assert f["total"]["base_historico"] == 25981.07 and f["total"]["base_verbas"] == 1993.71
    assert f["total"]["base"] == 27974.78
    dez = f["competencias"][0]
    assert dez == {"competencia": "12/2025", "base_historico": 12768.22, "base_verbas": 52.16,
                   "base": 12820.38, "depositado": 0.0, "valor": 1025.63}
    assert f["multa"]["ativa"] and f["multa"]["percentual"] == "QUARENTA_POR_CENTO"
    assert r["honorarios"][0]["base"] == 8452.89 and r["honorarios"][0]["valor"] == 845.29
    assert r["custas"]["base"] == 8452.89 and r["totais"]["liquido_exequente"] == 8452.89
    # 20/12/2025 é meia-noite BRT: não pode virar 19/12 nem cair noutro mês (UTC)
    assert ocs["20/12/2025"]["competencia"] == "12/2025"


def test_comparar_lista_so_o_que_mudou():
    antes = L.resumo(_pjc(hist_dez="12000.00", hist_ago="12119.02", base_hon="8303.93", custas="166.08"))
    depois = L.resumo(_pjc())
    difs = L.comparar(antes, depois)
    secoes = {d["secao"] for d in difs}
    assert secoes == {"FGTS", "Histórico salarial", "Honorários", "Custas", "Totais"}
    assert not [d for d in difs if d["secao"] == "Verba"]
    fg = {(d["competencia"], d["campo"]): (d["antes"], d["depois"]) for d in difs if d["secao"] == "FGTS"}
    assert set(c for c, _ in fg) == {"12/2025", "08/2026"}
    assert fg[("12/2025", "base_historico")] == (12000.0, 12768.22)
    assert fg[("08/2026", "base_historico")] == (12119.02, 13212.85)
    assert L.comparar(depois, depois) == []


def test_conferencia_sem_divergencia_devolve_os_numeros():
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc()))
    assert cv["ok"] and cv["pendencias"] == []
    fg = cv["numeros"]["fgts"]
    assert fg["base_encontrada"] == {"historico": 25981.07, "verbas": 1993.71, "total": 27974.78}
    assert fg["base_esperada"] == {"verbas": 1993.71}
    assert cv["numeros"]["honorarios"][0]["base"] == 8452.89
    assert cv["numeros"]["custas"]["base"] == 8452.89


def test_conferencia_acusa_pago_nao_lancado_com_esperado_e_encontrado():
    """O caso que passou como "ok": 13º sem os pagos em nenhuma ocorrência."""
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc(pago_13=("0E-25", "0E-25"))))
    oc = [p for p in cv["pendencias"] if p["tipo"] == "ocorrencia"]
    assert {(p["competencia"], p["esperado"], p["encontrado"]) for p in oc} == {
        ("12/2025", 768.22, 0.0), ("09/2026", 1093.83, 0.0)}
    assert all(p["item"] == "13º SALÁRIO" and p["campo"] == "pago" for p in oc)
    # sem os pagos a diferença do 13º cresce e a base das verbas gravada não fecha
    assert any(p["tipo"] == "fgts_base" and p["campo"] == "base das verbas (total)" for p in cv["pendencias"])
    assert not cv["ok"]


def test_conferencia_acusa_base_do_fgts_incidencia_honorarios_e_custas():
    # histórico com FGTS na prévia e um mês com a base ZERADA no PJC. Só a
    # presença é conferida: o PJE-Calc proporcionaliza as pontas e soma o 13º
    # em dezembro, então valor diferente do mensal bruto não é divergência.
    r = L.resumo(_pjc())
    r["fgts"]["competencias"][0]["base_historico"] = 12000.0     # ≠ do bruto: não acusa
    r["fgts"]["competencias"][1]["base_historico"] = 0.0         # zerada: acusa
    cv = L.conferir_valores(PREVIA, r)
    meses = {p["competencia"]: (p["esperado"], p["encontrado"]) for p in cv["pendencias"]
             if p["campo"] == "base do histórico"}
    assert meses == {"08/2026": (13212.85, 0.0)}
    # histórico SEM FGTS na prévia, mas o PJC o levou à base
    cv = L.conferir_valores({**PREVIA, "historico_salarial": []}, L.resumo(_pjc()))
    assert any(p["tipo"] == "fgts_historico" and (p["esperado"], p["encontrado"]) == (False, True)
               for p in cv["pendencias"])
    assert {p["competencia"] for p in cv["pendencias"] if p["campo"] == "base do histórico"} == {"12/2025", "08/2026"}
    # incidência da verba: prévia manda FGTS, PJC saiu sem
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc(fgts_13o="false")))
    inc = next(p for p in cv["pendencias"] if p["tipo"] == "incidencia")
    assert (inc["item"], inc["campo"], inc["esperado"], inc["encontrado"]) == (
        "13º SALÁRIO", "incidência de FGTS", True, False)
    # honorários: alíquota da prévia × PJC; custas: tipo
    pv = json.loads(json.dumps(PREVIA))
    pv["honorarios"][0]["aliquota_pct"] = 0.15
    pv["custas_judiciais"]["custas_conhecimento_reclamado"] = "NAO_SE_APLICA"
    cv = L.conferir_valores(pv, L.resumo(_pjc()))
    campos = {(p["tipo"], p["campo"]): (p["esperado"], p["encontrado"]) for p in cv["pendencias"]}
    assert campos[("honorarios", "alíquota (%)")] == (15.0, 10.0)
    assert campos[("custas", "tipo")] == ("NAO_SE_APLICA", "CALCULADA_2_POR_CENTO")


def test_historico_de_execucoes_vem_do_registro_da_sessao(tmp_path):
    a, b = tmp_path / "PROCESSO_1_20261211_175400.pjc", tmp_path / "PROCESSO_1_20261211_191300.pjc"
    a.write_bytes(_pjc(hist_dez="12000.00")); b.write_bytes(_pjc())
    b.with_suffix(".pdf").write_bytes(b"%PDF-1.4")
    log = tmp_path / "s_automation.log"
    log.write_text(
        "\n===== RUN 2026-12-11T17:20:01.5 =====\nFase 1\n"
        f"PJC_GERADO:{a}\n[FIM DA EXECUÇÃO]\n"
        "\n===== RUN 2026-12-11T18:00:00 =====\nERRO na automação v2: x\n"        # sem PJC: não entra
        "\n===== RUN 2026-12-11T18:40:00 =====\n"
        f"RELATORIO_PDF_GERADO:{b.with_suffix('.pdf')}\nPJC_GERADO:{b}\n"
        "\n===== RUN 2026-12-11T20:00:00 =====\nPJC_GERADO:/nao/existe.pjc\n", encoding="utf-8")
    ex = L.execucoes_do_registro(log)
    assert [(e["n"], e["gerado"], bool(e["pdf"])) for e in ex] == [
        (1, "2026-12-11 14:54:00", False), (2, "2026-12-11 16:13:00", True)]
    assert L.escolher_execucao(ex, "")["n"] == 2
    assert L.escolher_execucao(ex, "1")["n"] == 1
    assert L.escolher_execucao(ex, "14:54")["n"] == 1 and L.escolher_execucao(ex, "16:13")["n"] == 2
    assert L.escolher_execucao(ex, "15:40")["n"] == 2          # pelo início da execução
    assert L.escolher_execucao(ex, "16:14")["n"] == 2          # um minuto de diferença de relógio
    assert L.escolher_execucao(ex, "09:00") is None
    assert L.faixa_de_paginas("1,3-4,9", 4) == [0, 2, 3]


# ── pelo conector ────────────────────────────────────────────────────────────

@pytest.fixture
def sessao_com_duas_execucoes(amb, monkeypatch, tmp_path):  # noqa: F811
    A, D, M, WE, app, _ = amb
    import modules.webapp_v2 as W2
    nav = _cli(app); nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    sid = "11111111-2222-3333-4444-555555555555"
    A.registrar_dono(sid, 0)
    exp = tmp_path / "exports"; exp.mkdir()
    a, b = exp / "PROCESSO_1_20261211_175400.pjc", exp / "PROCESSO_1_20261211_191300.pjc"
    a.write_bytes(_pjc(hist_dez="12000.00", hist_ago="12119.02", base_hon="8303.93", custas="166.08"))
    b.write_bytes(_pjc())
    (W2._STORE_DIR / "logs").mkdir()
    (W2._STORE_DIR / "logs" / f"{sid}_automation.log").write_text(
        f"\n===== RUN 2026-12-11T17:20:00 =====\nPJC_GERADO:{a}\n"
        f"\n===== RUN 2026-12-11T18:40:00 =====\nPJC_GERADO:{b}\n", encoding="utf-8")
    monkeypatch.setattr(M, "_calculo", lambda s: {"status": "pjc_exportado", "pjc": str(b)} if s == sid else None)
    monkeypatch.setattr(M, "_previa", lambda s: PREVIA if s == sid else None)
    return M, ia, tk["access_token"], sid, a, b


def test_ler_pjc_resumo_integral_e_partes(sessao_com_duas_execucoes, monkeypatch):
    M, ia, t, sid, a, b = sessao_com_duas_execucoes
    txt, erro = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid)
    assert not erro and "Execução 2 de 2" in txt and "http" not in txt          # conteúdo, sem link
    assert '"data":"20/12/2025","competencia":"12/2025","devido":820.38,"pago":768.22' in txt
    assert '"data":"09/09/2026","competencia":"09/2026","devido":1230.56,"pago":1093.83' in txt
    assert '"base_historico":25981.07,"base_verbas":1993.71,"base":27974.78' in txt
    assert '"base":8452.89' in txt and txt.rstrip().endswith("[fim]")
    # filtros
    txt, _ = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, secao="verbas", verba="saldo")
    assert "SALDO DE SALÁRIO" in txt and "13º SALÁRIO" not in txt and '"fgts":' not in txt.split("\n\n", 1)[1][:8]
    # execução anterior, pelo horário
    txt, _ = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, execucao="14:54", secao="fgts")
    assert "Execução 1 de 2" in txt and '"base_historico":24119.02' in txt
    # integral, em partes com next_offset
    monkeypatch.setattr(M, "_PARTE", 1500)
    p1, _ = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, modo="integral")
    assert "<Calculo>" in p1 and "offset=" in p1
    prox = int(p1.rsplit("offset=", 1)[1].split()[0])
    partes, guarda = [p1.split("\n\n", 1)[1].rsplit("\n\n[continua", 1)[0]], 0
    while prox and guarda < 50:
        p, _ = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, modo="integral", offset=prox)
        corpo = p.split("\n\n", 1)[1]
        if "\n\n[continua" in corpo:
            partes.append(corpo.rsplit("\n\n[continua", 1)[0]); prox = int(p.rsplit("offset=", 1)[1].split()[0])
        else:
            partes.append(corpo.rsplit("\n\n[fim]", 1)[0]); prox = 0
        guarda += 1
    assert "".join(partes) == L.xml_do_pjc(b.read_bytes())[1]


def test_comparar_execucoes_pelo_conector(sessao_com_duas_execucoes):
    M, ia, t, sid, a, b = sessao_com_duas_execucoes
    txt, erro = _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, modo="comparar",
                        execucao="16:13", comparar_com="14:54")
    assert not erro and "ANTES: execução 1" in txt and "DEPOIS: execução 2" in txt
    linhas = [json.loads(l) for l in txt.splitlines() if l.startswith("{")]
    assert {l["secao"] for l in linhas} == {"FGTS", "Histórico salarial", "Honorários", "Custas", "Totais"}
    assert {l["competencia"] for l in linhas if l["secao"] == "FGTS"} == {"12/2025", "08/2026"}
    # padrão: a última contra a que a precede
    assert _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, modo="comparar")[0].startswith("ANTES: execução 1")
    assert _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid, modo="comparar", execucao="1")[1]


def test_ler_relatorio_e_sigilo(sessao_com_duas_execucoes, monkeypatch):
    M, ia, t, sid, a, b = sessao_com_duas_execucoes
    # sem PDF naquela execução: diz, e não inventa
    txt, erro = _chamar(ia, t, "pjecalc_ler_relatorio", sessao=sid)
    assert erro and "não tem relatório em PDF" in txt
    b.with_suffix(".pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(L, "texto_do_pdf", lambda p: ["Resumo do Cálculo\nBase FGTS 27.974,78", "Honorários 845,29"])
    txt, erro = _chamar(ia, t, "pjecalc_ler_relatorio", sessao=sid)
    assert not erro and "página 1 de 2" in txt and "27.974,78" in txt and "845,29" in txt and "http" not in txt
    txt, _ = _chamar(ia, t, "pjecalc_ler_relatorio", sessao=sid, paginas="2")
    assert "845,29" in txt and "27.974,78" not in txt


def test_outra_conta_nao_le_os_arquivos(sessao_com_duas_execucoes, amb):  # noqa: F811
    """Sigilo: as ferramentas só devolvem arquivos de sessão da própria conta."""
    M, ia, t, sid, a, b = sessao_com_duas_execucoes
    A, D, _, WE, app, _ = amb
    adm = _cli(app); adm.post("/login", data={"senha": SENHA})
    c = _cli(app)
    c.post("/cadastro", data={"nome": "Servidora", "email": "s@vara.jus.br",
                              "senha": "uma-senha-longa-1", "confirmar": "uma-senha-longa-1"})
    adm.post("/admin/usuarios/1/liberar")
    c.post("/login", data={"usuario": "s@vara.jus.br", "senha": "uma-senha-longa-1"})
    ia_u, _, _, tk_u = _autorizar(app, c)
    for nome, extra in (("pjecalc_ler_pjc", {}), ("pjecalc_ler_pjc", {"modo": "integral"}),
                        ("pjecalc_ler_pjc", {"modo": "comparar"}), ("pjecalc_ler_relatorio", {})):
        txt, erro = _chamar(ia_u, tk_u["access_token"], nome, sessao=sid, **extra)
        assert erro and txt == "Sessão não encontrada nesta conta."
    assert not _chamar(ia, t, "pjecalc_ler_pjc", sessao=sid)[1]          # o dono lê


def test_resultado_traz_execucoes_e_conferencia_de_valores(sessao_com_duas_execucoes, monkeypatch):
    M, ia, t, sid, a, b = sessao_com_duas_execucoes
    monkeypatch.setattr(M, "_arquivo_da_sessao", lambda s, tipo: None)
    import webapp
    monkeypatch.setattr(webapp, "_automacao_runners", {}, raising=False)
    txt, erro = _chamar(ia, t, "pjecalc_resultado", sessao=sid)
    assert not erro and "Execuções desta sessão" in txt and "2. .PJC gravado em 2026-12-11 16:13:00" in txt
    assert "CONFERÊNCIA DE VALORES prévia × PJC: sem divergência" in txt and '"total": 27974.78' in txt and '"historico": 25981.07' in txt
    # divergência persistida pela execução aparece com esperado × encontrado
    import modules.webapp_v2 as W2
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc(pago_13=("0E-25", "0E-25"))))
    (W2._STORE_DIR / f"{sid}.fidelidade.json").write_text(
        json.dumps({"ok": True, "pjc": str(b), "conferencia_valores": cv}), encoding="utf-8")
    txt, _ = _chamar(ia, t, "pjecalc_resultado", sessao=sid)
    assert "13º SALÁRIO · 12/2025 · pago: esperado 768.22 × encontrado 0.0" in txt


def test_totais_sem_quadro_no_pjc_e_soma_sem_arredondar_por_mes():
    """PJE-Calc 2.15.1 não grava `gprec`/`dadosEstruturados`: o bruto sai da base
    das custas e a nota manda ao relatório. E a base do FGTS soma os valores
    brutos do arquivo — arredondar mês a mês deslocava o total em um centavo."""
    import re
    nome, xml = L.xml_do_pjc(_pjc(hist_dez="12768.214", hist_ago="13212.854"))
    xml = re.sub(r"<gprec>.*?</gprec>|<dadosEstruturados>.*?</dadosEstruturados>", "", xml, flags=re.S)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(nome, xml.encode("iso-8859-1"))
    r = L.resumo(buf.getvalue())
    assert r["fgts"]["total"]["base_historico"] == 25981.07            # 12768.21 + 13212.85 daria .06
    t = r["totais"]
    assert t["bruto_devido_ao_reclamante"] == 8452.89 and "liquido_exequente" not in t
    assert "relatório" in t["nota"] and t["honorarios"][0]["valor"] == 845.29
    assert L.conferir_valores(PREVIA, r)["ok"]


def test_ferias_indenizadas_fora_da_base_do_fgts_e_honorarios_com_fgts_nao_sao_divergencia():
    """Caixa de melhorias, registro 15: o PJE-Calc tira da base do FGTS as
    férias indenizadas e o abono, e a base dos honorários pode somar o FGTS a
    depositar. Nenhum dos dois é erro do cálculo."""
    r = L.resumo(_pjc())
    mes = r["fgts"]["competencias"][-1]["competencia"]
    r["verbas"].append({
        "nome": "FÉRIAS + 1/3", "tipo": "principal calculada", "ativa": True, "periodo": "",
        "ocorrencia_de_pagamento": None, "gerar_principal": None, "compor_principal": "SIM",
        "incidencias": {"fgts": True, "cs_inss": False, "irpf": False},
        "total": {"devido": 500.0, "pago": 0.0, "diferenca": 500.0},
        "ocorrencias": [{"data": "", "competencia": mes, "devido": 500.0, "pago": 0.0, "diferenca": 500.0}]})
    cv = L.conferir_valores(PREVIA, r)
    assert not [p for p in cv["pendencias"] if p["tipo"] == "fgts_base"], cv["pendencias"]
    assert cv["numeros"]["fgts"]["base_esperada"]["ferias_e_abono"] == 500.0
    # base maior que a esperada com as férias continua sendo divergência
    r["fgts"]["total"]["base_verbas"] += 900.0
    assert [p for p in L.conferir_valores(PREVIA, r)["pendencias"] if p["tipo"] == "fgts_base"]
    # honorários sobre o bruto somado ao FGTS a depositar: aceito
    r = L.resumo(_pjc())
    r["honorarios"][0]["base"] = round(r["honorarios"][0]["base"] + r["totais"]["fgts_a_depositar"], 2)
    r["honorarios"][0]["valor"] = round(r["honorarios"][0]["base"] * r["honorarios"][0]["aliquota_pct"] / 100, 2)
    assert not [p for p in L.conferir_valores(PREVIA, r)["pendencias"]
                if p["tipo"] == "honorarios" and "bruto" in p["campo"]]
    r["honorarios"][0]["base"] += 123.0
    assert [p for p in L.conferir_valores(PREVIA, r)["pendencias"] if p["tipo"] == "honorarios"]
