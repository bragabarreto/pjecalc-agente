"""Padrões adotados no silêncio da sentença: a coleta só lê as mensagens do
normalizador e não muda o que ele devolve."""
import copy
import logging
import threading

from learning import padroes_adotados as PA
from tests.test_preferencias import PREVIA

LOG = logging.getLogger("modules.json_normalizer")


def test_coleta_so_o_que_e_silencio_da_sentenca():
    with PA.coletando() as itens:
        LOG.info("Normalizer #80-DR: Súmula 340 NÃO determinada expressamente (sentença silente) — verbas ficam ÚNICAS")
        LOG.warning("Normalizer: comentário de 'X' tinha 900 caracteres — ajustado ao limite de 255")
        LOG.warning("Normalizer: 13º 'DÉCIMO TERCEIRO' período 01/2026→03/2026 sem dezembro e contrato sem dezembro — fallback DESLIGAMENTO (#72)")
        LOG.warning("Normalizer: 13º 'DÉCIMO TERCEIRO' período 01/2026→03/2026 sem dezembro e contrato sem dezembro — fallback DESLIGAMENTO (#72)")
    assert len(itens) == 2
    assert "Súmula 340" in itens[0]["parametro"] and "13º" in itens[1]["parametro"]
    assert not itens[0]["detalhe"].startswith("Normalizer")


def test_nao_muda_o_resultado_e_capta_a_mensagem_real():
    from modules.json_normalizer import _norm_dano_moral_sumula_439_false
    a, b = copy.deepcopy(PREVIA), copy.deepcopy(PREVIA)
    a["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] = True
    b["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] = True
    _norm_dano_moral_sumula_439_false(a)
    with PA.coletando() as itens:
        _norm_dano_moral_sumula_439_false(b)
    assert a == b
    assert len(itens) == 1 and "Súmula 439" in itens[0]["parametro"]


def test_devolve_o_nivel_do_registro_e_ignora_outra_thread():
    antes = LOG.level
    LOG.setLevel(logging.WARNING)
    try:
        with PA.coletando() as itens:
            assert LOG.isEnabledFor(logging.INFO)
            t = threading.Thread(target=lambda: LOG.warning("Normalizer: PA 01/01/2025 GOZADAS sem gozo declarado e concessivo até 01/01/2027"))
            t.start(); t.join()
        assert itens == [] and LOG.level == logging.WARNING and not LOG.handlers
    finally:
        LOG.setLevel(antes)


def test_guarda_por_calculo_e_vazio_nao_apaga(tmp_path, monkeypatch):
    import modules.webapp_v2 as W
    monkeypatch.setattr(W, "_STORE_DIR", tmp_path)
    PA.guardar("s1", [{"parametro": "divisor da verba: não fixado", "detalhe": "verba 'HORAS EXTRAS 50%'"}])
    PA.guardar("s1", [])
    assert PA.linhas("s1") == ["divisor da verba: não fixado — verba 'HORAS EXTRAS 50%'"]
    assert PA.linhas("s2") == []


def test_coleta_esquecida_sai_na_seguinte():
    antes = LOG.level
    PA.inicia()                      # a normalização levantou: ninguém encerrou
    h = PA.inicia()
    assert [x for x in LOG.handlers if isinstance(x, PA._Coletor)] == [h]
    PA.encerra(h)
    assert not [x for x in LOG.handlers if isinstance(x, PA._Coletor)] and LOG.level == antes
