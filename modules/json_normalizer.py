"""Normalização de JSON legacy → schema v2 canônico.

Converte JSONs gerados por versões anteriores do prompt (Projeto Claude
Externo) para o formato canônico definido em ``docs/schema-v2/99-pydantic-models.py``.

Tratamentos cobertos (todos idempotentes — aplicar em JSON já canônico é no-op):

1. FGTS multa ``NAO_APURAR`` → ``ativa=false`` + ``CALCULADA/QUARENTA_POR_CENTO``
2. FGTS multa ``percentual=null`` → ``QUARENTA_POR_CENTO``
3. FGTS ``compor_principal`` bool → SimNao enum (``true``→``"SIM"``, ``false``→``"NAO"``)
4. FGTS ``multa`` bool → FGTSMulta dict (``true``→``{ativa:true,...}``, ``false``→``{ativa:false,...}``)
5. ``recolhimentos_existentes`` legacy (competencia/valor/observacao) → schema canônico
4. Honorários: traduz valores legacy do campo ``tipo`` para o enum ``tipo_honorario``
5. Honorários: traduz ``base_apuracao`` legacy ("BRUTO"/"LIQUIDO") para enum canônico
6. Correção/juros: ``IPCA_E``/``IPCA-E`` → ``IPCAE``
7. Datas ``MM/YYYY`` em ``parametros_calculo.data_inicio_calculo/data_termino_calculo``
   → ``DD/MM/YYYY``
"""
from __future__ import annotations

import calendar
import copy
import re
from typing import Any


# ─── Limite do campo "Comentários" da verba ──────────────────────────────
# verba-calculo.xhtml: <h:inputTextarea id="comentarios" ...
# onchange="limitarTextArea(this, 255)"> — o PJE-Calc corta o que passa de 255
# caracteres, no meio da frase. O texto é ajustado AQUI, antes da prévia, para
# o revisor ver exatamente o que será gravado (o bot só aplica).
LIMITE_COMENTARIO_VERBA = 255


def limitar_comentario(texto: Any, limite: int = LIMITE_COMENTARIO_VERBA) -> Any:
    """Deixa o comentário dentro do limite do campo, sem cortar no meio da palavra.

    Quebras de linha e espaços repetidos viram um espaço. Se ainda passar do
    limite, termina na última frase completa quando ela quase enche o campo
    (85%); senão corta na última palavra e põe reticências, que avisam o
    revisor de que o texto foi encurtado.
    """
    if not isinstance(texto, str):
        return texto
    import re as _re
    t = _re.sub(r"\s+", " ", texto).strip()
    if len(t) <= limite:
        return t
    # fim de frase: ponto/ponto e vírgula seguido de espaço e maiúscula, aspas
    # ou sinal ("cap. 7" e "art. 118" não contam)
    fins = [m.end() for m in _re.finditer(r"[.;!?](?=\s+[A-ZÀ-Ý\"'“‘(⚠])", t[: limite + 1])
            if m.end() <= limite]
    if fins and fins[-1] >= int(limite * 0.85):
        return t[: fins[-1]]
    corte = t[: limite - 1]
    esp = corte.rfind(" ")
    if esp >= int(limite * 0.6):
        corte = corte[:esp]
    return corte.rstrip(" ,;:-—") + "…"


def _norm_limite_comentarios(data: dict[str, Any]) -> dict[str, Any]:
    """Comentários de verbas e reflexos dentro do limite do campo do PJE-Calc."""
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        alvos = [v.get("parametros")]
        alvos += [r.get("parametros_override") for r in v.get("reflexos") or [] if isinstance(r, dict)]
        for p in alvos:
            if not isinstance(p, dict) or not isinstance(p.get("comentarios"), str):
                continue
            novo = limitar_comentario(p["comentarios"])
            if novo != p["comentarios"]:
                if len(p["comentarios"]) > LIMITE_COMENTARIO_VERBA:
                    import logging
                    logging.getLogger(__name__).warning("Normalizer: comentário de '%s' tinha %d caracteres — ajustado ao limite de %d",
                                 v.get("nome_pjecalc"), len(p["comentarios"]), LIMITE_COMENTARIO_VERBA)
                p["comentarios"] = novo or None
    return data


LIMITE_DESCRICAO_MULTA = 60   # multas-indenizacoes.xhtml: descricao maxlength="60"
LIMITE_TERCEIRO_MULTA = 100   # idem: terceiro maxlength="100"


def _norm_multas_indenizacoes(data: dict[str, Any]) -> dict[str, Any]:
    """Página Multas e Indenizações (20/12/2026, 0001097-98).

    - descrição e nome do terceiro dentro do limite do campo (o que passa é
      cortado pelo PJE-Calc sem aviso);
    - honorário com `excluir_multas_da_base`: guarda a alíquota da sentença em
      `aliquota_sentenca_pct` (a `aliquota_pct` é a que vai ao PJE-Calc e é
      reduzida depois da liquidação — modules/honorarios_sem_multa.py);
      desmarcado, a alíquota da sentença volta.
    """
    import logging
    log = logging.getLogger(__name__)
    for m in data.get("multas_indenizacoes") or []:
        if not isinstance(m, dict):
            continue
        for campo, limite in (("descricao", LIMITE_DESCRICAO_MULTA), ("terceiro_nome", LIMITE_TERCEIRO_MULTA)):
            txt = m.get(campo)
            if isinstance(txt, str) and len(" ".join(txt.split())) > limite:
                m[campo] = limitar_comentario(txt, limite)
                log.warning("Normalizer: %s da multa tinha %d caracteres — ajustado ao limite de %d: %r",
                            campo, len(txt), limite, m[campo])
            elif isinstance(txt, str):
                m[campo] = " ".join(txt.split())
    for h in data.get("honorarios") or []:
        if not isinstance(h, dict):
            continue
        ch_aliq = "aliquota_pct" if "aliquota_pct" in h or "percentual" not in h else "percentual"
        if h.get("excluir_multas_da_base"):
            if h.get("aliquota_sentenca_pct") in (None, "") and h.get(ch_aliq) is not None:
                h["aliquota_sentenca_pct"] = h[ch_aliq]
        elif h.get("aliquota_sentenca_pct") not in (None, ""):
            h[ch_aliq] = h["aliquota_sentenca_pct"]
            h["aliquota_sentenca_pct"] = None
    return data


def _norm_fgts_recolhidos_mensais(fgts: dict[str, Any], parametros: dict | None) -> None:
    """Coluna "Recolhido" das Ocorrências do FGTS: competência em MM/AAAA, uma
    linha por mês. O extrato separa o depósito do 13º ("13/AAAA"); o PJE-Calc o
    apura em dezembro. Mês anterior ao início do cálculo (prescrito) não existe
    na página e sai."""
    itens = fgts.get("recolhidos_mensais")
    if not isinstance(itens, list) or not itens:
        return
    import logging
    log = logging.getLogger(__name__)
    pc = parametros or {}
    ini = None
    for ch in ("data_inicio_calculo", "data_admissao"):
        m = re.match(r"^\d{2}/(\d{2})/(\d{4})", str(pc.get(ch) or ""))
        if m:
            ini = max(ini or (0, 0), (int(m[2]), int(m[1])))
    soma: dict[tuple[int, int], float] = {}
    outros = []
    for it in itens:
        if not isinstance(it, dict):
            continue
        c = str(it.get("competencia") or it.get("mes") or "").strip()
        m = re.match(r"^(\d{1,2})/(\d{4})$", c)
        a, b = (m[2], m[1]) if m else (re.match(r"^(\d{4})-(\d{2})", c) or [None, None, None])[1:3]
        v = it.get("valor_brl", it.get("valor"))
        if not a or not 1 <= int(b) <= 13 or not isinstance(v, (int, float)):
            outros.append(it)  # o schema aponta o erro
            continue
        k = (int(a), min(int(b), 12))
        if ini and k < ini:
            log.info("Normalizer: FGTS recolhido em %s é anterior ao início do cálculo — retirado", c)
            continue
        if v:
            soma[k] = soma.get(k, 0.0) + float(v)
    fgts["recolhidos_mensais"] = [
        {"competencia": f"{m:02d}/{a}", "valor_brl": round(v, 2)} for (a, m), v in sorted(soma.items())
    ] + outros


def _norm_fgts(fgts: dict[str, Any], *, parametros: dict | None = None) -> dict[str, Any]:
    # compor_principal: projeto externo gera bool; Pydantic espera "SIM"/"NAO"
    cp = fgts.get("compor_principal")
    if isinstance(cp, bool):
        fgts["compor_principal"] = "SIM" if cp else "NAO"

    # multa: projeto externo gera bool; Pydantic espera objeto FGTSMulta
    multa = fgts.get("multa")
    if isinstance(multa, bool):
        fgts["multa"] = {
            "ativa": multa,
            "tipo_valor": "CALCULADA",
            "percentual": "QUARENTA_POR_CENTO",
        }
        multa = fgts["multa"]

    if isinstance(multa, dict):
        tv = multa.get("tipo_valor")
        if tv == "NAO_APURAR":
            multa["ativa"] = False
            multa["tipo_valor"] = "CALCULADA"
            if not multa.get("percentual"):
                multa["percentual"] = "QUARENTA_POR_CENTO"
        if multa.get("percentual") is None:
            multa["percentual"] = "QUARENTA_POR_CENTO"

    _norm_fgts_recolhidos_mensais(fgts, parametros)
    recs = fgts.get("recolhimentos_existentes")
    if isinstance(recs, list):
        nrecs = []
        for r in recs:
            if not isinstance(r, dict):
                nrecs.append(r)
                continue
            nr = dict(r)
            # competencia (single) → competencia_inicio/fim
            if "competencia" in nr and "competencia_inicio" not in nr:
                nr["competencia_inicio"] = nr.pop("competencia")
                nr.setdefault("competencia_fim", nr["competencia_inicio"])
            # valor → valor_total_depositado_brl
            if "valor" in nr and "valor_total_depositado_brl" not in nr and "valor_depositado_brl" not in nr:
                nr["valor_total_depositado_brl"] = nr.pop("valor")
            # #80-BN (0001972-05): a IA emitia o saldo do EXTRATO como
            # `valor_brl` (campo que o schema tolera via extra='allow' mas
            # NINGUÉM lê) — o total abaixo somava 0 e a migração p/
            # saldos_a_deduzir nunca disparava → dedução do FGTS perdida.
            if nr.get("valor_brl") and not nr.get("valor_total_depositado_brl"):
                nr["valor_total_depositado_brl"] = nr.pop("valor_brl")
            # observacao → descricao
            if "observacao" in nr and "descricao" not in nr:
                nr["descricao"] = nr.pop("observacao")
            nr.setdefault("tipo", "DEPOSITO_REGULAR")
            nrecs.append(nr)
        fgts["recolhimentos_existentes"] = nrecs

    # Saldo a deduzir: se o JSON tem recolhimentos mas não tem saldos_a_deduzir,
    # auto-gerar a partir do total dos recolhimentos.
    # Usuário documentou (12/05/2026): a verba Expresso "VALOR PAGO" estava
    # representando incorretamente o saldo FGTS depositado. A forma certa é
    # preencher a seção "Saldo e/ou Saque" da página FGTS.
    saldos = fgts.get("saldos_a_deduzir")
    if not saldos and fgts.get("recolhimentos_existentes"):
        total = sum(
            r.get("valor_total_depositado_brl", 0) or 0
            for r in fgts["recolhimentos_existentes"]
            if isinstance(r, dict)
        )
        if total > 0:
            # Data: preferir a data_referencia do próprio extrato (#80-BN),
            # depois data_demissao, senão hoje.
            data_extrato = None
            for r in fgts["recolhimentos_existentes"]:
                if isinstance(r, dict) and r.get("data_referencia"):
                    data_extrato = r["data_referencia"]
                    break
            if not data_extrato and parametros and isinstance(parametros, dict):
                data_extrato = parametros.get("data_demissao")
            if not data_extrato:
                from datetime import date as _date
                data_extrato = _date.today().strftime("%d/%m/%Y")
            fgts["saldos_a_deduzir"] = [{"data": data_extrato, "valor_brl": round(total, 2)}]
            fgts["deduzir_do_fgts"] = True
            fgts["recolhimentos_existentes"] = []
    elif saldos and fgts.get("recolhimentos_existentes"):
        # A automação só lança "Saldo e/ou Saque". Recolhimentos de mesmo total
        # são o mesmo depósito (inclusive prévias antigas, que guardavam a lista
        # depois da conversão): fica só o saldo. Total diferente = a prévia fica
        # INCOMPLETA (schema `_verifica_recolhimentos_fgts`), nunca em silêncio.
        def _soma(itens, chave):
            return sum(float(i.get(chave) or 0) for i in itens if isinstance(i, dict))
        if abs(_soma(fgts["recolhimentos_existentes"], "valor_total_depositado_brl")
               - _soma(saldos, "valor_brl")) < 0.01:
            fgts["recolhimentos_existentes"] = []
    # Saldo lançado sem dedução só tem efeito quando a Base da Multa o usa
    # ("Saldo e/ou Saque", "Devido (+) Saldo", "Devido (-) Saldo"). Fora disso
    # o saldo seria inócuo: mantém-se o comportamento de sempre (deduzir).
    if fgts.get("saldos_a_deduzir") and not fgts.get("deduzir_do_fgts") \
            and "SALDO" not in str(fgts.get("incidencia") or "").upper() \
            and "DEPOSITADO" not in str(fgts.get("incidencia") or "").upper():
        fgts["deduzir_do_fgts"] = True
    return fgts


# PJE-Calc TipoHonorarioEnum (descoberto via javap em pjecalc-negocio-2.14.0.jar):
#   ADVOCATICIOS, ASSISTENCIAIS, CONTRATUAIS, PERICIAIS_CONTADOR,
#   PERICIAIS_DOCUMENTOSCOPIO, PERICIAIS_ENGENHEIRO, PERICIAIS_INTERPRETE,
#   PERICIAIS_MEDICO, PERICIAIS_OUTROS, SUCUMBENCIAIS, LEILOEIRO
# Mapeamos valores legacy do agente externo para o nome canônico do PJE-Calc.
_TIPO_HONORARIO_MAP = {
    # Sucumbenciais
    "SUCUMBENCIAIS": "SUCUMBENCIAIS",
    "SUCUMBENCIAL": "SUCUMBENCIAIS",
    "ADVOCATICIO_SUCUMBENCIAL": "SUCUMBENCIAIS",
    "ADVOCATICIOS_SUCUMBENCIAIS": "SUCUMBENCIAIS",
    # Contratuais
    "CONTRATUAIS": "CONTRATUAIS",
    "CONTRATUAL": "CONTRATUAIS",
    "ADVOCATICIO_CONTRATUAIS": "CONTRATUAIS",
    "ADVOCATICIOS_CONTRATUAIS": "CONTRATUAIS",
    # Advocatícios genéricos
    "ADVOCATICIOS": "ADVOCATICIOS",
    "ADVOCATICIO": "ADVOCATICIOS",
    # Periciais
    "PERICIAIS": "PERICIAIS_OUTROS",
    "PERICIAL": "PERICIAIS_OUTROS",
    "PERICIAIS_OUTROS": "PERICIAIS_OUTROS",
    "PERICIAIS_CONTADOR": "PERICIAIS_CONTADOR",
    "PERICIAIS_MEDICO": "PERICIAIS_MEDICO",
    "PERICIAIS_ENGENHEIRO": "PERICIAIS_ENGENHEIRO",
    "PERICIAIS_INTERPRETE": "PERICIAIS_INTERPRETE",
    "PERICIAIS_DOCUMENTOSCOPIO": "PERICIAIS_DOCUMENTOSCOPIO",
    # Outros
    "ASSISTENCIAIS": "ASSISTENCIAIS",
    "LEILOEIRO": "LEILOEIRO",
}

# PJE-Calc BaseParaApuracaoDeHonorarioEnum (extraído via javap):
#   BRUTO, BRUTO_MENOS_CONTRIBUICAO_SOCIAL,
#   BRUTO_MENOS_CONTRIBUICAO_SOCIAL_MENOS_PREVIDENCIA_PRIVADA,
#   VERBAS_QUE_NAO_COMPOE_O_PRINCIPAL.
# Nota: BRUTO_DEVIDO_AO_RECLAMANTE é para Custas, NÃO para Honorários.
_BASE_APURACAO_MAP = {
    "BRUTO": "BRUTO",
    "BRUTO_DEVIDO_AO_RECLAMANTE": "BRUTO",  # legacy alias
    "LIQUIDO": "BRUTO_MENOS_CONTRIBUICAO_SOCIAL",
    "LIQUIDO_DEVIDO_AO_RECLAMANTE": "BRUTO_MENOS_CONTRIBUICAO_SOCIAL",
    "BRUTO_MENOS_CS": "BRUTO_MENOS_CONTRIBUICAO_SOCIAL",
    "BRUTO_MENOS_CS_MENOS_PP": "BRUTO_MENOS_CONTRIBUICAO_SOCIAL_MENOS_PREVIDENCIA_PRIVADA",
}


def _norm_honorario(h: dict[str, Any], *, processo: dict | None = None) -> dict[str, Any]:
    # Normalizar tipo_honorario/tipo para enum canônico do PJE-Calc
    # (independe de se veio com alias "tipo" ou explicito "tipo_honorario").
    for key in ("tipo_honorario", "tipo"):
        if key in h:
            val = h[key]
            if isinstance(val, str) and val in _TIPO_HONORARIO_MAP:
                h[key] = _TIPO_HONORARIO_MAP[val]
    for key in ("base_para_apuracao", "base_apuracao"):
        if key in h:
            val = h[key]
            if isinstance(val, str) and val in _BASE_APURACAO_MAP:
                h[key] = _BASE_APURACAO_MAP[val]

    # Auto-credor: PJE-Calc exige nome+doc do credor obrigatório.
    # Se ausente, gerar a partir do oposto do devedor:
    #   devedor=RECLAMADO → credor = reclamante
    #   devedor=RECLAMANTE → credor = reclamado
    if not h.get("credor") and processo:
        devedor = h.get("tipo_devedor") or h.get("devedor")
        if devedor == "RECLAMADO":
            parte = processo.get("reclamante", {})
        elif devedor in ("RECLAMANTE", "RECLAMANTE_ARCADO_PELA_UNIAO"):
            parte = processo.get("reclamado", {})
        else:
            parte = None
        if parte and parte.get("nome"):
            df = parte.get("doc_fiscal") or {}
            h["credor"] = {
                "nome": parte["nome"],
                "doc_fiscal_tipo": df.get("tipo", "CPF"),
                "doc_fiscal_numero": df.get("numero", ""),
            }

    # base_para_apuracao OBRIGATÓRIA p/ honorário CALCULADO (ONASSES 0000495-10,
    # 18/06/2026): sem ela o PJE-Calc rejeita o save ("Campo obrigatório: Base
    # para Apuração") e o honorário não é registrado. A IA frequentemente omite.
    # Default BRUTO (valor bruto da condenação — base padrão dos sucumbenciais
    # "...% sobre o valor da condenação"). Fidelidade prévia↔automação: o
    # normalizer corrige ANTES da prévia, espelhando o que o bot aplica.
    _tv = str(h.get("tipo_valor") or "CALCULADO").upper()
    if "CALCULAD" in _tv and not (h.get("base_para_apuracao") or h.get("base_apuracao")):
        h["base_para_apuracao"] = "BRUTO"

    # #80-BZ-2 (0000042-58, 27/07/2026): honorário INFORMADO com PLACEHOLDER
    # 0,01 — a IA emitia 0.01 quando a sentença fixa % sobre base que o
    # PJE-Calc não computa ("valor dos pedidos improcedentes, a apurar em
    # liquidação") e o bot gravava R$ 0,01 no cálculo (ERRADO). Regra: valor
    # de honorário INFORMADO é o valor REAL ou NADA — placeholder vira None
    # (a prévia mostra o campo vazio p/ o calculista informar; o bot recusa
    # criar honorário INFORMADO sem valor).
    if "INFORMAD" in _tv:
        try:
            _vi = float(h.get("valor_informado_brl") or 0)
        except Exception:
            _vi = 0.0
        if 0 < _vi <= 0.01:
            h["valor_informado_brl"] = None
            _com = str(h.get("comentarios") or "")
            if "VALOR A INFORMAR" not in _com.upper():
                h["comentarios"] = ("⚠ VALOR A INFORMAR NA PRÉVIA (sentença não "
                                    "fixa valor apurável pelo PJE-Calc). " + _com).strip()
    return h


def _norm_correcao(c: dict[str, Any]) -> dict[str, Any]:
    idx = c.get("indice_trabalhista")
    if isinstance(idx, str) and idx in ("IPCA_E", "IPCA-E"):
        c["indice_trabalhista"] = "IPCAE"
    return c


def _norm_correcao_caso_a_vs_b(data: dict[str, Any]) -> None:
    """Salvaguarda contra confusão da IA entre Caso A (cálculo TODO pós-Lei
    14.905) e Caso B (cálculo CRUZA 30/08/2024).

    Bug histórico (proc. 0000533-22.2026 02/06/2026): IA emitiu Caso A (sem combinações,
    IPCA + TAXA_LEGAL) para cálculo com data_inicio_calculo=14/04/2021
    (anterior a 30/08/2024) e data_ajuizamento=14/04/2026. Resultado: para
    o período 14/04/2021–29/08/2024 (~3 anos) o PJE-Calc aplicava IPCA +
    TAXA_LEGAL (regime Lei 14.905) quando o correto era IPCAE + SELIC
    (modelo TST E-ED-RR-20407 pré-Lei 14.905).

    Regra (per prompt e jurisprudência):
    - **Caso A** requer AMBAS data_inicio_calculo >= 30/08/2024
      E data_ajuizamento >= 30/08/2024.
    - **Caso B** = cálculo CRUZA 30/08/2024 (data_inicio_calculo
      < 30/08/2024 <= data_termino_calculo). Exige combinacao com
      indice_combinado=IPCA + data_inicio_combinacao=30/08/2024 +
      juros_combinacoes apropriadas.

    Esta função detecta cálculos que cruzam a data-corte e ajusta a config
    para Caso B se IA emitiu Caso A.
    """
    from datetime import datetime as _dt
    cjm = data.get("correcao_juros_multa")
    pc = data.get("parametros_calculo")
    if not isinstance(cjm, dict) or not isinstance(pc, dict):
        return
    ini_str = pc.get("data_inicio_calculo")
    fim_str = pc.get("data_termino_calculo") or pc.get("data_demissao")
    if not (isinstance(ini_str, str) and isinstance(fim_str, str)):
        return
    try:
        ini = _dt.strptime(ini_str, "%d/%m/%Y")
        fim = _dt.strptime(fim_str, "%d/%m/%Y")
    except Exception:
        return
    corte = _dt(2024, 8, 30)
    aju_str = pc.get("data_ajuizamento")
    aju = None
    if isinstance(aju_str, str):
        try:
            aju = _dt.strptime(aju_str, "%d/%m/%Y")
        except Exception:
            aju = None

    # ── 1) CORREÇÃO — combinação IPCA a partir de 30/08/2024 quando o
    # cálculo CRUZA a data-corte (Lei 14.905). Bug proc. 0000533-22.2026 02/06/2026.
    cruza_corte = ini < corte <= fim
    if cruza_corte and not bool(cjm.get("combinar_outro_indice")):
        cjm["indice_trabalhista"] = "IPCAE"
        cjm["combinar_outro_indice"] = True
        cjm["indice_combinado"] = "IPCA"
        cjm["data_inicio_combinacao"] = "30/08/2024"

    # ── 2) JUROS — modelo TST E-ED-RR-20407 (validado contra sentença proc. 0000183-68.2025
    # 0000183-68, 10/06/2026): a FASE 1 (pré-judicial) usa juros do art. 39
    # caput da Lei 8.177/91 = TRD_SIMPLES; a TAXA_LEGAL entra como COMBINAÇÃO
    # a partir do AJUIZAMENTO (ou SELIC→TAXA_LEGAL se ajuizamento pré-corte).
    #
    # Bug histórico proc. 0000183-68.2025 (10/06/2026): regra anterior (commit 587f862) emitia
    # juros=TAXA_LEGAL SEM combinações quando ajuizamento >= 30/08/2024 —
    # aplicava taxa legal DESDE O VENCIMENTO de cada verba (fase pré-judicial),
    # quando o devido era TRD (≈0) até o ajuizamento. Usuário corrigia à mão.
    #
    # Nota sobre 587f862: aquele fix evitava o PJE-Calc auto-converter para
    # SEM_JUROS a combinação TAXA_LEGAL@ajuizamento REDUNDANTE com fase 1
    # TAXA_LEGAL. Com fase 1 = TRD_SIMPLES a combinação NÃO é redundante e
    # persiste corretamente (comprovado no PJC proc. 0000183-68.2025: <juros>TRD_SIMPLES</juros>
    # + combinarOutroJuros TAXA_LEGAL@11/02/2025).
    #
    # Salvaguarda conservadora: só corrige quando a IA emitiu o padrão antigo
    # (juros=TAXA_LEGAL na fase 1). Outras tabelas (sentenças explícitas,
    # JUROS_PADRAO, SEM_JUROS...) são preservadas.
    if aju is not None and cjm.get("juros") == "TAXA_LEGAL":
        cjm["juros"] = "TRD_SIMPLES"
        cjm["aplicar_juros_fase_pre_judicial"] = True
        if aju >= corte:
            cjm["juros_combinacoes"] = [{
                "data_inicio": aju_str,
                "tabela": "TAXA_LEGAL",
                "descricao": f"Do ajuizamento ({aju_str}) — Lei 14.905/2024 (CC art. 406 §): IPCA + SELIC-IPCA",
            }]
        else:
            cjm["juros_combinacoes"] = [
                {
                    "data_inicio": aju_str,
                    "tabela": "SELIC",
                    "descricao": f"Fase 2 — ajuizamento ({aju_str}) até 29/08/2024 (SELIC engloba correção e juros)",
                },
                {
                    "data_inicio": "30/08/2024",
                    "tabela": "TAXA_LEGAL",
                    "descricao": "Fase 3 — Lei 14.905/2024 (CC art. 406 §) — IPCA + SELIC-IPCA a partir de 30/08/2024",
                },
            ]


_CORTE_EC_113 = "09/12/2021"
_RE_CONDENACAO_FAZENDA = re.compile(r"condena[çc][ãa]o\s+impost[ao]\s+[àa]\s+fazenda\s+p[úu]blica", re.I)
_RE_REGIME_GERAL = re.compile(r"14\.905|20407|ADCs?'?s?\s*(?:n[ºo°.s]*\s*)*58", re.I)


def _sentenca_manda_regime_da_fazenda(texto: str) -> bool:
    """Bloco de juros da Fazenda Pública na sentença, sem o bloco do regime geral.

    Com os dois blocos (devedor principal privado e ente público subsidiário) a
    leitura é da extração: vale o regime do devedor principal (OJ 382 SDI-1).
    """
    for m in _RE_CONDENACAO_FAZENDA.finditer(texto):
        if re.search(r"\bn[ãa]o\b[^.;]{0,40}$", texto[max(0, m.start() - 60):m.start()], re.I):
            continue
        if re.search(r"113/2021", texto[m.end():m.end() + 1500]):
            return not _RE_REGIME_GERAL.search(texto)
    return False


def _norm_correcao_fazenda_publica(data: dict[str, Any], sentenca_texto: str | None = None) -> bool:
    """Condenação da Fazenda Pública: monta as fases da EC 113/2021 (22/12/2026).

    Devolve True quando o regime é o da Fazenda (o Caso A/B, que é do regime
    geral — Tema 1191 ressalva "as dívidas da Fazenda Pública" —, não se aplica).

      até 08/12/2021: IPCA-E + juros da poupança desde o ajuizamento (Tema 810);
      de 09/12/2021 em diante: só a SELIC, desde o vencimento da parcela.

    A SELIC entra como tabela de JUROS, com "Sem Correção" no índice, para não
    somar as duas (Tema 1191, parte final do item I) e não entrar na base do IR.
    Roda uma vez: depois vale o que o revisor deixar na prévia.
    """
    from datetime import datetime as _dt
    cjm = data.get("correcao_juros_multa")
    regime = cjm.get("regime_fazenda_publica") if isinstance(cjm, dict) else None
    if not regime and sentenca_texto and _sentenca_manda_regime_da_fazenda(sentenca_texto):
        cjm = data["correcao_juros_multa"] = cjm if isinstance(cjm, dict) else {}
        regime = "EC_113"
    if regime != "EC_113":
        return bool(regime)

    pc = data.get("parametros_calculo") or {}

    def _data(chave: str):
        try:
            return _dt.strptime(str(pc.get(chave) or ""), "%d/%m/%Y")
        except ValueError:
            return None

    corte = _dt.strptime(_CORTE_EC_113, "%d/%m/%Y")
    ini, aju = _data("data_inicio_calculo") or _data("data_admissao"), _data("data_ajuizamento")
    cjm["indices_adicionais"] = []
    cjm["aplicar_juros_fase_pre_judicial"] = True
    cjm["base_juros_verbas"] = cjm.get("base_juros_verbas") or "VERBAS"
    if ini is not None and ini >= corte:
        cjm.update(indice_trabalhista="SEM_CORRECAO", combinar_outro_indice=False,
                   indice_combinado=None, data_inicio_combinacao=None,
                   juros="SELIC", juros_combinacoes=[])
    else:
        fases = [{"data_inicio": _CORTE_EC_113, "tabela": "SELIC",
                  "descricao": "EC 113/2021, art. 3º — SELIC, uma única vez"}]
        if aju is not None and aju < corte:
            fases.insert(0, {"data_inicio": pc["data_ajuizamento"], "tabela": "FAZENDA_PUBLICA",
                             "descricao": "Do ajuizamento a 08/12/2021 — juros da poupança (Tema 810)"})
        cjm.update(indice_trabalhista="IPCAE", combinar_outro_indice=True,
                   indice_combinado="SEM_CORRECAO", data_inicio_combinacao=_CORTE_EC_113,
                   juros="SEM_JUROS", juros_combinacoes=fases)
    cjm["regime_fazenda_publica"] = "EC_113_APLICADO"
    return True


def _norm_selic_sem_outro_indice(data: dict[str, Any]) -> None:
    """Regime geral, ação ajuizada antes de 30/08/2024: SELIC não soma com IPCA-E.

    INVARIANTE PERMANENTE — NÃO REVERTER. Tema 1191 do STF, item I: a SELIC "não
    pode ser cumulada com a aplicação de outros índices de atualização monetária,
    cumulação que representaria bis in idem". A configuração antiga (IPCA-E até
    29/08/2024 + SELIC desde o ajuizamento) somava os dois — medido no PJE-Calc
    2.16.0 em 22/12/2026: R$ 3.575,94 em vez de R$ 3.365,55.

    Entra "Sem Correção" do ajuizamento a 29/08/2024 e o IPCA volta em 30/08/2024.
    Só age na configuração padrão do modelo TST; outras ficam como estão.
    """
    cjm = data.get("correcao_juros_multa")
    if not isinstance(cjm, dict) or cjm.get("regime_fazenda_publica") or cjm.get("indices_adicionais"):
        return
    fases = [f for f in cjm.get("juros_combinacoes") or [] if isinstance(f, dict)]
    aju = (data.get("parametros_calculo") or {}).get("data_ajuizamento")
    if [f.get("data_inicio") for f in fases] != [aju, "30/08/2024"] or fases[1].get("tabela") != "TAXA_LEGAL" \
            or fases[0].get("tabela") not in ("SELIC", "SELIC_FAZENDA", "SELIC_BACEN"):
        return
    segundo = cjm.get("indice_combinado") if cjm.get("combinar_outro_indice") else None
    if cjm.get("indice_trabalhista") != "IPCAE" or segundo not in (None, "IPCA"):
        return
    cjm.update(combinar_outro_indice=True, indice_combinado="SEM_CORRECAO", data_inicio_combinacao=aju,
               indices_adicionais=[{"data_inicio": "30/08/2024", "indice": "IPCA"}])


_RE_HON_SOBRE_IMPROCEDENTES = re.compile(
    r"sobre\b[^.;]{0,160}\b(?:pedidos?|pretens(?:[ãa]o|[õo]es)|pleitos?|parcelas?|verbas?|t[íi]tulos?)\b[^.;]{0,80}"
    r"(?:improcedent|indeferid|rejeitad|sucumb)"
    r"|sobre\s+(?:o\s+)?valor\s+(?:atualizado\s+|corrigido\s+)?(?:da|atribu[íi]do\s+[àa])\s+causa", re.I)


def _sentenca_manda_honorario_sobre_improcedentes(texto: str) -> bool:
    """A passagem tem de falar de honorários (e não de custas) logo antes, sem negação."""
    for m in _RE_HON_SOBRE_IMPROCEDENTES.finditer(texto):
        if re.search(r"\b(?:n[ãa]o|descabe\w*|indevid\w*|afasta\w*|vedad\w*)\b[^.;,]{0,80}$",
                     texto[max(0, m.start() - 100):m.start()], re.I):
            continue
        rubricas = re.findall(r"honor[áa]ri|sucumb[êe]nc|custas", texto[max(0, m.start() - 500):m.start()], re.I)
        if rubricas and rubricas[-1].lower() != "custas":
            return True
    return False


