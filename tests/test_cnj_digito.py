"""O PJE-Calc recusa o cálculo com "Dígito não confere" e nada é gravado —
o bot para na Fase 1 em vez de rodar as fases seguintes no vazio."""
import inspect

from modules import playwright_v2 as pv


def test_digito_verificador_cnj():
    assert pv._cnj_digito_esperado(pv._split_cnj("0001484-16.2026.5.07.0003")) == "16"
    assert pv._cnj_digito_esperado(pv._split_cnj("0000123-45.2024.5.07.0001")) == "38"


def test_fase_processo_para_com_digito_invalido():
    src = inspect.getsource(pv.PlaywrightAutomatorV2.fase_processo)
    assert "_cnj_digito_esperado" in src and "raise NumeroDoProcessoInvalido" in src
    assert src.index("_cnj_digito_esperado") < src.index('self._preencher("numero"')


def test_digito_invalido_interrompe_a_execucao():
    """A sequência de fases engole os erros de cada fase; este tem de passar por ela."""
    src = open(pv.__file__, encoding="utf-8").read()
    assert issubclass(pv.NumeroDoProcessoInvalido, RuntimeError)
    assert "raise NumeroDoProcessoInvalido(" in src
    fase = src[src.index("def _run_fase("):]
    assert fase.index("except NumeroDoProcessoInvalido:") < fase.index("except Exception as e:")


def test_registro_nao_leva_item_de_outro_calculo():
    f = pv._item_de_recentes_para_registro
    proprio = "0000007-55.2026.5.07.0003"
    assert f("4 / 0000007-55.2026.5.07.0003 / FULANO DE TESTE", proprio).startswith("4 / 0000007-55")
    outro = f("2 / 0001234-56.2026.5.07.0003 / BELTRANA DE TAL", proprio)
    assert outro == "2 / (outro cálculo)" and "BELTRANA" not in outro and "0001234" not in outro
    assert f("1 / Processo Não Informado / Reclamante Não Informado", proprio) == "1 / (outro cálculo)"
    src = open(pv.__file__, encoding="utf-8").read()
    assert 'f"  ℹ Recentes items: {all_texts}"' in src
    assert src.count(".text_content() or \"\").strip()[:80]") == 0
