"""Caixa de melhorias, registro 7: a opção de excluir o aviso da multa de 40%
não alcança o FGTS do 13º da projeção do aviso; a prévia avisa que é à mão."""
import copy

from modules.json_normalizer import normalize_v2_json
from tests.test_fgts_fora_das_verbas import _previa, _schema, _verba


def _avisos(previa):
    p = _schema().PreviaCalculoV2.model_validate(normalize_v2_json(copy.deepcopy(previa)))
    return [a for a in p.meta.validacao.avisos if "13º salário da projeção" in a]


def test_avisa_so_quando_ha_exclusao_do_aviso_projecao_e_13():
    d = _previa(_verba("13º SALÁRIO", "01/01/2026", "04/11/2026"), _verba("SALDO DE SALÁRIO", "01/11/2026", "04/11/2026"))
    assert not _avisos(d)                                   # sem excluir o aviso da multa
    d["fgts"]["multa"]["excluir_aviso_da_multa"] = True
    (a,) = _avisos(d)
    assert "À MÃO" in a and "13º SALÁRIO" in a
    e = copy.deepcopy(d)
    e["verbas_principais"] = e["verbas_principais"][1:]     # sem 13º no cálculo
    assert not _avisos(e)
    e = copy.deepcopy(d)
    e["parametros_calculo"]["apuracao_aviso_previo"] = "NAO_APURAR"     # sem aviso a projetar
    assert not _avisos(e)
    e = copy.deepcopy(d)
    e["fgts"]["multa"]["ativa"] = False
    assert not _avisos(e)