def _norm_honorarios_sobre_improcedentes(data: dict[str, Any], sentenca_texto: str | None = None) -> None:
    """Honorário do reclamante sobre os pedidos improcedentes (22/12/2026).

    REGRA DO USUÁRIO: só se aplica se a SENTENÇA determinar. O padrão da casa é a
    base única (valor da condenação) para as duas partes. Se a extração trouxe a
    base e o texto da sentença não a menciona num trecho de honorários, volta-se
    ao padrão.

    O PJE-Calc não calcula essa base: o honorário é INFORMADO, com alíquota ×
    soma dos valores da petição inicial, vencimento no ajuizamento e a MESMA
    atualização do crédito trabalhista (regra do usuário, 23/12/2026): índice
    trabalhista e juros do cálculo — na fase da SELIC, ela está nos juros. Valor já preenchido — inclusive na revisão — fica.
    """
    causa = (data.get("processo") or {}).get("valor_da_causa_brl")
    aju = (data.get("parametros_calculo") or {}).get("data_ajuizamento")
    for h in data.get("honorarios") or []:
        if not isinstance(h, dict) or (h.get("tipo_devedor") or h.get("devedor")) != "RECLAMANTE":
            continue
        if (h.get("base_para_apuracao") or h.get("base_apuracao")) == "SOBRE_O_VALOR_DA_CAUSA":
            h.pop("base_apuracao", None)
            h["base_para_apuracao"] = None
            h["pedidos_improcedentes"] = [{"pedido": "VALOR DA CAUSA", "valor_brl": causa}]
        pedidos = [p for p in h.get("pedidos_improcedentes") or [] if isinstance(p, dict)]
        if not pedidos:
            continue
        # Já convertido antes e agora CALCULADO: decisão da revisão — respeitar.
        revisto = h.get("tipo_valor") == "CALCULADO" and h.get("correcao_monetaria")
        aliquota = h.get("aliquota_sentenca_pct") or h.get("aliquota_pct") or h.get("percentual")
        if revisto:
            h["pedidos_improcedentes"] = []
            h["base_para_apuracao"] = h.get("base_para_apuracao") or "BRUTO"
            continue
        if sentenca_texto and not _sentenca_manda_honorario_sobre_improcedentes(sentenca_texto):
            h["pedidos_improcedentes"] = []
            if aliquota:
                h.update(tipo_valor="CALCULADO", base_para_apuracao="BRUTO", valor_informado_brl=None)
            import logging
            logging.getLogger(__name__).warning(
                "Normalizer: honorário do reclamante sobre improcedentes sem determinação na sentença — base única")
            continue
        h.update(tipo_valor="INFORMADO", base_para_apuracao=None)
        if not h.get("valor_informado_brl") and aliquota and all(p.get("valor_brl") for p in pedidos):
            fator = float(aliquota) / (100 if float(aliquota) >= 1 else 1)
            h["valor_informado_brl"] = round(fator * sum(float(p["valor_brl"]) for p in pedidos), 2)
        if h.get("aplicar_juros") is None:
            h["aplicar_juros"] = True
        if not h.get("data_vencimento"):
            h["data_vencimento"] = aju
        if not h.get("correcao_monetaria"):
            h["correcao_monetaria"] = "UTILIZAR_INDICE_TRABALHISTA"


