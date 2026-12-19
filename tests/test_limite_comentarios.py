"""Comentários da verba dentro do limite do campo do PJE-Calc (255 caracteres).

verba-calculo.xhtml: textarea `comentarios` com limitarTextArea(this, 255) —
o excedente é cortado no meio da frase. O limite é aplicado na geração da
prévia (prompt + normalizer), na tela e conferido pelo bot.
"""
from pathlib import Path

from modules.json_normalizer import (LIMITE_COMENTARIO_VERBA, limitar_comentario,
                                     normalize_v2_json)

RAIZ = Path(__file__).resolve().parent.parent
LONGO = ("Sentença cap. 7: 'converte-se a obrigação em indenização substitutiva. As reclamadas "
         "deverão pagar ao autor o valor correspondente a 12 meses de salários, considerando a "
         "remuneração real de R$ 2.700,00, com os devidos reflexos em férias mais um terço, décimos "
         "terceiros salários e FGTS acrescido da multa de 40%.' Período: 01/04/2025 a 31/03/2026. "
         "Natureza indenizatória.")


def test_limite_e_o_do_campo_do_pjecalc():
    xhtml = (RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/pages/calculo/verba/verba-calculo.xhtml"
             ).read_text(encoding="latin-1")
    trecho = xhtml[xhtml.index('id="comentarios"'):][:400]
    assert f"limitarTextArea(this, {LIMITE_COMENTARIO_VERBA})" in trecho


def test_limitar_comentario():
    assert limitar_comentario("curto\n  texto ") == "curto texto"
    assert limitar_comentario(None) is None
    out = limitar_comentario(LONGO)
    assert len(LONGO) > 255 and len(out) <= 255
    assert out.endswith("…") and not out[:-1].endswith(" ")
    assert LONGO.startswith(out[:-1])          # só corta o fim, palavra inteira
    assert limitar_comentario(out) == out      # idempotente
    assert len(limitar_comentario("x" * 600)) == 255
    quase = "A" * 230 + ". Bbbb " + "c" * 60
    assert limitar_comentario(quase) == "A" * 230 + "."   # frase inteira quase enche o campo


def test_normalizer_limita_verbas_e_reflexos():
    previa = {"verbas_principais": [{
        "nome_pjecalc": "INDENIZAÇÃO ADICIONAL", "estrategia": "manual",
        "parametros": {"comentarios": LONGO},
        "reflexos": [{"nome": "FGTS", "parametros_override": {"comentarios": LONGO}}],
    }]}
    out = normalize_v2_json(previa)
    v = out["verbas_principais"][0]
    assert len(v["parametros"]["comentarios"]) <= 255
    for r in v.get("reflexos") or []:
        assert len((r.get("parametros_override") or {}).get("comentarios") or "") <= 255
    again = normalize_v2_json(out)
    assert again["verbas_principais"][0]["parametros"]["comentarios"] == v["parametros"]["comentarios"]


def test_limitacao_a_inicial_respeita_o_limite():
    from modules.limitacao_inicial import _comentario
    out = _comentario(LONGO, {"apurado": 9000.0, "inicial": 8636.0, "fator": 0.959556})
    assert out.startswith("LIMITACAO A INICIAL:") and len(out) <= 255


def test_prompt_previa_e_bot_observam_o_limite():
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
    assert "NO MÁXIMO 255 CARACTERES" in SYSTEM_PROMPT_V2_EXTERNAL
    tpl = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    for marca in ("parametros.comentarios=this.value", ".comentarios=this.value||null"):
        linha = next(l for l in tpl.splitlines() if marca in l)
        bloco = tpl[tpl.index(linha) - 300: tpl.index(linha) + len(linha)]
        assert 'maxlength="255"' in bloco
    bot = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    assert 'self._setar_text_se_diferente("comentarios", _com)' in bot
    assert "limitar_comentario(str(p.comentarios))" in bot


# ─── Comentários dos PARÂMETROS DO CÁLCULO: JG + periciais a cargo da União ───

def _previa_uniao(nome_rec="MARIA DA SILVA", com_suc=True):
    hons = [{"tipo_honorario": "PERICIAIS_MEDICO", "tipo_devedor": "RECLAMANTE_ARCADO_PELA_UNIAO",
             "tipo_valor": "INFORMADO", "valor_informado_brl": 1500.0,
             "credor": {"nome": "JOAO PERITO", "doc_fiscal_tipo": "CPF", "doc_fiscal_numero": ""}}]
    if com_suc:
        hons.append({"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMANTE",
                     "tipo_valor": "CALCULADO", "aliquota_pct": 10, "base_para_apuracao": "BRUTO"})
    return {"processo": {"reclamante": {"nome": nome_rec}, "reclamado": {"nome": "EMPRESA X LTDA"}},
            "parametros_calculo": {"justica_gratuita": {"reclamante": True, "reclamado": False},
                                   "comentarios_jg": None},
            "honorarios": hons, "verbas_principais": []}


def test_periciais_pela_uniao_viram_comentario_ao_lado_da_frase_de_jg():
    from modules.json_normalizer import _build_comentarios_jg
    out = normalize_v2_json(_previa_uniao())
    c = out["parametros_calculo"]["comentarios_jg"]
    jg = _build_comentarios_jg("reclamante", "MARIA DA SILVA", "EMPRESA X LTDA")
    assert c.startswith(jg + " Honorários periciais de R$ 1.500,00")   # frase de JG inteira, antes
    assert "a cargo da União" in c and len(c) <= 255
    # o PJE-Calc não tem devedor União: o honorário não vai para a página Honorários
    assert [h["tipo_devedor"] for h in out["honorarios"]] == ["RECLAMANTE"]
    # idempotente: a re-normalização (confirmação/execução) mantém o comentário
    assert normalize_v2_json(out)["parametros_calculo"]["comentarios_jg"] == c


def test_periciais_pela_uniao_sem_frase_de_jg():
    out = normalize_v2_json(_previa_uniao(com_suc=False))
    c = out["parametros_calculo"]["comentarios_jg"]
    assert c.startswith("Honorários periciais de R$ 1.500,00 (perito JOAO PERITO) a cargo da União")
    assert "art. 790-B" in c and len(c) <= 255 and out["honorarios"] == []


def test_frase_de_jg_nunca_e_encurtada_e_a_da_uniao_cabe_no_que_sobra():
    from modules.json_normalizer import _build_comentarios_jg
    nome = "MARIA APARECIDA DOS SANTOS OLIVEIRA DE ALBUQUERQUE CAVALCANTE"
    jg = _build_comentarios_jg("reclamante", nome, "EMPRESA X LTDA")
    c = normalize_v2_json(_previa_uniao(nome_rec=nome))["parametros_calculo"]["comentarios_jg"]
    assert c.startswith(jg) and len(c) <= 255
    assert c[len(jg):].strip().startswith("Honorários periciais") and c.endswith("União.")
    # frase de JG que já enche o campo: fica inteira e nada é acrescentado
    nome = "N" * 150
    jg = _build_comentarios_jg("reclamante", nome, "EMPRESA X LTDA")
    assert normalize_v2_json(_previa_uniao(nome_rec=nome))["parametros_calculo"]["comentarios_jg"] == jg


def test_previa_mostra_o_comentario_que_o_bot_grava():
    tpl = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert 'data-campo="parametros_calculo.comentarios_jg"' in tpl
    assert 'data-campo="parametros_calculo.comentarios"' not in tpl
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
    assert "RECLAMANTE_ARCADO_PELA_UNIAO" in SYSTEM_PROMPT_V2_EXTERNAL
