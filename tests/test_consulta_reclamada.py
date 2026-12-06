"""Consulta da reclamada pelo CNPJ: Simples Nacional e atividade econômica."""
import modules.consulta_reclamada as cr

CNPJ = "12.345.678/0001-95"


def _receita(monkeypatch, **campos):
    base = {"opcao_pelo_simples": False, "data_opcao_pelo_simples": None,
            "data_exclusao_do_simples": None, "cnae_fiscal_descricao": "Restaurantes e similares"}
    monkeypatch.setattr(cr, "_buscar_cnpj", lambda cnpj: {**base, **campos})


def test_optante_recorta_o_periodo_ao_contrato_e_avisa_do_periodo_anterior(monkeypatch):
    _receita(monkeypatch, opcao_pelo_simples=True, data_opcao_pelo_simples="2019-11-18")
    res = cr.consultar_reclamada(CNPJ, "10/03/2018", "15/03/2024")
    assert res["simples"]["periodo_no_contrato"] == {"inicio": "11/2019", "fim": "03/2024"}
    assert "antes disso" in res["simples"]["aviso"]
    assert res["atividade"] == "Restaurantes e similares" and res["rat_pct"] in (1.0, 2.0, 3.0)


def test_excluida_do_simples_antes_do_contrato_nao_gera_periodo(monkeypatch):
    _receita(monkeypatch, data_opcao_pelo_simples="2010-01-01", data_exclusao_do_simples="2015-12-31")
    res = cr.consultar_reclamada(CNPJ, "01/02/2020", "01/02/2024")
    assert res["ok"] and res["simples"]["periodo_no_contrato"] is None


def test_opcao_e_exclusao_no_mesmo_dia_nao_e_periodo(monkeypatch):
    _receita(monkeypatch, data_opcao_pelo_simples="2007-07-01", data_exclusao_do_simples="2007-07-01")
    assert cr.consultar_reclamada(CNPJ, "01/01/2007", "01/01/2010")["simples"]["periodo_no_contrato"] is None


def test_atividade_sem_correspondencia_fica_vazia(monkeypatch):
    _receita(monkeypatch, cnae_fiscal_descricao="Atividade que não existe na tabela")
    res = cr.consultar_reclamada(CNPJ)
    assert res["ok"] and res["atividade"] is None and res["rat_pct"] is None


def test_falha_da_receita_e_cnpj_invalido_nao_levantam():
    assert cr.consultar_reclamada("123")["ok"] is False
    assert cr.consultar_reclamada(CNPJ)["ok"] is False      # rede desligada nos testes (conftest)


def _payload(**extra):
    return {"processo": {"reclamado": {"nome": "X", "doc_fiscal": {"tipo": "CNPJ", "numero": CNPJ}}},
            "parametros_calculo": {"data_admissao": "10/03/2018", "data_demissao": "15/03/2024"}, **extra}


def test_aplicar_na_previa_preenche_so_quando_a_sentenca_nao_decide(monkeypatch):
    _receita(monkeypatch, opcao_pelo_simples=True, data_opcao_pelo_simples="2019-11-18")
    p = _payload()
    assert cr.aplicar_na_previa(p, "condeno ao pagamento de horas extras")["ok"]
    assert p["empregador_cs"] == {"atividade_economica": "Restaurantes e similares",
                                  "periodos_simples": [{"inicio": "11/2019", "fim": "03/2024"}]}
    # a sentença trata do Simples ou do SAT: ela prevalece, não consulta
    for texto in ("a reclamada é optante do Simples Nacional", "alíquota SAT de 1%"):
        p = _payload()
        assert cr.aplicar_na_previa(p, texto) is None and "empregador_cs" not in p
    # a prévia já traz o campo (IA ou revisor): não sobrescreve
    p = _payload(empregador_cs={"atividade_economica": "Bancos múltiplos, com carteira comercial", "periodos_simples": []})
    assert cr.aplicar_na_previa(p, "") is None
    # reclamada pessoa física
    p = _payload()
    p["processo"]["reclamado"]["doc_fiscal"] = {"tipo": "CPF", "numero": "12345678901"}
    assert cr.aplicar_na_previa(p, "") is None


def test_schema_aceita_empregador_cs_e_endpoint_lista_as_atividades():
    from modules.webapp_v2 import PreviaCalculoV2
    campo = PreviaCalculoV2.model_fields["empregador_cs"]
    modelo = campo.annotation.__args__[0]
    assert modelo(atividade_economica="Restaurantes e similares",
                  periodos_simples=[{"inicio": "11/2019", "fim": "03/2024"}]).periodos_simples[0].fim == "03/2024"
    assert len({i["descricao"] for itens in cr._atividades().values() for i in itens}) > 1400


def test_bot_aplica_empregador_cs_na_tela_regerar_e_confere_no_dom():
    """Ids reais de regerar-inss.xhtml (explorados em 06/12/2026) e verificação
    de cada passo: a atividade só vale com `codigoAtividade` preenchido e o
    período só vale se aparecer na tabela; falha cancela e é denunciada."""
    from pathlib import Path
    src = Path(__file__).resolve().parent.parent.joinpath("modules/playwright_v2.py").read_text(encoding="utf-8")
    i = src.index("def _aplicar_empregador_cs")
    corpo = src[i:src.index("\n    def ", i + 10)]
    for trecho in ("formulario:aliquotaEmpregador:0", "formulario:atividadesEconomicas",
                   "suggestionautoCompleteAtividades:suggest", "formulario:codigoAtividade",
                   "dataInicioSimplesInputDate", "dataTerminoSimplesInputDate",
                   "formulario:cmdIncluirPeriodoSimples", "formulario:confirmarGeracao",
                   "formulario:cancelarGeracao", "🛑 Empregador (CS) NÃO aplicado"):
        assert trecho in corpo, trecho
    assert "self._aplicar_empregador_cs()" in src


def test_fim_do_simples_nao_passa_do_mes_corrente(monkeypatch):
    """O PJE-Calc recusa período do Simples que termina depois do mês corrente."""
    from datetime import date
    import modules.consulta_reclamada as cr
    monkeypatch.setattr(cr, "_buscar_cnpj", lambda c: {
        "opcao_pelo_simples": True, "data_opcao_pelo_simples": "2010-01-01", "cnae_fiscal_descricao": "x"})
    res = cr.consultar_reclamada("07604432000150", "01/06/2016", "01/02/2099")
    assert res["simples"]["periodo_no_contrato"] == {"inicio": "06/2016", "fim": date.today().strftime("%m/%Y")}