def _norm_multa_467_como_reflexo(data: dict[str, Any]) -> None:
    """Salvaguarda: MULTA DO ART. 467 emitida como VERBA PRINCIPAL autônoma.

    INVARIANTE PERMANENTE — NÃO REVERTER.

    Bug histórico (proc. 0000447-51, 11/06/2026): IA emitiu MULTA 467 como
    verba principal (expresso_alvo=MULTA DO ARTIGO 477 + multiplicador 0.5).
    O Expresso não cria 2ª verba do mesmo alvo; os reflexos candidatos
    "MULTA DO ARTIGO 467 DA CLT SOBRE X" ficaram todos ativo=false e a multa
    FALTOU na liquidação (e, se criada, valeria 50% de 1 salário — errado).

    Correção: remover a verba autônoma e convertê-la em reflexos
    checkbox_painel sobre as verbas rescisórias estritas + multa_artigo_467
    no FGTS (multa 40% na base, padrão da jurisprudência).
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return

    def _eh_467(v: dict) -> bool:
        blob = " ".join(
            str(v.get(k) or "")
            for k in ("nome_pjecalc", "nome_sentenca", "expresso_alvo")
        ).upper()
        return "467" in blob

    autonomas_467 = [v for v in verbas if isinstance(v, dict) and _eh_467(v)]
    if not autonomas_467:
        return

    # Verbas-alvo dos reflexos: rescisórias estritas (excluir multas,
    # indenizações, deduções e a própria 467/477).
    _EXCLUIR = ("MULTA", "INDENIZA", "DANO", "VALOR PAGO", "DEVOLU",
                "SEGURO", "FGTS", "HONORÁRIO", "HONORARIO")
    restantes = [v for v in verbas if isinstance(v, dict) and not _eh_467(v)]
    n_reflexos = 0
    for v in restantes:
        nome = str(v.get("nome_pjecalc") or v.get("expresso_alvo") or "").strip()
        if not nome or any(t in nome.upper() for t in _EXCLUIR):
            continue
        reflexos = v.setdefault("reflexos", [])
        if not isinstance(reflexos, list):
            continue
        alvo = f"MULTA DO ARTIGO 467 DA CLT SOBRE {nome}"
        if any(
            isinstance(r, dict) and (r.get("expresso_reflex_alvo") or "").upper() == alvo.upper()
            for r in reflexos
        ):
            continue
        reflexos.append({
            "id": f"r-{v.get('id') or nome[:8]}-467",
            "nome": f"Multa do Art. 467 sobre {nome}",
            "estrategia_reflexa": "checkbox_painel",
            "expresso_reflex_alvo": alvo,
            "parametros_override": None,
            "ocorrencias_override": None,
        })
        n_reflexos += 1

    # FGTS: multa 467 sobre a multa de 40% (base padrão)
    fgts = data.get("fgts")
    if isinstance(fgts, dict):
        fgts["multa_artigo_467"] = True

    # Remover as verbas autônomas 467
    data["verbas_principais"] = restantes
    import logging
    logging.getLogger(__name__).warning(
        "Normalizer: MULTA 467 emitida como verba autônoma — convertida em "
        "%d reflexo(s) checkbox_painel + fgts.multa_artigo_467=true "
        "(invariante proc. 0000447-51.2026 11/06/2026)",
        n_reflexos,
    )


def _norm_rsr_comissionista_como_reflexo(data: dict[str, Any]) -> None:
    """Integração de comissões: o repouso é REFLEXO da integração, não verba.

    INVARIANTE PERMANENTE — NÃO REVERTER (regra do usuário, 20/12/2026).

    0001534-42: a prévia trazia `COMISSÃO - INTEGRAÇÃO` (não compõe o
    principal, reflexos em 13º e férias) E a verba autônoma `REPOUSO SEMANAL
    REMUNERADO (COMISSIONISTA)` com reflexos próprios em 13º, férias e aviso —
    reflexo sobre reflexo, R$ 1.768,21 a maior no PJC.

    Quando há verba de integração de comissões (alvo Expresso COMISSÃO/GORJETA)
    sobre o MESMO histórico da verba de repouso do comissionista, a verba de
    repouso é retirada (com os reflexos dela) e o repouso passa a ser um
    reflexo `checkbox_painel` da integração. Sem verba de integração nada é
    tocado: a condenação pode ser só o repouso (Súmula 27 do TST), caso em que
    a verba autônoma é a forma adequada.
    """
    import logging
    import unicodedata as _ud

    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return

    def _n(txt) -> str:
        t = _ud.normalize("NFD", str(txt or "").upper())
        return " ".join("".join(c for c in t if _ud.category(c) != "Mn").split())

    def _hist(v: dict) -> str:
        fc = (v.get("parametros") or {}).get("formula_calculado") or {}
        return _n((fc.get("base_calculo") or {}).get("historico_nome"))

    def _eh_rsr_comissionista(v: dict) -> bool:
        return "REPOUSO SEMANAL REMUNERADO (COMISSIONISTA)" in (
            _n(v.get("expresso_alvo")) + " | " + _n(v.get("nome_pjecalc")))

    def _eh_integracao(v: dict) -> bool:
        return _n(v.get("expresso_alvo")) in ("COMISSAO", "GORJETA") and not _eh_rsr_comissionista(v)

    integracoes = [v for v in verbas if isinstance(v, dict) and _eh_integracao(v)]
    if not integracoes:
        return
    retirar = []
    for r in [v for v in verbas if isinstance(v, dict) and _eh_rsr_comissionista(v)]:
        hr = _hist(r)
        cands = [c for c in integracoes if _hist(c) and _hist(c) == hr]
        if not cands and not hr and len(integracoes) == 1:
            cands = integracoes
        if len(cands) != 1:
            continue  # sem integração do mesmo histórico (ou ambígua): não mexe
        c = cands[0]
        nome_c = str(c.get("nome_pjecalc") or c.get("expresso_alvo") or "").strip()
        reflexos = c.get("reflexos")
        if not isinstance(reflexos, list):
            reflexos = c["reflexos"] = []
        ja = any(isinstance(x, dict) and "REPOUSO" in _n(
            str(x.get("expresso_reflex_alvo") or "") + " " + str(x.get("nome") or "")) for x in reflexos)
        if not ja:
            reflexos.insert(0, {
                "id": f"r-{c.get('id') or 'com'}-rsr",
                "nome": f"Repouso Semanal Remunerado sobre {nome_c}",
                "estrategia_reflexa": "checkbox_painel",
                "expresso_reflex_alvo": f"REPOUSO SEMANAL REMUNERADO SOBRE {nome_c}",
                "parametros_override": None,
                "ocorrencias_override": None,
            })
        retirar.append(r)
        logging.getLogger(__name__).warning(
            "Normalizer: verba autônoma '%s' (com %d reflexo(s)) retirada — o repouso passa a "
            "reflexo de '%s' (integração de comissões; regra de 20/12/2026)",
            r.get("nome_pjecalc"), len(r.get("reflexos") or []), nome_c)
    if retirar:
        data["verbas_principais"] = [v for v in verbas if not any(v is r for r in retirar)]


def _norm_fgts_por_fora(data: dict[str, Any]) -> None:
    """Salário por fora (#69 — caso proc. 0000566-12.2026): a condenação de FGTS recai SÓ sobre
    a parcela extrafolha; o FGTS do salário registrado já foi depositado e está
    FORA da lide. Quando há histórico cujo nome indica 'por fora'/'extrafolha',
    força a incidência FGTS APENAS nele:
    - histórico por fora → incidencias.fgts = True;
    - demais históricos salariais (registrado / última remuneração / total) →
      incidencias.fgts = False.

    Safeguard determinístico: a IA frequentemente inverte (registrado=true,
    por fora=false) → FGTS sobre 5.275 (já pago) em vez de sobre 1.800. Só atua
    quando o padrão 'por fora' é detectado (presença do histórico). NÃO mexe em
    incidencias.cs_inss (INSS sobre a diferença é devido normalmente).
    """
    hist = data.get("historico_salarial")
    if not isinstance(hist, list) or not hist:
        return

    def _eh_por_fora(nome: str) -> bool:
        n = (nome or "").upper()
        return ("POR FORA" in n) or ("EXTRAFOLHA" in n) or ("EXTRA FOLHA" in n) \
            or ("EXTRA-FOLHA" in n)

    por_fora = [h for h in hist if isinstance(h, dict) and _eh_por_fora(h.get("nome", ""))]
    if not por_fora:
        return  # padrão não detectado → não mexe

    alterou = 0
    for h in hist:
        if not isinstance(h, dict):
            continue
        inc = h.get("incidencias")
        if not isinstance(inc, dict):
            inc = {}
            h["incidencias"] = inc
        desejado = _eh_por_fora(h.get("nome", ""))
        if inc.get("fgts") != desejado:
            inc["fgts"] = desejado
            alterou += 1

    if alterou:
        import logging
        logging.getLogger(__name__).warning(
            "Normalizer: salário por fora — incidência FGTS ajustada em %d "
            "histórico(s) (só a parcela extrafolha incide; registrado já "
            "depositado) — #69, proc. 0000566-12.2026", alterou,
        )


def _periodo_contem_dezembro(pi_str: str, pf_str: str) -> bool:
    """True se o intervalo [pi, pf] (DD/MM/YYYY) contém algum mês 12."""
    from datetime import datetime as _dt
    try:
        pi = _dt.strptime(pi_str, "%d/%m/%Y")
        pf = _dt.strptime(pf_str, "%d/%m/%Y")
    except Exception:
        return True  # na dúvida, não mexer
    y, m = pi.year, pi.month
    while (y, m) <= (pf.year, pf.month):
        if m == 12:
            return True
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return False


# #80-DR (0001065-93, 16/09/2026) — a DIVISÃO em duas verbas (#80-DK) só é
# usada quando a sentença determina EXPRESSAMENTE a Súmula 340 (ou a OJ 397 da
# SDI-1, que é a mesma regra p/ o comissionista). Menção acompanhada de negação
# na vizinhança ("não se aplica a Súmula 340", "sem aplicação da Súmula 340",
# "a sentença não menciona Súmula 340") NÃO é determinação expressa.
_SUM340_EXPRESSA_RE = None  # compilado sob demanda em _menciona_sumula_340_expressa
_SUM340_NEGACAO_RE = None


def _menciona_sumula_340_expressa(texto: Any) -> bool:
    """O texto invoca EXPRESSAMENTE a Súmula 340 do TST (ou OJ 397 SDI-1)?

    Comparação sem acentos/caixa. Uma menção NEGADA numa janela de ±70
    caracteres ("não se aplica", "não menciona", "sem aplicação", "afasta",
    "inaplicável", "não incide", "não cabe") não conta.
    """
    global _SUM340_EXPRESSA_RE, _SUM340_NEGACAO_RE
    import re as _re
    if _SUM340_EXPRESSA_RE is None:
        _SUM340_EXPRESSA_RE = _re.compile(
            r"(?:SUM(?:ULA|\.)?\s*(?:N[O.]?\s*)?340\b"
            r"|\bOJ\s*-?\s*(?:N[O.]?\s*)?397\b"
            r"|ORIENTACAO\s+JURISPRUDENCIAL\s+(?:N[O.]?\s*)?397\b)"
        )
        _SUM340_NEGACAO_RE = _re.compile(
            r"(?:\bNAO\s+(?:SE\s+)?(?:APLIC|INCID|MENCION|CIT|INVOC|DETERMIN|CABE|HA\b|FALA|TRAT)"
            r"|\bSEM\s+(?:APLICA|MENCAO|INVOCA|REFERENCIA)"
            r"|\bINAPLIC|\bAFAST|\bDESCAB|\bNAO\s+E\s+O\s+CASO)"
        )
    t = _sa_upper(texto)
    if not t:
        return False
    for m in _SUM340_EXPRESSA_RE.finditer(t):
        janela = t[max(0, m.start() - 70): m.end() + 70]
        if _SUM340_NEGACAO_RE.search(janela):
            continue
        return True
    return False


_SUM340_SINAIS = (
    "SUMULA 340", "SÚMULA 340", "SUM 340", "SUM. 340", "S. 340",
    "OJ 397", "OJ-397", "ORIENTACAO JURISPRUDENCIAL 397",
    "COMISSIONIST", "COMISSAO", "COMISSÃO", "COMISSOES", "COMISSÕES",
    "PRODUTIVIDADE", "PARCELA VARIAVEL", "PARCELA VARIÁVEL",
    "SALARIO VARIAVEL", "SALÁRIO VARIÁVEL", "REMUNERACAO VARIAVEL",
    "REMUNERAÇÃO VARIÁVEL", "POR PECA", "POR PEÇA", "GORJETA", "TAREFA",
    "APENAS O ADICIONAL", "SOMENTE O ADICIONAL", "SO O ADICIONAL",
)


def _historico_base_do_saldo(data: dict[str, Any], dem_d) -> str | None:
    """Qual histórico salarial é a base do SALDO DE SALÁRIO — #80-DA.

    A regra do usuário é "a base é o ÚLTIMO salário". Quando isso é
    determinável sem adivinhação, devolve o nome; caso contrário devolve
    None e o saldo NÃO é coagido para CALCULADO (fica como a IA emitiu).

    Ordem: (1) histórico único; (2) um chamado "ÚLTIMA REMUNERAÇÃO";
    (3) exatamente UM vigente na dispensa. Com dois vigentes (ex.:
    'SALARIO BASE' + 'ADICIONAL DE INSALUBRIDADE', 0000565-27) a escolha é
    jurídica, não mecânica — melhor preservar o valor da IA do que arriscar
    uma base incompleta.
    """
    import unicodedata as _ud
    from datetime import datetime as _dt

    hs = data.get("historico_salarial")
    if not isinstance(hs, list) or not hs:
        return None
    nomes = [h.get("nome") for h in hs if isinstance(h, dict) and h.get("nome")]
    if len(nomes) == 1:
        return nomes[0]

    def _n(t: str) -> str:
        return "".join(c for c in _ud.normalize("NFD", str(t))
                       if _ud.category(c) != "Mn").upper().strip()

    for nome in nomes:
        if _n(nome) == "ULTIMA REMUNERACAO":
            return nome

    if dem_d is None:
        return None
    vigentes = []
    for h in hs:
        if not isinstance(h, dict) or not h.get("nome"):
            continue
        ini, fim = h.get("competencia_inicial"), h.get("competencia_final")
        try:
            d_ini = _dt.strptime(ini, "%d/%m/%Y") if ini else None
            d_fim = _dt.strptime(fim, "%d/%m/%Y") if fim else None
        except Exception:
            continue
        if d_ini and d_ini > dem_d:
            continue
        if d_fim and d_fim < dem_d.replace(day=1):
            continue
        vigentes.append(h["nome"])
    return vigentes[0] if len(vigentes) == 1 else None


def _norm_saldo_salario_calculado_proporcional(data: dict[str, Any]) -> None:
    """SALDO DE SALÁRIO = CALCULADO + proporcionalidade (#80-CR).

    Regra do usuário (juiz/calculista, 08/09/2026), confirmada por auditoria:

      "O saldo de salário é sempre referente ao último mês de trabalho, em
       proporcionalidade aos dias trabalhados. O período deve contemplar do
       início do último mês de trabalho até a data da dispensa, NUNCA
       considerando o aviso prévio indenizado projetado. A base é o último
       salário, sempre selecionada a opção de proporcionalidade — o que gera
       o cálculo proporcional aos dias do período. O preferido é que o
       PJE-Calc apure o valor e o sistema apenas ajuste os parâmetros."

    **Medido em 56 processos (08/09/2026):** `proporcionaliza=SIM` aparecia em
    ZERO deles; 41 traziam o saldo como INFORMADO e, destes, 28 SEM nenhuma das
    exceções documentadas — a IA fazia a conta à mão ("R$ 1.701,00 / 30 x 12 =
    R$ 680,40") e informava o resultado, em vez de deixar o PJE-Calc apurar.
    Dos 15 CALCULADO, 13 usavam `divisor=30 + quantidade=<dias>`, modelo que
    depende de a IA contar os dias certo (um saiu com `quantidade=30` num
    saldo, outro com `divisor=220`). A proporcionalidade elimina a contagem: o
    PJE-Calc rateia a base pelos dias do próprio período.

    ⚠ NÃO confundir com SALÁRIO RETIDO: retido é mês INTEGRAL não pago (verba
    própria); saldo é a fração do MÊS DA DISPENSA. Verba de saldo cujo período
    não cai no mês da dispensa é retido rotulado errado — aqui só sinalizamos,
    porque renomear mudaria a identidade da verba.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    pc = data.get("parametros_calculo") or {}
    dem = pc.get("data_demissao") if isinstance(pc, dict) else None
    import logging
    from datetime import datetime as _dt
    _log = logging.getLogger(__name__)
    dem_d = None
    if dem:
        try:
            dem_d = _dt.strptime(dem, "%d/%m/%Y")
        except Exception:
            dem_d = None
    for v in verbas:
        if not isinstance(v, dict):
            continue
        nome = " ".join(str(v.get(k) or "") for k in ("nome_pjecalc", "expresso_alvo"))
        if "SALDO" not in nome.upper():
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        pi, pf = p.get("periodo_inicio"), p.get("periodo_fim")
        # salário retido rotulado como saldo → sinalizar, não coagir
        if dem_d and pi:
            try:
                pi_d = _dt.strptime(pi, "%d/%m/%Y")
                if (pi_d.year, pi_d.month) != (dem_d.year, dem_d.month):
                    _log.warning(
                        "Normalizer #80-CR: '%s' com período %s→%s FORA do mês da "
                        "dispensa (%s) — provável SALÁRIO RETIDO rotulado como saldo; "
                        "não coagido, revisar na prévia",
                        v.get("nome_pjecalc"), pi, pf, dem,
                    )
                    continue
            except Exception:
                pass
        # período: 1º dia do mês da dispensa → dispensa (sem projeção de AP)
        if dem_d:
            novo_pi = dem_d.replace(day=1).strftime("%d/%m/%Y")
            if pi != novo_pi or pf != dem:
                _log.warning(
                    "Normalizer #80-CR: período do saldo '%s' %s→%s → %s→%s "
                    "(1º dia do mês da dispensa até a dispensa, sem AP projetado)",
                    v.get("nome_pjecalc"), pi, pf, novo_pi, dem,
                )
            p["periodo_inicio"], p["periodo_fim"] = novo_pi, dem
        # valor: CALCULADO com proporcionalidade (PJE-Calc apura)
        #
        # ⚠ #80-DA — só coagir quando houver COMO NOMEAR a base. Um
        # `base_calculo` HISTORICO_SALARIAL sem `historico_nome` faz o bot
        # tentar incluir o histórico '' na tabela da verba; o PJE-Calc recusa
        # o save ("Campo obrigatório: Histórico Salarial") e a liquidação
        # trava em "Falta selecionar pelo menos um Histórico Salarial para
        # apurar o Valor Devido da Verba SALDO DE SALÁRIO" — ou seja, a
        # coerção transformava um saldo INFORMADO que funcionava num cálculo
        # sem PJC. Medido em 0000228-38, 0000565-27 e 0001972-05 (09/09/2026).
        antes = str(p.get("valor"))
        fc_atual = p.get("formula_calculado")
        bc_atual = fc_atual.get("base_calculo") if isinstance(fc_atual, dict) else None
        nome_base = None
        if isinstance(bc_atual, dict) and bc_atual.get("historico_nome"):
            nome_base = bc_atual["historico_nome"]
        else:
            nome_base = _historico_base_do_saldo(data, dem_d)
        if not nome_base:
            _log.warning(
                "Normalizer #80-DA: saldo '%s' mantido %s — não há histórico "
                "salarial identificável para a base (o PJE-Calc recusaria o "
                "save com 'Campo obrigatório: Histórico Salarial'); o período "
                "foi ajustado e o valor da IA preservado",
                v.get("nome_pjecalc"), antes,
            )
            continue
        p["valor"] = "CALCULADO"
        fc = p.get("formula_calculado")
        if not isinstance(fc, dict):
            fc = {}
            p["formula_calculado"] = fc
        bc = fc.get("base_calculo")
        if not isinstance(bc, dict):
            bc = {"tipo": "HISTORICO_SALARIAL"}
            fc["base_calculo"] = bc
        bc.setdefault("tipo", "HISTORICO_SALARIAL")
        if not bc.get("historico_nome"):
            bc["historico_nome"] = nome_base
        bc["proporcionaliza"] = "SIM"
        fc["divisor"] = {"tipo": "OUTRO_VALOR", "valor": 1}
        # o multiplicador já reduzido pela limitação à inicial é preservado
        if not str(p.get("comentarios") or "").startswith("LIMITACAO A INICIAL"):
            fc["multiplicador"] = 1
        fc["quantidade"] = {"tipo": "INFORMADA", "valor": 1}
        vd = p.get("valor_devido")
        if isinstance(vd, dict):
            vd["tipo"] = "CALCULADO"
            vd["valor_informado_brl"] = None
        if antes != "CALCULADO":
            _log.warning(
                "Normalizer #80-CR: saldo '%s' %s → CALCULADO com "
                "proporcionalidade (o PJE-Calc apura; o valor da sentença "
                "serve de conferência, não de entrada)",
                v.get("nome_pjecalc"), antes,
            )


# ─── #80-DK — Súmula 340 TST: base MISTA (fixa + variável) = DUAS verbas ────
# Regra do usuário (15/09/2026, 0001156-86): verba de DURAÇÃO DO TRABALHO
# (horas extras, adicional noturno, intervalos inter/intrajornada, sobreaviso…)
# com remuneração parte FIXA + parte VARIÁVEL exige DUAS verbas, uma por
# parcela, com indicação específica no nome — mesmo que a sentença não cite a
# Súmula 340. Receita do PJC definitivo do calculista (CALCULO_278573):
#   • FIXA:     base histórico fixo, divisor 220 (ou carga horária), mult 1.5,
#               quantidade IMPORTADA_DO_CARTAO (Hs EXT), reflexos RSR/aviso/13º/férias
#   • VARIÁVEL: parcela VARIAVEL, base histórico das comissões, divisor
#               IMPORTADA_DO_CARTAO coluna "Hs Trabalhadas", mult 0.5 (só o
#               adicional), mesma quantidade, mesmos reflexos, nome com sufixo
#               " - REMUNERAÇÃO VARIÁVEL".
_DURACAO_TRABALHO_SINAIS = (
    "HORA EXTRA", "HORAS EXTRAS", "HORA-EXTRA", "HORAS-EXTRAS", " HE ",
    "INTERVALO", "INTERJORNADA", "INTRAJORNADA", "ADICIONAL NOTURNO",
    "HORA NOTURNA", "HORAS NOTURNAS", "SOBREAVISO", "PRONTIDAO",
    "IN ITINERE", "ITINERE",
)
_SUFIXO_REMUNERACAO_VARIAVEL = " - REMUNERAÇÃO VARIÁVEL"
_COLUNA_CARTAO_HS_TRABALHADAS = "Hs Trabalhadas"
_MAXLEN_DESCRICAO_PJECALC = 50  # #80-O


def _sa_upper(s: Any) -> str:
    """Upper sem acentos e com espaços colapsados (comparação tolerante)."""
    import unicodedata as _ud
    nfkd = _ud.normalize("NFKD", str(s or ""))
    sem = "".join(c for c in nfkd if not _ud.combining(c))
    return " ".join(sem.upper().split())


def _historico_parcela(data: dict[str, Any], nome: Any) -> str | None:
    """'FIXA' | 'VARIAVEL' do histórico salarial de nome `nome`; None se não existir."""
    alvo = _sa_upper(nome)
    if not alvo:
        return None
    for h in data.get("historico_salarial") or []:
        if isinstance(h, dict) and _sa_upper(h.get("nome")) == alvo:
            return "VARIAVEL" if _sa_upper(h.get("parcela")) == "VARIAVEL" else "FIXA"
    return None


def _eh_parcela_variavel(data: dict[str, Any], nome: Any) -> bool:
    """O histórico `nome` é parcela VARIÁVEL? Decide pelo `parcela` do
    historico_salarial; se o histórico não existir, pelo nome (sinais da
    Súmula 340: comissão, produtividade, gorjeta, peça…)."""
    parc = _historico_parcela(data, nome)
    if parc is not None:
        return parc == "VARIAVEL"
    n = _sa_upper(nome)
    return any(_sa_upper(sig) in n for sig in _SUM340_SINAIS)


def _eh_verba_duracao_trabalho(v: dict) -> bool:
    blob = " " + _sa_upper(" ".join(
        str(v.get(k) or "") for k in ("nome_pjecalc", "nome_sentenca", "expresso_alvo")
    )) + " "
    return any(sig in blob for sig in _DURACAO_TRABALHO_SINAIS)


def _nome_variavel(nome_base: str) -> str:
    """`<nome> - REMUNERAÇÃO VARIÁVEL`, respeitando o maxlength=50 do campo
    Nome do PJE-Calc (#80-O): trunca o NOME-BASE, nunca o sufixo."""
    suf = _SUFIXO_REMUNERACAO_VARIAVEL
    base = " ".join(str(nome_base or "").split())
    limite = _MAXLEN_DESCRICAO_PJECALC - len(suf)
    if len(base) > limite:
        base = base[:limite].rstrip(" -")
    return base + suf


def _tem_sufixo_variavel(nome: Any) -> bool:
    """O nome já identifica a verba da parcela VARIÁVEL? (sufixo canônico
    " - REMUNERAÇÃO VARIÁVEL" ou variantes que a IA já emitiu:
    "PARTE VARIÁVEL (SÚMULA 340 TST)", "PARCELA VARIÁVEL")."""
    n = _sa_upper(nome)
    return any(t in n for t in ("REMUNERACAO VARIAVEL", "PARCELA VARIAVEL", "PARTE VARIAVEL"))


def _nome_base_sem_parte_fixa(nome: Any) -> str:
    """'HORAS EXTRAS 50% - PARTE FIXA' → 'HORAS EXTRAS 50%'."""
    n = _sa_upper(nome)
    for t in (" - PARTE FIXA", " PARTE FIXA", " - PARCELA FIXA", " - REMUNERACAO FIXA"):
        if n.endswith(t):
            return n[: -len(t)].strip()
    return n


def _verba_irma_variavel_existe(verbas: list, v: dict) -> bool:
    """Já existe a verba-irmã `<nome> - REMUNERAÇÃO VARIÁVEL`? (idempotência:
    re-normalizar uma prévia já dividida NÃO pode dividir de novo)."""
    nome = _nome_base_sem_parte_fixa(v.get("nome_pjecalc") or v.get("expresso_alvo") or v.get("nome_sentenca"))
    if not nome:
        return False
    for o in verbas:
        if o is v or not isinstance(o, dict):
            continue
        on = _sa_upper(o.get("nome_pjecalc") or "")
        if on.startswith(nome) and _tem_sufixo_variavel(on):
            return True
    return False


def _norm_sumula_340_base_mista_duas_verbas(
    data: dict[str, Any], sentenca_texto: str | None = None
) -> None:
    """Súmula 340 TST — verba de duração do trabalho com base MISTA → DUAS verbas (#80-DK).

    INVARIANTE PERMANENTE — NÃO REVERTER.

    ⚠ #80-DR (regra do usuário, 16/09/2026, 0001065-93) — **a divisão SÓ é
    usada quando a sentença determina EXPRESSAMENTE a aplicação da Súmula 340
    do TST** (ou da OJ 397 da SDI-1). Supersede o "mesmo que a sentença não
    cite a súmula" do #80-DK. Ter duas bases (salário-base + adicional
    noturno, Súmula 264) NÃO é remuneração variável: é UMA verba com hora
    cheia e o adicional em `bases_compostas`.

    Bug que motivou: a IA concluiu na Etapa 1 que a Súmula 340 não se aplicava
    (sentença silente; adicional noturno é parcela fixa por natureza) e emitiu
    UMA verba com `bases_compostas=[ADICIONAL NOTURNO]`; este normalizer
    DIVIDIU assim mesmo porque o histórico ADICIONAL NOTURNO estava marcado
    `parcela=VARIAVEL`. Saíram `HORAS EXTRAS 50% - TEMPO A - REMUNERAÇÃO
    VARIÁVEL` e `INTERVALO INTRAJORNADA - REMUNERAÇÃO VARIÁVEL` (mult 0.5
    sobre o adicional noturno) e a fixa PERDEU o adicional da base. O
    calculista removeu as duas e devolveu o ADICIONAL NOTURNO como histórico
    adicional da base (PJC definitivo CALCULO_278804).

    Fonte da determinação expressa, em ordem: (1) `sentenca_texto` — o texto
    da sentença, quando o chamador o tem (extração in-app, Etapa 2);
    (2) sem o texto, o que a IA transcreveu na própria verba (`nome_pjecalc`,
    `nome_sentenca`, `comentarios`). Menção negada ("não se aplica a Súmula
    340") não conta — ver `_menciona_sumula_340_expressa`.

    O #80-CH detectava a base mista (histórico FIXO em `historico_nome` +
    parcela VARIÁVEL em `bases_compostas`) e apenas AVISAVA. Como a IA
    continuava emitindo UMA verba (0001156-86: `historico_nome=SALARIO BASE`,
    `bases_compostas=[COMISSOES]`, mult 1.5), o PJE-Calc aplicava a hora CHEIA
    (1.5) também sobre as comissões — excesso que o calculista corrigiu à mão
    criando `HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL` (e o mesmo para o
    INTERVALO INTERJORNADAS).

    Regra do usuário (15/09/2026): parte FIXA + parte VARIÁVEL exigem DUAS
    verbas, uma por parcela, com indicação específica no nome, mesmo que a
    sentença não cite a súmula. Nunca multiplicador médio.

    Divisão (ANTES da prévia — fidelidade prévia↔automação; o bot só aplica):
      • FIXA (a verba original): perde as bases variáveis de `bases_compostas`;
        tudo o mais intocado (mult 1.5, divisor 220, quantidade, reflexos).
      • VARIÁVEL (nova, logo após a fixa): `parcela=VARIAVEL`; base = histórico
        variável (o 1º como `historico_nome`, demais em `bases_compostas`);
        `multiplicador = mult − 1` (só o adicional) quando mult > 1;
        `divisor = IMPORTADA_DO_CARTAO / "Hs Trabalhadas"` quando a quantidade
        vem do cartão (comissões ÷ horas trabalhadas = valor-hora variável),
        senão o divisor da fixa; quantidade, período, incidências,
        ocorrência, característica copiados; reflexos espelhados com o alvo
        `<REFLEXO> SOBRE <nome variável>` (rótulo real do painel);
        estratégia `expresso_adaptado` com o MESMO `expresso_alvo` — o bot
        cria a 2ª verba do mesmo canônico via passada extra (#80-BY-12) e a
        renomeia; verba Manual permanece Manual.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    import logging
    _log = logging.getLogger(__name__)
    hists_var = [
        h.get("nome") for h in (data.get("historico_salarial") or [])
        if isinstance(h, dict) and _sa_upper(h.get("parcela")) == "VARIAVEL" and h.get("nome")
    ]
    novas: list[tuple[int, dict]] = []
    ids_existentes = {str(x.get("id")) for x in verbas if isinstance(x, dict)}
    # #80-DR: com o texto da sentença em mãos, ele é a ÚNICA fonte da
    # determinação expressa (a IA pode mencionar a súmula por conta própria).
    sentenca_expressa: bool | None = None
    if sentenca_texto is not None and str(sentenca_texto).strip():
        sentenca_expressa = _menciona_sumula_340_expressa(sentenca_texto)
    _avisou_sem_sumula = False
    for i, v in enumerate(verbas):
        if not isinstance(v, dict) or not _eh_verba_duracao_trabalho(v):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        nome_base = str(v.get("nome_pjecalc") or v.get("expresso_alvo") or v.get("nome_sentenca") or "").strip()
        # ⚠ `parametros.parcela` NÃO decide: a IA marca VARIAVEL na verba ÚNICA
        # mista (55 prévias do corpus: SALÁRIO DEVIDO + PRÊMIOS, mult 1.5). O
        # indicador de "já é a verba variável" é o NOME (sufixo).
        if not nome_base or _tem_sufixo_variavel(nome_base):
            continue
        if _verba_irma_variavel_existe(verbas, v):
            continue
        # ── #80-DR: gate da determinação EXPRESSA da Súmula 340 ──
        if sentenca_expressa is not None:
            expressa = sentenca_expressa
        else:
            expressa = _menciona_sumula_340_expressa(" ".join([
                nome_base, str(v.get("nome_sentenca") or ""),
                str(p.get("comentarios") or "")]))
        if not expressa:
            if not _avisou_sem_sumula:
                _log.info(
                    "Normalizer #80-DR: Súmula 340 NÃO determinada expressamente "
                    "(%s) — verbas de duração do trabalho ficam ÚNICAS, com todas "
                    "as bases em bases_compostas (sem divisão #80-DK)",
                    "sentença silente" if sentenca_expressa is not None
                    else "sem menção na verba",
                )
                _avisou_sem_sumula = True
            continue
        fc = p.get("formula_calculado")
        if not isinstance(fc, dict):
            continue
        base = fc.get("base_calculo")
        if not isinstance(base, dict) or _sa_upper(base.get("tipo")) != "HISTORICO_SALARIAL":
            continue
        hist_fixo = base.get("historico_nome")
        if not hist_fixo or _eh_parcela_variavel(data, hist_fixo):
            continue  # base já é SÓ variável → #80-CH (só adicional) cuida
        comp = [c for c in (base.get("bases_compostas") or []) if isinstance(c, dict) and c.get("verba")]
        var_comp = [c for c in comp if _eh_parcela_variavel(data, c.get("verba"))]
        fix_comp = [c for c in comp if c not in var_comp]
        if var_comp:
            var_nomes = [str(c["verba"]) for c in var_comp]
            origem = "bases_compostas"
        else:
            # sinal secundário: a verba fala em comissão/produtividade… E há
            # exatamente UM histórico VARIÁVEL cadastrado → é ele a base variável
            blob = _sa_upper(" ".join([nome_base, str(v.get("nome_sentenca") or ""),
                                       str(p.get("comentarios") or "")]))
            if len(hists_var) == 1 and any(_sa_upper(s) in blob for s in _SUM340_SINAIS):
                var_nomes = [str(hists_var[0])]
                origem = "comentário + histórico VARIAVEL único"
            else:
                continue

        # ── FIXA: perde as bases variáveis; parcela passa a FIXA (a base que
        # sobra é o histórico fixo — a IA marcava VARIAVEL por causa da mistura)
        base["bases_compostas"] = fix_comp
        p["parcela"] = "FIXA"

        # ── VARIÁVEL: cópia com a receita do calculista
        nv = copy.deepcopy(v)
        nid = f"{v.get('id')}_var"
        while nid in ids_existentes:
            nid += "_"
        ids_existentes.add(nid)
        nv["id"] = nid
        nv["nome_pjecalc"] = _nome_variavel(nome_base)
        nv["nome_sentenca"] = f"{v.get('nome_sentenca') or nome_base} - remuneração variável (Súmula 340 TST)"
        estr = _sa_upper(v.get("estrategia_preenchimento"))
        if estr in ("EXPRESSO_DIRETO", "EXPRESSO_ADAPTADO") and v.get("expresso_alvo"):
            nv["estrategia_preenchimento"] = "expresso_adaptado"  # mesmo alvo → #80-BY-12
        else:
            nv["estrategia_preenchimento"] = "manual"
            nv["expresso_alvo"] = None
        np_ = nv["parametros"]
        np_["parcela"] = "VARIAVEL"
        nfc = np_["formula_calculado"]
        nbase = nfc["base_calculo"]
        nbase["historico_nome"] = var_nomes[0]
        nbase["bases_compostas"] = [
            {"verba": n, "integralizar": next(
                (str(c.get("integralizar") or "NAO") for c in var_comp if str(c.get("verba")) == n), "NAO")}
            for n in var_nomes[1:]
        ]
        try:
            mult = float(fc.get("multiplicador"))
        except (TypeError, ValueError):
            mult = None
        novo_mult = round(mult - 1.0, 4) if (mult is not None and mult > 1.0) else mult
        if novo_mult is not None:
            nfc["multiplicador"] = novo_mult
        q = fc.get("quantidade") if isinstance(fc.get("quantidade"), dict) else {}
        if _sa_upper(q.get("tipo")) == "IMPORTADA_DO_CARTAO":
            nfc["divisor"] = {"tipo": "IMPORTADA_DO_CARTAO", "valor": None,
                              "tipo_cartao_ponto": _COLUNA_CARTAO_HS_TRABALHADAS}
        # reflexos espelhados: o rótulo do painel é "<REFLEXO> SOBRE <nome da verba>"
        for r in nv.get("reflexos") or []:
            if not isinstance(r, dict):
                continue
            if r.get("id"):
                r["id"] = f"{r['id']}_var"
            if r.get("verba_principal_id"):
                r["verba_principal_id"] = nid
            if r.get("nome"):
                r["nome"] = f"{r['nome']}{_SUFIXO_REMUNERACAO_VARIAVEL}"
            alvo = str(r.get("expresso_reflex_alvo") or "")
            if " SOBRE " in alvo.upper():
                pref = alvo[: alvo.upper().rindex(" SOBRE ")]
                r["expresso_reflex_alvo"] = f"{pref} SOBRE {nv['nome_pjecalc']}"
        np_["comentarios"] = (
            f"SUMULA 340 TST — PARCELA VARIAVEL ({', '.join(var_nomes)}): "
            f"so o adicional (mult {novo_mult}); base {var_nomes[0]}"
            + (" / divisor Hs Trabalhadas do cartao" if _sa_upper(q.get("tipo")) == "IMPORTADA_DO_CARTAO" else "")
            + ". " + str(p.get("comentarios") or "")
        ).strip()
        novas.append((i, nv))
        _log.warning(
            "Normalizer #80-DK: verba '%s' tem base MISTA (fixa '%s' + variável %s, "
            "via %s) → DIVIDIDA em duas (Súmula 340 TST): fixa mantém mult %s; "
            "'%s' parcela VARIAVEL mult %s%s",
            nome_base, hist_fixo, var_nomes, origem, mult, nv["nome_pjecalc"], novo_mult,
            " + divisor IMPORTADA_DO_CARTAO/Hs Trabalhadas" if _sa_upper(q.get("tipo")) == "IMPORTADA_DO_CARTAO" else "",
        )
    for i, nv in reversed(novas):
        verbas.insert(i + 1, nv)


def _norm_sumula_340_multiplicador(data: dict[str, Any]) -> None:
    """Súmula 340 do TST — HE sobre parcela variável = SÓ O ADICIONAL (#80-CH).

    Regra do usuário (03/09/2026): quando a hora extra incide sobre remuneração
    variável (comissionista, produtividade, peça, gorjeta), o empregado já
    recebeu a hora normal embutida na parcela variável; a condenação é apenas o
    ADICIONAL. Logo `multiplicador = adicional/100` — 0.5 (50%), 0.55 (55%),
    0.6 (60%) — e NUNCA 1.5 / 1.55 / 1.6, que é a hora cheia do mensalista.

    Bug que originou a regra (0001002-68, 09/08/2026): a verba
    'HORAS EXTRAS 55% - COMISSIONISTA - SUM 340 TST' saiu com multiplicador
    1.55 no PJC — R$ 14.302,70 liquidados contra ~R$ 5.075,15 devidos
    (R$ 9,2 mil a maior). Antes deste normalizer a expressão "Súmula 340" não
    existia em NENHUMA camada do sistema: das 2 ocorrências históricas, uma saiu
    0.5 (certa) e outra 1.55 (errada) — o acerto dependia do acaso da leitura.

    Coage apenas multiplicador > 1.0 (mult == 1.0 já é "só adicional de 100%").
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    import logging
    _log = logging.getLogger(__name__)
    for v in verbas:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        fc = p.get("formula_calculado")
        if not isinstance(fc, dict):
            continue
        mult = fc.get("multiplicador")
        try:
            mult = float(mult)
        except (TypeError, ValueError):
            continue
        if mult <= 1.0:
            continue
        nome = " ".join(str(v.get(k) or "") for k in
                        ("nome_pjecalc", "nome_sentenca", "expresso_alvo"))
        if not any(t in nome.upper() for t in ("HORA", "EXTRA")):
            continue
        # sinal de parcela variável: no nome, no comentário ou na base de cálculo
        base = fc.get("base_calculo")
        base_txt = ""
        if isinstance(base, dict):
            base_txt = " ".join(
                str(base.get(k) or "") for k in
                ("historico_nome", "salario_categoria_nome", "tipo")
            )
            for it in (base.get("bases_compostas") or []):
                if isinstance(it, dict):
                    base_txt += " " + str(it.get("verba") or "")
        alvo = (nome + " " + str(p.get("comentarios") or "") + " " + base_txt).upper()
        if not any(sig in alvo for sig in _SUM340_SINAIS):
            continue
        novo = round(mult - 1.0, 4)
        if novo <= 0:
            continue

        # ⚠ BASE MISTA (fixo + variável) — NUNCA coagir (#80-CH).
        # Empregado com salário base + comissões recebe HE CHEIA (1.5) sobre a
        # parte FIXA e HE só-adicional (0.5) sobre a VARIÁVEL. Cortar o
        # multiplicador único pela metade SUBESTIMARIA a parte fixa — erro tão
        # grave quanto o excesso que esta regra combate. O correto é DUAS
        # verbas, decisão que exige ler a sentença: aqui apenas sinalizamos.
        # Detectado na varredura de regressão sobre 336 prévias
        # (0000855-42: base SALARIO BASE + COMISSAO EXTRAFOLHA, mult 1.5).
        _hist = ""
        if isinstance(base, dict):
            _hist = str(base.get("historico_nome") or "").upper()
        _hist_variavel = any(t in _hist for t in _SUM340_SINAIS)
        _hist_fixo = (not _hist_variavel) and any(
            t in _hist for t in ("SALARIO", "SALÁRIO", "REMUNERACAO", "REMUNERAÇÃO",
                                 "PISO", "ORDENADO", "VENCIMENTO")
        )
        if _hist_fixo and _verba_irma_variavel_existe(verbas, v):
            # #80-DK já dividiu (ou a prévia já traz a irmã "- REMUNERAÇÃO
            # VARIÁVEL"): a fixa é legitimamente hora cheia — nada a avisar.
            continue
        if _hist_fixo:
            _log.warning(
                "Normalizer #80-CH: verba '%s' tem BASE MISTA (fixo '%s' + parcela "
                "variável) com multiplicador %s — NÃO coagido. Súmula 340 TST pede "
                "DUAS verbas: HE cheia (%s) sobre a parte fixa e HE só-adicional "
                "(%s) sobre a variável. REVISAR na prévia.",
                v.get("nome_pjecalc"), _hist, mult, mult, novo,
            )
            continue

        fc["multiplicador"] = novo
        _log.warning(
            "Normalizer #80-CH: Súmula 340 TST — verba '%s' com base em parcela "
            "variável: multiplicador %s → %s (condenação é SÓ o adicional; "
            "%s seria a hora cheia do mensalista)",
            v.get("nome_pjecalc"), mult, novo, mult,
        )


def _norm_13_ocorrencia_proporcional(data: dict[str, Any]) -> None:
    """13º com período ESTREITADO à condenação (#72 → #80-EJ, 04/12/2026).

    Regra do usuário (juiz/calculista, 04/12/2026): *"o período da verba deve
    ser ajustado de acordo com os limites da condenação e não necessariamente
    sempre em coincidência com o período contratual"* — se a condenação do 13º
    se limita ao proporcional de 2026, o período é 01/01/2026 → dispensa (a
    projeção do aviso indenizado vem de Dados do Cálculo, não do período).
    Manual §9.2: o período é sugerido pelo sistema e "Usuário pode ajustar";
    §9.9: as ocorrências são geradas "conforme Período e Ocorrência".

    ⚠ HISTÓRICO (#72, LUCAS 0000610-31, 17–18/06/2026): o período estreito
    travou a liquidação ("ocorrências do 13º devem estar contidas no período")
    e a solução adotada foi REEXPANDIR ao contrato + janela + desativar anos
    pagos. Aqueles testes rodaram ANTES do #76c (19/06/2026) — quando TODO
    Regerar era no-op por falta de verba selecionada —, logo a ocorrência
    STALE do Expresso (dezembro do ano anterior, gerada com o período default)
    nunca era regenerada. A reexpansão deixava o escopo depender só do filtro;
    quando a IA não estreitava (0001484-16, 04/12/2026) não havia janela e o
    13º saiu com 2021–2025 valorados (R$ 6.773,26 a maior).

    Agora (sempre que o 13º vem com período MAIS ESTREITO que o default do
    Expresso — max(admissão, início do cálculo)):
    - o período estreito é MANTIDO (é o que a prévia mostra e o bot aplica);
    - a JANELA = o próprio período, como salvaguarda: se alguma ocorrência
      stale do Expresso sobreviver ao Regerar, o filtro 14.0b (#80-CM) a
      inativa antes do Liquidar, e a guarda pós-PJC (#80-CG) a acusa;
    - ocorrência DEZEMBRO (nativa; o ano da rescisão ocorre na dispensa —
      medido no PJC do 0001484-16: 13º/2026 em 03/12/2026, 13 avos com a
      projeção). Contrato SEM dezembro algum → fallback DESLIGAMENTO.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    pc = data.get("parametros_calculo") or {}
    adm = pc.get("data_admissao") if isinstance(pc, dict) else None
    dem = pc.get("data_demissao") if isinstance(pc, dict) else None
    ini_calc = pc.get("data_inicio_calculo") if isinstance(pc, dict) else None
    import logging
    _log = logging.getLogger(__name__)
    default_ini = max(
        [d for d in (_fer_parse(adm), _fer_parse(ini_calc)) if d is not None],
        default=None,
    )
    for v in verbas:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if p.get("caracteristica") != "DECIMO_TERCEIRO_SALARIO":
            continue
        pi, pf = p.get("periodo_inicio"), p.get("periodo_fim")
        if not pi or not pf:
            continue
        sem_dezembro = not _periodo_contem_dezembro(pi, pf)
        if sem_dezembro and not (adm and dem and _periodo_contem_dezembro(adm, dem)):
            # contrato de ano único mid-year (sem dezembro em lugar nenhum)
            p["ocorrencia_pagamento"] = "DESLIGAMENTO"
            _log.warning(
                "Normalizer: 13º '%s' período %s→%s sem dezembro e contrato sem "
                "dezembro — fallback DESLIGAMENTO (#72)",
                v.get("nome_pjecalc"), pi, pf,
            )
            continue
        pi_d = _fer_parse(pi)
        estreito = pi_d is not None and default_ini is not None and pi_d > default_ini
        if sem_dezembro:
            p["ocorrencia_pagamento"] = "DEZEMBRO"
        if estreito and not p.get("janela_ocorrencias_inicio"):
            p["janela_ocorrencias_inicio"] = pi
            p["janela_ocorrencias_fim"] = pf
            _log.warning(
                "Normalizer: 13º '%s' período estreitado à condenação %s→%s — "
                "MANTIDO + janela de salvaguarda (filtro pré-Liquidar inativa "
                "ocorrência stale do Expresso) — #80-EJ",
                v.get("nome_pjecalc"), pi, pf,
            )


# ─── Férias: cadeia oficial dos períodos aquisitivos (#80-DC) ──────────────────
#
# Manual PJE-Calc §7: "O sistema gera automaticamente os dados de férias a partir
# de: datas de admissão e desligamento, regime de trabalho, faltas
# injustificadas"; "Período Aquisitivo: períodos sucessivos de um ano contados da
# data de admissão"; "Período Concessivo: um ano contado do dia seguinte ao
# término de cada aquisitivo"; situação sugerida = GOZADAS quando o concessivo
# termina em/antes do desligamento, INDENIZADAS quando termina depois.
#
# Medido no corpus (09/09/2026):
#   gozo padrão    = fim do concessivo − (prazo − 1) dias        151/151
#   data da ocorr. = gozo (gozadas) | desligamento (indenizadas)  31/31
#   a verba gera a ocorrência do PA ⟺ data ∈ [periodo_inicio, periodo_fim]  31/31


def _fer_mais_anos(d, k: int):
    from datetime import datetime as _dt  # noqa: F401
    try:
        return d.replace(year=d.year + k)
    except ValueError:
        return d.replace(month=2, day=28, year=d.year + k)


def _fer_parse(s: str | None):
    from datetime import datetime as _dt
    try:
        return _dt.strptime(s, "%d/%m/%Y")
    except (ValueError, TypeError):
        return None


def _fer_data_ocorrencia(pa: dict, dem_d):
    """Data em que a ocorrência deste período aquisitivo cai na verba.

    GOZADAS → início do gozo (o declarado, ou o padrão do PJE-Calc: fim do
    concessivo − (prazo − 1) dias). Demais → o desligamento.

    ⚠ #80-DS (0001065-93, 16/09/2026): o PJE-Calc só PRÉ-PREENCHE o gozo da
    linha cuja situação ele mesmo sugere como GOZADAS — isto é, quando o
    concessivo termina em/antes do desligamento (manual §7). Quando o revisor
    marca GOZADAS num PA cujo concessivo ainda corre na dispensa (o PJE-Calc
    sugerira INDENIZADAS), a linha da aba fica **sem gozo** (`gozo null` no
    PJC) e a ocorrência da verba cai no **DESLIGAMENTO** — não no "gozo
    padrão", que nem existe nessa linha (cairia depois da dispensa).

    Medido no PJC gerado do 0001065-93: PA 22/07/2024→21/07/2025, concessivo
    até 21/07/2026, dispensa 09/06/2026, aba `GOZADAS` com gozo `null` ⇒
    ocorrência em 09/06/2026 (mesma data do PA proporcional). A fórmula
    antiga previa 22/06/2026 (> período da verba) e o #80-CX abortava com
    "1 PA elegível × 2 linhas" — a ocorrência não deferida ficou ativa e
    valorada (R$ 2.717,80 a maior).
    """
    from datetime import timedelta as _td
    sit = str(pa.get("situacao") or "").upper()
    if sit in ("GOZADAS", "PARCIAL_GOZADAS"):
        g1 = pa.get("gozo_1")
        if isinstance(g1, dict):
            d = _fer_parse(g1.get("data_inicio"))
            if d:
                return d
        pa_fim = _fer_parse(pa.get("periodo_aquisitivo_fim"))
        if pa_fim is None:
            pa_ini = _fer_parse(pa.get("periodo_aquisitivo_inicio"))
            if pa_ini is None:
                return dem_d
            pa_fim = _fer_mais_anos(pa_ini, 1) - _td(days=1)
        # concessivo termina um ano depois do fim do aquisitivo
        conc_fim = _fer_mais_anos(pa_fim, 1)
        # #80-DS: concessivo que termina DEPOIS do desligamento ⇒ o PJE-Calc
        # não sugere gozo p/ esta linha (sugere INDENIZADAS); GOZADAS sem gozo
        # declarado ⇒ ocorrência no desligamento.
        if dem_d is not None and conc_fim > dem_d:
            return dem_d
        try:
            prazo = int(pa.get("prazo_dias") or 30)
        except (TypeError, ValueError):
            prazo = 30
        return conc_fim - _td(days=max(prazo, 1) - 1)
    return dem_d


def _fer_deferido(pa: dict) -> bool:
    """A condenação alcança este PA? `situacao` é fato; `deferido` é direito."""
    d = pa.get("deferido")
    if isinstance(d, bool):
        return d
    return str(pa.get("situacao") or "").upper() not in ("GOZADAS", "NAO_DIREITO")


def _norm_ferias_gozo_declarado_como_concessivo(data: dict[str, Any]) -> None:
    """Gozo declarado nos campos de CONCESSIVO vai para `gozo_1` — #80-DZ.

    **0000348-36 (29/09/2026):** a sentença diz que o PA 08/09/2023–07/09/2024
    "foi usufruído de 01/08/2025 a 30/08/2025"; a IA gravou essas datas em
    `periodo_concessivo_inicio/fim` e deixou `gozo_1` vazio. O concessivo é
    DERIVADO pelo PJE-Calc (12 meses após o PA) e o bot não o escreve — a aba
    ficou com o gozo PADRÃO (09/08→07/09/2025) e o PJE-Calc descontou 01–07/09
    do ADICIONAL DE INSALUBRIDADE (setembro 23/30: R$ 232,76 em vez de 303,60).

    Um concessivo real tem ~1 ano; "concessivo" de até 60 dias num PA gozado
    só pode ser o período de FRUIÇÃO. Move para `gozo_1` e restaura o
    concessivo derivado. Roda ANTES do #80-DC/#80-CY (que usam o gozo).
    """
    fer = data.get("ferias")
    if not isinstance(fer, dict) or not isinstance(fer.get("periodos"), list):
        return
    from datetime import timedelta as _td
    import logging
    _log = logging.getLogger(__name__)
    for pa in fer["periodos"]:
        if not isinstance(pa, dict):
            continue
        if (pa.get("situacao") or "").upper() not in ("GOZADAS", "PARCIAL_GOZADAS"):
            continue
        g1 = pa.get("gozo_1")
        if isinstance(g1, dict) and (g1.get("data_inicio") or g1.get("data_fim")):
            continue
        ci, cf = _fer_parse(pa.get("periodo_concessivo_inicio")), _fer_parse(pa.get("periodo_concessivo_fim"))
        if not ci or not cf or cf < ci or (cf - ci).days > 60:
            continue
        pa["gozo_1"] = {
            "data_inicio": ci.strftime("%d/%m/%Y"),
            "data_fim": cf.strftime("%d/%m/%Y"),
            "dobra": bool((g1 or {}).get("dobra")) if isinstance(g1, dict) else False,
        }
        pa_ini, pa_fim = _fer_parse(pa.get("periodo_aquisitivo_inicio")), _fer_parse(pa.get("periodo_aquisitivo_fim"))
        if pa_ini and pa_fim:
            pa["periodo_concessivo_inicio"] = (pa_fim + _td(days=1)).strftime("%d/%m/%Y")
            pa["periodo_concessivo_fim"] = (_fer_mais_anos(pa_ini, 2) - _td(days=1)).strftime("%d/%m/%Y")
        _log.warning(
            "Normalizer #80-DZ: PA %s — datas %s→%s estavam no CONCESSIVO; "
            "são o GOZO (≤60 dias) → movidas para gozo_1",
            pa.get("periodo_aquisitivo_inicio"), pa["gozo_1"]["data_inicio"], pa["gozo_1"]["data_fim"],
        )


def _norm_ferias_completar_periodos_do_contrato(data: dict[str, Any]) -> None:
    """A aba Férias espelha o CONTRATO INTEIRO, não só o deferido — #80-DC.

    O PJE-Calc gera a tabela de períodos aquisitivos de admissão + desligamento
    (manual §7). A prévia declarava só os períodos que a IA julgou condenados —
    e quando ela subdeclarava, a omissão ficava INVISÍVEL na revisão.

    **0000763-64 (09/09/2026):** a prévia declarou 2 dos 5 períodos; o PJC
    definitivo do calculista valorou os 5 (R$ 12.446,12 × R$ 4.915,89 nossos).
    Enquanto o erro do sistema era de EXCESSO, a subdeclaração ficava encoberta;
    depois do #80-CY ela virou subcálculo — pior, porque não salta aos olhos.

    Fix: completar a lista com os PAs que faltam, com a situação SUGERIDA pelo
    manual, e `deferido=False`. Nada muda no valor — os acrescentados nascem
    fora da condenação — mas aparecem na prévia para o revisor marcar.
    """
    pc = data.get("parametros_calculo") or {}
    adm = pc.get("data_admissao") if isinstance(pc, dict) else None
    dem = pc.get("data_demissao") if isinstance(pc, dict) else None
    fer = data.get("ferias")
    if not isinstance(fer, dict):
        return
    periodos = fer.get("periodos")
    if not isinstance(periodos, list):
        return
    adm_d, dem_d = _fer_parse(adm), _fer_parse(dem)
    if not adm_d or not dem_d or dem_d <= adm_d:
        return

    from datetime import timedelta as _td
    import logging
    _log = logging.getLogger(__name__)

    # resolve `deferido` do que a IA declarou (preserva o comportamento atual:
    # declarado e não-gozado = deferido)
    declarados = {}
    for pa in periodos:
        if not isinstance(pa, dict):
            continue
        if pa.get("deferido") is None:
            pa["deferido"] = _fer_deferido(pa)
        d = _fer_parse(pa.get("periodo_aquisitivo_inicio"))
        if d:
            declarados[d.date()] = pa

    acrescentados = []
    k = 0
    while True:
        pa_ini = _fer_mais_anos(adm_d, k)
        if pa_ini > dem_d:
            break
        pa_fim = _fer_mais_anos(pa_ini, 1) - _td(days=1)
        proporcional = pa_fim > dem_d
        if proporcional:
            pa_fim = dem_d
        k += 1
        if any(abs((d - pa_ini.date()).days) <= 45 for d in declarados):
            continue
        conc_ini = pa_fim + _td(days=1)
        conc_fim = _fer_mais_anos(_fer_mais_anos(pa_ini, 1) - _td(days=1), 1)
        # manual §7: gozadas quando o concessivo termina em/antes do desligamento
        situacao = "GOZADAS" if (not proporcional and conc_fim <= dem_d) else "INDENIZADAS"
        novo = {
            "periodo_aquisitivo_inicio": pa_ini.strftime("%d/%m/%Y"),
            "periodo_aquisitivo_fim": pa_fim.strftime("%d/%m/%Y"),
            "prazo_dias": 30,
            "situacao": situacao,
            "dobra": False,
            "abono": False,
            "dias_abono": 0,
            "deferido": False,
        }
        if not proporcional:
            novo["periodo_concessivo_inicio"] = conc_ini.strftime("%d/%m/%Y")
            novo["periodo_concessivo_fim"] = conc_fim.strftime("%d/%m/%Y")
        periodos.append(novo)
        acrescentados.append(f"{novo['periodo_aquisitivo_inicio']} ({situacao})")

    periodos.sort(key=lambda x: (_fer_parse(x.get("periodo_aquisitivo_inicio"))
                                 or _fer_parse("01/01/1900")))
    if acrescentados:
        _log.warning(
            "Normalizer #80-DC: aba Férias completada com %d período(s) do "
            "contrato que a prévia não declarava — %s. Marcados 'deferido=False' "
            "(não entram no cálculo); se a sentença os alcança, marcar na prévia",
            len(acrescentados), ", ".join(acrescentados),
        )


def _norm_ferias_periodo_limitado_ao_deferido(data: dict[str, Any]) -> None:
    """Período da verba de FÉRIAS limitado ao que a condenação abrange — #80-CY.

    Regra do usuário (juiz/calculista, 09/09/2026): *"nas duas verbas, limitar
    sempre o período da condenação ao período envolvido na condenação referente
    à verba — assim já se evita incluir na condenação período não abrangido por
    ela."*

    **Os PAs vêm da ABA Férias, gerada de admissão + desligamento** (manual §7).
    O período da verba não os cria: FILTRA quais geram ocorrência, pela DATA DA
    OCORRÊNCIA — início do gozo (gozadas) ou o desligamento (indenizadas). Ver
    a cadeia medida em `_fer_data_ocorrencia`.

    **Critério (#80-DC, exato):** o `periodo_inicio` mais BAIXO que ainda deixa
    de fora todos os PAs não deferidos —

        pi = (maior data de ocorrência NÃO deferida anterior ao 1º deferido) + 1 dia
           = data do 1º deferido, se não houver nenhuma antes

    Erra-se de propósito para o lado CEDO: se a data estimada ficar tarde demais
    perde-se um PA DEFERIDO (subcálculo, irrecuperável); se ficar cedo demais
    entra um PA a mais, que o #80-CX zera depois (recuperável).

    ⚠ Substitui o proxy `1º PA deferido + 1 ano` (#80-CY original), que
    funcionava só porque o gozo padrão cai perto de um ano depois do início do
    PA — e que eliminava indevidamente PAs ANTIGOS deferidos (0000763-64).

    ⚠️ Só ESTREITA (`novo > atual`), nunca alarga: alargar reintroduziria PA
    anterior. `periodo_fim` fica INTOCADO — encurtá-lo mexeria nos avos do PA
    proporcional final, que é justamente o que se quer preservar.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    pc = data.get("parametros_calculo") or {}
    dem_d = _fer_parse(pc.get("data_demissao") if isinstance(pc, dict) else None)
    fer = data.get("ferias") or {}
    periodos = fer.get("periodos") if isinstance(fer, dict) else None
    if not dem_d or not isinstance(periodos, list) or not periodos:
        return

    from datetime import timedelta as _td
    import logging
    _log = logging.getLogger(__name__)

    dentro, fora = [], []
    for pa in periodos:
        if not isinstance(pa, dict):
            continue
        d = _fer_data_ocorrencia(pa, dem_d)
        if d is None:
            continue
        (dentro if _fer_deferido(pa) else fora).append(d)
    if not dentro or not fora:
        return
    primeiro = min(dentro)

    for v in verbas:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if p.get("caracteristica") != "FERIAS":
            continue
        if p.get("ocorrencia_pagamento") != "PERIODO_AQUISITIVO":
            continue
        pi = _fer_parse(p.get("periodo_inicio"))
        pf = _fer_parse(p.get("periodo_fim"))
        if not pi or not pf:
            continue
        # ⚠ CIRÚRGICO: só mexer quando há ocorrência INDEVIDA a excluir. Sem
        # esta guarda o critério estreitava 197 de 208 prévias do corpus — em
        # 189 delas sem nada a remover, só encurtando o período à toa.
        indevidas = [d for d in fora if pi <= d <= pf and d < primeiro]
        if not indevidas:
            continue
        novo_pi = max(indevidas) + _td(days=1)
        if novo_pi <= pi:
            continue  # nunca alargar
        antigo = p.get("periodo_inicio")
        p["periodo_inicio"] = novo_pi.strftime("%d/%m/%Y")
        _log.warning(
            "Normalizer: FÉRIAS '%s' periodo_inicio %s → %s — %d ocorrência(s) "
            "de PA NÃO deferido ficam fora (últimas em %s); a 1ª deferida ocorre "
            "em %s (#80-CY/#80-DC)",
            v.get("nome_pjecalc"), antigo, p["periodo_inicio"], len(indevidas),
            max(indevidas).strftime("%d/%m/%Y"), primeiro.strftime("%d/%m/%Y"),
        )


def _norm_cap_periodo_fim_na_demissao(data: dict[str, Any]) -> None:
    """Coerência ocorrência×período (PJE-Calc / validador Regra 1) — #75.

    Para verbas com ocorrência NÃO-MENSAL (DESLIGAMENTO, DEZEMBRO,
    PERIODO_AQUISITIVO), o PJE-Calc REJEITA a liquidação quando `periodo_fim` é
    POSTERIOR à `data_demissao` ("A data final não pode ser maior que a data
    demissão, para 'Ocorrências de Pagamento' diferentes de Mensal"). O schema
    flagueia isso como completude=INCOMPLETO e a automação NÃO INICIA.

    ⚠ #80-EG (0000448-36 e 0001397-60, 07–08/10/2026): a antiga EXCEÇÃO para o
    AVISO PRÉVIO ("projeção legal — periodo_fim pode passar da demissão") era
    FALSA. O PJE-Calc recusa o save dos parâmetros do AVISO PRÉVIO (ocorrência
    DESLIGAMENTO) com periodo_fim > demissão — 'A data final não pode ser maior
    que a data demissão, para o caso de "Ocorrências de Pagamento" diferentes
    de Mensal' — em 3 tentativas, e a verba fica com os defaults do Expresso
    (sem divisor 30, sem base). A projeção do aviso vive em Dados do Cálculo
    (`projeta_aviso_indenizado` + `data_termino_calculo`), não no período da
    verba. Corpus: 29/33 avisos já vinham com periodo_fim = demissão; os 4 que
    vazaram foram recusados. Sem exceção: capa TODA ocorrência não-Mensal.

    Bug (processo 0000953-… demissão 05/11/2025, 19/06/2026): o 13º (verba única
    multi-ano) ficava com `periodo_fim = data_termino_calculo` (07/12/2025 =
    aviso projetado) + ocorrência DEZEMBRO → bloqueio. As demais rescisórias já
    vinham capadas na demissão; só o 13º vazava a data_termino. Cap em
    `data_demissao` (= regra do prompt: "13º DEZEMBRO → periodo_fim = demissão").
    Fidelidade prévia↔automação: corrige ANTES da prévia.
    """
    pc = data.get("parametros_calculo") or {}
    dem = pc.get("data_demissao") if isinstance(pc, dict) else None
    if not dem:
        return
    from datetime import datetime as _dt
    import logging
    _log = logging.getLogger(__name__)
    try:
        d_dem = _dt.strptime(dem, "%d/%m/%Y")
    except (ValueError, TypeError):
        return
    _NAO_MENSAL = {"DESLIGAMENTO", "DEZEMBRO", "PERIODO_AQUISITIVO"}
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if str(p.get("ocorrencia_pagamento") or "") not in _NAO_MENSAL:
            continue
        # #80-EG: AVISO PRÉVIO NÃO é exceção — o PJE-Calc recusa o save com
        # periodo_fim > demissão (ver docstring). A projeção fica em Dados do
        # Cálculo.
        pf = p.get("periodo_fim")
        if not pf:
            continue
        try:
            d_pf = _dt.strptime(pf, "%d/%m/%Y")
        except (ValueError, TypeError):
            continue
        if d_pf > d_dem:
            p["periodo_fim"] = dem
            _log.warning(
                "Normalizer: verba '%s' ocorr=%s periodo_fim=%s POSTERIOR à "
                "demissão=%s → cap em %s (#75 — PJE-Calc rejeita ≠ Mensal)",
                v.get("nome_pjecalc"), p.get("ocorrencia_pagamento"), pf, dem, dem,
            )


def _norm_ocorrencia_desligamento_fora_do_mes(data: dict[str, Any]) -> None:
    """#80-BU (0000198-03, 19/07/2026) — NÃO REVERTER.

    Verba com `ocorrencia_pagamento=DESLIGAMENTO` gera a ocorrência única no
    MÊS DA DEMISSÃO. Se o período da verba termina ANTES desse mês (ex.:
    diferença de feriado de 07/09/2024 com demissão 11/07/2025), o PJE-Calc
    REJEITA o save SILENCIOSAMENTE (ocorrência fora do período) — as 3 verbas
    do 0000198-03 foram perdidas com '✓ criado' falso. Parcela devida num mês
    específico anterior à rescisão é MENSAL (o período de 1 mês gera a
    ocorrência única naquele mês). Fidelidade prévia↔automação: coagir ANTES
    da prévia."""
    pc = data.get("parametros_calculo") or {}
    dem = pc.get("data_demissao") if isinstance(pc, dict) else None
    if not dem:
        return
    from datetime import datetime as _dt
    import logging
    _log = logging.getLogger(__name__)
    try:
        d_dem = _dt.strptime(dem, "%d/%m/%Y")
    except (ValueError, TypeError):
        return
    mes_dem = (d_dem.year, d_dem.month)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if str(p.get("ocorrencia_pagamento") or "") != "DESLIGAMENTO":
            continue
        pf = p.get("periodo_fim")
        if not pf:
            continue
        try:
            d_pf = _dt.strptime(pf, "%d/%m/%Y")
        except (ValueError, TypeError):
            continue
        if (d_pf.year, d_pf.month) < mes_dem:
            p["ocorrencia_pagamento"] = "MENSAL"
            _log.warning(
                "Normalizer: verba '%s' DESLIGAMENTO com periodo_fim=%s ANTERIOR "
                "ao mês da demissão (%s) → ocorrencia=MENSAL (#80-BU — PJE-Calc "
                "rejeitaria o save com a ocorrência fora do período)",
                v.get("nome_pjecalc"), pf, dem,
            )


def _norm_cap_periodo_inicio_admissao(data: dict[str, Any]) -> None:
    """Coerência período×admissão — #80-BO (0000771-41, 18/07/2026).

    Nenhuma verba pode começar ANTES da data_admissao (não havia contrato).
    A IA frequentemente emite `periodo_inicio` = 1º dia do MÊS da admissão
    (ex.: admissão 08/12/2025 → período 01/12/2025), e o validador da prévia
    bloqueia o /confirmar com "periodo_inicio ANTERIOR à data_admissao" — o
    botão 'Confirmar e Iniciar Automação' parece morto para o usuário.

    Fix: capar `periodo_inicio` (verbas + reflexos com parametros_override)
    na data_admissao ANTES da prévia (fidelidade prévia↔automação) — mesmo
    padrão dos caps #75 (demissão) e #78 (prescrição)."""
    pc = data.get("parametros_calculo") or {}
    adm = pc.get("data_admissao") if isinstance(pc, dict) else None
    if not adm:
        return
    from datetime import datetime as _dt
    import logging
    _log = logging.getLogger(__name__)
    try:
        d_adm = _dt.strptime(adm, "%d/%m/%Y")
    except (ValueError, TypeError):
        return

    def _cap(container: dict, campo: str, rotulo: str) -> None:
        val = container.get(campo)
        if not val:
            return
        try:
            d_val = _dt.strptime(val, "%d/%m/%Y")
        except (ValueError, TypeError):
            return
        if d_val < d_adm:
            container[campo] = adm
            _log.warning(
                "Normalizer: %s periodo_inicio=%s ANTERIOR à admissão=%s → "
                "cap em %s (#80-BO)", rotulo, val, adm, adm,
            )

    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if isinstance(p, dict):
            _cap(p, "periodo_inicio", f"verba '{v.get('nome_pjecalc')}'")
        for r in v.get("reflexos") or []:
            if isinstance(r, dict) and isinstance(r.get("parametros_override"), dict):
                _cap(r["parametros_override"], "periodo_inicio",
                     f"reflexo '{r.get('nome')}'")


def _norm_contrato_em_curso(data: dict[str, Any]) -> None:
    """Contrato EM CURSO (sem `data_demissao`): não há aviso prévio a apurar nem
    a projetar. O PJE-Calc aceita Desligamento vazio desde que haja Data Final
    (manual: "Período de cálculo requer pelo menos Desligamento OU Data Final").
    """
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict) or (pc.get("data_demissao") or "").strip():
        return
    pc["data_demissao"] = None
    pc["projeta_aviso_indenizado"] = False
    pc["apuracao_aviso_previo"] = "NAO_APURAR"


def _norm_prazo_aviso_informado(data: dict[str, Any]) -> None:
    """Prazo do aviso "Informado" sem a quantidade de dias → 30 + 3 por ano
    completo, até 90 (Lei 12.506/2011; 30 antes de 13/10/2011), ANTES da prévia.

    A conta era feita pela automação e o número não aparecia para o revisor
    (fidelidade prévia↔automação). O valor informado na prévia prevalece.
    """
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict) or pc.get("apuracao_aviso_previo") != "APURACAO_INFORMADA":
        return
    if pc.get("prazo_aviso_previo_dias"):
        return
    adm, dem = _fer_parse(pc.get("data_admissao")), _fer_parse(pc.get("data_demissao"))
    if adm is None or dem is None or dem < adm:
        return
    anos = dem.year - adm.year - ((dem.month, dem.day) < (adm.month, adm.day))
    vigente = (dem.year, dem.month, dem.day) >= (2011, 10, 13)
    pc["prazo_aviso_previo_dias"] = min(30 + 3 * anos, 90) if vigente else 30


def _norm_prescricao_marco_fixado_na_sentenca(
    data: dict[str, Any], sentenca_texto: str | None = None
) -> None:
    """Marco prescricional ANTERIOR ao quinquênio fixado na sentença (#80-EK).

    0001484-16 (04/12/2026): a sentença acrescentou os 141 dias de suspensão
    da Lei 14.010/2020 e fixou o marco em 30/04/2021 (o quinquênio seria
    18/09/2021). A IA emitiu `data_inicio_calculo=30/04/2021` com
    `prescricao_quinquenal=true`; o #78 capou tudo em 18/09/2021 (o PJE-Calc
    recusa data anterior ao piso com o checkbox marcado) → comissões e
    diferença de periculosidade de 30/04 a 17/09/2021 PERDIDAS.

    Manual §5.2: "Prescrição Quinquenal — aplica [ajuizamento − 5 anos]";
    "Data Inicial / Data Final — limita período do cálculo". Logo, com marco
    próprio da sentença: checkbox DESMARCADO + Data Inicial = marco (as verbas
    passam a sugerir início = max(admissão, Data Inicial)).

    Só age com sinal na sentença: a data emitida em `data_inicio_calculo`
    aparece no texto perto de "prescri". Sem isso o #78 segue capando (a IA
    também erra datas — FRANCISCA 0001858-66).

    #80-EP — o checkbox "Prescrição do FGTS" faz o MESMO corte (ajuizamento −
    5 anos) nos depósitos: no 0001484-16 o FGTS começou em 18/09/2021 com a
    Data Inicial em 30/04/2021 (alerta "As ocorrências do FGTS iniciam em data
    diferente da Data Inicial…") e o FGTS + 40% das diferenças de 30/04 a
    17/09/2021 sumiu (~R$ 890). Com marco próprio, os DOIS checkboxes são
    desmarcados — a Data Inicial limita verbas e FGTS. Também age em prévia já
    normalizada (quinquenal já false, FGTS ainda true).
    """
    import re
    pc = data.get("parametros_calculo") or {}
    if not isinstance(pc, dict) or not (
        pc.get("prescricao_quinquenal") or pc.get("prescricao_fgts")
    ):
        return
    if not sentenca_texto or not str(sentenca_texto).strip():
        return
    ini = _fer_parse(pc.get("data_inicio_calculo"))
    aju = _fer_parse(pc.get("data_ajuizamento"))
    if ini is None or aju is None:
        return
    try:
        piso = aju.replace(year=aju.year - 5)
    except ValueError:
        piso = aju.replace(year=aju.year - 5, day=28)
    if ini >= piso:
        return
    texto = str(sentenca_texto)
    alvo = pc["data_inicio_calculo"]
    achou = False
    for m in re.finditer(re.escape(alvo), texto):
        janela = texto[max(0, m.start() - 400): m.end() + 400].lower()
        if "prescri" in janela:
            achou = True
            break
    if not achou:
        return
    import logging
    pc["prescricao_quinquenal"] = False
    pc["prescricao_fgts"] = False  # #80-EP
    logging.getLogger(__name__).warning(
        "Normalizer #80-EK/EP: sentença fixa o marco prescricional em %s (anterior "
        "ao quinquênio %s) ⇒ prescricao_quinquenal=false + prescricao_fgts=false "
        "+ Data Inicial = marco (os checkboxes imporiam ajuizamento − 5 anos)",
        alvo, piso.strftime("%d/%m/%Y"),
    )


def _norm_cap_periodo_inicio_prescricao(data: dict[str, Any]) -> None:
    """Coerência período×prescrição quinquenal (PJE-Calc) — #78.

    Quando `prescricao_quinquenal=True`, o PJE-Calc REJEITA o save de parâmetros
    de qualquer verba cujo `periodo_inicio` seja ANTERIOR ao piso prescricional
    (data_ajuizamento − 5 anos): "A data de início informada não pode ser
    anterior à data da prescrição quinquenal (5 anos antes da Data do
    Ajuizamento)". O save falha, a verba fica desconfigurada, e na liquidação a
    listagem vem vazia → guard anti-fantasma aborta a exportação.

    Bug (FRANCISCA/L'Oréal 0001858-66, ajuizamento 24/11/2025, 19/06/2026): HORAS
    EXTRAS 50% e INTERVALO INTRAJORNADA vinham com periodo_inicio=04/07/2020 <
    piso 24/11/2020 → save rejeitado → 2 verbas, listagem vazia → abort. O mesmo
    valha p/ `data_inicio_calculo` (a IA o setou 04/07/2020, inconsistente com o
    piso).

    Fix: capar `data_inicio_calculo` e cada `periodo_inicio` (verba + reflexo) no
    piso prescricional ANTES da prévia (fidelidade prévia↔automação). O período
    anterior ao piso é prescrito (não calculável); o usuário revê na prévia. Só
    age quando prescricao_quinquenal=True (se False, PJE-Calc não aplica o piso).
    """
    pc = data.get("parametros_calculo") or {}
    if not isinstance(pc, dict) or not pc.get("prescricao_quinquenal"):
        return
    aju = pc.get("data_ajuizamento")
    if not aju:
        return
    from datetime import datetime as _dt
    import logging
    _log = logging.getLogger(__name__)
    try:
        d_aju = _dt.strptime(aju, "%d/%m/%Y")
    except (ValueError, TypeError):
        return
    # Piso = ajuizamento − 5 anos (mesma data, ano−5). 29/02 → 28/02.
    try:
        piso = d_aju.replace(year=d_aju.year - 5)
    except ValueError:
        piso = d_aju.replace(year=d_aju.year - 5, day=28)
    piso_str = piso.strftime("%d/%m/%Y")

    def _cap(container: dict, campo: str, rotulo: str) -> None:
        val = container.get(campo)
        if not val:
            return
        try:
            d_val = _dt.strptime(val, "%d/%m/%Y")
        except (ValueError, TypeError):
            return
        if d_val < piso:
            container[campo] = piso_str
            _log.warning(
                "Normalizer: %s=%s ANTERIOR ao piso prescricional=%s "
                "(ajuizamento %s − 5a) → cap em %s (#78)",
                rotulo, val, piso_str, aju, piso_str,
            )

    # data_inicio_calculo do cálculo
    _cap(pc, "data_inicio_calculo", "data_inicio_calculo")
    # periodo_inicio de cada verba principal + seus reflexos
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if isinstance(p, dict):
            _cap(p, "periodo_inicio", f"verba '{v.get('nome_pjecalc')}'")
        for r in v.get("reflexos") or []:
            if isinstance(r, dict) and isinstance(r.get("parametros"), dict):
                _cap(r["parametros"], "periodo_inicio",
                     f"reflexo '{r.get('nome_pjecalc')}' de '{v.get('nome_pjecalc')}'")


def _norm_justa_causa_exclui_rescisorias(data: dict[str, Any]) -> None:
    """Súmula 171 TST / CLT art. 482 (#68 — safeguard determinístico).

    Na JUSTA CAUSA do empregado ou no PEDIDO DE DEMISSÃO, AUTO-remove de
    `verbas_principais` as rescisórias INEQUIVOCAMENTE indevidas — aviso prévio
    (qualquer), multa/indenização de 40% do FGTS, saque/liberação do FGTS como
    verba, e seguro-desemprego.

    NÃO toca em:
    - FÉRIAS / 13º (férias VENCIDAS são devidas mesmo na justa causa — o schema
      apenas FLAGA para revisão);
    - MULTA 477/467 (devidas se as rescisórias não forem pagas no prazo);
    - DIFERENÇA SALARIAL e demais verbas do curso do contrato.

    Só atua quando `modalidade_rescisao` foi extraída (campo opcional) — sem
    ela, nenhuma exclusão é aplicada (retrocompatível).

    Motivo (proc. 0000566-12, 15/06/2026): a extração alucina rescisórias
    indevidas em ~25% das vezes nessa modalidade; o prompt sozinho não zera.
    """
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict):
        return
    if pc.get("modalidade_rescisao") not in ("justa_causa", "pedido_demissao"):
        return
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return

    def _indevida(v: dict) -> bool:
        nome = " ".join(
            str(v.get(k) or "")
            for k in ("nome_pjecalc", "nome_sentenca", "expresso_alvo")
        ).upper()
        if "AVISO" in nome and ("PRÉVIO" in nome or "PREVIO" in nome):
            return True
        if ("40" in nome or "QUARENTA" in nome) and "FGTS" in nome:
            return True
        if "FGTS" in nome and ("SAQUE" in nome or "LIBERA" in nome):
            return True
        if "SEGURO" in nome and "DESEMPREGO" in nome:
            return True
        return False

    restantes = [v for v in verbas if not (isinstance(v, dict) and _indevida(v))]
    removidas = len(verbas) - len(restantes)
    if removidas:
        data["verbas_principais"] = restantes
        import logging
        logging.getLogger(__name__).warning(
            "Normalizer: rescisão '%s' — %d verba(s) rescisória(s) indevida(s) "
            "removida(s) (Súmula 171: aviso/40%%FGTS/saque/seguro)",
            pc.get("modalidade_rescisao"), removidas,
        )


def _norm_data(s: str, *, is_fim: bool) -> str:
    """Normaliza MM/YYYY → DD/MM/YYYY. Mantém valor se já estiver em DD/MM/YYYY."""
    if not isinstance(s, str):
        return s
    if len(s) == 7 and s[2] == "/":
        try:
            mm = int(s[:2])
            yyyy = int(s[3:])
            if is_fim:
                last_day = calendar.monthrange(yyyy, mm)[1]
                return f"{last_day:02d}/{mm:02d}/{yyyy}"
            return f"01/{mm:02d}/{yyyy}"
        except (ValueError, TypeError):
            return s
    return s


def _norm_parametros(p: dict[str, Any]) -> dict[str, Any]:
    if "data_inicio_calculo" in p:
        p["data_inicio_calculo"] = _norm_data(p["data_inicio_calculo"], is_fim=False)
    if "data_termino_calculo" in p:
        p["data_termino_calculo"] = _norm_data(p["data_termino_calculo"], is_fim=True)

    # Validação cruzada: data_inicio_calculo deve ser >= data_admissao
    # (regra do PJE-Calc). Se não for, usar data_admissao como início.
    # Caso típico: usuário especificou MM/YYYY (ex: "08/2023") que virou
    # 01/08/2023 mas admissão foi 04/08/2023.
    adm = p.get("data_admissao")
    ini = p.get("data_inicio_calculo")
    if isinstance(adm, str) and isinstance(ini, str) and len(adm) == 10 and len(ini) == 10:
        try:
            from datetime import datetime as _dt
            d_adm = _dt.strptime(adm, "%d/%m/%Y")
            d_ini = _dt.strptime(ini, "%d/%m/%Y")
            if d_ini < d_adm:
                p["data_inicio_calculo"] = adm
        except ValueError:
            pass

    # Validação cruzada: prescrição quinquenal só é possível se período
    # entre admissão e ajuizamento for >= 5 anos.
    if p.get("prescricao_quinquenal") and isinstance(adm, str) and len(adm) == 10:
        aj = p.get("data_ajuizamento")
        if isinstance(aj, str) and len(aj) == 10:
            try:
                from datetime import datetime as _dt
                d_adm2 = _dt.strptime(adm, "%d/%m/%Y")
                d_aj = _dt.strptime(aj, "%d/%m/%Y")
                anos = (d_aj - d_adm2).days / 365.25
                if anos < 5:
                    p["prescricao_quinquenal"] = False
            except ValueError:
                pass

    # Validação cruzada: data_termino_calculo deve ser <= data_demissao + (projeção AP)
    # Quando projeta_aviso_indenizado=True, o cálculo legitimamente vai ALÉM
    # da data_demissao, até demissao + dias projetados (até 90 dias na Lei
    # 12.506/2011). NÃO comprimir nesse caso.
    # Quando projeta_aviso_indenizado=False, limitar a data_demissao + 90 dias
    # como safety (não exatamente demissao — alguns JSONs usam datas com
    # aviso prévio embutido).
    dem = p.get("data_demissao")
    fim = p.get("data_termino_calculo")
    projeta_ap = p.get("projeta_aviso_indenizado", False)
    if isinstance(dem, str) and isinstance(fim, str) and len(dem) == 10 and len(fim) == 10:
        try:
            from datetime import datetime as _dt, timedelta as _td
            d_dem = _dt.strptime(dem, "%d/%m/%Y")
            d_fim = _dt.strptime(fim, "%d/%m/%Y")
            # Lei 12.506/2011: até 90 dias de aviso prévio (30 base + 60 prop)
            # Margem de segurança: 100 dias para acomodar avos arredondados
            margem_max = _td(days=100 if projeta_ap else 100)
            limite = d_dem + margem_max
            if d_fim > limite:
                p["data_termino_calculo"] = dem  # comprimir ao demissao em caso extremo
        except ValueError:
            pass
    return p


def _build_comentarios_jg(parte_lower: str, nome_rec: str, nome_red: str) -> str:
    """Constrói texto canônico de suspensão JG.

    Formato canônico (concordância sempre feminina via "parte"):
      "Suspensão de exigibilidade dos honorários sucumbenciais devidos pela
       parte <reclamante|reclamada> — <NOME>, beneficiária da Justiça
       Gratuita (art. 791-A, § 4º, da CLT)."

    parte_lower ∈ {"reclamante", "reclamado", "ambos"}
    """
    if parte_lower == "ambos":
        return (
            f"Suspensão de exigibilidade dos honorários sucumbenciais devidos "
            f"pela parte reclamante - {nome_rec} e pela parte reclamada - {nome_red}, "
            f"ambas beneficiárias da Justiça Gratuita (art. 791-A, § 4º, da CLT)."
        )
    nome_alvo = nome_rec if parte_lower == "reclamante" else nome_red
    return (
        f"Suspensão de exigibilidade dos honorários sucumbenciais devidos "
        f"pela parte {parte_lower} - {nome_alvo}, beneficiária da Justiça "
        f"Gratuita (art. 791-A, § 4º, da CLT)."
    )


def _norm_comentarios_jg(data: dict[str, Any]) -> dict[str, Any]:
    """Sintetiza `parametros_calculo.comentarios_jg` a partir dos fatos do JSON.

    Política (26/05/2026, user feedback): IA preenche apenas FATOS no JSON
    (concessão de JG + honorários sucumbenciais). Normalizer DEDUZ e SINTETIZA
    o texto canônico de suspensão de exigibilidade ANTES da prévia, para
    preservar fidelidade prévia↔automação.

    Lógica:
    1. Se comentarios_jg já vem preenchido pelo usuário, valida concordância
       e normaliza para formato canônico (compat. com legacy "pelo Reclamante,
       beneficiário").
    2. Se comentarios_jg é null/vazio, AUTO-GERA a partir de:
       - parametros_calculo.justica_gratuita.{reclamante, reclamado}
       - honorarios[*] onde tipo_honorario=SUCUMBENCIAIS
       - processo.reclamante.nome / processo.reclamado.nome
       Só gera quando há INTERSEÇÃO (parte JG ∩ parte com sucumbenciais).

    Idempotente.
    """
    import re as _re
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict):
        return data

    proc = data.get("processo") or {}
    nome_rec = ((proc.get("reclamante") or {}).get("nome") or "").strip()
    nome_red = ((proc.get("reclamado")  or {}).get("nome") or "").strip()

    txt = pc.get("comentarios_jg")
    if txt and isinstance(txt, str) and (
        "Suspensão de exigibilidade" in txt or "suspensão de exigibilidade" in txt
    ):
        # Caso 1: texto já existe — extrair parte + reescrever em formato canônico
        parte_lower = None
        if _re.search(r"\bpelo\s+Reclamante|\bdo\s+Reclamante|\bReclamante,\s*benefici", txt):
            parte_lower = "reclamante"
        elif _re.search(r"\bpelo\s+Reclamado|\bdo\s+Reclamado|\bReclamado,\s*benefici", txt):
            parte_lower = "reclamado"
        elif "ambas" in txt.lower() or "ambos" in txt.lower():
            parte_lower = "ambos"
        elif "parte reclamante" in txt.lower() and "parte reclamada" in txt.lower():
            parte_lower = "ambos"
        elif "parte reclamante" in txt.lower():
            parte_lower = "reclamante"
        elif "parte reclamada" in txt.lower():
            parte_lower = "reclamado"
        if parte_lower is None:
            return data  # preserva original (formato desconhecido)
        pc["comentarios_jg"] = _build_comentarios_jg(parte_lower, nome_rec, nome_red)
        return data

    # Caso 2: comentarios_jg null/vazio → auto-gerar a partir dos FATOS
    jg = pc.get("justica_gratuita") or {}
    if not isinstance(jg, dict):
        return data
    jg_rec = bool(jg.get("reclamante", False))
    jg_red = bool(jg.get("reclamado", False))
    if not (jg_rec or jg_red):
        return data  # ninguém é beneficiário — sem comentário

    # Verificar interseção com sucumbenciais
    suc_rec = False
    suc_red = False
    for hon in data.get("honorarios", []) or []:
        if not isinstance(hon, dict): continue
        if hon.get("tipo_honorario") != "SUCUMBENCIAIS": continue
        dev = hon.get("tipo_devedor", "")
        if dev == "RECLAMANTE": suc_rec = True
        elif dev == "RECLAMADO": suc_red = True

    aplica_rec = jg_rec and suc_rec
    aplica_red = jg_red and suc_red
    if aplica_rec and aplica_red:
        parte_lower = "ambos"
    elif aplica_rec:
        parte_lower = "reclamante"
    elif aplica_red:
        parte_lower = "reclamado"
    else:
        return data  # JG concedida mas sem sucumbenciais contra essa parte

    pc["comentarios_jg"] = _build_comentarios_jg(parte_lower, nome_rec, nome_red)
    return data


# ─── Comentários dos PARÂMETROS DO CÁLCULO (calculo.xhtml, 255 caracteres) ───
# Um só campo recebe, nesta ordem: (1) a frase de suspensão dos honorários
# advocatícios sucumbenciais (JG) — NUNCA encurtada; (2) a frase dos honorários
# periciais a cargo da União, na forma mais completa que couber no que sobra.
LIMITE_COMENTARIO_CALCULO = 255
_DEVEDOR_UNIAO = "RECLAMANTE_ARCADO_PELA_UNIAO"
_MARCA_PERICIAIS_UNIAO = "Honorários periciais"


def _brl(valor: Any) -> str:
    try:
        return f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return ""


def _frases_periciais_uniao(hons: list[dict[str, Any]]) -> list[str]:
    """Da mais completa à mais curta; a primeira que couber é a usada."""
    com_perito, so_valor = [], []
    for h in hons:
        v = _brl(h.get("valor_informado_brl")) if h.get("valor_informado_brl") else ""
        nome = str(((h.get("credor") or {}) if isinstance(h.get("credor"), dict) else {}).get("nome") or "").strip()
        if v:
            so_valor.append(f"R$ {v}")
            com_perito.append(f"R$ {v}" + (f" (perito {nome})" if nome else ""))
    de_p = (" de " + "; ".join(com_perito)) if com_perito else ""
    de_v = (" de " + " e ".join(so_valor)) if so_valor else ""
    frases = [
        f"{_MARCA_PERICIAIS_UNIAO}{de_p} a cargo da União - parte reclamante sucumbente no objeto da "
        f"perícia e beneficiária da Justiça Gratuita (art. 790-B, § 4º, da CLT).",
        f"{_MARCA_PERICIAIS_UNIAO}{de_v} a cargo da União - parte reclamante beneficiária da Justiça "
        f"Gratuita (art. 790-B, § 4º, da CLT).",
        f"{_MARCA_PERICIAIS_UNIAO}{de_v} a cargo da União (art. 790-B, § 4º, da CLT).",
        f"{_MARCA_PERICIAIS_UNIAO}{de_v} a cargo da União.",
        f"{_MARCA_PERICIAIS_UNIAO} a cargo da União.",
    ]
    return list(dict.fromkeys(frases))


_RE_PERICIAIS = re.compile(r"honor[aá]rios\s+periciais", re.I)
_RE_PELA_UNIAO = re.compile(
    r"(?:pel[ao]|(?:[aà]\s+cargo|[aà]\s+conta|[aà]s\s+expensas|responsabilidade|encargo)\s+d[ao])"
    r"\s+(?:pr[oó]pria\s+)?Uni[aã]o", re.I)
_RE_VALOR_BRL = re.compile(r"R\$\s*([\d.]+,\d{2})")


def _periciais_uniao_no_texto(sentenca_texto: Any) -> tuple[bool, float | None]:
    """A sentença põe os honorários periciais a cargo da União? → (sim, valor).

    Vale a ÚLTIMA passagem "honorários periciais … pela/a cargo da União" (o
    dispositivo vem no fim); a União tem de aparecer até 350 caracteres depois.
    """
    texto = str(sentenca_texto or "")
    achado: tuple[bool, float | None] = (False, None)
    for m in _RE_PERICIAIS.finditer(texto):
        trecho = texto[m.end():m.end() + 350]
        u = _RE_PELA_UNIAO.search(trecho)
        if not u:
            continue
        v = _RE_VALOR_BRL.search(trecho[:u.start()])
        valor = None
        if v:
            try:
                valor = float(v.group(1).replace(".", "").replace(",", "."))
            except ValueError:
                valor = None
        achado = (True, valor)
    return achado


def _norm_periciais_uniao_pelo_texto(data: dict[str, Any], sentenca_texto: str | None = None) -> None:
    """Honorários periciais a cargo da União que a extração não registrou.

    0001097-98 (20/12/2026): a sentença fixou R$ 1.000,00 de honorários
    periciais "arcados pela União Federal"; a prévia saiu sem o honorário e o
    comentário do cálculo sem a frase. Aqui o honorário é reposto com devedor
    União (ou o pericial lançado contra o reclamante é corrigido) e
    `_norm_comentarios_calculo`, logo depois, o converte na frase do comentário.
    Só age com o texto da sentença e sem frase da União já gravada.
    """
    if not isinstance(data, dict) or not sentenca_texto or not str(sentenca_texto).strip():
        return
    sim, valor = _periciais_uniao_no_texto(sentenca_texto)
    if not sim:
        return
    pc = data.get("parametros_calculo") if isinstance(data.get("parametros_calculo"), dict) else {}
    txt = str(pc.get("comentarios_jg") or "")
    i = txt.find(_MARCA_PERICIAIS_UNIAO)
    if i >= 0 and "União" in txt[i:]:
        return
    hons = data.get("honorarios")
    if not isinstance(hons, list):
        hons = []
        data["honorarios"] = hons
    periciais = [h for h in hons if isinstance(h, dict)
                 and str(h.get("tipo_honorario") or "").upper().startswith("PERICIAIS")]
    if any(str(h.get("tipo_devedor") or "").upper() == _DEVEDOR_UNIAO for h in periciais):
        return
    import logging
    _log = logging.getLogger(__name__)
    do_reclamante = [h for h in periciais if str(h.get("tipo_devedor") or "").upper() == "RECLAMANTE"]
    if do_reclamante:
        for h in do_reclamante:
            h["tipo_devedor"] = _DEVEDOR_UNIAO
        _log.warning("Normalizer: honorários periciais lançados contra o reclamante — a sentença os "
                     "põe a cargo da União; devedor corrigido")
        return
    if periciais:
        return  # pericial devido pela reclamada: outra perícia; não mexer
    hons.append({
        "tipo_honorario": "PERICIAIS_OUTROS",
        "tipo_devedor": _DEVEDOR_UNIAO,
        "tipo_valor": "INFORMADO",
        "valor_informado_brl": valor,
        "credor": {"nome": ""},
    })
    _log.warning("Normalizer: sentença fixa honorários periciais a cargo da União (R$ %s) e a "
                 "extração não os registrou — anotados no comentário do cálculo", valor)


def _norm_comentarios_calculo(data: dict[str, Any]) -> dict[str, Any]:
    """Monta `parametros_calculo.comentarios_jg` (campo Comentários de Dados do Cálculo).

    Honorário com devedor União (`RECLAMANTE_ARCADO_PELA_UNIAO`) não tem como ser
    lançado na página Honorários — o PJE-Calc só oferece Reclamante/Reclamado.
    Ele SAI de `honorarios[]` e vira frase neste comentário, depois da frase de
    JG. A frase de JG não é tocada; a da União ocupa só o espaço que sobra.
    Idempotente: sem honorário de origem, a frase já gravada é mantida.
    """
    import logging
    _log = logging.getLogger(__name__)
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict):
        return _norm_comentarios_jg(data)

    # separa a frase da União já gravada (sempre a última) do resto
    txt = pc.get("comentarios_jg")
    cauda = ""
    if isinstance(txt, str):
        i = txt.find(_MARCA_PERICIAIS_UNIAO)
        if i >= 0 and "União" in txt[i:]:
            cauda = txt[i:].strip()
            pc["comentarios_jg"] = txt[:i].strip() or None

    data = _norm_comentarios_jg(data)
    pc = data["parametros_calculo"]
    jg = str(pc.get("comentarios_jg") or "").strip()

    hons = data.get("honorarios")
    da_uniao = [h for h in hons or [] if isinstance(h, dict)
                and str(h.get("tipo_devedor") or h.get("devedor") or "").upper() == _DEVEDOR_UNIAO]
    if da_uniao:
        data["honorarios"] = [h for h in hons if h not in da_uniao]
        espaco = LIMITE_COMENTARIO_CALCULO - (len(jg) + 1 if jg else 0)
        cauda = next((f for f in _frases_periciais_uniao(da_uniao) if len(f) <= espaco), "")
        if cauda:
            _log.warning("Normalizer: %d honorário(s) a cargo da União fora da página Honorários — "
                         "anotado(s) nos comentários do cálculo: %s", len(da_uniao), cauda)
        else:
            _log.warning("Normalizer: honorários periciais a cargo da União NÃO anotados — a frase de "
                         "JG (%d caracteres) não deixa espaço no campo Comentários (255)", len(jg))

    final = " ".join(x for x in (jg, cauda) if x)
    pc["comentarios_jg"] = final or None
    return data


def _eh_aviso_previo(v: dict[str, Any]) -> bool:
    """True se a verba é AVISO PRÉVIO (por característica ou nome/alvo)."""
    p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
    carac = str(p.get("caracteristica") or "").upper()
    alvo = str(v.get("expresso_alvo") or "").upper()
    nome = str(v.get("nome_pjecalc") or "").upper()
    return (
        "AVISO_PREVIO" in carac
        or "AVISO PRÉVIO" in alvo or "AVISO PREVIO" in alvo
        or "AVISO PRÉVIO" in nome or "AVISO PREVIO" in nome
    )


def _norm_aviso_previo_divisor_30(data: dict[str, Any]) -> None:
    """#80-AB — AVISO PRÉVIO CALCULADO deve usar divisor=30 (base DIÁRIA).

    O aviso prévio indenizado é proporcional (Lei 12.506/2011: 30 dias + 3 por
    ano completo). No PJE-Calc isso se traduz em fórmula de base DIÁRIA:
    `valor = base × quantidade(dias) / 30`. A IA às vezes emite
    `divisor=1, quantidade=1` ("1 mês") → só 30 dias, PERDENDO os dias
    proporcionais (ex.: proc. 0001876-87.2025 tinha 33 dias mas saiu 30).

    Regra estrutural: para AVISO PRÉVIO, divisor SEMPRE = 30. Quando divisor≠30,
    força 30 PRESERVANDO o valor — converte a quantidade da unidade antiga
    ("meses") para "dias" (qtd' = qtd × 30 / divisor_antigo). Assim:
      - divisor=1, qtd=1  → divisor=30, qtd=30 (mesmo valor, 30 dias)
      - a IA que já emite divisor=30, qtd=33 é preservada (33 dias corretos).
    """
    if not isinstance(data, dict):
        return
    import logging
    _log = logging.getLogger(__name__)
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    for v in verbas:
        if not isinstance(v, dict) or not _eh_aviso_previo(v):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if str(p.get("valor") or "").upper() != "CALCULADO":
            continue
        fc = p.get("formula_calculado")
        if not isinstance(fc, dict):
            continue
        div = fc.get("divisor")
        if not isinstance(div, dict):
            div = {"tipo": "OUTRO_VALOR", "valor": 30.0}
            fc["divisor"] = div
        try:
            div_val = float(div.get("valor")) if div.get("valor") is not None else None
        except (TypeError, ValueError):
            div_val = None
        if div_val == 30.0:
            continue  # já correto — nada a fazer
        # Preservar o valor: qtd' = qtd × 30 / divisor_antigo
        old_div = div_val if (div_val and div_val > 0) else 1.0
        q = fc.get("quantidade")
        if not isinstance(q, dict):
            q = {"tipo": "INFORMADA", "valor": 1.0}
            fc["quantidade"] = q
        try:
            q_val = float(q.get("valor")) if q.get("valor") is not None else 1.0
        except (TypeError, ValueError):
            q_val = 1.0
        q["valor"] = q_val * 30.0 / old_div
        q.setdefault("tipo", "INFORMADA")
        div["tipo"] = "OUTRO_VALOR"
        div["valor"] = 30.0
        _log.warning(
            "Normalizer #80-AB: AVISO PRÉVIO '%s' divisor %s→30 (qtd %s→%s dias) "
            "— base diária Lei 12.506/2011",
            v.get("nome_pjecalc"), old_div, q_val, q["valor"],
        )


_RE_PRECEDENTE_DANO_MORAL_AJUIZAMENTO = re.compile(r"202-65\.2011\.5\.04\.0030")


def _norm_dano_moral_no_ajuizamento(data: dict[str, Any], sentenca_texto: str | None = None) -> None:
    """Dano moral atualizado DESDE O AJUIZAMENTO ⇒ ocorrência na data do ajuizamento.

    O PJE-Calc corrige a verba a partir da data da ocorrência. Com ocorrência no
    DESLIGAMENTO, a indenização recebe a correção da fase pré-judicial entre a
    dispensa e o ajuizamento, que a sentença não manda (0001097-98, 20/12/2026:
    R$ 14,41 a mais no bruto). A data posterior à dispensa só é aceita com
    ocorrência MENSAL: período de um dia = o ajuizamento, uma ocorrência com o
    valor informado.

    Só quando a sentença manda. Sinais: (1) o texto cita o precedente da SDI-1
    do TST (E-RR-202-65.2011.5.04.0030 — SELIC desde o ajuizamento, afastado o
    critério cindido da Súmula 439); (2) a própria extração pôs o início do
    período no mês do ajuizamento, sem conseguir modelar a ocorrência.
    Idempotente. Ajuizamento anterior à dispensa não é alterado.
    """
    if not isinstance(data, dict):
        return
    pc = data.get("parametros_calculo")
    if not isinstance(pc, dict):
        return
    _meta = data.get("meta")
    if isinstance(_meta, dict) and (_meta.get("preferencias") or {}).get("dano_moral_sumula_439") == "sim":
        return  # o usuário optou pelo critério da Súmula 439
    aj, dem = pc.get("data_ajuizamento"), pc.get("data_demissao")
    d_aj, d_dem = _fer_parse(aj), _fer_parse(dem)
    if not d_aj or not d_dem or d_aj <= d_dem:
        return
    pelo_texto = bool(sentenca_texto) and bool(
        _RE_PRECEDENTE_DANO_MORAL_AJUIZAMENTO.search(str(sentenca_texto)))
    import logging
    _log = logging.getLogger(__name__)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        nome = (str(v.get("nome_pjecalc") or "") + " " + str(v.get("expresso_alvo") or "")).upper()
        if "DANO MORAL" not in nome:
            continue
        p = v.get("parametros")
        if not isinstance(p, dict) or str(p.get("valor") or "").upper() != "INFORMADO":
            continue
        if str(p.get("ocorrencia_pagamento") or "").upper() != "DESLIGAMENTO":
            continue
        d_pi = _fer_parse(p.get("periodo_inicio"))
        pela_extracao = bool(d_pi and (d_pi.year, d_pi.month) == (d_aj.year, d_aj.month)
                             and (d_aj.year, d_aj.month) != (d_dem.year, d_dem.month))
        if not (pelo_texto or pela_extracao):
            continue
        p["ocorrencia_pagamento"] = "MENSAL"
        p["periodo_inicio"] = aj
        p["periodo_fim"] = aj
        _log.warning("Normalizer: DANO MORAL '%s' com atualização desde o ajuizamento — ocorrência "
                     "MENSAL em %s (era DESLIGAMENTO)", v.get("nome_pjecalc"), aj)


def _norm_dano_moral_sumula_439_false(data: dict[str, Any]) -> None:
    """#80-AC — INDENIZAÇÃO POR DANO MORAL: Súmula 439 do TST = FALSE.

    A opção "Juros — Aplicar Súmula nº 439 do TST" deve estar DESMARCADA nas
    verbas de dano moral (o PJE-Calc pode deixá-la marcada por default em verba
    indenizatória, o que anteciparia os juros para a data do ajuizamento). Força
    `juros_aplicar_sumula_439=False` — o bot então desmarca explicitamente.
    """
    if not isinstance(data, dict):
        return
    # Preferência do usuário (modules/preferencias.py) registrada na prévia:
    # ele escolheu aplicar a Súmula 439 quando a sentença é omissa.
    _meta = data.get("meta")
    if isinstance(_meta, dict) and (_meta.get("preferencias") or {}).get("dano_moral_sumula_439") == "sim":
        return
    import logging
    _log = logging.getLogger(__name__)
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    for v in verbas:
        if not isinstance(v, dict):
            continue
        nome = str(v.get("nome_pjecalc") or "").upper()
        alvo = str(v.get("expresso_alvo") or "").upper()
        if "DANO MORAL" not in nome and "DANO MORAL" not in alvo:
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        if p.get("juros_aplicar_sumula_439") is not False:
            p["juros_aplicar_sumula_439"] = False
            _log.warning(
                "Normalizer #80-AC: DANO MORAL '%s' → juros_aplicar_sumula_439=False",
                v.get("nome_pjecalc"),
            )


def _carga_horaria_mensal_do_cartao(data: dict[str, Any]) -> float | None:
    """Extrai a carga horária mensal (jornada_mensal_media) do 1º cartão de
    ponto com esse dado. Retorna float ou None."""
    cartoes = data.get("cartoes_de_ponto")
    candidatos = list(cartoes) if isinstance(cartoes, list) else []
    cp_sing = data.get("cartao_de_ponto")
    if isinstance(cp_sing, dict):
        candidatos.append(cp_sing)
    for cp in candidatos:
        if not isinstance(cp, dict):
            continue
        jp = cp.get("jornada_padrao")
        if not isinstance(jp, dict):
            continue
        raw = jp.get("jornada_mensal_media")
        if raw is None:
            continue
        try:
            val = float(str(raw).replace(".", "").replace(",", ".")) if isinstance(raw, str) else float(raw)
        except (TypeError, ValueError):
            continue
        if val and val > 0:
            return round(val, 2)
    return None


def _norm_divisor_cartao_para_carga_horaria(data: dict[str, Any]) -> None:
    """#80-AF — DIVISOR IMPORTADA_DO_CARTAO → OUTRO_VALOR (carga horária fixa).

    Para verbas CALCULADO (ex.: ADICIONAL NOTURNO), a IA às vezes emite
    `divisor.tipo=IMPORTADA_DO_CARTAO`. Isso é incorreto: o divisor é a CARGA
    HORÁRIA MENSAL (base do valor-hora), um número fixo — não uma coluna do
    cartão (que pode ser 0 em meses sem aquela grandeza, gerando "divisor zero"
    e ocorrências desativadas; e o save trava com "Campo obrigatório: Cartão de
    Ponto" pois o bot só vincula a coluna da QUANTIDADE). A QUANTIDADE segue
    IMPORTADA_DO_CARTAO (horas noturnas/extras). Coage o divisor para
    OUTRO_VALOR com a carga horária mensal do cartão (ou 220 default).
    """
    if not isinstance(data, dict):
        return
    import logging
    _log = logging.getLogger(__name__)
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    carga = _carga_horaria_mensal_do_cartao(data) or 220.0
    for v in verbas:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict) or str(p.get("valor") or "").upper() != "CALCULADO":
            continue
        fc = p.get("formula_calculado")
        if not isinstance(fc, dict):
            continue
        div = fc.get("divisor")
        if not isinstance(div, dict):
            continue
        if str(div.get("tipo") or "").upper() != "IMPORTADA_DO_CARTAO":
            continue
        # #80-DK — EXCEÇÃO: parcela VARIÁVEL (Súmula 340) com coluna declarada.
        # Receita do calculista (0001156-86): comissões ÷ "Hs Trabalhadas" do
        # cartão = valor-hora da parcela variável. O bot agora vincula a coluna
        # do DIVISOR (mini-crud Incluir + verificação) — a razão original desta
        # coerção ("o bot só vincula a coluna da QUANTIDADE") não vale aqui.
        if _sa_upper(p.get("parcela")) == "VARIAVEL" and div.get("tipo_cartao_ponto"):
            _log.info(
                "Normalizer #80-AF: verba '%s' parcela VARIAVEL mantém divisor "
                "IMPORTADA_DO_CARTAO/%s (#80-DK)", v.get("nome_pjecalc"), div.get("tipo_cartao_ponto"),
            )
            continue
        div["tipo"] = "OUTRO_VALOR"
        div["valor"] = carga
        div["tipo_cartao_ponto"] = None
        _log.warning(
            "Normalizer #80-AF: verba '%s' divisor IMPORTADA_DO_CARTAO → "
            "OUTRO_VALOR=%s (carga horária mensal) — evita divisor zero",
            v.get("nome_pjecalc"), carga,
        )


