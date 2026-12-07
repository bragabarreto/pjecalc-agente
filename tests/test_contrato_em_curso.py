"""Contrato em curso: prévia sem data de demissão é válida; sem aviso a apurar."""
import importlib

from modules.json_normalizer import normalize_v2_json


def test_sem_demissao_nao_apura_nem_projeta_aviso():
    d = normalize_v2_json({"parametros_calculo": {
        "data_admissao": "01/03/2020", "data_demissao": "", "data_termino_calculo": "30/11/2026",
        "projeta_aviso_indenizado": True, "apuracao_aviso_previo": "APURACAO_CALCULADA"}})
    pc = d["parametros_calculo"]
    assert pc["data_demissao"] is None
    assert pc["projeta_aviso_indenizado"] is False and pc["apuracao_aviso_previo"] == "NAO_APURAR"


def test_com_demissao_nada_muda():
    d = normalize_v2_json({"parametros_calculo": {
        "data_admissao": "01/03/2020", "data_demissao": "10/10/2026", "data_termino_calculo": "09/11/2026",
        "projeta_aviso_indenizado": True, "apuracao_aviso_previo": "APURACAO_CALCULADA"}})
    assert d["parametros_calculo"]["projeta_aviso_indenizado"] is True


def test_esquema_aceita_demissao_ausente_e_prompt_ensina():
    W = importlib.import_module("modules.webapp_v2")
    campo = W.PreviaCalculoV2.model_fields["parametros_calculo"].annotation.model_fields["data_demissao"]
    assert not campo.is_required()
    from modules.extraction_v2 import SYSTEM_PROMPT_V2
    assert "CONTRATO EM CURSO" in SYSTEM_PROMPT_V2 and "NUNCA invente uma data de dispensa" in SYSTEM_PROMPT_V2


def test_gozadas_sem_gozo_com_concessivo_apos_a_dispensa_vira_indenizadas():
    """O PJE-Calc recusa a aba Férias inteira (gozo obrigatório; o sugerido cai
    depois da demissão). Caso fictício 0000123-38, 06/12/2026."""
    from modules.json_normalizer import _norm_ferias_situacao_coerente_com_contrato
    d = {"parametros_calculo": {"data_admissao": "01/03/2021", "data_demissao": "30/06/2024"},
         "ferias": {"periodos": [
             {"periodo_aquisitivo_inicio": "01/03/2022", "periodo_aquisitivo_fim": "28/02/2023",
              "periodo_concessivo_fim": "29/02/2024", "situacao": "GOZADAS", "deferido": False},
             {"periodo_aquisitivo_inicio": "01/03/2023", "periodo_aquisitivo_fim": "29/02/2024",
              "periodo_concessivo_fim": "28/02/2025", "situacao": "GOZADAS", "deferido": False},
             {"periodo_aquisitivo_inicio": "01/03/2023", "periodo_aquisitivo_fim": "29/02/2024",
              "periodo_concessivo_fim": "28/02/2025", "situacao": "GOZADAS", "deferido": False,
              "gozo_1": {"data_inicio": "01/04/2024", "data_fim": "30/04/2024"}}]}}
    _norm_ferias_situacao_coerente_com_contrato(d)
    sit = [p["situacao"] for p in d["ferias"]["periodos"]]
    assert sit == ["GOZADAS", "INDENIZADAS", "GOZADAS"]
    assert d["ferias"]["periodos"][1]["deferido"] is False