def _norm_reflexos_pos_contratuais_manual(data: dict[str, Any]) -> None:
    """#80-AG — reflexos de verba PÓS-CONTRATUAL viram estrategia "manual".

    Caso proc. 0000706-46 (estabilidade gestante): a IA emitiu os 3 reflexos
    (13º, Férias+1/3, FGTS) com `estrategia_reflexa=checkbox_painel`. Mas o
    PJE-Calc NÃO pré-cadastra candidatos de reflexo no painel "Exibir" para
    verba adaptada pós-contratual — o bot tentava o checkbox ×3, caía no
    fallback tardio e os reflexos se perdiam. Fluxo correto (CLAUDE.md,
    "Reflexos pós-contratuais"): cada reflexo é uma verba MANUAL Tipo=REFLEXO
    com característica própria (Férias+1/3→FERIAS, 13º→DECIMO_TERCEIRO_SALARIO,
    FGTS→COMUM) e período = período da principal.

    Detecção de principal pós-contratual (qualquer um):
      • periodo_inicio da verba POSTERIOR à data_demissao; OU
      • nome/nome_sentenca contém ESTABILIDADE ou Lei 9.029.
    """
    if not isinstance(data, dict):
        return
    import logging
    from datetime import datetime as _dt
    _log = logging.getLogger(__name__)
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    pc = data.get("parametros_calculo") if isinstance(data.get("parametros_calculo"), dict) else {}
    dem = pc.get("data_demissao")
    d_dem = None
    try:
        d_dem = _dt.strptime(dem, "%d/%m/%Y") if dem else None
    except (ValueError, TypeError):
        d_dem = None

    def _eh_pos_contratual(v: dict) -> bool:
        nome = f"{v.get('nome_pjecalc') or ''} {v.get('nome_sentenca') or ''}".upper()
        if "ESTABILIDADE" in nome or "9.029" in nome or "9029" in nome:
            return True
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        pi = p.get("periodo_inicio")
        if d_dem and pi:
            try:
                return _dt.strptime(pi, "%d/%m/%Y") > d_dem
            except (ValueError, TypeError):
                pass
        return False

    def _caracteristica_por_nome(nome_r: str) -> str:
        # #80-AG-11 (empírico, run 11 proc. 0000706-46.2026): característica FERIAS/
        # DECIMO_TERCEIRO TRAVA o radio de ocorrência (disabled) em DEZEMBRO/
        # PERÍODO AQUISITIVO — e o PJE-Calc REJEITA período pós-demissão p/
        # ocorrências ≠ Mensal. Beco sem saída p/ reflexo pós-contratual.
        # Solução: COMUM + MENSAL (como o FGTS, que salva) com fórmula de avos
        # mensais (qtd=1, div=12 → base/12 por mês; 12 meses = integral ✓).
        return "COMUM"

    for v in verbas:
        if not isinstance(v, dict) or not _eh_pos_contratual(v):
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        for r in v.get("reflexos") or []:
            if not isinstance(r, dict):
                continue
            mudou = False
            if r.get("estrategia_reflexa") != "manual":
                r["estrategia_reflexa"] = "manual"
                mudou = True
            ov = r.get("parametros_override")
            if not isinstance(ov, dict):
                ov = {}
                r["parametros_override"] = ov
            if not ov.get("caracteristica"):
                ov["caracteristica"] = _caracteristica_por_nome(r.get("nome") or "")
                mudou = True
            # #80-AG-9: Ocorrência de Pagamento = MENSAL — o PJE-Calc REJEITA
            # "data final > demissão" para ocorrências ≠ Mensal, e o reflexo
            # pós-contratual PRECISA do período além da demissão. (FGTS passava
            # porque COMUM defaulta MENSAL; 13º/FÉRIAS defaultavam DEZEMBRO/
            # PERÍODO AQUISITIVO e o save falhava.)
            if not ov.get("ocorrencia_pagamento"):
                ov["ocorrencia_pagamento"] = "MENSAL"
                mudou = True
            # Período do reflexo = período da principal (pós-contratual)
            if not ov.get("periodo_inicio") and p.get("periodo_inicio"):
                ov["periodo_inicio"] = p["periodo_inicio"]
                mudou = True
            if not ov.get("periodo_fim") and p.get("periodo_fim"):
                ov["periodo_fim"] = p["periodo_fim"]
                mudou = True
            if mudou:
                _log.warning(
                    "Normalizer #80-AG: reflexo '%s' de '%s' (pós-contratual) → "
                    "estrategia=manual, caracteristica=%s, periodo=%s→%s",
                    r.get("nome"), v.get("nome_pjecalc"),
                    ov.get("caracteristica"), ov.get("periodo_inicio"), ov.get("periodo_fim"),
                )


def _norm_reflexos_expresso_saneados(data: dict[str, Any]) -> None:
    """#80-AJ — reflexos Expresso (checkbox_painel) de verba IN-CONTRATO:
    sanear o `expresso_reflex_alvo` p/ casar com o rótulo real do checkbox
    e REMOVER reflexos "FGTS SOBRE X" (que não existem como checkbox).

    Caso proc. 0000905-05 (02/07/2026): dos 5 reflexos da HORAS
    EXTRAS 50%, só 3 (Aviso/Férias/13º) casaram o checkbox no painel "Exibir";
    RSR e FGTS caíram no fallback MANUAL (indevido — reflexo de HE deve ser
    SEMPRE Expresso; o manual é EXCEÇÃO reservada a verba pós-contratual).
    Duas causas, ambas estruturais:

    1. RSR: a IA emitiu `expresso_reflex_alvo` com o qualificador
       "(COMISSIONISTA)" — "REPOUSO SEMANAL REMUNERADO (COMISSIONISTA) SOBRE
       HORAS EXTRAS 50%". O painel rotula o candidato SEM esse parêntese, e o
       matcher (`txt.includes(alvo)`) falha porque o alvo é MAIS LONGO que o
       rótulo. Fix: remover qualificadores entre parênteses do alvo.

    2. FGTS: "FGTS SOBRE <verba>" NÃO é um checkbox de reflexo no painel — os
       candidatos que o PJE-Calc pré-cadastra p/ HE são RSR/Aviso/Férias/13º/
       Multa477 (nunca FGTS). O FGTS sobre a verba já é computado pela seção
       FGTS (incidência SOBRE_O_TOTAL_DEVIDO compõe todas as verbas na base).
       Um reflexo "FGTS sobre X" à parte é REDUNDANTE (dupla contagem) e sem
       checkbox → cai no manual e falha. Fix: remover o reflexo; o FGTS incide
       via a seção FGTS.

    ⚠ Só toca reflexos `checkbox_painel` (in-contrato). Reflexos `manual` já
    foram coagidos por `_norm_reflexos_pos_contratuais_manual` (estabilidade)
    e são preservados — inclusive o FGTS SOBRE INDENIZAÇÃO manual do proc. 0000706-46.2026.
    Por isso DEVE rodar DEPOIS daquele.
    """
    if not isinstance(data, dict):
        return
    import logging
    import re as _re
    _log = logging.getLogger(__name__)
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return

    def _sanear_alvo(alvo: str) -> str:
        # Remove "(QUALQUER COISA)" e colapsa espaços.
        s = _re.sub(r"\s*\([^)]*\)\s*", " ", alvo or "")
        return _re.sub(r"\s+", " ", s).strip()

    for v in verbas:
        if not isinstance(v, dict):
            continue
        reflexos = v.get("reflexos")
        if not isinstance(reflexos, list) or not reflexos:
            continue
        novos: list = []
        for r in reflexos:
            if not isinstance(r, dict):
                novos.append(r)
                continue
            estrat = (r.get("estrategia_reflexa") or "checkbox_painel").lower()
            # Preservar reflexos manuais (pós-contratual) intocados.
            if estrat != "checkbox_painel":
                novos.append(r)
                continue
            alvo = r.get("expresso_reflex_alvo") or ""
            alvo_saneado = _sanear_alvo(alvo)
            nome = (r.get("nome") or "").upper()
            # (2) FGTS sobre verba: não é reflexo checkbox — remover.
            _eh_fgts = (
                alvo_saneado.upper().startswith("FGTS SOBRE")
                or (nome.startswith("FGTS") and "SOBRE" in nome)
            )
            if _eh_fgts:
                _log.warning(
                    "Normalizer #80-AJ: reflexo '%s' de '%s' REMOVIDO — FGTS "
                    "sobre verba não é checkbox de reflexo; incide via seção "
                    "FGTS (SOBRE_O_TOTAL_DEVIDO). Reflexo à parte = dupla "
                    "contagem.", r.get("nome"), v.get("nome_pjecalc"),
                )
                continue
            # (1) Sanear qualificador entre parênteses no alvo do checkbox.
            if alvo_saneado != alvo:
                r["expresso_reflex_alvo"] = alvo_saneado
                _log.warning(
                    "Normalizer #80-AJ: reflexo '%s' — alvo saneado "
                    "'%s' → '%s' (qualificador entre parênteses não existe no "
                    "rótulo do checkbox do painel).",
                    r.get("nome"), alvo, alvo_saneado,
                )
            novos.append(r)
        if len(novos) != len(reflexos):
            v["reflexos"] = novos


def _norm_gerar_diferenca_com_valor_pago(data: dict[str, Any]) -> None:
    """#80-EA — verba com VALOR PAGO ⇒ `gerar_principal`/`gerar_reflexa` = DIFERENCA.

    **0000725-37 (02/10/2026):** a IA emitiu as duas DIFERENÇAS
    SALARIAIS (piso CCT × salário pago, `valor_pago.tipo=CALCULADO` sobre o
    histórico SALARIO BASE) com `gerar_reflexa="DEVIDO"` e
    `gerar_principal="DEVIDO"`. No PJE-Calc "Gerar Reflexa: Devido" faz os
    reflexos incidirem sobre o DEVIDO BRUTO (o piso inteiro, R$ 2.808,98/mês)
    em vez da DIFERENÇA (R$ 195,09): 13º/férias/periculosidade/HE saíram
    ~14× maiores e o cálculo liquidou ~R$ 280 mil contra R$ 31 mil do
    definitivo. O calculista trocou os dois radios para DIFERENÇA à mão.

    Regra: sempre que a verba carrega um valor pago a abater — `valor_pago`
    CALCULADO (histórico) ou INFORMADO com `valor_brl > 0` — os dois radios
    são DIFERENCA. Sem valor pago, DEVIDO ≡ DIFERENÇA e nada é tocado.
    Exceção: verbas de DEDUÇÃO ("VALOR PAGO - …", "DEVOLUÇÃO …"), em que o
    valor vive em `valor_pago` por desenho (#80-AD) — o default do Expresso
    é preservado.
    """
    if not isinstance(data, dict):
        return
    import logging
    _log = logging.getLogger(__name__)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        alvo = f"{v.get('expresso_alvo') or ''} {v.get('nome_pjecalc') or ''}".upper()
        if "VALOR PAGO" in alvo or "DEVOLU" in alvo or "DEDU" in alvo:
            continue
        vp = p.get("valor_pago")
        if not isinstance(vp, dict):
            continue
        tipo = str(vp.get("tipo") or "").upper()
        try:
            valor = float(vp.get("valor_brl") or 0)
        except (TypeError, ValueError):
            valor = 0.0
        tem_pago = tipo == "CALCULADO" or (tipo == "INFORMADO" and valor > 0)
        if not tem_pago:
            continue
        mudou = []
        for campo in ("gerar_reflexa", "gerar_principal"):
            if str(p.get(campo) or "DIFERENCA").upper() != "DIFERENCA":
                mudou.append(f"{campo}={p.get(campo)}")
                p[campo] = "DIFERENCA"
        if mudou:
            _log.warning(
                "Normalizer #80-EA: verba '%s' tem valor pago (%s) mas %s → "
                "coagido para DIFERENCA (com DEVIDO os reflexos incidem sobre o "
                "devido bruto, não sobre a diferença — 0000725-37)",
                v.get("nome_pjecalc"), tipo, ", ".join(mudou),
            )


_FER_NAO_GOZADAS_RE = None


def _dispositivo_da_sentenca(texto: str | None) -> str | None:
    """Trecho do DISPOSITIVO (título executivo). None se não identificável."""
    import re
    if not texto or not str(texto).strip():
        return None
    t = str(texto)
    m = None
    for m in re.finditer(r"\bDISPOSITIVO\b", t):
        pass
    if m is None:
        for m in re.finditer(
            r"(?i)\b(diante do exposto|ante o exposto|isto posto|pelo exposto|"
            r"posto isso|em face do exposto)\b", t):
            pass
    if m is None:
        return None
    return t[m.start():]


def _clausulas(disp: str) -> list[str]:
    import re
    return [c for c in re.split(r";|\n|\.\s", disp) if c.strip()]


_NEGA_RE = r"improced|indefer|rejeit|n[ãa]o\s+conhe|exclu[ií]"


def _norm_escopo_condenacao_pelo_dispositivo(
    data: dict[str, Any], sentenca_texto: str | None = None
) -> None:
    """Salvaguarda #80-EJ: escopo de 13º e FÉRIAS conforme o DISPOSITIVO.

    0001484-16 (04/12/2026): o dispositivo condenou só o "décimo terceiro
    salário proporcional de 2026" e "as férias dos períodos aquisitivos
    2025/2026 ... e 2026/2027"; os anos anteriores ficaram APENAS com
    diferenças reflexas das comissões (reflexos da verba COMISSÃO). A IA
    misturou as duas coisas: deixou o 13º com o período 2021→2026 e marcou
    `deferido=true` nos PAs gozados 2021/22–2024/25 — R$ 14,2 mil a maior.

    Age só com sinal INEQUÍVOCO do dispositivo (cláusulas de improcedência e
    de reflexos são ignoradas):
    - 13º: a ÚNICA condenação principal em 13º é "proporcional de AAAA" ⇒
      `periodo_inicio` = 01/01/AAAA (só ESTREITA; o _norm_13 grava a janela);
    - FÉRIAS: cláusula que lista PAs ("períodos aquisitivos 2025/2026 ... e
      2026/2027", aceita faixa "2019/2020 a 2022/2023") ⇒ `deferido` = PA
      listado. O período da verba é então estreitado pelo #80-CY, que usa a
      DATA DA OCORRÊNCIA (gozo/desligamento) — não o início do PA: o PA
      anterior, gozado dentro do PA deferido, ficaria dentro do período.
    """
    import re
    import logging
    _log = logging.getLogger(__name__)
    disp = _dispositivo_da_sentenca(sentenca_texto)
    if not disp:
        return
    verbas = data.get("verbas_principais")
    pc = data.get("parametros_calculo") or {}
    dem_d = _fer_parse(pc.get("data_demissao") if isinstance(pc, dict) else None)

    # ── 13º ────────────────────────────────────────────────────────────────
    r13 = r"(?:d[ée]cimo[\s-]+terceiro|\b13\s*[ºo°ª])"
    anos_prop: set[int] = set()
    outro_13 = False
    for cl in _clausulas(disp):
        low = cl.lower()
        for m in re.finditer(r13 + r"(?:\s+sal[áa]rios?)?", low):
            antes = low[:m.start()]
            depois = low[m.end():m.end() + 40]
            if re.search(_NEGA_RE, antes) or re.search(r"reflex", antes):
                continue
            mp = re.match(
                r"\s*(?:\(?s\)?\s*)?proporcion\w*\s+(?:de|do\s+ano\s+de|"
                r"referente\s+(?:a|ao\s+ano\s+de))?\s*(\d{4})", depois)
            if mp:
                anos_prop.add(int(mp.group(1)))
            else:
                # menção de 13º principal sem "proporcional de AAAA" ⇒ ambíguo
                outro_13 = True
    if (isinstance(verbas, list) and len(anos_prop) == 1 and not outro_13
            and dem_d is not None):
        ano = next(iter(anos_prop))
        if ano in (dem_d.year, dem_d.year + 1):
            from datetime import datetime as _dt
            alvo = _dt(ano, 1, 1)
            for v in verbas:
                p = v.get("parametros") if isinstance(v, dict) else None
                if not isinstance(p, dict):
                    continue
                if p.get("caracteristica") != "DECIMO_TERCEIRO_SALARIO":
                    continue
                pi = _fer_parse(p.get("periodo_inicio"))
                if pi is None or pi >= alvo:
                    continue
                antigo = p.get("periodo_inicio")
                p["periodo_inicio"] = alvo.strftime("%d/%m/%Y")
                _log.warning(
                    "Normalizer #80-EJ: 13º '%s' — dispositivo condena só o "
                    "proporcional de %d ⇒ periodo_inicio %s → %s",
                    v.get("nome_pjecalc"), ano, antigo, p["periodo_inicio"],
                )
    elif anos_prop and outro_13:
        _log.info("Normalizer #80-EJ: 13º — dispositivo com outras condenações "
                  "de 13º além do proporcional %s; período não alterado",
                  sorted(anos_prop))

    # ── FÉRIAS ─────────────────────────────────────────────────────────────
    fer = data.get("ferias") or {}
    periodos = fer.get("periodos") if isinstance(fer, dict) else None
    if not isinstance(periodos, list) or not periodos:
        return
    anos_pa: set[int] = set()
    for cl in _clausulas(disp):
        low = cl.lower()
        mf = re.search(r"f[ée]rias", low)
        if not mf:
            continue
        antes = low[:mf.start()]
        if re.search(_NEGA_RE, antes) or re.search(r"reflex", antes):
            continue
        resto = low[mf.start():]
        if not re.search(r"aquisitiv", resto):
            continue
        for a1, _b1, a2, _b2 in re.findall(
                r"(\d{4})\s*/\s*(\d{4})\s+a\s+(\d{4})\s*/\s*(\d{4})", resto):
            anos_pa.update(range(int(a1), int(a2) + 1))
        for a, b in re.findall(r"(\d{4})\s*/\s*(\d{4})", resto):
            if int(b) == int(a) + 1:
                anos_pa.add(int(a))
    if not anos_pa:
        return
    mudou = []
    for pa in periodos:
        if not isinstance(pa, dict):
            continue
        ini = _fer_parse(pa.get("periodo_aquisitivo_inicio"))
        if ini is None:
            continue
        novo = ini.year in anos_pa
        if pa.get("deferido") is not novo:
            mudou.append(f"{pa.get('periodo_aquisitivo_inicio')}:{pa.get('deferido')}→{novo}")
            pa["deferido"] = novo
    if mudou:
        _log.warning(
            "Normalizer #80-EJ: FÉRIAS — dispositivo defere os PAs %s ⇒ "
            "deferido ajustado: %s",
            sorted(f"{a}/{a + 1}" for a in anos_pa), mudou,
        )


def _sentenca_fala_de_ferias_nao_gozadas(texto: str | None) -> bool:
    """Sinal textual de férias NÃO fruídas (vencidas/dobra/indenizadas)."""
    global _FER_NAO_GOZADAS_RE
    if not texto:
        return False
    import re as _re
    import unicodedata as _ud
    if _FER_NAO_GOZADAS_RE is None:
        _FER_NAO_GOZADAS_RE = _re.compile(
            r"ferias\s+(vencidas|nao\s+gozad|nao\s+usufru|nao\s+conced|nao\s+fru|em\s+dobro)"
            r"|(nao\s+gozad|nao\s+usufru|nao\s+conced|nao\s+fru)\w*\s+(as\s+)?ferias"
            r"|dobra\s+d[ae]s?\s+ferias|ferias\s+indenizadas"
        )
    t = _ud.normalize("NFD", str(texto)).encode("ascii", "ignore").decode().lower()
    return bool(_FER_NAO_GOZADAS_RE.search(t))


def _norm_ferias_situacao_coerente_com_contrato(
    data: dict[str, Any], sentenca_texto: str | None = None
) -> None:
    """#80-EB — PA cujo concessivo terminou ANTES da dispensa é GOZADAS.

    **0000725-37 (02/10/2026) — reflexo de férias ZERADO.** A
    sentença deferiu reflexos da diferença salarial em "férias + 1/3 dos PAs
    2020/2021, 2021/2022 e 2022/2023". A IA marcou os três como
    `situacao=INDENIZADAS` (usou a situação como sinônimo de "deferido" —
    #80-DC). O PJE-Calc apura férias INDENIZADAS na data da RESCISÃO, com a
    remuneração daquele momento (CLT art. 146): a diferença salarial já não
    existia em 04/2026 → base 0 → reflexo R$ 0,00 nos três PAs. Quando o
    calculista trocou 2020/21 e 2021/22 para GOZADAS (a sugestão do próprio
    PJE-Calc), os reflexos apareceram (R$ 65,03 + R$ 151,73 — média do PA);
    o PA 2022/23 ficou INDENIZADAS e seguiu zerado, "mesmo após várias
    tentativas de ajuste".

    Regra (manual §7): concessivo terminado em/antes do desligamento ⇒
    GOZADAS. Coage `INDENIZADAS` → `GOZADAS` nesses PAs (preservando
    `deferido`) SALVO quando há evidência de férias NÃO fruídas: a sentença
    fala em férias vencidas/não gozadas/em dobro/indenizadas, há verba
    principal de FÉRIAS cobrindo o PA, ou o PA tem `dobra`/gozo declarado.
    Também normaliza o FIM de PA completo para exatamente 1 ano (a IA
    gravou 26/08/2024→02/04/2026 num PA que vai até 25/08/2025 — só o último
    PA, proporcional, termina na dispensa).
    """
    fer = data.get("ferias")
    if not isinstance(fer, dict) or not isinstance(fer.get("periodos"), list):
        return
    pc = data.get("parametros_calculo") if isinstance(data.get("parametros_calculo"), dict) else {}
    dem_d = _fer_parse(pc.get("data_demissao"))
    if not dem_d:
        return
    import logging
    from datetime import timedelta as _td
    _log = logging.getLogger(__name__)

    # verbas principais de FÉRIAS (vencidas/dobra) — cobrem PAs não fruídos
    periodos_ferias_verba = []
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        nome = f"{v.get('expresso_alvo') or ''} {v.get('nome_pjecalc') or ''} {v.get('nome_sentenca') or ''}".upper()
        if "FÉRIAS" not in nome and "FERIAS" not in nome:
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        pi, pf = _fer_parse(p.get("periodo_inicio")), _fer_parse(p.get("periodo_fim"))
        if pi and pf:
            periodos_ferias_verba.append((pi, pf))
    sentenca_nao_gozadas = _sentenca_fala_de_ferias_nao_gozadas(sentenca_texto)

    for pa in fer["periodos"]:
        if not isinstance(pa, dict):
            continue
        ini = _fer_parse(pa.get("periodo_aquisitivo_inicio"))
        if not ini:
            continue
        fim_1ano = _fer_mais_anos(ini, 1) - _td(days=1)
        proporcional = fim_1ano > dem_d
        # (a) PA completo tem exatamente 1 ano
        fim = _fer_parse(pa.get("periodo_aquisitivo_fim"))
        if not proporcional and fim and fim != fim_1ano:
            _log.warning(
                "Normalizer #80-EB: PA %s terminava em %s — PA completo tem 1 ano; "
                "fim corrigido para %s", pa.get("periodo_aquisitivo_inicio"),
                pa.get("periodo_aquisitivo_fim"), fim_1ano.strftime("%d/%m/%Y"),
            )
            pa["periodo_aquisitivo_fim"] = fim_1ano.strftime("%d/%m/%Y")
            pa["periodo_concessivo_inicio"] = (fim_1ano + _td(days=1)).strftime("%d/%m/%Y")
            pa["periodo_concessivo_fim"] = _fer_mais_anos(fim_1ano, 1).strftime("%d/%m/%Y")
        if proporcional:
            continue
        # (a2) GOZADAS sem gozo declarado num PA cujo concessivo ainda corre
        # na dispensa: o PJE-Calc não salva a aba (o gozo é obrigatório e o
        # sugerido cai depois da demissão — "O período deve estar contido
        # entre a Data Inicial do Período Aquisitivo e a Data de Demissão"), e
        # a aba INTEIRA fica com a sugestão default. A sugestão do próprio
        # PJE-Calc para esse PA é INDENIZADAS (manual §7). `deferido` intocado.
        _conc_fim_a2 = _fer_parse(pa.get("periodo_concessivo_fim")) or _fer_mais_anos(fim_1ano, 1)
        _tem_gozo = any(isinstance(pa.get(k), dict) and pa[k].get("data_inicio")
                        for k in ("gozo_1", "gozo_2", "gozo_3"))
        if (str(pa.get("situacao") or "").upper() == "GOZADAS" and not _tem_gozo
                and _conc_fim_a2 > dem_d):
            _log.warning(
                "Normalizer: PA %s GOZADAS sem gozo declarado e concessivo até %s (após a "
                "dispensa) — situação ajustada para INDENIZADAS (o PJE-Calc recusa a aba)",
                pa.get("periodo_aquisitivo_inicio"), _conc_fim_a2.strftime("%d/%m/%Y"))
            pa["situacao"] = "INDENIZADAS"
            continue
        # (b) INDENIZADAS num PA cujo concessivo terminou antes da dispensa
        if str(pa.get("situacao") or "").upper() != "INDENIZADAS":
            continue
        conc_fim = _fer_parse(pa.get("periodo_concessivo_fim")) or _fer_mais_anos(fim_1ano, 1)
        if conc_fim > dem_d:
            continue  # o PJE-Calc sugere INDENIZADAS — nada a fazer
        gozo = pa.get("gozo_1") if isinstance(pa.get("gozo_1"), dict) else None
        if gozo and (gozo.get("data_inicio") or gozo.get("data_fim")):
            continue  # fruição declarada (gozo parcial/dobra) — não mexer
        if pa.get("dobra"):
            continue
        if sentenca_nao_gozadas:
            continue
        if any(pi <= fim_1ano and pf >= ini for pi, pf in periodos_ferias_verba):
            continue  # férias condenadas como verba própria cobrem este PA
        if pa.get("deferido") is None:
            pa["deferido"] = _fer_deferido(pa)  # resolver ANTES de mudar o FATO
        pa["situacao"] = "GOZADAS"
        _log.warning(
            "Normalizer #80-EB: PA %s→%s INDENIZADAS com concessivo encerrado em %s "
            "(antes da dispensa %s) → GOZADAS (sugestão do PJE-Calc; `deferido=%s` "
            "preservado). INDENIZADAS aqui zera o reflexo de férias — 0000725-37",
            pa.get("periodo_aquisitivo_inicio"), pa.get("periodo_aquisitivo_fim"),
            conc_fim.strftime("%d/%m/%Y"), dem_d.strftime("%d/%m/%Y"), pa.get("deferido"),
        )


# Tipos de reflexo que o PJE-Calc pré-cadastra como CHECKBOX no painel
# "Exibir" das verbas Expresso (observado em DIFERENÇA SALARIAL, HE, adicionais,
# rescisórias). Qualquer outro tipo NÃO tem checkbox e precisa ser verba
# Manual Tipo=REFLEXO (#80-EC).
_REFLEXOS_COM_CHECKBOX_EXPRESSO = (
    "13", "DÉCIMO TERCEIRO", "DECIMO TERCEIRO", "FÉRIAS", "FERIAS",
    "AVISO PRÉVIO", "AVISO PREVIO", "MULTA DO ARTIGO 477", "MULTA DO ART. 477",
    "MULTA 477", "MULTA DO ARTIGO 467", "MULTA DO ART. 467", "MULTA 467",
    "REPOUSO SEMANAL", "RSR", "DSR", "DESCANSO SEMANAL",
)


def _reflexo_tipo(nome: str) -> str:
    """Prefixo do reflexo antes de ' SOBRE ' (o TIPO: 13º, Férias, HE…)."""
    n = (nome or "").upper().strip()
    return n.split(" SOBRE ")[0].strip() if " SOBRE " in n else n


_OJ394_CORTE = (2023, 3, 20)  # horas extras trabalhadas a partir de 20/03/2023
_OJ394_SUFIXO = " - OJ 394"
_OJ394_RE = None
_OJ394_NEG_RE = None


def _menciona_oj_394(texto: Any) -> bool:
    """A sentença determina a repercussão do repouso MAJORADO pelas horas
    extras nas demais parcelas (OJ 394 da SDI-1, redação de 2023)? Vale a
    referência à OJ, ao precedente (IRR 9 do TST — IncJulgRREmbRep 10169-57.2013.5.05.0024)
    ou a descrição da própria dinâmica. Menção negada na vizinhança
    ("não repercute", "indefiro", "afasta") não conta."""
    global _OJ394_RE, _OJ394_NEG_RE
    import re as _re
    if _OJ394_RE is None:
        _OJ394_RE = _re.compile(
            r"(?:\bOJ\s*-?\s*(?:N[O.]?\s*)?394\b"
            r"|ORIENTACAO\s+JURISPRUDENCIAL\s+(?:N[O.]?\s*)?394\b"
            r"|10169-57\.2013"
            # IRR 9 do TST = precedente do entendimento atual da OJ 394
            r"|\bIRR\s*-?\s*(?:N[O.]?\s*)?0*9\b"
            r"|\bTEMA\s+(?:REPETITIVO\s+)?(?:N[O.]?\s*)?0*9\s+(?:DE\s+IRR\s+)?DO\s+(?:C\.\s*)?TST\b"
            r"|\bTEMA\s+REPETITIVO\s+(?:N[O.]?\s*)?0*9\b"
            r"|MAJORACAO\s+DO\s+(?:VALOR\s+DO\s+)?(?:REPOUSO|RSR|DSR|DESCANSO)[^.]{0,200}(?:REPERCUT|REFLET|INCID|INTEGR)"
            r"|(?:REPOUSO|RSR|DSR|DESCANSO)[^.]{0,80}MAJORAD[^.]{0,160}(?:REPERCUT|REFLET|INCID|INTEGR))"
        )
        _OJ394_NEG_RE = _re.compile(
            r"(?:\bNAO\s+(?:SE\s+)?(?:APLIC|INCID|REPERCUT|REFLET|CABE|HA\b|DEVE)"
            r"|\bSEM\s+(?:APLICA|REPERCUSS|REFLEX)|\bINAPLIC|\bAFAST|\bDESCAB|\bINDEFIR|\bINDEFER|\bIMPROCED"
            # entendimento ANTIGO da OJ 394 (horas anteriores a 20/03/2023)
            r"|\bINDEVID|\bVEDA|\bSOB\s+PENA\s+DE|\bREDACAO\s+(?:ANTERIOR|ANTIGA|ORIGINAL))"
        )
    t = _sa_upper(texto)
    for m in _OJ394_RE.finditer(t):
        if not _OJ394_NEG_RE.search(t[max(0, m.start() - 70): m.end() + 70]):
            return True
    return False


def _oj394_tipo_reflexo(r: dict) -> str:
    """'RSR' | 'ALVO' (13º, férias, aviso) | '' para um reflexo."""
    n = _sa_upper(r.get("expresso_reflex_alvo") or r.get("nome"))
    if n.startswith(("REPOUSO SEMANAL", "RSR", "DSR", "DESCANSO SEMANAL")):
        return "RSR"
    if n.startswith(("13", "DECIMO TERCEIRO", "FERIAS", "AVISO PREVIO")):
        return "ALVO"
    return ""


def _oj394_eh_hora_extra(v: dict) -> bool:
    """A verba é de horas extras? A OJ 394 trata da integração das HORAS EXTRAS
    habituais no repouso. Caixa de melhorias, registro 4 (30/12/2026): com o
    Tema 9 citado no texto, uma diferença de remuneração variável de valor
    mensal foi dividida em 20/03/2023, março ficou nas duas verbas e o repouso
    passou a repercutir sem determinação da sentença."""
    for chave in ("nome_pjecalc", "expresso_alvo", "nome_sentenca"):
        n = _sa_upper(v.get(chave))
        if any(s in n for s in ("HORA EXTRA", "HORAS EXTRAS", "HORAS SUPLEMENTARES",
                                "SOBREJORNADA", "SOBRELABOR", "EXTRAORDINARI")):
            return True
    return False


_OJ394_NAO = "nao_dividir_oj_394"


def _oj394_desfaz(verbas: list) -> None:
    """Desfaz a divisão da verba marcada com `parametros.nao_dividir_oj_394`.

    Caixa de melhorias, registro 4: a regra roda de novo a cada alteração e na
    confirmação, de modo que apagar a 2ª verba e devolver o período à 1ª não
    adiantava: a divisão voltava. Com a marca (na 1ª ou na 2ª), as duas voltam
    a ser uma, com o período inteiro e os meses das duas, sem o repouso na
    base dos reflexos; e a marca fica na verba, para a regra não a dividir de
    novo."""
    def _meses(alvo: Any, fonte: Any) -> None:
        a = alvo.get("ocorrencias_override") if isinstance(alvo, dict) else None
        f = fonte.get("ocorrencias_override") if isinstance(fonte, dict) else None
        if isinstance(a, dict) and isinstance(f, dict) and isinstance(f.get("valores_mensais"), list):
            a["valores_mensais"] = list(a.get("valores_mensais") or []) + f["valores_mensais"]

    def _sem_repouso(v: dict) -> None:
        for r in v.get("reflexos") or []:
            ov = r.get("parametros_override") if isinstance(r, dict) else None
            if isinstance(ov, dict) and isinstance(ov.get("bases_adicionais"), list):
                ov["bases_adicionais"] = [b for b in ov["bases_adicionais"] if "REPOUSO" not in _sa_upper(b)]
                if not ov["bases_adicionais"]:
                    ov.pop("bases_adicionais")

    def _marca(v: Any) -> bool:
        return isinstance(v, dict) and isinstance(v.get("parametros"), dict) and bool(v["parametros"].get(_OJ394_NAO))

    for a in [v for v in verbas if isinstance(v, dict) and isinstance(v.get("parametros"), dict)]:
        if a not in verbas:
            continue
        pref = f"{a.get('id')}_oj394"
        b = next((x for x in verbas if x is not a and isinstance(x, dict)
                  and str(x.get("id") or "").rstrip("_") == pref), None)
        if not (_marca(a) or _marca(b)):
            continue
        a["parametros"][_OJ394_NAO] = True
        if isinstance(b, dict) and isinstance(b.get("parametros"), dict):
            if b["parametros"].get("periodo_fim"):
                a["parametros"]["periodo_fim"] = b["parametros"]["periodo_fim"]
            _meses(a, b)
            dos_b = {str(r.get("id")): r for r in b.get("reflexos") or [] if isinstance(r, dict)}
            for r in a.get("reflexos") or []:
                if isinstance(r, dict) and f"{r.get('id')}_oj394" in dos_b:
                    _meses(r, dos_b[f"{r.get('id')}_oj394"])
            verbas.remove(b)
        _sem_repouso(a)


def _norm_oj_394(data: dict[str, Any], sentenca_texto: str | None = None) -> None:
    """OJ 394 da SDI-1 (redação de 2023): o repouso majorado pelas horas extras
    entra na BASE dos reflexos em 13º, férias e aviso — só para horas extras
    trabalhadas a partir de 20/03/2023.

    Regra do usuário (06/12/2026): só quando a SENTENÇA determinar (referência
    à OJ, ao precedente do TST ou à própria dinâmica). Sinal: o texto da
    sentença ou, sem ele, um reflexo que a IA já emitiu com o repouso em
    `parametros_override.bases_adicionais`.

    No PJE-Calc (confirmado em 06/12/2026, verba-calculo.xhtml): o form do
    reflexo oferece em "Base de Cálculo" os demais reflexos ATIVOS da mesma
    principal; incluir o "REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE <verba>"
    é aceito e salvo. Como a base vale para o período inteiro do reflexo, a
    verba que CRUZA 20/03/2023 é dividida em duas na prévia: a 1ª termina em
    19/03/2023 (sem o repouso na base); a 2ª, "<nome> - OJ 394", começa em
    20/03/2023 com o repouso na base. Idempotente.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    import logging
    from datetime import datetime as _date
    _log = logging.getLogger(__name__)
    corte = _date(*_OJ394_CORTE)
    pelo_texto = bool(sentenca_texto and str(sentenca_texto).strip()) and _menciona_oj_394(sentenca_texto)

    def _marcada(v: dict) -> bool:
        for r in v.get("reflexos") or []:
            ov = r.get("parametros_override") if isinstance(r, dict) else None
            if isinstance(ov, dict) and any("REPOUSO" in _sa_upper(b) for b in (ov.get("bases_adicionais") or [])):
                return True
        return False

    def _por_base(v: dict) -> None:
        refl = [r for r in (v.get("reflexos") or []) if isinstance(r, dict)]
        rsr = next((r for r in refl if _oj394_tipo_reflexo(r) == "RSR"), None)
        nome_rsr = str(rsr.get("expresso_reflex_alvo") or rsr.get("nome"))
        for r in refl:
            if _oj394_tipo_reflexo(r) != "ALVO" or _sa_upper(r.get("estrategia_reflexa") or "CHECKBOX_PAINEL") != "CHECKBOX_PAINEL":
                continue
            ov = r.get("parametros_override")
            if not isinstance(ov, dict):
                ov = r["parametros_override"] = {}
            ov["bases_adicionais"] = [nome_rsr]

    def _filtra_meses(obj: Any, antes: bool) -> None:
        vm = obj.get("valores_mensais") if isinstance(obj, dict) else None
        if not isinstance(vm, list):
            return
        def _ok(e):
            try:
                mm, aa = str(e.get("mes")).split("/")
                d = _date(int(aa), int(mm), 1)
            except Exception:
                return True
            return (d < _date(2023, 3, 1)) if antes else (d >= _date(2023, 3, 1))
        obj["valores_mensais"] = [e for e in vm if _ok(e)]  # março/2023 fica na 2ª

    _oj394_desfaz(verbas)
    novas: list[tuple[int, dict]] = []
    ids = {str(x.get("id")) for x in verbas if isinstance(x, dict)}
    nomes = {_sa_upper(x.get("nome_pjecalc")) for x in verbas if isinstance(x, dict)}
    for i, v in enumerate(verbas):
        if not isinstance(v, dict) or not isinstance(v.get("parametros"), dict):
            continue
        tipos = [_oj394_tipo_reflexo(r) for r in (v.get("reflexos") or []) if isinstance(r, dict)]
        if "RSR" not in tipos or "ALVO" not in tipos:
            continue
        if v["parametros"].get(_OJ394_NAO):      # o usuário desfez a divisão: ela não volta
            continue
        # Pelo texto da sentença, só as horas extras; a verba que a extração
        # marcou de propósito (repouso nas bases adicionais) segue valendo.
        if not (_marcada(v) or (pelo_texto and _oj394_eh_hora_extra(v))):
            continue
        p = v["parametros"]
        ini, fim = _fer_parse(p.get("periodo_inicio")), _fer_parse(p.get("periodo_fim"))
        if not ini or not fim or fim < corte:
            continue
        nome = str(v.get("nome_pjecalc") or v.get("expresso_alvo") or v.get("nome_sentenca") or "").strip()
        if ini >= corte or _sa_upper(nome).endswith(_sa_upper(_OJ394_SUFIXO)):
            _por_base(v)
            continue
        # cruza o corte → divide
        limite = _MAXLEN_DESCRICAO_PJECALC - len(_OJ394_SUFIXO)
        novo_nome = " ".join(nome.split())[:limite].rstrip(" -") + _OJ394_SUFIXO
        if _sa_upper(novo_nome) in nomes:
            continue
        nv = copy.deepcopy(v)
        nid = f"{v.get('id')}_oj394"
        while nid in ids:
            nid += "_"
        ids.add(nid)
        nomes.add(_sa_upper(novo_nome))
        nv["id"], nv["nome_pjecalc"] = nid, novo_nome
        nv["nome_sentenca"] = f"{v.get('nome_sentenca') or nome} - a partir de 20/03/2023 (OJ 394 SDI-1)"
        if _sa_upper(v.get("estrategia_preenchimento")) in ("EXPRESSO_DIRETO", "EXPRESSO_ADAPTADO") and v.get("expresso_alvo"):
            nv["estrategia_preenchimento"] = "expresso_adaptado"  # mesmo alvo → 2ª passada (#80-BY-12)
        p["periodo_fim"] = "19/03/2023"
        nv["parametros"]["periodo_inicio"] = "20/03/2023"
        for chave in ("janela_ocorrencias_inicio", "janela_ocorrencias_fim"):
            p.pop(chave, None)
            nv["parametros"].pop(chave, None)
        _filtra_meses(v.get("ocorrencias_override"), True)
        _filtra_meses(nv.get("ocorrencias_override"), False)
        for r in v.get("reflexos") or []:
            if isinstance(r, dict):
                _filtra_meses(r.get("ocorrencias_override"), True)
                ov = r.get("parametros_override")
                if isinstance(ov, dict):
                    ov.pop("bases_adicionais", None)
        for r in nv.get("reflexos") or []:
            if not isinstance(r, dict):
                continue
            _filtra_meses(r.get("ocorrencias_override"), False)
            if r.get("id"):
                r["id"] = f"{r['id']}_oj394"
            if r.get("verba_principal_id"):
                r["verba_principal_id"] = nid
            alvo = str(r.get("expresso_reflex_alvo") or "")
            if " SOBRE " in alvo.upper():
                tipo = alvo[: alvo.upper().index(" SOBRE ")]
                r["expresso_reflex_alvo"] = f"{tipo} SOBRE {novo_nome}"
                if r.get("nome"):
                    r["nome"] = r["expresso_reflex_alvo"]
        _por_base(nv)
        nv["parametros"]["comentarios"] = (
            "OJ 394 SDI-1: horas a partir de 20/03/2023; repouso majorado na base de 13o, ferias e aviso. "
            + str(p.get("comentarios") or "")).strip()[:255]
        novas.append((i, nv))
        _log.warning("Normalizer OJ 394: verba '%s' cruza 20/03/2023 → dividida; '%s' leva o repouso na base "
                     "dos reflexos em 13º, férias e aviso", nome, novo_nome)
    for i, nv in reversed(novas):
        verbas.insert(i + 1, nv)


def _norm_reflexos_sem_checkbox_viram_manual(data: dict[str, Any]) -> None:
    """#80-EC — reflexo cujo TIPO não é candidato Expresso ⇒ `manual` COM fórmula.

    **0000725-37 (02/10/2026):** a sentença deferiu reflexos da
    diferença salarial em ADICIONAL DE PERICULOSIDADE 30% e em HORAS EXTRAS
    pagas. A IA emitiu ambos como `checkbox_painel`
    (`expresso_reflex_alvo="ADICIONAL DE PERICULOSIDADE 30% SOBRE DIFERENCA
    SALARIAL"`). O painel "Exibir" da DIFERENÇA SALARIAL só oferece 13º /
    AVISO PRÉVIO / FÉRIAS + 1/3 / MULTA 477; o bot tentou o checkbox 5×,
    caiu no fallback Manual e criou o reflexo com a fórmula GENÉRICA
    (divisor 1, multiplicador 1, quantidade 1) — a periculosidade saiu como
    100% da base (R$ 29.868 em vez de R$ 563) e as HE sem divisor 220.

    Regra: tipo fora de `_REFLEXOS_COM_CHECKBOX_EXPRESSO` → `estrategia_reflexa=
    "manual"` + `parametros_override` com a fórmula derivada do nome
    (percentual → multiplicador; HE/noturno → divisor 220), característica
    COMUM, ocorrência MENSAL, período e incidências da principal. A prévia
    passa a mostrar exatamente o que o bot vai lançar (fidelidade).
    """
    if not isinstance(data, dict):
        return
    import logging
    import re as _re
    _log = logging.getLogger(__name__)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        for r in v.get("reflexos") or []:
            if not isinstance(r, dict):
                continue
            if (r.get("estrategia_reflexa") or "checkbox_painel").lower() != "checkbox_painel":
                continue
            tipo = _reflexo_tipo(r.get("expresso_reflex_alvo") or r.get("nome") or "")
            if not tipo or any(k in tipo for k in _REFLEXOS_COM_CHECKBOX_EXPRESSO):
                continue
            ov = r.get("parametros_override")
            if not isinstance(ov, dict):
                ov = {}
                r["parametros_override"] = ov
            r["estrategia_reflexa"] = "manual"
            m_pct = _re.search(r"(\d{1,3})\s*%", tipo)
            pct = float(m_pct.group(1)) / 100.0 if m_pct else None
            eh_hora = any(k in tipo for k in ("HORAS EXTRAS", "HORA EXTRA", "ADICIONAL NOTURNO",
                                                "INTERVALO", "SOBREAVISO", "IN ITINERE"))
            if ov.get("outro_valor_multiplicador") is None:
                if eh_hora and pct is not None and "NOTURNO" not in tipo:
                    ov["outro_valor_multiplicador"] = round(1.0 + pct, 4)   # HE 50% → 1,5
                elif pct is not None:
                    ov["outro_valor_multiplicador"] = round(pct, 4)         # periculosidade 30% → 0,3
                elif "PERICULOSIDADE" in tipo:
                    ov["outro_valor_multiplicador"] = 0.3
                elif eh_hora:
                    ov["outro_valor_multiplicador"] = 1.5
            if ov.get("outro_valor_divisor") is None:
                ov["outro_valor_divisor"] = 220.0 if eh_hora else 1.0
            if not ov.get("caracteristica"):          # a IA emite as chaves com null
                ov["caracteristica"] = "COMUM"
            if not ov.get("ocorrencia_pagamento"):
                ov["ocorrencia_pagamento"] = "MENSAL"
            if not ov.get("periodo_inicio") and p.get("periodo_inicio"):
                ov["periodo_inicio"] = p["periodo_inicio"]
            if not ov.get("periodo_fim") and p.get("periodo_fim"):
                ov["periodo_fim"] = p["periodo_fim"]
            if not ov.get("incidencias") and isinstance(p.get("incidencias"), dict):
                ov["incidencias"] = dict(p["incidencias"])
            aviso = ""
            if eh_hora:
                aviso = (" ⚠ a QUANTIDADE mensal (horas pagas nos holerites) não é "
                         "derivável — conferir/ajustar nas ocorrências do reflexo.")
                ov["comentarios"] = (ov.get("comentarios") or "") + aviso
            _log.warning(
                "Normalizer #80-EC: reflexo '%s' de '%s' não tem checkbox no painel "
                "Expresso (tipo '%s') → estrategia=manual, divisor=%s, "
                "multiplicador=%s, %s/%s, período %s→%s.%s",
                r.get("nome"), v.get("nome_pjecalc"), tipo,
                ov.get("outro_valor_divisor"), ov.get("outro_valor_multiplicador"),
                ov.get("caracteristica"), ov.get("ocorrencia_pagamento"),
                ov.get("periodo_inicio"), ov.get("periodo_fim"), aviso,
            )


def _norm_ocorrencias_calculada_devido_zero(data: dict[str, Any]) -> None:
    """Verba CALCULADA com pago por competência: `valor_devido: 0` ao lado de um
    `valor_pago` > 0 é o hábito de preencher o campo, não uma ordem de zerar a
    ocorrência (o resultado seria diferença negativa). Vira `null` = manter o
    devido calculado pelo PJE-Calc. Antes da prévia: o revisor vê o campo vazio.
    """
    if not isinstance(data, dict):
        return
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        if str(getattr(p.get("valor"), "value", p.get("valor")) or "").upper() != "CALCULADO":
            continue
        ov = v.get("ocorrencias_override")
        if not isinstance(ov, dict) or ov.get("modo") != "valores_mensais":
            continue
        for o in ov.get("valores_mensais") or []:
            if not isinstance(o, dict):
                continue
            try:
                if o.get("valor_devido") is not None and float(o["valor_devido"]) == 0 \
                        and float(o.get("valor_pago") or 0) > 0:
                    o["valor_devido"] = None
            except (TypeError, ValueError):
                pass


def _norm_informado_ocorrencia_unica_periodo_mes(data: dict[str, Any]) -> None:
    """#80-EE — verba INFORMADA de ocorrência ÚNICA ⇒ período = o próprio mês.

    **0000725-37 (02/10/2026):** as 4 MULTAS NORMATIVAS (uma por
    instrumento coletivo) vieram com período = vigência do instrumento
    (13/05/2021→28/02/2022…) e `ocorrencias_override.valores_mensais` com UM
    mês. O PJE-Calc gerou uma ocorrência por mês do período com o valor
    informado (10 × R$ 1.419,53 = R$ 14.195) e a Fase 5, que zeraria os
    demais meses na grade, abortou nas 5 verbas (LockTimeout pós-Regerar,
    "NENHUMA das 4 strategies navegou para Ocorrências"). R$ 55 mil a maior
    só nas multas.

    Com o período restrito ao mês da ocorrência, o PJE-Calc gera EXATAMENTE
    uma ocorrência com o valor informado — sem depender da grade. Vale para
    INFORMADO + MENSAL + `valores_mensais` com um único mês (ou vários meses
    iguais). Juros/correção não mudam: correm da data da ocorrência.
    """
    if not isinstance(data, dict):
        return
    import logging
    import re as _re
    _log = logging.getLogger(__name__)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        if str(p.get("valor") or "").upper() != "INFORMADO":
            continue
        if str(p.get("ocorrencia_pagamento") or "MENSAL").upper() != "MENSAL":
            continue
        ov = v.get("ocorrencias_override")
        if not isinstance(ov, dict) or ov.get("modo") != "valores_mensais":
            continue
        meses = []
        for o in ov.get("valores_mensais") or []:
            if not isinstance(o, dict):
                continue
            m = _re.match(r"^\s*(\d{2})/(\d{4})\s*$", str(o.get("mes") or ""))
            if not m:
                meses = []
                break
            try:
                if float(o.get("valor_devido") or 0) <= 0 and float(o.get("valor_pago") or 0) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            meses.append((int(m.group(2)), int(m.group(1)), o))
        if len({(a, b) for a, b, _ in meses}) != 1:
            continue
        ano, mes, occ = meses[0]
        ini = f"01/{mes:02d}/{ano}"
        fim = f"{calendar.monthrange(ano, mes)[1]:02d}/{mes:02d}/{ano}"
        pi, pf = p.get("periodo_inicio"), p.get("periodo_fim")
        # clamp ao período da verba quando ele cai dentro do mês (ex.: 13/05)
        d_pi, d_pf = _fer_parse(pi), _fer_parse(pf)
        d_ini, d_fim = _fer_parse(ini), _fer_parse(fim)
        if d_pi and d_ini and d_pi > d_ini and d_pi <= d_fim:
            ini = pi
        if d_pf and d_fim and d_pf < d_fim and d_pf >= d_ini:
            fim = pf
        if (pi, pf) == (ini, fim):
            continue
        p["periodo_inicio"], p["periodo_fim"] = ini, fim
        try:
            vd = float(occ.get("valor_devido") or 0)
            if vd > 0 and isinstance(p.get("valor_devido"), dict):
                p["valor_devido"]["valor_informado_brl"] = vd
        except (TypeError, ValueError):
            pass
        _log.warning(
            "Normalizer #80-EE: verba INFORMADA '%s' tem ocorrência ÚNICA em %02d/%d — "
            "período %s→%s restrito a %s→%s (o PJE-Calc gera 1 ocorrência; antes "
            "gerava uma por mês do período — 0000725-37)",
            v.get("nome_pjecalc"), mes, ano, pi, pf, ini, fim,
        )


def _norm_expresso_alvo_canonico(data: dict[str, Any]) -> None:
    """#80-AR — `expresso_alvo` DEVE ser o nome CANÔNICO EXATO (rol das 54).

    Regra do usuário (04/07/2026): "toda vez que for usada a estratégia
    lançamento expresso adaptado, deve ser registrado corretamente o nome
    canônico da parcela, como está no PJE-Calc, para que o sistema busque
    corretamente, independentemente do nome que será usado após a alteração".

    A automação localiza o checkbox da tela Expresso pelo `expresso_alvo`;
    se a IA registrar ali o nome RENOMEADO (que pertence a `nome_pjecalc`)
    ou um nome inventado, o match falha e a verba cai em recovery/Manual.

    Salvaguarda (ANTES da prévia — fidelidade prévia↔automação):
    1. resolve `expresso_alvo` contra o catálogo canônico (tolerante a
       acento/espaço/hífen — `resolver_verba_expresso`); coage p/ canônico;
    2. se não resolver, tenta `nome_pjecalc`/`nome_sentenca` (a IA pode ter
       trocado os campos);
    3. se NADA resolver, rebaixa a estratégia p/ `manual` (o Expresso jamais
       acharia o checkbox; o fluxo Manual aceita qualquer nome) e loga.
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    try:
        from modules.expresso_verbas_canonicas import resolver_verba_expresso
    except Exception:  # pragma: no cover — módulo indisponível: no-op
        return
    import logging
    _log = logging.getLogger(__name__)
    for v in verbas:
        if not isinstance(v, dict):
            continue
        estrategia = str(v.get("estrategia_preenchimento") or "").lower()
        if estrategia not in ("expresso_direto", "expresso_adaptado"):
            continue
        alvo = str(v.get("expresso_alvo") or "")
        canonico = resolver_verba_expresso(alvo)
        if canonico:
            if canonico != alvo:
                v["expresso_alvo"] = canonico
                _log.warning(
                    "Normalizer #80-AR: expresso_alvo '%s' → canônico '%s' (verba '%s')",
                    alvo, canonico.rstrip(), v.get("nome_pjecalc"),
                )
            continue
        # alvo não resolve — IA pode ter posto o nome renomeado no alvo
        for cand in (v.get("nome_pjecalc"), v.get("nome_sentenca")):
            canonico = resolver_verba_expresso(str(cand or ""))
            if canonico:
                v["expresso_alvo"] = canonico
                _log.warning(
                    "Normalizer #80-AR: expresso_alvo '%s' não é canônico — "
                    "resolvido via '%s' → '%s'",
                    alvo, cand, canonico.rstrip(),
                )
                break
        else:
            v["estrategia_preenchimento"] = "manual"
            _log.warning(
                "Normalizer #80-AR: expresso_alvo '%s' (verba '%s') não casa "
                "NENHUMA das 54 canônicas — estratégia rebaixada p/ MANUAL "
                "(Expresso jamais acharia o checkbox).",
                alvo, v.get("nome_pjecalc"),
            )


def _norm_nomes_iso8859(data: dict[str, Any]) -> None:
    """#80-BD — nomes de verbas/reflexos/históricos SEM caracteres fora do
    ISO-8859-1 (0000200-70, PJC definitivo): o PJE-Calc grava em ISO-8859-1;
    o travessão '—' (e '–', aspas curvas, '…') vira '¿' no banco/PJC —
    'DIFERENÇA SALARIAL — SALÁRIO PAGO POR FORA' saiu como '...¿ SALÁRIO...'
    e o calculista teve de RECRIAR 3 verbas manualmente só p/ corrigir nomes.
    Sanear ANTES da prévia (fidelidade): o usuário vê o nome que será gravado."""
    _MAPA = {"—": "-", "–": "-", "‘": "'", "’": "'",
             "“": '"', "”": '"', "…": "...", " ": " "}

    def _sanear(s):
        if not isinstance(s, str):
            return s
        for k, v in _MAPA.items():
            s = s.replace(k, v)
        # qualquer resíduo não-representável em ISO-8859-1 → '-'
        return s.encode("iso-8859-1", "replace").decode("iso-8859-1").replace("?", "-") \
            if s != s.encode("iso-8859-1", "ignore").decode("iso-8859-1") else s

    import re as _re
    def _limpar(s):
        s2 = _sanear(s)
        return _re.sub(r"\s+", " ", s2).strip() if isinstance(s2, str) else s2

    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        for campo in ("nome_pjecalc",):
            if v.get(campo):
                novo = _limpar(v[campo])
                if novo != v[campo]:
                    import logging
                    logging.getLogger(__name__).warning(
                        "Normalizer #80-BD: nome '%s' → '%s' (ISO-8859-1)",
                        v[campo], novo)
                    v[campo] = novo
        for r in v.get("reflexos") or []:
            if isinstance(r, dict) and r.get("nome"):
                r["nome"] = _limpar(r["nome"])
    for h in data.get("historico_salarial") or []:
        if isinstance(h, dict) and h.get("nome"):
            h["nome"] = _limpar(h["nome"])


def _norm_integridade_historicos(data: dict[str, Any]) -> None:
    """#80-AZ — INTEGRIDADE REFERENCIAL das bases de histórico das verbas.

    Bug (0000544-51, 04/07/2026): a IA emitiu
    `base_calculo.historico_nome="SALARIO BASE ACUMULO"` mas o
    `historico_salarial` só tem "SALARIO BASE" — referência SOLTA. O select
    `baseHistoricos` do form nunca tem essa opção → timeout ×3 → save da verba
    rejeitado ("Campo obrigatório: Histórico Salarial") → liquidação bloqueada
    ("Falta selecionar pelo menos um Histórico Salarial...") após 25min de run.

    Salvaguarda (ANTES da prévia): para cada referência de histórico em
    `base_calculo.historico_nome` e `valor_pago.base_historico_nome` que NÃO
    exista em `historico_salarial[].nome`:
    - se houver EXATAMENTE 1 histórico cujo nome esteja CONTIDO na referência
      (ou vice-versa) → coage para o nome real (a IA costuma inventar sufixo:
      "SALARIO BASE ACUMULO" → "SALARIO BASE");
    - senão → log ERROR explícito (a referência precisa ser corrigida na
      prévia, ou o histórico adicionado — sem isso a liquidação FALHARÁ).
    """
    if not isinstance(data, dict):
        return
    import logging
    _log = logging.getLogger(__name__)
    historicos = [
        str(h.get("nome") or "").strip()
        for h in (data.get("historico_salarial") or [])
        if isinstance(h, dict) and h.get("nome")
    ]
    if not historicos:
        return

    def _n(s: str) -> str:
        import unicodedata
        nfkd = unicodedata.normalize("NFKD", str(s or ""))
        sem = "".join(c for c in nfkd if not unicodedata.combining(c))
        return " ".join(sem.upper().split())

    hist_norm = {_n(h): h for h in historicos}

    def _resolver(ref: str) -> str | None:
        rn = _n(ref)
        if rn in hist_norm:
            return hist_norm[rn]  # existe (talvez com acento/caixa diferente)
        cands = [h for hn, h in hist_norm.items() if hn in rn or rn in hn]
        return cands[0] if len(cands) == 1 else None

    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") if isinstance(v.get("parametros"), dict) else {}
        alvos = []
        fc = p.get("formula_calculado")
        if isinstance(fc, dict) and isinstance(fc.get("base_calculo"), dict):
            alvos.append((fc["base_calculo"], "historico_nome", "base_calculo"))
        vp = p.get("valor_pago")
        if isinstance(vp, dict):
            alvos.append((vp, "base_historico_nome", "valor_pago"))
        for obj, campo, rotulo in alvos:
            ref = obj.get(campo)
            if not ref:
                continue
            if _n(ref) in hist_norm:
                if hist_norm[_n(ref)] != ref:
                    obj[campo] = hist_norm[_n(ref)]
                continue
            resolvido = _resolver(str(ref))
            if resolvido:
                obj[campo] = resolvido
                _log.warning(
                    "Normalizer #80-AZ: verba '%s' — %s.%s '%s' NÃO existe em "
                    "historico_salarial; coagido p/ '%s' (único candidato por "
                    "continência).",
                    v.get("nome_pjecalc"), rotulo, campo, ref, resolvido,
                )
            else:
                _log.error(
                    "Normalizer #80-AZ: verba '%s' referencia histórico "
                    "INEXISTENTE '%s' (%s.%s) e NENHUM candidato único — a "
                    "liquidação FALHARÁ ('Falta selecionar Histórico Salarial'). "
                    "Corrija a prévia: adicione o histórico ou ajuste o nome. "
                    "Históricos existentes: %s",
                    v.get("nome_pjecalc"), ref, rotulo, campo, historicos,
                )


def _norm_cartao_coluna_repousos(data: dict[str, Any]) -> None:
    """#80-EG (0000448-36, 08/10/2026) — HE de DOMINGO/FERIADO importada do
    cartão usa a coluna "Hs Ext Diárias em Repousos", não "Hs EXT".

    Com `extras_domingos_separado` (descanso separado) o PJE-Calc apura as
    horas dos repousos em coluna PRÓPRIA — "Hs Ext Diárias em Repousos" —
    e "Hs EXT" fica só com as extras dos dias úteis (zero numa programação
    de 8h). A heurística do bot mandava toda "HORAS EXTRAS" para "Hs EXT":
    a HE 100% (1 domingo/mês, 5h) liquidaria R$ 0. Fidelidade prévia↔bot:
    a coluna é declarada em `quantidade.tipo_cartao_ponto` ANTES da prévia.
    Só age quando a verba não declara coluna e o nome sinaliza repouso
    (100% / DOMINGO / FERIADO / REPOUSO / DSR).
    """
    verbas = data.get("verbas_principais")
    if not isinstance(verbas, list):
        return
    cps = []
    cp = data.get("cartao_de_ponto")
    if isinstance(cp, dict):
        cps.append(cp)
    for c in data.get("cartoes_de_ponto") or []:
        if isinstance(c, dict):
            cps.append(c)
    separado = any(
        bool(c.get("extras_domingos_separado"))
        or bool(c.get("extras_sabados_domingos_separado"))
        or bool((c.get("descanso") or {}).get("apurar_domingos_trabalhados"))
        or bool((c.get("descanso") or {}).get("apurar_sabados_domingos"))
        for c in cps
    )
    if not separado:
        return
    import logging
    import re as _re
    _log = logging.getLogger(__name__)
    _SINAL = _re.compile(r"100\s*%|DOMINGO|FERIADO|REPOUSO|\bDSR\b", _re.I)
    for v in verbas:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") or {}
        fc = p.get("formula_calculado") if isinstance(p, dict) else None
        q = fc.get("quantidade") if isinstance(fc, dict) else None
        if not isinstance(q, dict) or q.get("tipo") != "IMPORTADA_DO_CARTAO":
            continue
        if q.get("tipo_cartao_ponto"):
            continue
        nome = f"{v.get('nome_pjecalc') or ''} {v.get('expresso_alvo') or ''} {v.get('nome_sentenca') or ''}"
        if not _SINAL.search(nome):
            continue
        q["tipo_cartao_ponto"] = "Hs Ext Diárias em Repousos"
        _log.warning(
            "Normalizer #80-EG: verba '%s' importa quantidade do cartão e é de "
            "repouso (domingo/feriado) — coluna 'Hs Ext Diárias em Repousos' "
            "(não 'Hs EXT', que fica zerada com descanso separado)",
            v.get("nome_pjecalc"),
        )


def _norm_turnos_meia_noite(data: dict[str, Any]) -> None:
    """#80-BZ (0000042-58, 27/07/2026; regra do usuário) — NÃO REVERTER.

    O PJE-Calc REJEITA jornada que ultrapassa o dia seguinte ("A jornada
    diária não deve ultrapassar o dia seguinte"). O registro CORRETO de
    jornada noturna é em DUAS LINHAS (regra do calculista, 27/07/2026):
    ex. 17h→6h c/ 30min de intervalo →
      linha do dia:      17:00–20:30, 21:00–23:59
      linha do dia seg.: 00:00–06:00

    Ou seja: o turno da virada é capado em 23:59 e os turnos PÓS-meia-noite
    vão para o INÍCIO da jornada SEGUINTE (na escala, ciclo — a sobra do
    último dia trabalhado cai na folga; wrap p/ a 1ª linha quando o último
    dia do ciclo trabalha overnight). Aceita tanto o par quebrado
    ((X→00:00)+(00:00→Y)) quanto o overnight único (X→Y com Y<X).
    "24:00" normaliza para "00:00".
    """
    cp = data.get("cartao_de_ponto")
    if not isinstance(cp, dict):
        return

    def _min(h: str) -> int | None:
        try:
            hh, mm = str(h).strip().split(":")
            return int(hh) * 60 + int(mm)
        except Exception:
            return None

    def _split_jornadas(jornadas: list, *, ciclico: bool) -> int:
        """Aplica o split in-place; retorna nº de viradas tratadas."""
        n = len(jornadas)
        if n == 0:
            return 0
        moves = 0
        for i in range(n):
            jd = jornadas[i]
            if not isinstance(jd, dict) or not isinstance(jd.get("turnos"), list):
                continue
            turnos = jd["turnos"]
            ficam: list = []
            sobra: list = []
            virou = False
            for t in turnos:
                if not isinstance(t, dict):
                    ficam.append(t)
                    continue
                t = dict(t)
                if str(t.get("saida", "")).strip() == "24:00":
                    t["saida"] = "00:00"
                if virou:
                    sobra.append(t)
                    continue
                e, s = _min(t.get("entrada")), _min(t.get("saida"))
                if e is None or s is None:
                    ficam.append(t)
                    continue
                if s == 0 and e > 0:
                    # turno termina exatamente na virada → capa em 23:59;
                    # os turnos seguintes pertencem ao dia seguinte
                    t["saida"] = "23:59"
                    ficam.append(t)
                    virou = True
                elif s < e:
                    # overnight único (ex.: 17:00→06:00) → 17:00–23:59 aqui
                    # e 00:00–saida na jornada seguinte
                    sobra.append({"entrada": "00:00", "saida": t.get("saida")})
                    t["saida"] = "23:59"
                    ficam.append(t)
                    virou = True
                else:
                    ficam.append(t)
            if not sobra:
                jd["turnos"] = ficam
                continue
            destino = (i + 1) % n if ciclico else (i + 1 if i + 1 < n else None)
            jd["turnos"] = ficam
            if destino is None:
                import logging
                logging.getLogger(__name__).warning(
                    "#80-BZ: sobra pós-meia-noite da última jornada sem destino — mantida capada em 23:59")
                moves += 1
                continue
            jdest = jornadas[destino]
            if not isinstance(jdest, dict):
                jdest = jornadas[destino] = {"turnos": []}
            if not isinstance(jdest.get("turnos"), list):
                jdest["turnos"] = []
            jdest["turnos"] = (sobra + jdest["turnos"])[:6]
            moves += 1
        return moves

    n_viradas = 0
    esc = cp.get("escala")
    if isinstance(esc, dict) and isinstance(esc.get("jornadas"), list):
        n_viradas += _split_jornadas(esc["jornadas"], ciclico=True)
    prog = cp.get("programacao_semanal")
    if isinstance(prog, list):
        # Seg..Dom (+Feriado no fim): domingo (idx 6) transborda p/ segunda
        # (idx 0); Feriado (idx 7) não tem "dia seguinte" — capa em 23:59.
        dias = prog[:7]
        n_viradas += _split_jornadas(dias, ciclico=True)
        if len(prog) > 7:
            n_viradas += _split_jornadas(prog[7:8], ciclico=False)
    if n_viradas:
        import logging
        logging.getLogger(__name__).info(
            "#80-BZ: %d jornada(s) noturna(s) registrada(s) em duas linhas "
            "(dia: até 23:59; dia seguinte: a partir de 00:00)", n_viradas,
        )


# #80-EI (10/11/2026) — Incidências do HISTÓRICO SALARIAL na geração da prévia.
# Regra do usuário: (a) CS/INSS do histórico quase NUNCA — a Justiça do Trabalho
# só executa contribuição sobre as parcelas da CONDENAÇÃO (não sobre os salários
# de todo o contrato), então o histórico sai com cs_inss=False salvo determinação
# EXPRESSA na sentença; (b) FGTS do histórico só quando a sentença manda apurar o
# FGTS do contrato (eventualmente deduzindo recolhidos) — e então apenas nos
# históricos que representam o salário EFETIVAMENTE praticado, sem dupla incidência
# (referências de piso/paradigma ficam de fora; componentes homônimos sobrepostos
# contam uma vez). A automação só aplica o que a prévia mostrar.
_HIST_REFERENCIA_RE = None
_HIST_SALARIO_PRINCIPAL_RE = None
_FGTS_CONTRATO_RE = None
_CS_SALARIOS_EXPRESSA_RE = None
_CS_NEGACAO_RE = None


def _janelas_em_torno(texto: str, padrao, raio: int = 160):
    for m in padrao.finditer(texto):
        yield texto[max(0, m.start() - raio): m.end() + raio]


def _sentenca_manda_fgts_do_contrato(texto: Any) -> bool:
    global _FGTS_CONTRATO_RE
    import re as _re
    t = _sa_upper(texto)
    if not t:
        return False
    if _FGTS_CONTRATO_RE is None:
        _FGTS_CONTRATO_RE = _re.compile(
            r"NAO\s+(?:RECOLHID|DEPOSITAD)|NAO\s+FORAM\s+(?:RECOLHID|DEPOSITAD)"
            r"|DEPOSITOS?\s+(?:DO\s+FGTS\s+)?(?:NAO|DEVIDOS|FUNDIARIOS)"
            r"|RECOLHIMENTOS?\s+(?:DO\s+)?FGTS|DIFERENCAS?\s+DE\s+FGTS"
            r"|TODO\s+O\s+(?:PERIODO|CONTRATO)|DURANTE\s+(?:TODO\s+)?O\s+CONTRATO"
            r"|DEDUC\w+|ABATIDOS?|CONTA\s+VINCULADA"
        )
    for j in _janelas_em_torno(t, _re.compile(r"\bFGTS\b")):
        if _FGTS_CONTRATO_RE.search(j):
            return True
    return False


def _sentenca_manda_cs_sobre_salarios(texto: Any) -> bool:
    global _CS_SALARIOS_EXPRESSA_RE, _CS_NEGACAO_RE
    import re as _re
    t = _sa_upper(texto)
    if not t:
        return False
    if _CS_SALARIOS_EXPRESSA_RE is None:
        _CS_SALARIOS_EXPRESSA_RE = _re.compile(
            r"(?:CONTRIBUICO\w*|INSS|PREVIDENCI\w*)[^.]{0,120}"
            r"(?:SALARIOS?\s+(?:PAGOS?|CONTRATUAIS)|TODO\s+O\s+PERIODO|PERIODO\s+CONTRATUAL"
            r"|DURANTE\s+(?:TODO\s+)?O\s+CONTRATO)"
        )
        _CS_NEGACAO_RE = _re.compile(
            r"\bNAO\b|\bSEM\b|INCOMPETEN|AFAST|INDEVID|\bEXCLU"
        )
    for m in _CS_SALARIOS_EXPRESSA_RE.finditer(t):
        janela = t[max(0, m.start() - 80): m.end() + 40]
        if _CS_NEGACAO_RE.search(janela):
            continue
        return True
    return False


def _comp_int_ei(comp: Any) -> int | None:
    try:
        m, a = str(comp or "").split("/")
        return int(a) * 12 + int(m)
    except Exception:
        return None


def _norm_competencias_ativas(data: dict) -> None:
    """Parcela periódica (trimestral, semestral, anual em mês certo): a verba é
    CALCULADA e MENSAL e só os meses de vencimento ficam ativos (manual §9.9).
    Deriva `competencias_ativas` de `meses_de_pagamento` × período quando a
    prévia ainda não as traz; lista que cobre o período todo = sem restrição."""
    import re as _re

    def _ym(txt, pat):
        m = _re.fullmatch(pat, str(txt or "").strip())
        return (int(m.group(2)) * 12 + int(m.group(1)) - 1) if m else None

    for v in data.get("verbas_principais") or []:
        p = v.get("parametros") if isinstance(v, dict) else None
        if not isinstance(p, dict):
            continue
        meses = sorted({int(m) for m in (p.get("meses_de_pagamento") or [])
                        if str(m).strip().isdigit() and 1 <= int(m) <= 12})
        ativas = []
        for c in p.get("competencias_ativas") or []:
            c = str(c).strip()
            if _re.fullmatch(r"\d{2}/\d{4}", c) and c not in ativas:
                ativas.append(c)
        if not meses and not ativas:
            p.pop("meses_de_pagamento", None)
            p.pop("competencias_ativas", None)
            continue
        ini = _ym(p.get("periodo_inicio"), r"\d{2}/(\d{2})/(\d{4})")
        fim = _ym(p.get("periodo_fim"), r"\d{2}/(\d{2})/(\d{4})")
        if ini is not None and fim is not None and fim >= ini:
            todas = [f"{n % 12 + 1:02d}/{n // 12}" for n in range(ini, fim + 1)]
            if not ativas and meses:
                ativas = [c for c in todas if int(c[:2]) in meses]
            if len(meses) == 12 or (ativas and set(todas) <= set(ativas)):
                p.pop("meses_de_pagamento", None)
                p.pop("competencias_ativas", None)
                continue
        ativas.sort(key=lambda c: (int(c[3:]), int(c[:2])))
        p["meses_de_pagamento"] = meses
        p["competencias_ativas"] = ativas


def _norm_ferias_terco_exato(data: dict) -> None:
    """FÉRIAS + 1/3: multiplicador = terço EXATO (regra do usuário, 19/12/2026).

    0001713-73: 10/12 de R$ 1.621,00 + 1/3 = R$ 1.801,11; com multiplicador
    1,33 o .PJC saiu R$ 1.796,61 (R$ 4,50, 0,25 %, a menos). O campo do
    PJE-Calc aceita 8 casas e o bot as grava (#80-EH). Só troca o 1,33 —
    multiplicador já reduzido pela limitação à inicial, dobra (2,66) ou outro
    valor escolhido na revisão ficam como estão."""
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        nome = " ".join(str(v.get(k) or "") for k in ("nome_pjecalc", "expresso_alvo")).upper()
        if "FÉRIAS + 1/3" not in nome and "FERIAS + 1/3" not in nome:
            continue
        fc = (v.get("parametros") or {}).get("formula_calculado")
        if not isinstance(fc, dict):
            continue
        try:
            m = float(fc.get("multiplicador"))
        except (TypeError, ValueError):
            continue
        if abs(m - 1.33) < 1e-9:
            fc["multiplicador"] = 1.33333333

    # reflexos de férias com multiplicador declarado na prévia (reflexo Manual)
    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        for r in v.get("reflexos") or []:
            if not isinstance(r, dict):
                continue
            alvo = str(r.get("expresso_reflex_alvo") or r.get("nome") or "").upper()
            if not (alvo.startswith("FÉRIAS") or alvo.startswith("FERIAS")):
                continue
            ov = r.get("parametros_override")
            if not isinstance(ov, dict):
                continue
            try:
                if abs(float(ov.get("outro_valor_multiplicador")) - 1.33) < 1e-9:
                    ov["outro_valor_multiplicador"] = 1.33333333
            except (TypeError, ValueError):
                pass


def _norm_ultima_remuneracao_com_evolucao(data: dict) -> None:
    """Evolução salarial NÃO cabe no histórico "ÚLTIMA REMUNERAÇÃO" (19/12/2026,
    0001713-73 — NÃO REVERTER).

    No PJE-Calc esse histórico é o default criado a partir do valor da última
    remuneração de Dados do Cálculo, e a tela trava o valor de cada ocorrência
    (`historico-salarial.xhtml`: `valor` com `disabled` quando
    `registro.nome == 'ÚLTIMA REMUNERAÇÃO'`; o painel de competências/valor nem
    é renderizado para ele). A prévia mostrava R$ 1.518,00 em 2025 e
    R$ 1.621,00 em 2026; o .PJC saiu com R$ 1.621,00 em todos os meses, em
    silêncio — toda verba de ano anterior calcularia pelo último salário.

    Histórico com esse nome e evolução de valores DIFERENTES é renomeado para
    "SALÁRIO BASE" (histórico próprio, que o bot cria e no qual aplica a
    evolução mês a mês — #80-L), e as verbas que o usam como base passam a
    apontar para o nome novo. Evolução de valor único fica como está."""
    import unicodedata as _ud

    def _n(t) -> str:
        return "".join(c for c in _ud.normalize("NFD", str(t or ""))
                       if _ud.category(c) != "Mn").upper().strip()

    hist = data.get("historico_salarial")
    if not isinstance(hist, list):
        return
    alvo = None
    for h in hist:
        if not isinstance(h, dict) or _n(h.get("nome")) != "ULTIMA REMUNERACAO":
            continue
        valores = set()
        for st in h.get("evolucao") or []:
            try:
                v = round(float((st or {}).get("valor_brl") or 0), 2)
            except (TypeError, ValueError):
                continue
            if v > 0:
                valores.add(v)
        if len(valores) >= 2:
            alvo = h
            break
    if alvo is None:
        return
    existentes = {_n(h.get("nome")) for h in hist if isinstance(h, dict) and h is not alvo}
    novo = next(n for n in ("SALÁRIO BASE", "SALÁRIO CONTRATUAL", "SALÁRIO DO CONTRATO")
                if _n(n) not in existentes)
    alvo["nome"] = novo

    def _trocar(no) -> None:
        if isinstance(no, dict):
            for k, v in no.items():
                if k in ("historico_nome", "base_historico_nome") and _n(v) == "ULTIMA REMUNERACAO":
                    no[k] = novo
                elif k == "bases_compostas" and isinstance(v, list):
                    for it in v:
                        if isinstance(it, dict) and _n(it.get("verba")) == "ULTIMA REMUNERACAO":
                            it["verba"] = novo
                else:
                    _trocar(v)
        elif isinstance(no, list):
            for it in no:
                _trocar(it)

    for chave in ("verbas_principais", "cartao_de_ponto", "cartoes_de_ponto", "fgts",
                  "contribuicao_social", "seguro_desemprego"):
        _trocar(data.get(chave))


def _norm_historico_incidencias(
    data: dict[str, Any], sentenca_texto: str | None = None
) -> None:
    """Calibra `incidencias.{fgts,cs_inss}` dos históricos salariais (#80-EI)."""
    global _HIST_REFERENCIA_RE, _HIST_SALARIO_PRINCIPAL_RE
    import re as _re
    hists = data.get("historico_salarial")
    if not isinstance(hists, list) or not hists:
        return
    if _HIST_REFERENCIA_RE is None:
        _HIST_REFERENCIA_RE = _re.compile(
            r"PISO|PARADIGM|CATEGORIA|NORMATIV|\bCCT\b|\bACT\b|EQUIPARA|REFERENCIA"
        )
        _HIST_SALARIO_PRINCIPAL_RE = _re.compile(
            r"^(?:ULTIMA\s+REMUNERACAO|SALARIO(?:\s+(?:BASE|REGISTRADO|CONTRATUAL|MENSAL))?"
            r"|REMUNERACAO(?:\s+MENSAL)?)$"
        )
    fgts = data.get("fgts") if isinstance(data.get("fgts"), dict) else {}
    texto_ok = bool(sentenca_texto and str(sentenca_texto).strip())
    fgts_contrato = bool(
        fgts.get("incide_sobre_historico_contrato")
        or fgts.get("saldos_a_deduzir")
        or fgts.get("deduzir_do_fgts")
        or fgts.get("recolhimentos_existentes")
        or fgts.get("recolhidos_mensais")
        or (texto_ok and _sentenca_manda_fgts_do_contrato(sentenca_texto))
    )
    # Salário "por fora"/extrafolha com FGTS já decidido (#69): é condenação
    # expressa de FGTS sobre a parcela — conta como sinal do contrato.
    if not fgts_contrato:
        fgts_contrato = any(
            isinstance(h, dict)
            and _re.search(r"POR FORA|EXTRAFOLHA", _sa_upper(h.get("nome")))
            and isinstance(h.get("incidencias"), dict)
            and h["incidencias"].get("fgts") is True
            for h in hists
        )
    cs_expressa = texto_ok and _sentenca_manda_cs_sobre_salarios(sentenca_texto)

    mantidos: dict[str, list[tuple[int, int]]] = {}
    for h in sorted(
        (x for x in hists if isinstance(x, dict)),
        key=lambda x: _comp_int_ei(x.get("competencia_inicial")) or 0,
    ):
        inc = h.get("incidencias")
        if not isinstance(inc, dict):
            inc = {}
            h["incidencias"] = inc
        nome = _sa_upper(h.get("nome"))
        if _re.match(r"^ULTIMA\s+REMUNERACAO\b", nome):
            # Regra do usuário (10/11/2026): o histórico "ÚLTIMA REMUNERAÇÃO"
            # (default do PJE-Calc) NUNCA recebe incidência de CS nem de FGTS.
            inc["cs_inss"] = False
            inc["fgts"] = False
            continue
        if not cs_expressa:
            inc["cs_inss"] = False
        if not fgts_contrato or _HIST_REFERENCIA_RE.search(nome):
            inc["fgts"] = False
            continue
        if inc.get("fgts") is False:
            continue
        ini = _comp_int_ei(h.get("competencia_inicial")) or 0
        fim = _comp_int_ei(h.get("competencia_final")) or 999999
        chave = "SALARIO_PRINCIPAL" if _HIST_SALARIO_PRINCIPAL_RE.match(nome) else nome
        faixas = mantidos.setdefault(chave, [])
        if any(ini <= f and i <= fim for i, f in faixas):
            inc["fgts"] = False  # dupla incidência: mesmo componente já marcado
        else:
            inc["fgts"] = True
            faixas.append((ini, fim))




# ── #80-EO — Exclusões nascem com o PADRÃO do PJE-Calc (TBVERBA) ──────────
# Extraído do H2 do PJE-Calc Cidadão (tabela TBVERBA, 05/12/2026):
# (faltas justificadas, faltas não justificadas, férias gozadas). Verbas
# Expresso fora desta tabela e verbas Manual (construtor de VerbaDeCalculo)
# nascem com as três DESMARCADAS.
_EXCLUSOES_PADRAO_EXPRESSO = {
    **{n: (True, True, True) for n in (
        "ADICIONAL DE HORAS EXTRAS 50%", "ADICIONAL DE SOBREAVISO",
        "ADICIONAL NOTURNO 20%", "COMISSAO", "GORJETA", "HORAS EXTRAS 100%",
        "HORAS EXTRAS 50%", "HORAS IN ITINERE", "INTERVALO INTERJORNADAS",
        "INTERVALO INTRAJORNADA", "VALE TRANSPORTE")},
    **{n: (False, True, True) for n in (
        "ADICIONAL DE INSALUBRIDADE 10%", "ADICIONAL DE INSALUBRIDADE 20%",
        "ADICIONAL DE INSALUBRIDADE 40%", "ADICIONAL DE PERICULOSIDADE 30%",
        "ADICIONAL DE PRODUTIVIDADE 30%", "ADICIONAL DE RISCO 40%",
        "ADICIONAL DE TRANSFERENCIA 25%", "DIFERENCA SALARIAL",
        "GRATIFICACAO DE FUNCAO", "GRATIFICACAO POR TEMPO DE SERVICO",
        "SALDO DE SALARIO", "SALARIO RETIDO", "FERIADO EM DOBRO",
        "REPOUSO SEMANAL REMUNERADO EM DOBRO")},
}


def _norm_exclusoes_padrao_pjecalc(data: dict) -> None:
    """#80-EO (0001484-16, 05/12/2026): a prévia mostrava as Exclusões
    DESMARCADAS (default do schema) enquanto o PJE-Calc as cria MARCADAS no
    Expresso — e o bot só marcava, nunca desmarcava. A prévia passa a nascer
    com o padrão do PJE-Calc da verba (fidelidade), e o bot aplica o que a
    prévia disser nos dois sentidos.

    Só age UMA vez por verba (marcador `padrao_pjecalc_aplicado`): depois
    disso o valor é decisão do revisor. Só preenche o padrão quando a IA não
    marcou exclusão nenhuma (padrão de não-decisão: 2.137/2.161 no corpus);
    se a IA marcou alguma, preserva a escolha dela."""
    import logging
    import unicodedata as _ud
    _log = logging.getLogger(__name__)

    def _n(s):
        s = _ud.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode()
        return " ".join(s.upper().split())

    for v in data.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        par = v.get("parametros")
        if not isinstance(par, dict) or str(par.get("tipo") or "").upper() == "REFLEXO":
            continue
        exc = par.get("exclusoes")
        if not isinstance(exc, dict):
            exc = {}
            par["exclusoes"] = exc
        if exc.get("padrao_pjecalc_aplicado"):
            continue
        chaves = ("faltas_justificadas", "faltas_nao_justificadas", "ferias_gozadas")
        estr = str(v.get("estrategia_preenchimento") or "").lower()
        if estr.startswith("expresso") and not any(bool(exc.get(k)) for k in chaves):
            padrao = _EXCLUSOES_PADRAO_EXPRESSO.get(_n(v.get("expresso_alvo") or v.get("nome_pjecalc")))
            if padrao:
                for k, val in zip(chaves, padrao):
                    exc[k] = val
                _log.info(
                    "#80-EO exclusões de '%s' = padrão PJE-Calc %s",
                    v.get("nome_pjecalc"), dict(zip(chaves, padrao)))
        exc["padrao_pjecalc_aplicado"] = True


def normalize_v2_json(
    payload: dict[str, Any], *, sentenca_texto: str | None = None
) -> dict[str, Any]:
    """Normaliza JSON v2 legacy para o formato canônico.

    Idempotente: aplicar várias vezes não muda o resultado. Não muta o
    payload original — retorna deep-copy normalizado.

    `sentenca_texto` (opcional, #80-DR): texto da sentença quando o chamador o
    tem (Etapa 2 da extração in-app). É a fonte primária p/ decidir se a
    Súmula 340 foi determinada EXPRESSAMENTE (divisão #80-DK). Sem ele, o
    normalizer usa o que a IA transcreveu na própria verba.
    """
    if not isinstance(payload, dict):
        return payload
    data = copy.deepcopy(payload)

    # 1. Parâmetros — datas MM/YYYY
    if isinstance(data.get("parametros_calculo"), dict):
        data["parametros_calculo"] = _norm_parametros(data["parametros_calculo"])

    # 1b. Comentários JG — concordância "parte reclamante/reclamada — NOME, beneficiária"
    _norm_periciais_uniao_pelo_texto(data, sentenca_texto=sentenca_texto)
    data = _norm_comentarios_calculo(data)

    # 2. FGTS — multa + recolhimentos + saldo a deduzir
    if isinstance(data.get("fgts"), dict):
        params = data.get("parametros_calculo")
        data["fgts"] = _norm_fgts(data["fgts"], parametros=params if isinstance(params, dict) else None)

    # 2b. Filtrar verbas Expresso que representam SALDO FGTS (errôneamente
    # classificadas como verba). O agente externo às vezes coloca o saldo a
    # deduzir como verba 'VALOR PAGO - NÃO TRIBUTÁVEL' (Expresso), mas isso é
    # incorreto — o saldo deve ir em fgts.saldos_a_deduzir, não como verba.
    # Detectamos pelo nome_pjecalc + presence de recolhimentos no fgts.
    verbas = data.get("verbas_principais")
    if isinstance(verbas, list) and data.get("fgts", {}).get("saldos_a_deduzir"):
        novas_verbas = []
        for v in verbas:
            if isinstance(v, dict):
                nome = (v.get("nome_pjecalc") or "").upper()
                expr = (v.get("expresso_alvo") or "").upper()
                # Detectar verbas que são na verdade saldo FGTS
                if "FGTS DEP" in nome and "ATRASO" in nome:
                    continue  # pular - saldo já vai via fgts.saldos_a_deduzir
                if "VALOR PAGO" in expr and "TRIBUT" in expr and "FGTS DEP" in nome:
                    continue
            novas_verbas.append(v)
        # Só substituir se algo foi filtrado (preserva lista quando não há match)
        if len(novas_verbas) < len(verbas):
            data["verbas_principais"] = novas_verbas

    # 3. Honorários — tipo + base_apuracao + auto-credor
    hons = data.get("honorarios")
    if isinstance(hons, list):
        proc = data.get("processo") or {}
        data["honorarios"] = [
            _norm_honorario(dict(h), processo=proc) if isinstance(h, dict) else h
            for h in hons
        ]

    # 3b. Verbas — normalizar valor_pago CALCULADO:
    # IA às vezes emite `historico_nome` em vez de `base_historico_nome`,
    # e omite `base_tipo`. Sem essas chaves, o bot não aciona o painel de
    # Base do Valor Pago, e o JSF rejeita o save com "Campo obrigatório:
    # Base do Valor Pago" — fazendo Liquidação travar com "Falta selecionar
    # pelo menos um Histórico Salarial para apurar o Valor Devido da Verba X".
    verbas = data.get("verbas_principais")
    if isinstance(verbas, list):
        for v in verbas:
            if not isinstance(v, dict):
                continue
            params = v.get("parametros")
            if not isinstance(params, dict):
                continue
            vp = params.get("valor_pago")
            if not isinstance(vp, dict):
                continue
            if (vp.get("tipo") or "").upper() == "CALCULADO":
                # 1) historico_nome → base_historico_nome (mantém ambos por compat)
                hist_legacy = vp.get("historico_nome")
                if hist_legacy and not vp.get("base_historico_nome"):
                    vp["base_historico_nome"] = hist_legacy
                # 2) Se tem histórico mas sem base_tipo, inferir HISTORICO_SALARIAL
                if vp.get("base_historico_nome") and not vp.get("base_tipo"):
                    vp["base_tipo"] = "HISTORICO_SALARIAL"
                # 3) proporcionalizar (bool) → proporcionaliza_historico (SimNao)
                prop = vp.get("proporcionalizar")
                if prop is not None and not vp.get("proporcionaliza_historico"):
                    vp["proporcionaliza_historico"] = "SIM" if prop else "NAO"

    # 4. Correção/juros — IPCA-E
    if isinstance(data.get("correcao_juros_multa"), dict):
        data["correcao_juros_multa"] = _norm_correcao(data["correcao_juros_multa"])

    # Salvaguarda: detectar cálculo que CRUZA 30/08/2024 (Lei 14.905) e
    # corrigir config se IA emitiu Caso A indevidamente (deveria ser Caso B).
    # Fazenda Pública tem regime próprio: não passa pela regra geral.
    if not _norm_correcao_fazenda_publica(data, sentenca_texto):
        _norm_correcao_caso_a_vs_b(data)
        _norm_selic_sem_outro_indice(data)
    _norm_honorarios_sobre_improcedentes(data, sentenca_texto)

    # Salvaguarda #80-BD: nomes de verbas/reflexos/históricos sem caracteres
    # fora do ISO-8859-1 (travessão '—' vira '¿' no PJE-Calc). ANTES do #80-AZ
    # (integridade referencial compara nomes já saneados).
    _norm_nomes_iso8859(data)

    # Salvaguarda #80-AZ: referências de histórico das verbas (base_calculo/
    # valor_pago) DEVEM apontar p/ históricos EXISTENTES — referência solta
    # rejeita o save da verba e bloqueia a liquidação 25min depois.
    _norm_integridade_historicos(data)

    # Salvaguarda #80-AR: expresso_alvo (direto/adaptado) DEVE ser o nome
    # CANÔNICO EXATO do rol das 54 — é por ele que a automação acha o checkbox
    # da tela Expresso, independentemente do nome_pjecalc renomeado. Coage p/
    # canônico (ou rebaixa p/ manual se nada resolver) ANTES da prévia.
    _norm_expresso_alvo_canonico(data)

    # Salvaguarda: MULTA 467 emitida como verba principal autônoma →
    # converter em reflexos checkbox_painel + multa_artigo_467 no FGTS.
    _norm_multa_467_como_reflexo(data)
    # Integração de comissões: repouso do comissionista vira reflexo (20/12/2026)
    _norm_rsr_comissionista_como_reflexo(data)

    # Salvaguarda Súmula 171 (#68): na justa causa / pedido de demissão,
    # remover rescisórias INEQUIVOCAMENTE indevidas (aviso/40%FGTS/saque/seguro).
    # FÉRIAS/13º NÃO são tocados (vencidas podem ser devidas) — o schema FLAGA
    # para revisão.
    _norm_justa_causa_exclui_rescisorias(data)

    # Salvaguarda #72: 13º proporcional do ano da rescisão (período sem
    # dezembro) → ocorrência DESLIGAMENTO (senão a ocorrência DEZEMBRO cai fora
    # do período e a liquidação trava).
    # #80-EJ (ANTES do _norm_13 e do #80-DC/#80-CY): escopo de 13º e férias
    # lido do DISPOSITIVO — só com sinal inequívoco.
    _norm_escopo_condenacao_pelo_dispositivo(data, sentenca_texto=sentenca_texto)
    _norm_13_ocorrencia_proporcional(data)
    _norm_exclusoes_padrao_pjecalc(data)

    # Salvaguarda #80-CH: Súmula 340 TST — HE sobre parcela variável
    # (comissionista/produtividade/peça) condena SÓ o adicional: multiplicador
    # 0.5/0.55/0.6, nunca 1.5/1.55/1.6.
    # Salvaguarda #80-DK (ANTES do #80-CH): base MISTA (histórico fixo +
    # parcela variável) → DUAS verbas, fixa (hora cheia) + "- REMUNERAÇÃO
    # VARIÁVEL" (só o adicional, base comissões, divisor Hs Trabalhadas).
    # #80-DR: SOMENTE quando a sentença determina EXPRESSAMENTE a Súmula 340.
    _norm_sumula_340_base_mista_duas_verbas(data, sentenca_texto=sentenca_texto)
    _norm_sumula_340_multiplicador(data)

    # Salvaguarda #80-CR: SALDO DE SALÁRIO = CALCULADO + proporcionalidade,
    # período do 1º dia do mês da dispensa até a dispensa (sem AP projetado).
    _norm_saldo_salario_calculado_proporcional(data)

    # Salvaguarda #75: ocorrência NÃO-MENSAL com periodo_fim POSTERIOR à
    # demissão → cap em data_demissao (PJE-Calc rejeita; bloqueia automação).
    # APÓS o _norm_13 (que pode setar DEZEMBRO) — o cap é a última palavra.
    _norm_cap_periodo_fim_na_demissao(data)

    # Salvaguarda #80-DC: a aba Férias espelha o CONTRATO — completar os PAs que
    # a prévia não declarou (deferido=False) para que a omissão seja VISÍVEL.
    # #80-DZ ANTES: gozo declarado no campo de concessivo → gozo_1.
    _norm_ferias_gozo_declarado_como_concessivo(data)
    # #80-EB (0000725-37): PA com concessivo encerrado ANTES da dispensa é
    # GOZADAS (manual §7) — INDENIZADAS ali faz o PJE-Calc apurar a ocorrência
    # na rescisão e o reflexo de diferença já extinta sai R$ 0,00. Também
    # corrige PA completo p/ 1 ano. ANTES do #80-DC/#80-CY (que leem a aba).
    _norm_ferias_situacao_coerente_com_contrato(data, sentenca_texto=sentenca_texto)
    _norm_ferias_completar_periodos_do_contrato(data)

    # Salvaguarda #80-CY: período da verba de FÉRIAS estreitado até a 1ª data de
    # ocorrência deferida — o PJE-Calc deixa de gerar as ocorrências dos PAs não
    # deferidos anteriores. DEPOIS do #80-DC (que resolve `deferido`).
    _norm_ferias_periodo_limitado_ao_deferido(data)

    # Salvaguarda #78: com prescricao_quinquenal=True, periodo_inicio (verba/
    # reflexo) e data_inicio_calculo NÃO podem ser anteriores ao piso
    # prescricional (ajuizamento − 5a) — PJE-Calc rejeita o save da verba e a
    # liquidação aborta com listagem vazia. Cap no piso ANTES da prévia.
    # #80-EK (ANTES do #78): marco prescricional próprio da sentença, anterior
    # ao quinquênio → desmarca a quinquenal; a Data Inicial carrega o marco.
    _norm_contrato_em_curso(data)
    _norm_prazo_aviso_informado(data)
    _norm_prescricao_marco_fixado_na_sentenca(data, sentenca_texto=sentenca_texto)
    _norm_cap_periodo_inicio_prescricao(data)
    _norm_cap_periodo_inicio_admissao(data)
    _norm_ocorrencia_desligamento_fora_do_mes(data)

    # Salvaguarda salário por fora (#69): FGTS incide SÓ sobre a parcela
    # extrafolha (o registrado já foi depositado). Corrige a inversão comum da
    # IA (registrado=true / por fora=false).
    _norm_fgts_por_fora(data)

    # Salvaguarda #80-AB: AVISO PRÉVIO CALCULADO deve usar divisor=30 (base
    # diária, Lei 12.506/2011 — aviso proporcional 30 + 3/ano). A IA às vezes
    # emite divisor=1/quantidade=1 ("1 mês") → só 30 dias, perdendo os dias
    # proporcionais. Força divisor=30 preservando o valor (converte a qtd de
    # "meses" para "dias").
    _norm_aviso_previo_divisor_30(data)

    # Salvaguarda #80-AC: INDENIZAÇÃO POR DANO MORAL — a opção "Aplicar Súmula
    # 439 do TST" deve ser FALSE (o PJE-Calc pode deixá-la marcada por default
    # em verba indenizatória). Garante juros_aplicar_sumula_439=False.
    _norm_dano_moral_sumula_439_false(data)

    # Salvaguarda #80-AF: DIVISOR de verba CALCULADO nunca deve ser
    # IMPORTADA_DO_CARTAO — o divisor é a CARGA HORÁRIA (base p/ o valor-hora),
    # fixa. Importá-lo do cartão gera "divisor zero" em meses sem a coluna e
    # trava o save ("Campo obrigatório: Cartão de Ponto"). Coage p/ OUTRO_VALOR
    # usando a carga horária mensal do cartão (ou 220).
    _norm_divisor_cartao_para_carga_horaria(data)

    # Salvaguarda #80-EG: HE de domingo/feriado importada do cartão com
    # descanso separado → coluna "Hs Ext Diárias em Repousos" declarada na prévia.
    _norm_cartao_coluna_repousos(data)

    # Salvaguarda #80-BZ (0000042-58, 27/07/2026): jornada NOTURNA quebrada na
    # meia-noite — a IA emite (X→00:00)+(00:00→Y); o PJE-Calc REJEITA o save
    # da escala/programação com "A jornada diária não deve ultrapassar o dia
    # seguinte". O formato aceito (H2 real) é UM turno overnight (ex.:
    # 19:00→07:00). Fundir os pares quebrados ANTES da prévia (fidelidade).
    _norm_turnos_meia_noite(data)

    # Salvaguarda #80-AG: reflexos de verba PÓS-CONTRATUAL (indenização de
    # estabilidade, Lei 9.029) NUNCA são checkbox_painel — o PJE-Calc não
    # pré-cadastra candidatos p/ verba adaptada pós-contratual. Coage p/
    # estrategia "manual" + característica default (FERIAS/13º) + período da
    # principal, conforme fluxo documentado (verba Manual Tipo=REFLEXO).
    _norm_reflexos_pos_contratuais_manual(data)

    # Salvaguarda #80-AJ: reflexos Expresso (checkbox_painel) de verba
    # IN-CONTRATO — sanear alvo do checkbox (remover qualificador entre
    # parênteses tipo "(COMISSIONISTA)" que não existe no rótulo do painel) e
    # REMOVER "FGTS SOBRE X" (não é checkbox de reflexo; FGTS incide via seção
    # FGTS). Reflexo de HE deve ser SEMPRE Expresso — nunca manual (proc. 0000447-51.2026
    # 0000905-05). DEVE rodar APÓS o _pos_contratuais_manual (preserva os
    # reflexos manuais de estabilidade).
    _norm_reflexos_expresso_saneados(data)

    # Salvaguarda #80-EC (0000725-37): reflexo cujo TIPO não é candidato de
    # checkbox do Expresso (periculosidade/HE/noturno SOBRE diferença…) vira
    # `manual` COM a fórmula (multiplicador pelo %, divisor 220 p/ horas) —
    # senão o fallback do bot cria o reflexo com div 1/mult 1 (100% da base).
    # DEPOIS do #80-AJ (que já saneou alvos e removeu "FGTS SOBRE").
    _norm_reflexos_sem_checkbox_viram_manual(data)
    _norm_oj_394(data, sentenca_texto=sentenca_texto)

    # Salvaguarda #80-EA (0000725-37): verba com VALOR PAGO (CALCULADO ou
    # INFORMADO > 0) ⇒ gerar_reflexa/gerar_principal = DIFERENCA. Com DEVIDO
    # os reflexos incidem sobre o devido BRUTO (piso inteiro) — R$ 280 mil
    # contra R$ 31 mil no definitivo.
    _norm_gerar_diferenca_com_valor_pago(data)

    # Salvaguarda #80-EE (0000725-37): verba INFORMADA com ocorrência ÚNICA
    # (multa normativa etc.) tem o período restrito ao mês — o PJE-Calc gera
    # 1 ocorrência, sem depender da Fase 5 (grade de ocorrências).
    _norm_informado_ocorrencia_unica_periodo_mes(data)
    _norm_dano_moral_no_ajuizamento(data, sentenca_texto=sentenca_texto)
    _norm_ocorrencias_calculada_devido_zero(data)

    # 4b. Cartão de Ponto — sanitização + migração + defaults
    #
    # 4b.0 SANITIZAÇÃO ANTI-STUB (bug recorrente, proc. 0000533-22.2026 01/06/2026):
    # IA frequentemente emite stub `{ocorrencias_override:[], preenchimento:'LIVRE'}`
    # sem datas/jornada quando a sentença NÃO tem cartão de ponto. O Pydantic
    # rejeita esse stub (data_inicial/data_final required) → /confirmar 422.
    # Anular ANTES de qualquer outra migração — defesa em 2ª camada (prompt
    # é a 1ª) para garantir fidelidade prévia↔automação.
    def _cartao_e_stub_vazio(cp: object) -> bool:
        """True se cartão não tem nenhum dado útil de jornada."""
        if not isinstance(cp, dict) or not cp:
            return False  # null/empty já tratados separado
        # Campos OBRIGATÓRIOS de um cartão real
        if cp.get("data_inicial") or cp.get("data_final"):
            return False
        # Programação semanal com algum dia preenchido
        ps = cp.get("programacao_semanal")
        if isinstance(ps, dict):
            for dia, conf in ps.items():
                if isinstance(conf, dict) and conf.get("turnos"):
                    return False
        # Escala configurada (tipo != OUTRA ou tem jornadas com turnos)
        esc = cp.get("escala")
        if isinstance(esc, dict):
            tipo = esc.get("tipo")
            if tipo and tipo != "OUTRA":
                return False
            jornadas = esc.get("jornadas") or []
            for j in jornadas:
                if isinstance(j, dict) and j.get("turnos"):
                    return False
        # Jornada padrão com algum dia > 00:00
        jp = cp.get("jornada_padrao")
        if isinstance(jp, dict):
            for k, v in jp.items():
                if k.endswith("_hhmm") and v and v not in ("00:00", "0", ""):
                    return False
        # Ocorrências override com pelo menos 1 dia
        oo = cp.get("ocorrencias_override")
        if isinstance(oo, list) and any(isinstance(o, dict) and o.get("data") for o in oo):
            return False
        # Tudo vazio → stub
        return True
    cp_singular = data.get("cartao_de_ponto")
    if _cartao_e_stub_vazio(cp_singular):
        data["cartao_de_ponto"] = None
        cp_singular = None
    cp_lista_pre = data.get("cartoes_de_ponto") or []
    cp_lista_filtrada = [c for c in cp_lista_pre if not _cartao_e_stub_vazio(c)]
    if len(cp_lista_filtrada) != len(cp_lista_pre):
        data["cartoes_de_ponto"] = cp_lista_filtrada
    # 4b.1 Migração singular → lista: se IA enviou cartao_de_ponto (singular)
    # e cartoes_de_ponto está vazio, migrar para list[1].
    # Suporta multi-período (proc. 0000296-85.2026: 2 jornadas distintas em 2 períodos).
    cp_lista = data.get("cartoes_de_ponto") or []
    if cp_singular and not cp_lista:
        if isinstance(cp_singular, dict) and cp_singular:  # não-vazio
            data["cartoes_de_ponto"] = [cp_singular]
            cp_lista = [cp_singular]
    # Após migração, processar TODOS os cartões para defaults HH:MM
    _JP_DEFAULTS: dict[str, str] = {
        "segunda_hhmm": "08:00", "terca_hhmm": "08:00", "quarta_hhmm": "08:00",
        "quinta_hhmm":  "08:00", "sexta_hhmm": "08:00",
        "sabado_hhmm":  "00:00", "domingo_hhmm": "00:00",
    }
    for cp_item in cp_lista:
        if not isinstance(cp_item, dict):
            continue
        jp = cp_item.get("jornada_padrao")
        if isinstance(jp, dict):
            for campo, default in _JP_DEFAULTS.items():
                if jp.get(campo) is None:
                    jp[campo] = default
    # Compat: também aplicar ao singular (caso bot legacy ainda leia)
    if isinstance(cp_singular, dict):
        jp = cp_singular.get("jornada_padrao")
        if isinstance(jp, dict):
            for campo, default in _JP_DEFAULTS.items():
                if jp.get(campo) is None:
                    jp[campo] = default

    # 5. Enums de fórmula CALCULADO — mapear variantes geradas pelo Projeto Claude
    #    para os valores canônicos do Pydantic (idempotente).
    _DIVISOR_MAP = {
        "PADRAO_MENSAL": "OUTRO_VALOR",   # divisor=30 já deve estar em .valor
        "MENSAL":        "OUTRO_VALOR",
        "DIARIO":        "OUTRO_VALOR",
    }
    _QUANTIDADE_MAP = {
        "AVOS_CONTRATO":         "AVOS",
        "AVOS_PROPORCIONAL":     "AVOS",
        "CALCULADA":             "APURADA",
        "DIAS_UTEIS_TRABALHADOS": "INFORMADA",
        "DIAS_TRABALHADOS":      "INFORMADA",
        "DIAS_CORRIDOS":         "INFORMADA",
    }
    # base_calculo.tipo (TipoBaseTabelada): OUTRO_VALOR não é válido aqui —
    # o Projeto Claude usa OUTRO_VALOR quando não sabe qual base usar;
    # padronizar para HISTORICO_SALARIAL (base mais comum).
    _BASE_CALCULO_MAP = {
        "OUTRO_VALOR": "HISTORICO_SALARIAL",
        "SALARIO_BASE": "HISTORICO_SALARIAL",
    }
    for v in data.get("verbas_principais", []):
        if not isinstance(v, dict):
            continue
        _nome_verba = (v.get("nome_pjecalc") or v.get("expresso_alvo") or "").upper()
        for _key in ("parametros", "parametros_reflexo"):
            p = v.get(_key)
            if not isinstance(p, dict):
                continue
            fc = p.get("formula_calculado")
            if isinstance(fc, dict):
                div = fc.get("divisor")
                if isinstance(div, dict) and div.get("tipo") in _DIVISOR_MAP:
                    div["tipo"] = _DIVISOR_MAP[div["tipo"]]
                    # PADRAO_MENSAL implica divisor=30 se valor ainda não foi definido
                    if div["tipo"] == "OUTRO_VALOR" and div.get("valor") is None:
                        div["valor"] = 30.0
                # ⚠ INVARIANTE CLT (26/05/2026, fidelidade prévia↔automação):
                # 13º SALÁRIO e FÉRIAS + 1/3 têm divisor=12 SEMPRE (constante
                # legal — CLT art. 130 / CF art. 7º XVII). Se IA externa gerar
                # outro valor (bug proc. 0000296-85.2026: divisor=1), normalizer CORRIGE
                # AQUI — antes da prévia — para preservar fidelidade
                # prévia↔automação. Bot apenas aplica o que está na prévia.
                if isinstance(div, dict) and div.get("valor") is not None:
                    _is_13o = "13" in _nome_verba and "SAL" in _nome_verba
                    _is_ferias = "FÉRIAS + 1/3" in _nome_verba or "FERIAS + 1/3" in _nome_verba
                    if _is_13o or _is_ferias:
                        try:
                            if float(div["valor"]) != 12.0:
                                div["valor"] = 12
                                div["tipo"] = "OUTRO_VALOR"
                        except (TypeError, ValueError):
                            pass
                qtd = fc.get("quantidade")
                if isinstance(qtd, dict) and qtd.get("tipo") in _QUANTIDADE_MAP:
                    qtd["tipo"] = _QUANTIDADE_MAP[qtd["tipo"]]
                bc = fc.get("base_calculo")
                if isinstance(bc, dict) and bc.get("tipo") in _BASE_CALCULO_MAP:
                    bc["tipo"] = _BASE_CALCULO_MAP[bc["tipo"]]

            # 6. Defensa contra `valor_informado_brl` negativo emitido pela IA.
            #    Em PJE-Calc, TODOS os valores monetários no JSON são positivos —
            #    o sistema trata sinais internamente (ex.: VALOR PAGO já é
            #    intrinsecamente uma dedução, mas o valor informado é positivo).
            #    Schema Pydantic exige Field(gt=0) → bloquearia o JSON.
            #    Aplicamos abs() defensivamente e idempotente.
            vd = p.get("valor_devido")
            if isinstance(vd, dict) and vd.get("tipo") == "INFORMADO":
                vi = vd.get("valor_informado_brl")
                if isinstance(vi, (int, float)) and vi < 0:
                    vd["valor_informado_brl"] = abs(vi)
            vp = p.get("valor_pago")
            if isinstance(vp, dict):
                vb = vp.get("valor_brl")
                if isinstance(vb, (int, float)) and vb < 0:
                    vp["valor_brl"] = abs(vb)

    # 6.ante Coerência temporal das verbas e data_termino_calculo.
    #
    # Regras:
    #   (a) Verbas com ocorrencia_pagamento DESLIGAMENTO (Saldo de Salário,
    #       Multa 477, Aviso Prévio etc) devem ter periodo_inicio = 1º dia
    #       do mês da demissão. PJE-Calc gera ocorrências para o mês inteiro
    #       e RECUSA a liquidação se a ocorrência ficar fora do período
    #       declarado. Bot às vezes coloca periodo_inicio = periodo_fim =
    #       data_demissao, gerando inconsistência.
    #
    #   (b) data_termino_calculo deve ser ≥ MAX(periodo_fim) entre todas as
    #       verbas. Caso usuário/IA tenha colocado data_demissao mas haja
    #       Aviso Prévio Indenizado projetado (Lei 12.506/2011: até +90 dias),
    #       estabilidade, pensão vitalícia etc, a data fica curta e ocorrências
    #       projetadas saem do período de cálculo.
    pc_cal = data.get("parametros_calculo") or {}
    data_demissao_str = pc_cal.get("data_demissao") if isinstance(pc_cal, dict) else None
    def _parse_br(s: str | None):
        if not s or not isinstance(s, str):
            return None
        try:
            d, m, y = s.split("/")
            return (int(y), int(m), int(d))
        except Exception:
            return None
    def _format_br(triple):
        return f"{triple[2]:02d}/{triple[1]:02d}/{triple[0]:04d}"
    demi_tuple = _parse_br(data_demissao_str)

    _OCORRENCIAS_DESLIG = {"DESLIGAMENTO"}
    max_fim = None  # tupla (y,m,d) — usada para regra (b)
    for v in data.get("verbas_principais", []) or []:
        if not isinstance(v, dict):
            continue
        p = v.get("parametros") or {}
        if not isinstance(p, dict):
            continue
        ocor = p.get("ocorrencia_pagamento")
        pi = p.get("periodo_inicio")
        pf = p.get("periodo_fim")
        # (a) Ajustar periodo_inicio para 1º do mês da demissão quando
        # ocor=DESLIGAMENTO e periodo_inicio==data_demissao (==periodo_fim).
        if (
            ocor in _OCORRENCIAS_DESLIG
            and demi_tuple is not None
            and pi == data_demissao_str
            and pf == data_demissao_str
        ):
            primeiro_mes = (demi_tuple[0], demi_tuple[1], 1)
            p["periodo_inicio"] = _format_br(primeiro_mes)
        # (a.bis) REVERTIDO 24/05/2026: tentativa de expandir periodo_fim
        # para último dia do mês violou validação 'periodo_fim ≤ data_demissao
        # para DESLIGAMENTO'. Solução alternativa: o bot faz Regerar Ocorrências
        # antes de tentar setar valorDevido (em _configurar_ocorrencias_informado_inline).
        # Período declarado 01/12-01/12 fica preservado.
        # (b) Calcular max_fim de todas as verbas
        pf_atual = p.get("periodo_fim")
        pf_t = _parse_br(pf_atual)
        if pf_t and (max_fim is None or pf_t > max_fim):
            max_fim = pf_t

    # (b) Garantir data_termino_calculo >= max_fim.
    dt_termino_str = pc_cal.get("data_termino_calculo") if isinstance(pc_cal, dict) else None
    dt_termino_t = _parse_br(dt_termino_str)
    if max_fim and (dt_termino_t is None or dt_termino_t < max_fim):
        if isinstance(pc_cal, dict):
            pc_cal["data_termino_calculo"] = _format_br(max_fim)

    # 6.ante.bis Histórico Salarial CALCULADO mal-formado.
    #
    # IA às vezes confunde o schema de histórico salarial CALCULADO (que tem
    # apenas quantidade_pct + base_referencia) com o de verba CALCULADO (que
    # tem base_calculo, divisor, multiplicador, quantidade).
    #
    # Quando emite `calculado: {"base_calculo": {"tipo": "SALARIO_MINIMO"}}`,
    # o Pydantic rejeita por falta de quantidade_pct e base_referencia.
    #
    # Conversão idempotente: extrair tipo do base_calculo erroneamente
    # aninhado e reescrever como {quantidade_pct: 1.0, base_referencia: "TIPO"}.
    # quantidade_pct=1.0 = 1× referência = 100% (MULTIPLICADOR, não percentual 0-100).
    _hist = data.get("historico_salarial")
    if isinstance(_hist, list):
        for h in _hist:
            if not isinstance(h, dict):
                continue
            calc = h.get("calculado")
            if not isinstance(calc, dict):
                continue
            # Detectar formato errado: tem base_calculo mas falta quantidade_pct/base_referencia
            if (
                "base_calculo" in calc
                and ("quantidade_pct" not in calc or "base_referencia" not in calc)
            ):
                bc = calc.get("base_calculo")
                tipo = None
                if isinstance(bc, dict):
                    tipo = bc.get("tipo") or bc.get("base")
                if tipo:
                    calc["base_referencia"] = str(tipo)
                if "quantidade_pct" not in calc:
                    calc["quantidade_pct"] = 1.0
                # Limpar campo errado para evitar confusão futura
                calc.pop("base_calculo", None)
            # Salvaguarda: se IA emitiu quantidade_pct=100.0 com base SALARIO_MINIMO/
            # SALARIO_DA_CATEGORIA (clássico bug "100% interpretado como 100×"),
            # corrigir para 1.0. Casos legítimos de múltiplos > 10 não existem
            # nesse contexto (ninguém recebe 100 salários mínimos como salário base).
            qpct = calc.get("quantidade_pct")
            base = (calc.get("base_referencia") or "").upper()
            if (
                isinstance(qpct, (int, float))
                and qpct >= 10.0
                and base in ("SALARIO_MINIMO", "SALARIO_DA_CATEGORIA")
            ):
                # Heurística: 100.0 → 1.0; 150.0 → 1.5; 200.0 → 2.0
                calc["quantidade_pct"] = float(qpct) / 100.0

    # 6.bis Histórico Salarial — CONSOLIDAÇÃO de entradas duplicadas por valor de SM
    # tabelado em períodos contíguos. Defesa em 2ª camada caso prompt falhe.
    #
    # Quando a IA emite N entradas tipo "SALARIO MINIMO 2024" R$ 1412 + "SALARIO
    # MINIMO 2025" R$ 1518 + ..., o normalizer detecta que os valores batem com
    # a tabela oficial do salário mínimo (R$ 1.320 em 2023, R$ 1.412 em 2024,
    # R$ 1.518 em 2025, R$ 1.622 em 2026) e consolida em UMA entrada CALCULADO
    # com base SALARIO_MINIMO + quantidade_pct=1.0. PJE-Calc resolve o valor de
    # cada competência pela tabela oficial.
    #
    # Heurística: se TODAS as entradas têm valor_brl ∈ {SM oficial por ano} e
    # períodos contíguos, consolidar.
    SM_OFICIAL = {
        2018: 954.00, 2019: 998.00, 2020: 1045.00, 2021: 1100.00,
        2022: 1212.00, 2023: 1320.00, 2024: 1412.00, 2025: 1518.00,
        2026: 1622.00,
    }
    def _competencia_ano(comp: str | None) -> int | None:
        try:
            return int((comp or "").split("/")[-1])
        except Exception:
            return None
    if isinstance(_hist, list) and len(_hist) >= 2:
        # Considerar apenas entradas INFORMADO com valor que bate com SM oficial
        candidatas: list[dict] = []
        for h in _hist:
            if not isinstance(h, dict):
                continue
            if (h.get("tipo_valor") or "").upper() != "INFORMADO":
                continue
            val = h.get("valor_brl")
            if not isinstance(val, (int, float)):
                continue
            ano = _competencia_ano(h.get("competencia_inicial"))
            if ano is None or ano not in SM_OFICIAL:
                continue
            # tolerância 1 centavo
            if abs(float(val) - SM_OFICIAL[ano]) > 0.01:
                continue
            candidatas.append(h)
        # Só consolidar se TODAS as entradas históricas forem SM-tabelado
        if len(candidatas) == len(_hist) and len(candidatas) >= 2:
            comp_inicial = candidatas[0].get("competencia_inicial")
            comp_final = candidatas[-1].get("competencia_final")
            # Preservar incidências e parcela da primeira (defaults razoáveis)
            inc = candidatas[0].get("incidencias") or {"fgts": True, "cs_inss": True}
            parcela = candidatas[0].get("parcela") or "FIXA"
            consolidada = {
                "nome": "SALARIO MINIMO",
                "parcela": parcela,
                "incidencias": inc,
                "competencia_inicial": comp_inicial,
                "competencia_final": comp_final,
                "tipo_valor": "CALCULADO",
                "valor_brl": None,
                "calculado": {
                    "quantidade_pct": 1.0,
                    "base_referencia": "SALARIO_MINIMO",
                },
            }
            data["historico_salarial"] = [consolidada]

    # 6.ter Histórico Salarial — CONSOLIDAÇÃO por NOME CANÔNICO + EVOLUÇÃO
    #
    # Quando a IA emite N entradas adjacentes que representam o MESMO
    # componente lógico com valores diferentes em períodos contíguos (ex.:
    # proc. 0000533-22.2026 01/06/2026: "SALÁRIO ABRIL/2021" R$ 2577 + "SALÁRIO MAIO-JUN/2021"
    # R$ 2650 + "SALÁRIO JUL/2021-SET/2022" R$ 2928 + …), consolidar em UMA
    # entrada com campo `evolucao` listando as mudanças de valor por competência.
    #
    # Heurística:
    #  1) Normalizar nome (strip date markers "/AAAA", "AGO-SET/2024", anos soltos)
    #  2) Agrupar entradas ADJACENTES com mesmo nome canônico, mesmo tipo_valor
    #     (INFORMADO), mesmas incidências, mesma parcela, períodos contíguos
    #  3) Se grupo ≥ 2 entradas → 1 entrada consolidada com evolucao[]
    import re as _re_evol
    def _canonical_nome(nome: str | None) -> str:
        s = (nome or "").upper().strip()
        # Remove sufixos de data: "ABRIL/2021", "MAIO-JUN/2021", "JUL/2021-SET/2022",
        # "AGO-SET/2024", "OUT/2022-JUL/2024", anos soltos "2024", "2025"
        # Substitui padrões MES/AAAA e MES-MES/AAAA
        meses = (
            "JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ|"
            "JANEIRO|FEVEREIRO|MARCO|MARÇO|ABRIL|MAIO|JUNHO|JULHO|"
            "AGOSTO|SETEMBRO|OUTUBRO|NOVEMBRO|DEZEMBRO"
        )
        pad_intervalo = _re_evol.compile(
            rf"\b({meses})(/\d{{2,4}})?(\s*-\s*({meses}))?(/\d{{2,4}})?\b"
        )
        s = pad_intervalo.sub("", s)
        # Anos soltos (2018-2030)
        s = _re_evol.sub(r"\b20\d{2}\b", "", s)
        # Múltiplos espaços/traços/barras residuais
        s = _re_evol.sub(r"[\s\-/]+", " ", s).strip()
        return s

    def _competencia_a_int(comp: str | None) -> int | None:
        try:
            m, a = (comp or "").split("/")
            return int(a) * 12 + int(m)
        except Exception:
            return None

    def _comp_seguinte(comp: str | None) -> str | None:
        n = _competencia_a_int(comp)
        if n is None:
            return None
        n += 1
        return f"{n % 12 or 12:02d}/{(n - 1) // 12}"

    # Re-fetch após a consolidação SM (6.bis) — `data["historico_salarial"]`
    # pode ter mudado, mas `_hist` ainda referencia a lista antiga.
    _hist_atual = data.get("historico_salarial")
    if isinstance(_hist_atual, list) and len(_hist_atual) >= 2:
        novo: list[dict] = []
        i = 0
        while i < len(_hist_atual):
            h_atual = _hist_atual[i] if isinstance(_hist_atual[i], dict) else None
            if not h_atual or (h_atual.get("tipo_valor") or "").upper() != "INFORMADO":
                if h_atual:
                    novo.append(h_atual)
                i += 1
                continue
            nome_canon = _canonical_nome(h_atual.get("nome"))
            inc = h_atual.get("incidencias") or {}
            parcela = h_atual.get("parcela") or "FIXA"
            grupo = [h_atual]
            j = i + 1
            while j < len(_hist_atual):
                h_prox = _hist_atual[j] if isinstance(_hist_atual[j], dict) else None
                if not h_prox:
                    break
                # Só agrupa se: mesmo nome canônico, mesmo tipo INFORMADO,
                # mesmas incidências, mesma parcela, e período contíguo.
                if (h_prox.get("tipo_valor") or "").upper() != "INFORMADO":
                    break
                if _canonical_nome(h_prox.get("nome")) != nome_canon:
                    break
                if (h_prox.get("incidencias") or {}) != inc:
                    break
                if (h_prox.get("parcela") or "FIXA") != parcela:
                    break
                # Contiguidade: competencia_final do grupo + 1 == competencia_inicial do próximo
                esperado = _comp_seguinte(grupo[-1].get("competencia_final"))
                if esperado != h_prox.get("competencia_inicial"):
                    break
                grupo.append(h_prox)
                j += 1
            if len(grupo) >= 2:
                # Consolida em 1 entrada com evolucao[]
                evolucao = [
                    {"competencia": g["competencia_inicial"], "valor_brl": float(g["valor_brl"])}
                    for g in grupo
                ]
                consolidada = {
                    "nome": nome_canon or "SALARIO",
                    "parcela": parcela,
                    "incidencias": inc,
                    "competencia_inicial": grupo[0]["competencia_inicial"],
                    "competencia_final": grupo[-1]["competencia_final"],
                    "tipo_valor": "INFORMADO",
                    "valor_brl": float(grupo[0]["valor_brl"]),
                    "calculado": None,
                    "evolucao": evolucao,
                }
                novo.append(consolidada)
                i = j
            else:
                novo.append(h_atual)
                i += 1
        if len(novo) != len(_hist_atual):
            data["historico_salarial"] = novo

    # 6.quater Evolução com MESES ZERADOS em parcela variável (#80-DU, 18/09/2026).
    # Comissões/produção/gorjetas têm meses sem a parcela — a IA emitia
    # `valor_brl: 0` na evolução e o schema rejeitava a prévia inteira
    # ("evolucao[].valor_brl deve ser > 0", 3 sessões em produção). Aqui:
    #  (a) degraus sem valor (None) são descartados;
    #  (b) histórico com degrau 0 cujo NOME sinaliza parcela variável recebe
    #      `parcela=VARIAVEL`; adicionais legais (noturno, insalubridade…)
    #      ficam FIXA — o schema admite 0 neles pelo nome (#80-DR);
    #  (c) `valor_brl` base ≤ 0 → valor do PRIMEIRO degrau positivo (o bot seta
    #      cada mês pela evolução; a base é só a semente do histórico no PJE-Calc).
    import re as _re_zero
    _SINAL_PARCELA_VARIAVEL = _re_zero.compile(
        r"COMISS|GORJET|PRODU|PR[EÊ]MI|PE[CÇ]A|TAREF|VARI[AÁ]V", _re_zero.I
    )
    for _h in data.get("historico_salarial") or []:
        if not isinstance(_h, dict):
            continue
        _ev = _h.get("evolucao")
        if not isinstance(_ev, list) or not _ev:
            continue
        _ev = [s for s in _ev if isinstance(s, dict) and s.get("valor_brl") is not None]
        _h["evolucao"] = _ev or None
        if not _ev:
            continue
        _tem_zero = any(float(s.get("valor_brl") or 0) == 0 for s in _ev)
        if (
            _tem_zero
            and str(_h.get("parcela") or "FIXA").upper() != "VARIAVEL"
            and _SINAL_PARCELA_VARIAVEL.search(str(_h.get("nome") or ""))
        ):
            _h["parcela"] = "VARIAVEL"
        _base = _h.get("valor_brl")
        try:
            _base_zero = _base is None or float(_base) <= 0
        except (TypeError, ValueError):
            _base_zero = True
        if _base_zero:
            _positivos = sorted(
                (s for s in _ev if float(s["valor_brl"]) > 0),
                key=lambda s: _competencia_a_int(s.get("competencia")) or 0,
            )
            if _positivos:
                _h["valor_brl"] = float(_positivos[0]["valor_brl"])

    # Evolução salarial não cabe no default "ÚLTIMA REMUNERAÇÃO" (o PJE-Calc
    # trava o valor mensal dele): vira histórico próprio antes da prévia.
    _norm_ultima_remuneracao_com_evolucao(data)

    # #80-EI — incidências do histórico (CS só com ordem expressa; FGTS conforme
    # a sentença, sem dupla incidência).
    _norm_historico_incidencias(data, sentenca_texto=sentenca_texto)

    # 6.bis Férias — normalizar valor "VENCIDAS" (não existe no enum) para
    # "INDENIZADAS" preservando o flag `dobra`. No PJE-Calc, "vencidas" significa
    # período concessivo expirado sem usufruto → direito à dobra (art. 137 CLT).
    # No nosso schema isso é representado por INDENIZADAS + dobra=true.
    # Idempotente.
    _ferias = data.get("ferias") or {}
    _periodos = _ferias.get("periodos") if isinstance(_ferias, dict) else None
    if isinstance(_periodos, list):
        for _p in _periodos:
            if not isinstance(_p, dict):
                continue
            _sit = (_p.get("situacao") or "").upper()
            if _sit == "VENCIDAS":
                _p["situacao"] = "INDENIZADAS"
                # Preservar dobra se já marcada; caso contrário, default True
                if "dobra" not in _p or _p.get("dobra") is None:
                    _p["dobra"] = True

    # 7. Honorários — `valor_informado_brl` negativo também recebe abs().
    for h in data.get("honorarios", []) or []:
        if not isinstance(h, dict):
            continue
        vi = h.get("valor_informado_brl")
        if isinstance(vi, (int, float)) and vi < 0:
            h["valor_informado_brl"] = abs(vi)

    # 8. Verbas de DEDUÇÃO (VALOR PAGO / DEVOLUÇÃO DESCONTOS):
    #    o valor da dedução pertence a `valor_pago.valor_brl`, NÃO a
    #    `valor_devido.valor_informado_brl`. Quando a IA inverte os campos
    #    (caso comum até o prompt ser atualizado), migrar automaticamente.
    #
    #    Também: na presença de QUALQUER verba dedução, o parâmetro global
    #    `parametros_calculo.zerar_valor_negativo` DEVE ser false — caso
    #    contrário a dedução é zerada no PJE-Calc.
    _NOMES_VERBAS_DEDUCAO = ("VALOR PAGO", "DEVOLUÇÃO DE DESCONTOS")
    tem_deducao = False
    for v in data.get("verbas_principais", []) or []:
        if not isinstance(v, dict):
            continue
        nome_pj = (v.get("nome_pjecalc") or "").upper()
        expr = (v.get("expresso_alvo") or "").upper()
        eh_deducao = any(t in nome_pj or t in expr for t in _NOMES_VERBAS_DEDUCAO)
        if not eh_deducao:
            continue
        tem_deducao = True
        p = v.get("parametros")
        if not isinstance(p, dict):
            continue
        vd = p.get("valor_devido") or {}
        vp = p.get("valor_pago") or {}
        vi = vd.get("valor_informado_brl") if isinstance(vd, dict) else None
        vp_atual = vp.get("valor_brl") if isinstance(vp, dict) else None
        # #80-AD: DEDUÇÃO — o valor pertence SEMPRE a `valor_pago.valor_brl` e
        # `valor_devido` deve ficar ZERADO com tipo=INFORMADO. Antes, a migração
        # só ocorria quando valor_pago estava vazio; quando a IA punha o valor em
        # AMBOS (valor_devido E valor_pago — caso proc. 0000030-98), o
        # valor_devido continuava > 0. Pior: a IA emitia
        # valor_devido.tipo="CALCULADO" com valor=INFORMADO → o Union do Pydantic
        # parseava como ValorDevidoCalculado (perdia o valor_informado_brl) e o
        # validador rejeitava a prévia ("valor_devido.valor_informado_brl > 0").
        # Canonizar SEMPRE: pegar o valor (de valor_pago OU valor_devido), pô-lo
        # em valor_pago e zerar valor_devido com tipo=INFORMADO.
        _val_deducao = None
        if isinstance(vp_atual, (int, float)) and vp_atual > 0:
            _val_deducao = vp_atual
        elif isinstance(vi, (int, float)) and vi > 0:
            _val_deducao = vi
        if _val_deducao is not None:
            if not isinstance(vp, dict):
                vp = {}
            vp["tipo"] = "INFORMADO"
            vp["valor_brl"] = _val_deducao
            vp.setdefault("proporcionalizar", False)
            p["valor_pago"] = vp
            # valor_devido ZERADO e coerente (tipo=INFORMADO, não CALCULADO)
            if not isinstance(vd, dict):
                vd = {}
            vd["tipo"] = "INFORMADO"
            vd["valor_informado_brl"] = 0.0
            vd.setdefault("proporcionalizar", False)
            p["valor_devido"] = vd
        # Garantir zerar_valor_negativo=False na própria verba
        if p.get("zerar_valor_negativo") is True:
            p["zerar_valor_negativo"] = False

    if tem_deducao:
        pc = data.get("parametros_calculo")
        if isinstance(pc, dict) and pc.get("zerar_valor_negativo") is True:
            pc["zerar_valor_negativo"] = False

    # Por último: nenhuma etapa acima deve voltar a alongar o comentário.
    _norm_ferias_terco_exato(data)
    _norm_competencias_ativas(data)
    # Quantidades mensais do cartão de ponto: depois de fixados períodos, férias
    # e cartões, dos quais dependem os dias reais de cada mês.
    from modules.planilha_cartao import normalizar as _norm_planilha_cartao
    _norm_planilha_cartao(data)
    # Base do FGTS nos meses incompletos: depende de datas, faltas e históricos.
    from modules.fgts_base_mensal import normalizar as _norm_fgts_base_mensal
    _norm_fgts_base_mensal(data)
    _norm_multas_indenizacoes(data)
    data = _norm_limite_comentarios(data)

    return data
