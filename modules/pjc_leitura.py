"""Leitura do .PJC e do relatório PDF no servidor, para a conferência pelo conector.

O assistente que roda na nuvem não baixa o link do .PJC (a rede dele bloqueia):
as ferramentas `pjecalc_ler_pjc` e `pjecalc_ler_relatorio` devolvem o CONTEÚDO,
lido aqui. Tudo é READ-ONLY — nada neste módulo altera prévia, PJC ou cálculo.

- `resumo(pjc)`              números da liquidação, por verba / competência;
- `comparar(a, b)`           só os valores que mudaram entre duas execuções;
- `conferir_valores(p, r)`   prévia × PJC COM NÚMEROS (esperado × encontrado);
- `execucoes_da_sessao(sid)` histórico (.PJC + PDF de cada execução), tirado do
                             registro persistido da própria sessão.

Datas do PJC são meia-noite BRT em milissegundos (#80-DT): lidas em UTC−3.
"""
from __future__ import annotations

from modules import cofre_sessao as _cofre
import datetime as _dt
import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

_BRT = _dt.timezone(_dt.timedelta(hours=-3))
TOLERANCIA = 0.02
_TAGS_VERBA = ("Calculada", "Informada", "Reflexo")


# ── primitivas ───────────────────────────────────────────────────────────────

def xml_do_pjc(pjc_bytes: bytes) -> tuple[str, str]:
    """(nome da entrada do ZIP, XML como texto)."""
    z = zipfile.ZipFile(io.BytesIO(pjc_bytes))
    nome = z.namelist()[0]
    return nome, z.read(nome).decode("iso-8859-1", "replace")


def _data(txt) -> _dt.date | None:
    try:
        return _dt.datetime.fromtimestamp(int(txt) / 1000, tz=_BRT).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _br(d: _dt.date | None) -> str | None:
    return d.strftime("%d/%m/%Y") if d else None


def _comp(d: _dt.date | None) -> str | None:
    return d.strftime("%m/%Y") if d else None


def _n(txt, casas: int = 2) -> float | None:
    try:
        return round(float(txt), casas)
    except (TypeError, ValueError):
        return None


def _z(txt) -> float:
    return _n(txt) or 0.0


def _f(txt) -> float:
    """Valor SEM arredondar, para somar: arredondar mês a mês e depois somar
    desloca o total em centavos (25.981,08 × 25.981,07 no 0001497-15)."""
    try:
        return float(txt)
    except (TypeError, ValueError):
        return 0.0


def _b(txt) -> bool | None:
    return {"true": True, "false": False}.get((txt or "").strip())


def _chave(nome) -> str:
    sem = unicodedata.normalize("NFD", str(nome or ""))
    sem = "".join(c for c in sem if unicodedata.category(c) != "Mn").upper()
    return re.sub(r"[^A-Z0-9%/+]+", " ", sem).strip()


def _enum(v) -> str:
    """Valor de enum da prévia (em memória vem de `model_dump()`: objeto Enum)."""
    return str(getattr(v, "value", v) or "").upper()


def _itens(el: ET.Element | None, tag: str, indice: dict[str, ET.Element]) -> list[ET.Element]:
    """Itens de uma coleção XStream (`<x><List|Set>…`), resolvendo `internalRef`."""
    out: list[ET.Element] = []
    if el is None:
        return out
    for lista in el:
        for it in lista:
            if it.tag == tag:
                out.append(it)
            elif it.tag == "internalRef" and (it.text or "").strip() in indice:
                out.append(indice[it.text.strip()])
    return out


def _indice(root: ET.Element, tag: str, campo: str) -> dict[str, ET.Element]:
    """id → definição completa (a que tem `campo`), fora das cópias `ocorrenciaOriginal`."""
    originais = {id(o) for orig in root.iter("ocorrenciaOriginal") for o in orig}
    return {e.findtext("id"): e for e in root.iter(tag)
            if e.find(campo) is not None and id(e) not in originais and e.findtext("id")}


# ── resumo ───────────────────────────────────────────────────────────────────

def _verbas(root: ET.Element) -> list[dict]:
    ocs_idx = _indice(root, "OcorrenciaDeVerba", "dataInicial")
    vistos, out = set(), []
    for el in root.iter():
        if el.tag not in _TAGS_VERBA or el.find("ocorrencias") is None:
            continue  # só definições completas (o XStream aninha referências)
        vid = el.findtext("id")
        nome = (el.findtext("nome") or el.findtext("descricao") or "").strip()
        if not nome or vid in vistos:
            continue
        vistos.add(vid)
        linhas, tot_d, tot_p = [], 0.0, 0.0
        for o in _itens(el.find("ocorrencias"), "OcorrenciaDeVerba", ocs_idx):
            d = _data(o.findtext("dataInicial"))
            devido, pago = _n(o.findtext("devido")), _n(o.findtext("pago"))
            ativa = o.findtext("ativo") != "false"
            linha = {"data": _br(d), "competencia": _comp(d), "devido": devido, "pago": pago,
                     "diferenca": round((devido or 0.0) - (pago or 0.0), 2)}
            if o.findtext("dataFinal"):
                linha["ate"] = _br(_data(o.findtext("dataFinal")))
            if not ativa:
                linha["ativa"] = False
            pa_i, pa_f = _data(o.findtext("dataInicialPeriodoAquisitivo")), _data(o.findtext("dataFinalPeriodoAquisitivo"))
            if pa_i and pa_f:
                linha["periodo_aquisitivo"] = f"{_br(pa_i)} a {_br(pa_f)}"
            linhas.append((d or _dt.date.min, linha))
            if ativa:
                tot_d += devido or 0.0
                tot_p += pago or 0.0
        linhas.sort(key=lambda t: t[0])
        out.append({
            "nome": nome,
            "tipo": {"Calculada": "principal calculada", "Informada": "principal informada",
                     "Reflexo": "reflexo"}[el.tag],
            "ativa": el.findtext("ativo") != "false",
            "periodo": f"{_br(_data(el.findtext('periodoInicial')))} a {_br(_data(el.findtext('periodoFinal')))}",
            "ocorrencia_de_pagamento": el.findtext("ocorrenciaDePagamento"),
            "incidencias": {"fgts": _b(el.findtext("incidenciaFGTS")),
                            "cs_inss": _b(el.findtext("incidenciaINSS")),
                            "irpf": _b(el.findtext("incidenciaIRPF"))},
            "gerar_principal": el.findtext("gerarPrincipal"),
            "compor_principal": el.findtext("comporPrincipal"),
            "total": {"devido": round(tot_d, 2), "pago": round(tot_p, 2),
                      "diferenca": round(tot_d - tot_p, 2)},
            "ocorrencias": [l for _, l in linhas],
        })
    out.sort(key=lambda v: (v["tipo"] == "reflexo", v["nome"]))
    return out


def _historicos(root: ET.Element) -> list[dict]:
    idx = _indice(root, "OcorrenciaDoHistoricoSalarial", "dataOcorrencia")
    vistos, out = set(), []
    for h in root.iter("HistoricoSalarial"):
        if h.find("ocorrencias") is None or h.findtext("id") in vistos:
            continue
        vistos.add(h.findtext("id"))
        ocs = []
        for o in _itens(h.find("ocorrencias"), "OcorrenciaDoHistoricoSalarial", idx):
            d = _data(o.findtext("dataOcorrencia"))
            ocs.append((d or _dt.date.min, {"competencia": _comp(d), "valor": _n(o.findtext("valor")),
                                             "fgts": _b(o.findtext("incidenciaFGTS")),
                                             "cs_inss": _b(o.findtext("incidenciaINSS"))}))
        ocs.sort(key=lambda t: t[0])
        out.append({"nome": (h.findtext("nome") or "").strip(),
                    "incidencias": {"fgts": _b(h.findtext("incidenciaFGTS")),
                                    "proporcionalizar_fgts": _b(h.findtext("aplicarProporcionalidadeFGTS")),
                                    "cs_inss": _b(h.findtext("incidenciaINSS"))},
                    "ocorrencias": [o for _, o in ocs]})
    return out


_ALIQ_FGTS = {"OITO_POR_CENTO": 0.08, "DOIS_POR_CENTO": 0.02}
_PCT_MULTA = {"QUARENTA_POR_CENTO": 0.40, "VINTE_POR_CENTO": 0.20}


def _fgts(root: ET.Element) -> dict | None:
    f = root.find("fgts/Fgts")
    if f is None:
        return None
    idx = _indice(root, "OcorrenciaDeFgts", "ocorrencia")
    linhas, tb_h, tb_v, t_dep, t_val = [], 0.0, 0.0, 0.0, 0.0
    for o in _itens(f.find("ocorrencias"), "OcorrenciaDeFgts", idx):
        d = _data(o.findtext("ocorrencia"))
        bh, bv, dep = _z(o.findtext("baseHistorico")), _z(o.findtext("baseVerba")), _z(o.findtext("depositado"))
        aliq = _ALIQ_FGTS.get(o.findtext("aliquotaDoFgtsEnum") or "", 0.08)
        valor = round(max((bh + bv) * aliq - dep, 0.0), 2)  # o PJE-Calc não compensa mês a maior
        linhas.append((d or _dt.date.min, {
            "competencia": _comp(d), "base_historico": bh, "base_verbas": bv,
            "base": round(bh + bv, 2), "depositado": dep, "valor": valor}))
        rh, rv, rd = _f(o.findtext("baseHistorico")), _f(o.findtext("baseVerba")), _f(o.findtext("depositado"))
        tb_h, tb_v, t_dep, t_val = tb_h + rh, tb_v + rv, t_dep + rd, t_val + max((rh + rv) * aliq - rd, 0.0)
    linhas.sort(key=lambda t: t[0])
    multa_on = f.findtext("multa") == "true"
    pct = _PCT_MULTA.get(f.findtext("multaDoFgts") or "")
    out = {
        "destino": f.findtext("destinoDoFgts"), "aliquota": f.findtext("aliquota"),
        "compor_principal": f.findtext("comporPrincipal"),
        "deduzir_do_fgts": _b(f.findtext("deduzirDoFGTS")),
        "multa": {"ativa": multa_on, "percentual": f.findtext("multaDoFgts"),
                  "tipo": f.findtext("tipoDoValorDaMulta"),
                  "base": f.findtext("incidenciaDoFgts"),
                  "excluir_aviso": _b(f.findtext("excluirAvisoDaMulta")),
                  "valor_informado": _n(f.findtext("valorInformadoDaMulta"))},
        "multa_artigo_467": _b(f.findtext("multaDoArtigo467")),
        "total": {"base_historico": round(tb_h, 2), "base_verbas": round(tb_v, 2),
                  "base": round(tb_h + tb_v, 2), "depositado": round(t_dep, 2),
                  "valor_nominal": round(t_val, 2)},
        "competencias": [l for _, l in linhas],
        "nota": ("valor = (base do histórico + base das verbas) × alíquota − depositado, "
                 "nunca menor que zero no mês, nominal "
                 "(sem correção nem juros), calculado na leitura; o .PJC guarda as bases e o depositado."),
    }
    if multa_on and pct and f.findtext("tipoDoValorDaMulta") == "CALCULADA":
        out["multa"]["valor_nominal_estimado"] = round((tb_h + tb_v) * 0.08 * pct, 2)
        out["multa"]["nota"] = ("estimativa nominal sobre o total devido; a base efetiva segue o campo "
                                "`base` e a exclusão do aviso — confira no relatório.")
    return out


def _cs(root: ET.Element) -> dict | None:
    i = root.find("inss/Inss")
    if i is None:
        return None
    idx = _indice(root, "OcorrenciaDeInssSobreSalariosDevidos", "dataOcorrenciaInss")
    linhas, tb, ts, te = [], 0.0, 0.0, 0.0
    dev = i.find("inssSobreSalariosDevidos/InssSobreSalariosDevidos")
    for o in _itens(dev.find("ocorrencias") if dev is not None else None,
                    "OcorrenciaDeInssSobreSalariosDevidos", idx):
        d = _data(o.findtext("dataOcorrenciaInss"))
        base = _z(o.findtext("valorBaseVerbas"))
        seg = _z(o.findtext("valorDevidoSeguradoFinal"))
        emp = round(_z(o.findtext("valorDevidoEmpresaFinal")) + _z(o.findtext("valorDevidoSAT"))
                    + _z(o.findtext("valorDevidoTerceiros")), 2)
        linha = {"competencia": _comp(d), "base_verbas": base, "segurado": seg, "empregador": emp}
        if _z(o.findtext("valorBase")):  # salário pago no mês: só define a alíquota do segurado
            linha["salario_pago"] = _z(o.findtext("valorBase"))
        if o.findtext("ocorrenciaDecimoTerceiro") == "true":
            linha["decimo_terceiro"] = True
        linhas.append((d or _dt.date.min, linha))
        tb += _f(o.findtext("valorBaseVerbas"))
        ts += _f(o.findtext("valorDevidoSeguradoFinal"))
        te += (_f(o.findtext("valorDevidoEmpresaFinal")) + _f(o.findtext("valorDevidoSAT"))
               + _f(o.findtext("valorDevidoTerceiros")))
    linhas.sort(key=lambda t: t[0])
    return {"aliquota_empregador": i.findtext("tipoAliquotaEmpregador"),
            "atividade_economica": i.findtext("atividadeEconomica"),
            "total": {"base_verbas": round(tb, 2), "segurado": round(ts, 2), "empregador": round(te, 2)},
            "competencias": [l for _, l in linhas],
            "nota": "valores nominais por competência (sem correção nem juros)."}


def _ir(root: ET.Element) -> dict | None:
    i = root.find("irpf/Irpf")
    if i is None:
        return None
    idx = _indice(root, "OcorrenciaDeIrpf", "dataOcorrencia")
    ocs = []
    for o in _itens(i.find("ocorrencias"), "OcorrenciaDeIrpf", idx):
        ocs.append({"tipo": o.findtext("tipo"), "verbas": _n(o.findtext("valorVerbas")),
                    "contribuicao_social": _n(o.findtext("valorContribuicaoSocial")),
                    "base": _n(o.findtext("valorBase")),
                    "meses": o.findtext("quantidadeCompetencias"),
                    "aliquota": _n(o.findtext("valorAliquota")),
                    "devido": _n(o.findtext("valorDevido"))})
    return {"apurar": _b(i.findtext("apurarImpostoRenda")), "ocorrencias": ocs}


def _honorarios(root: ET.Element) -> list[dict]:
    out = []
    for h in root.findall("honorarios/Set/Honorario"):
        out.append({"descricao": h.findtext("descricao"), "tipo": h.findtext("tipoHonorario"),
                    "devedor": h.findtext("tipoDeDevedor"), "credor": h.findtext("nomeCredor"),
                    "tipo_valor": h.findtext("tipoValor"), "aliquota_pct": _n(h.findtext("aliquota")),
                    "base_para_apuracao": h.findtext("baseParaApuracao"),
                    "base": _n(h.findtext("baseHonorario")), "valor": _n(h.findtext("valor")),
                    "vencimento": _br(_data(h.findtext("dataVencimento"))),
                    "correcao_monetaria": h.findtext("tipoDeIndiceDeCorrecao"),
                    "outro_indice_correcao": h.findtext("outroIndiceDeCorrecao"),
                    "aplicar_juros": _b(h.findtext("aplicarJuros")),
                    "cobranca_reclamante": h.findtext("tipoCobrancaReclamante")})
    return out


def _multas(root: ET.Element) -> list[dict]:
    """Página Multas e Indenizações. `total` = valor × índice de correção ×
    (1 + taxa de juros), como `Multa.getValorTotal()`; na multa calculada o
    valor já sai da base corrigida."""
    out = []
    for m in root.findall("multas/Set/Multa"):
        valor, indice, taxa = _f(m.findtext("valorMulta")), _f(m.findtext("indiceCorrecaoMulta")), _f(m.findtext("taxaJurosMulta"))
        juros = _b(m.findtext("aplicarJurosSobreMulta"))
        total = valor * (indice or 1.0) * (1.0 + (taxa if juros else 0.0))
        out.append({"descricao": m.findtext("descricao"),
                    "credor_devedor": m.findtext("tipoCredorDevedor"),
                    "terceiro": (m.findtext("nomeTerceiro") or None) if m.findtext("nomeTerceiro") != "null" else None,
                    "tipo_valor": m.findtext("tipoValorDaMulta"),
                    "valor": _n(m.findtext("valorMulta")),
                    "vencimento": _br(_data(m.findtext("dataVencimentoMulta"))),
                    "correcao_monetaria": m.findtext("opcaoIndiceDeCorrecaoDaMulta"),
                    "outro_indice": m.findtext("outroIndiceDeCorrecaoDaMulta"),
                    "aplicar_juros": juros,
                    "juros_a_partir_de": _br(_data(m.findtext("dataApartirDeAplicarJuros"))),
                    "aliquota_pct": _n(m.findtext("aliquotaMulta")),
                    "tipo_base": m.findtext("tipoBaseMulta"),
                    "base": _n(m.findtext("baseMulta")),
                    "indice_correcao": _n(m.findtext("indiceCorrecaoMulta"), 9),
                    "taxa_juros": _n(m.findtext("taxaJurosMulta"), 6),
                    "total": round(total, 2)})
    return out


def multas_na_base_do_bruto(multas: list[dict]) -> float:
    """Quanto das multas entra no "Bruto Devido ao Reclamante" (base dos
    honorários e das custas): + devidas ao reclamante − devidas ao reclamado
    (`Calculo.calcularBrutoDevidoAoReclamante`)."""
    tot = 0.0
    for m in multas or []:
        if m.get("credor_devedor") == "RECLAMANTE_RECLAMADO":
            tot += m.get("total") or 0.0
        elif m.get("credor_devedor") == "RECLAMADO_RECLAMANTE":
            tot -= m.get("total") or 0.0
    return round(tot, 2)


def _custas(root: ET.Element) -> dict | None:
    c = root.find("custasJudiciais/CustasJudiciais")
    if c is None:
        return None
    return {"base_para_calculadas": c.findtext("baseParaCustasCalculadas"),
            "base": _n(c.findtext("valorBaseCustasCalculadas")),
            "conhecimento_reclamado": {"tipo": c.findtext("tipoDeCustasDeConhecimentoDoReclamado"),
                                       "valor": _n(c.findtext("valorConhecimentoDoReclamado")),
                                       "piso": _n(c.findtext("pisoCustasConhecimentoReclamado")),
                                       "teto": _n(c.findtext("tetoCustasConhecimentoReclamado"))},
            "conhecimento_reclamante": {"tipo": c.findtext("tipoDeCustasDeConhecimentoDoReclamante"),
                                        "valor": _n(c.findtext("valorDeConhecimentoDoReclamante"))},
            "liquidacao": {"tipo": c.findtext("tipoDeCustasDeLiquidacao"),
                           "valor": _n(c.findtext("valorCustasDeLiquidacao"))}}


def _totais(root: ET.Element) -> dict:
    g, d = root.find("gprec"), root.find("dadosEstruturados")
    out: dict = {"data_liquidacao": _br(_data(root.findtext("dataDeLiquidacao")))}
    if g is not None:
        out.update({"liquido_exequente": _n(g.findtext("liquidoExequente")),
                    "inss_reclamante": _n(g.findtext("inssBeneficiario")),
                    "inss_reclamado": _n(g.findtext("inssExecutado")),
                    "imposto_de_renda": _n(g.findtext("impostoRenda")),
                    "fgts_a_depositar": _n(g.findtext("depositoFgts")),
                    "custas": _n(g.findtext("custasJudiciais"))})
    if d is not None:
        out["valor_principal"] = _n(d.findtext("valorPrincipal"))
        out["custas_reclamado"] = _n(d.findtext("custasReclamado"))
        out["custas_reclamante"] = _n(d.findtext("custasReclamante"))
        out["honorarios"] = [{"descricao": h.findtext("descricao"), "valor": _n(h.findtext("valor"))}
                             for h in d.findall("honorarios/honorario")]
    if g is None and d is None:
        # O PJE-Calc Cidadão 2.15.1 não grava no .PJC o quadro de totais
        # (`gprec`/`dadosEstruturados` só existem no 2.14.0): o líquido só está
        # no relatório. Fica o que as seções do próprio arquivo permitem.
        c = root.find("custasJudiciais/CustasJudiciais")
        if c is not None and c.findtext("baseParaCustasCalculadas") == "BRUTO_DEVIDO_AO_RECLAMANTE":
            out["bruto_devido_ao_reclamante"] = _n(c.findtext("valorBaseCustasCalculadas"))
            out["custas_reclamado"] = _n(c.findtext("valorConhecimentoDoReclamado"))
        if out.get("bruto_devido_ao_reclamante") is None:
            for h in root.findall("honorarios/Set/Honorario"):
                if h.findtext("baseParaApuracao") == "BRUTO" and _n(h.findtext("baseHonorario")):
                    out["bruto_devido_ao_reclamante"] = _n(h.findtext("baseHonorario"))
                    break
        out["honorarios"] = [{"descricao": f"{h.findtext('descricao')} ({h.findtext('tipoDeDevedor')})",
                              "valor": _n(h.findtext("valor"))}
                             for h in root.findall("honorarios/Set/Honorario")]
        out["nota"] = ("este .PJC não guarda o quadro de totais da liquidação: o líquido do reclamante, o "
                       "INSS e o IR totais estão no relatório (pjecalc_ler_relatorio). O bruto vem da base "
                       "das custas ou dos honorários; CS e IR por competência estão nas seções próprias.")
    return out


def resumo(pjc_bytes: bytes) -> dict:
    """Números do .PJC liquidado. Ocorrências: só a versão vigente (a cópia
    `ocorrenciaOriginal` é ignorada); inativas vêm marcadas `ativa: false`."""
    nome, xml = xml_do_pjc(pjc_bytes)
    root = ET.fromstring(xml)
    return {
        "arquivo": nome,
        "calculo": {"admissao": _br(_data(root.findtext("dataAdmissao"))),
                    "demissao": _br(_data(root.findtext("dataDemissao"))),
                    "ajuizamento": _br(_data(root.findtext("dataAjuizamento"))),
                    "inicio": _br(_data(root.findtext("dataInicioCalculo"))),
                    "termino": _br(_data(root.findtext("dataTerminoCalculo"))),
                    "liquidado": bool(root.findtext("hashCodeLiquidacao"))},
        "totais": _totais(root),
        "verbas": _verbas(root),
        "historicos": _historicos(root),
        "fgts": _fgts(root),
        "contribuicao_social": _cs(root),
        "imposto_de_renda": _ir(root),
        "honorarios": _honorarios(root),
        "multas": _multas(root),
        "custas": _custas(root),
    }


SECOES = ("totais", "verbas", "historicos", "fgts", "contribuicao_social",
          "imposto_de_renda", "honorarios", "multas", "custas")


# ── comparar duas execuções ──────────────────────────────────────────────────

def _plano(r: dict) -> dict[tuple, float | str | bool | None]:
    """(secao, item, competência, campo) → valor."""
    p: dict[tuple, object] = {}
    for k, v in (r.get("totais") or {}).items():
        if k == "honorarios":
            for h in v or []:
                p[("Totais", h.get("descricao") or "honorário", "", "valor")] = h.get("valor")
        elif k not in ("data_liquidacao", "nota"):
            p[("Totais", k, "", "valor")] = v
    for v in r.get("verbas") or []:
        nome = v["nome"]
        p[("Verba", nome, "", "ativa")] = v["ativa"]
        for k, x in (v.get("incidencias") or {}).items():
            p[("Verba", nome, "", f"incidência {k}")] = x
        rep: dict[str, int] = {}
        for o in v["ocorrencias"]:
            rep[o["data"]] = rep.get(o["data"], 0) + 1
            comp = o["data"] if rep[o["data"]] == 1 else f"{o['data']} ({rep[o['data']]}ª)"
            ativa = o.get("ativa", True)
            p[("Verba", nome, comp, "devido")] = o["devido"] if ativa else None
            p[("Verba", nome, comp, "pago")] = o["pago"] if ativa else None
    for h in r.get("historicos") or []:
        for o in h["ocorrencias"]:
            p[("Histórico salarial", h["nome"], o["competencia"], "valor")] = o["valor"]
            p[("Histórico salarial", h["nome"], o["competencia"], "fgts")] = o["fgts"]
    f = r.get("fgts") or {}
    for o in f.get("competencias") or []:
        for campo in ("base_historico", "base_verbas", "depositado", "valor"):
            p[("FGTS", "FGTS", o["competencia"], campo)] = o[campo]
    for k, x in (f.get("multa") or {}).items():
        if k not in ("nota", "valor_nominal_estimado"):  # estimativa derivada: não é dado do PJC
            p[("FGTS", "Multa", "", k)] = x
    for o in (r.get("contribuicao_social") or {}).get("competencias") or []:
        comp = o["competencia"] + (" (13º)" if o.get("decimo_terceiro") else "")
        for campo in ("base_verbas", "segurado", "empregador"):
            p[("Contribuição social", "CS", comp, campo)] = o[campo]
    for i, o in enumerate((r.get("imposto_de_renda") or {}).get("ocorrencias") or []):
        for campo in ("base", "devido"):
            p[("Imposto de renda", o.get("tipo") or f"ocorrência {i + 1}", "", campo)] = o[campo]
    for h in r.get("honorarios") or []:
        nome = f"{h.get('descricao') or h.get('tipo')} ({h.get('devedor')})"
        for campo in ("aliquota_pct", "base_para_apuracao", "base", "valor"):
            p[("Honorários", nome, "", campo)] = h[campo]
    for m in r.get("multas") or []:
        for campo in ("credor_devedor", "tipo_valor", "valor", "vencimento", "aliquota_pct", "tipo_base",
                      "base", "aplicar_juros", "total"):
            p[("Multas e indenizações", m.get("descricao") or "multa", "", campo)] = m.get(campo)
    c = r.get("custas") or {}
    if c:
        p[("Custas", "Custas", "", "base")] = c.get("base")
        p[("Custas", "Conhecimento (reclamado)", "", "valor")] = c["conhecimento_reclamado"]["valor"]
        p[("Custas", "Conhecimento (reclamante)", "", "valor")] = c["conhecimento_reclamante"]["valor"]
        p[("Custas", "Liquidação", "", "valor")] = c["liquidacao"]["valor"]
    return p


def _igual(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) < 0.005
    return a == b


def comparar(antes: dict, depois: dict) -> list[dict]:
    """Só o que mudou entre dois resumos: [{secao, item, competencia, campo, antes, depois}].
    Chave ausente de um lado aparece como `None`."""
    pa, pd = _plano(antes), _plano(depois)
    out = []
    for ch in list(pa) + [c for c in pd if c not in pa]:
        a, d = pa.get(ch), pd.get(ch)
        if not _igual(a, d):
            out.append({"secao": ch[0], "item": ch[1], "competencia": ch[2], "campo": ch[3],
                        "antes": a, "depois": d})
    return out


# ── conferência prévia × PJC com valores ─────────────────────────────────────

def _casar_verba(nome: str, verbas: list[dict], reflexo: bool) -> dict | None:
    """Verba do PJC pelo nome da prévia: igualdade, depois prefixo (o PJE-Calc
    trunca o nome em 50 e renomeia o reflexo — #80-O, OJ 394)."""
    alvo = _chave(nome)
    if not alvo:
        return None
    cand = [v for v in verbas if (v["tipo"] == "reflexo") == reflexo]
    for v in cand:
        if _chave(v["nome"]) == alvo:
            return v
    pref = [v for v in cand if _chave(v["nome"]).startswith(alvo[:50]) or alvo.startswith(_chave(v["nome"]))]
    return pref[0] if len(pref) == 1 else None


def _valores_mensais(obj: dict) -> list[dict]:
    ov = obj.get("ocorrencias_override") or {}
    if _enum(ov.get("modo")) != "VALORES_MENSAIS":
        return []
    return [o for o in ov.get("valores_mensais") or []
            if o.get("valor_devido") is not None or float(o.get("valor_pago") or 0) > 0]


def _nome_reflexo(r: dict, principal: str) -> str:
    alvo = r.get("expresso_reflex_alvo") or r.get("nome") or ""
    return alvo if " SOBRE " in f" {_chave(alvo)} " else f"{alvo} SOBRE {principal}"


def conferir_valores(previa: dict, res: dict) -> dict:
    """Prévia × PJC COM NÚMEROS. Cada divergência traz o esperado e o encontrado.

    Devolve {"ok", "pendencias": [...], "numeros": {...}} — os `numeros` vão
    sempre, mesmo sem pendência, para a conferência de quem lê a sentença.
    """
    pend: list[dict] = []
    verbas = res.get("verbas") or []

    def _p(tipo, item, campo, esperado, encontrado, competencia=""):
        pend.append({"tipo": tipo, "item": item, "competencia": competencia, "campo": campo,
                     "esperado": esperado, "encontrado": encontrado})

    # 1 e 3 — ocorrências (devido/pago por competência) e incidências, verba a verba
    com_fgts: set[str] = set()      # nomes (PJC) das verbas que a PRÉVIA manda incidir FGTS
    sem_decisao: set[str] = set()   # verbas do PJC cuja incidência a prévia não declara
    declaradas: set[str] = set()

    def _uma(obj: dict, nome: str, params: dict, reflexo: bool):
        pv = _casar_verba(nome, verbas, reflexo)
        if pv is None:
            return  # ausência é assunto da conferência de fidelidade (#80-AK)
        declaradas.add(pv["nome"])
        inc = (params or {}).get("incidencias")
        if inc is None:
            sem_decisao.add(pv["nome"])
            if pv["incidencias"]["fgts"]:
                com_fgts.add(pv["nome"])
        else:
            if inc.get("fgts"):
                com_fgts.add(pv["nome"])
            for chave, rotulo in (("fgts", "FGTS"), ("cs_inss", "CS/INSS"), ("irpf", "IRPF")):
                esp, enc = bool(inc.get(chave)), pv["incidencias"][chave]
                if pv["ativa"] and enc is not None and esp != enc:
                    _p("incidencia", pv["nome"], f"incidência de {rotulo}", esp, enc)
        itens = _valores_mensais(obj)
        if not itens or not pv["ativa"]:
            return
        livres = list(pv["ocorrencias"])
        for it in itens:
            mes = str(it.get("mes") or "")
            linha = next((o for o in livres if o["competencia"] == mes), None)
            if linha is None:
                _p("ocorrencia", pv["nome"], "ocorrência", "prevista na prévia", "não existe no PJC", mes)
                continue
            livres.remove(linha)
            if linha.get("ativa") is False:
                _p("ocorrencia", pv["nome"], "ocorrência", "ativa", "inativa", mes)
                continue
            pago = round(float(it.get("valor_pago") or 0), 2)
            if abs((linha["pago"] or 0.0) - pago) > TOLERANCIA:
                _p("ocorrencia", pv["nome"], "pago", pago, linha["pago"], mes)
            dv = it.get("valor_devido")
            if dv is not None and abs((linha["devido"] or 0.0) - float(dv)) > TOLERANCIA:
                _p("ocorrencia", pv["nome"], "devido", round(float(dv), 2), linha["devido"], mes)

    for v in previa.get("verbas_principais") or []:
        nome = v.get("nome_pjecalc") or v.get("expresso_alvo") or v.get("nome_sentenca") or ""
        _uma(v, nome, v.get("parametros") or {}, False)
        for r in v.get("reflexos") or []:
            _uma(r, _nome_reflexo(r, nome), r.get("parametros_override") or {}, True)
    for v in verbas:  # verba do PJC que a prévia não declara: vale a incidência do PJC
        if v["nome"] not in declaradas:
            sem_decisao.add(v["nome"])
            if v["incidencias"]["fgts"]:
                com_fgts.add(v["nome"])

    # 1b — ocorrências × período gravado na verba (só MENSAL comum: 13º, férias,
    # DESLIGAMENTO e parcela periódica têm tratamento próprio)
    for v in previa.get("verbas_principais") or []:
        p = v.get("parametros") or {}
        pv = _casar_verba(v.get("nome_pjecalc") or v.get("expresso_alvo") or "", verbas, False)
        if (pv is None or not pv["ativa"] or _enum(p.get("ocorrencia_pagamento") or "MENSAL") != "MENSAL"
                or pv.get("ocorrencia_de_pagamento") not in (None, "MENSAL")
                or p.get("janela_ocorrencias_inicio") or p.get("competencias_ativas")
                or _enum(p.get("caracteristica") or "COMUM") in ("FERIAS", "DECIMO_TERCEIRO_SALARIO")):
            continue
        ini, _, fim = pv["periodo"].partition(" a ")
        try:
            ini, fim = (_dt.datetime.strptime(x, "%d/%m/%Y").date() for x in (ini, fim))
        except ValueError:
            continue
        com_linha = set()
        for o in pv["ocorrencias"]:
            com_linha.add(o["competencia"])
            if o.get("ativa") is False or not o.get("data"):
                continue
            di = _dt.datetime.strptime(o["data"], "%d/%m/%Y").date()
            df = _dt.datetime.strptime(o["ate"], "%d/%m/%Y").date() if o.get("ate") else di
            if di < ini or df > fim:
                _p("ocorrencia_periodo", pv["nome"], "ocorrência ativa",
                   f"dentro de {pv['periodo']}", f"{o['data']}" + (f" a {o['ate']}" if o.get("ate") else ""),
                   o["competencia"])
        for m in range(ini.year * 12 + ini.month - 1, fim.year * 12 + fim.month):
            comp = f"{m % 12 + 1:02d}/{m // 12}"
            if comp not in com_linha:
                _p("ocorrencia_periodo", pv["nome"], "ocorrência",
                   f"uma por mês de {pv['periodo']}", "não existe no PJC", comp)

    # 2 — base do FGTS: esperada = históricos com FGTS (prévia) + verbas com FGTS (prévia)
    numeros: dict = {}
    fg = res.get("fgts")
    if fg:
        hist_fgts = {_chave(h.get("nome")) for h in previa.get("historico_salarial") or []
                     if (h.get("incidencias") or {}).get("fgts")}
        prop_fgts = {_chave(h.get("nome")) for h in previa.get("historico_salarial") or []
                     if (h.get("incidencias") or {}).get("proporcionalizar_fgts")}
        esp_h: dict[str, float] = {}
        for h in res.get("historicos") or []:
            na_previa = _chave(h["nome"]) in hist_fgts
            if h["incidencias"]["fgts"] is not None and na_previa != bool(h["incidencias"]["fgts"]):
                _p("fgts_historico", h["nome"], "incidência de FGTS do histórico",
                   na_previa, h["incidencias"]["fgts"])
            prop = h["incidencias"].get("proporcionalizar_fgts")
            if na_previa and prop is not None and prop != (_chave(h["nome"]) in prop_fgts):
                _p("fgts_historico", h["nome"], "Proporcionalizar FGTS", not prop, prop)
            if na_previa:
                for o in h["ocorrencias"]:
                    if o["fgts"] is not False:  # mês desmarcado na ocorrência não vai à base
                        esp_h[o["competencia"]] = esp_h.get(o["competencia"], 0.0) + (o["valor"] or 0.0)
        esp_v: dict[str, float] = {}
        # Férias indenizadas e abono pecuniário não entram na base do FGTS, e o
        # PJE-Calc os tira mesmo com a incidência marcada na verba (caixa de
        # melhorias, registro 15). O arquivo não diz qual ocorrência de férias é
        # indenizada: a parte das férias fica à parte, e a base encontrada é
        # aceita em qualquer ponto entre "sem as férias" e "com as férias".
        esp_fer: dict[str, float] = {}
        for v in verbas:
            if not v["ativa"] or v["nome"] not in com_fgts or v.get("compor_principal") == "NAO":
                continue
            fer = _chave(v["nome"]).startswith(("FERIAS", "ABONO PECUNIARIO"))
            for o in v["ocorrencias"]:
                if o.get("ativa") is not False:
                    esp_v[o["competencia"]] = esp_v.get(o["competencia"], 0.0) + o["diferenca"]
                    if fer:
                        esp_fer[o["competencia"]] = esp_fer.get(o["competencia"], 0.0) + max(o["diferenca"], 0.0)
        meses = [o["competencia"] for o in fg["competencias"]]
        dentro = set(meses)
        rec = {r.get("competencia"): float(r.get("valor_brl") or 0)
               for r in (previa.get("fgts") or {}).get("recolhidos_mensais") or []}
        if rec:
            tem = {o["competencia"]: o["depositado"] for o in fg["competencias"]}
            for m in list(rec) + [m for m in meses if m not in rec]:
                if abs(rec.get(m, 0.0) - tem.get(m, 0.0)) > TOLERANCIA:
                    _p("fgts_recolhido", "FGTS", "recolhido no mês", rec.get(m, 0.0),
                       tem.get(m, "competência não existe no PJC"), m)
        bases = {b.get("competencia"): b.get("valor_brl")
                 for b in (previa.get("fgts") or {}).get("bases_historico_mensais") or []}
        for m, v in bases.items():
            enc = next((o["base_historico"] for o in fg["competencias"] if o["competencia"] == m), None)
            if v is not None and (enc is None or abs(enc - v) > TOLERANCIA):
                _p("fgts_base", "FGTS", "base do histórico (mês incompleto)", v,
                   enc if enc is not None else "competência não existe no PJC", m)
        por_mes, t_eh, t_ev, t_fer = [], 0.0, 0.0, 0.0
        for o in fg["competencias"]:
            m = o["competencia"]
            eh, ev = round(esp_h.get(m, 0.0), 2), round(max(esp_v.get(m, 0.0), 0.0), 2)
            t_eh, t_ev = t_eh + eh, t_ev + ev
            fer = round(min(esp_fer.get(m, 0.0), ev), 2)
            t_fer += fer
            # Histórico: com "Proporcionalizar FGTS", o PJE-Calc reduz a base nas
            # pontas, nas férias gozadas e nas faltas — o valor mensal bruto
            # não é o esperado. Só a PRESENÇA é conferida: mês com histórico
            # com FGTS e base zero, ou base sem histórico com FGTS.
            if m not in bases and (eh > TOLERANCIA) != (o["base_historico"] > TOLERANCIA):
                _p("fgts_base", "FGTS", "base do histórico", eh, o["base_historico"], m)
            if not (ev - fer - TOLERANCIA <= o["base_verbas"] <= ev + TOLERANCIA):
                por_mes.append({"competencia": m, "esperada": ev, "encontrada": o["base_verbas"]})
        fora = round(sum(max(x, 0.0) for m, x in esp_v.items() if m not in dentro), 2)
        t_eh, t_ev, t_fer = round(t_eh, 2), round(t_ev, 2), round(t_fer, 2)
        tot = fg["total"]
        numeros["fgts"] = {
            "base_encontrada": {"historico": tot["base_historico"], "verbas": tot["base_verbas"], "total": tot["base"]},
            "base_esperada": {"verbas": t_ev},
            "historico_valor_mensal_bruto": t_eh,
            "depositado": tot["depositado"],
            "verbas_com_fgts": sorted(com_fgts),
            "historicos_com_fgts": sorted(h["nome"] for h in res.get("historicos") or []
                                          if _chave(h["nome"]) in hist_fgts),
            "criterio": ("base das verbas esperada = (devido − pago) das ocorrências ativas das verbas com "
                         "FGTS na prévia, na competência da ocorrência. Base do histórico: com Proporcionalizar "
                         "FGTS o PJE-Calc reduz os meses incompletos, de férias gozadas e de faltas, por isso a soma "
                         "bruta dos valores mensais (historico_valor_mensal_bruto) é só referência; confira "
                         "mês a mês em pjecalc_ler_pjc (secao=fgts e secao=historicos)"),
        }
        if fora:
            numeros["fgts"]["verbas_fora_das_competencias_do_fgts"] = fora
        if sem_decisao & com_fgts:
            numeros["fgts"]["incidencia_tomada_do_pjc"] = sorted(sem_decisao & com_fgts)
        if t_fer:
            numeros["fgts"]["base_esperada"]["ferias_e_abono"] = t_fer
            numeros["fgts"]["criterio"] += (". Férias indenizadas e abono pecuniário não entram na base do FGTS: "
                                           "a base encontrada é aceita entre a esperada sem as férias e a esperada com elas")
        if not (t_ev - t_fer - TOLERANCIA <= tot["base_verbas"] <= t_ev + TOLERANCIA):
            _p("fgts_base", "FGTS", "base das verbas (total)", t_ev, tot["base_verbas"])
        for d in por_mes[:60]:
            _p("fgts_base", "FGTS", "base das verbas", d["esperada"], d["encontrada"], d["competencia"])

    # 3 — contribuição social: salário pago por mês (só define a alíquota do segurado)
    pagos = {x.get("competencia"): x.get("valor_brl") for x in previa.get("salarios_pagos_cs") or []}
    if pagos:
        tem = {o["competencia"]: o.get("salario_pago", 0.0)
               for o in (res.get("contribuicao_social") or {}).get("competencias") or []
               if not o.get("decimo_terceiro")}
        for m, v in pagos.items():
            if m not in tem or abs(float(v or 0) - tem[m]) > TOLERANCIA:
                _p("cs_salario_pago", "Contribuição social", "salário pago no mês", v,
                   tem.get(m, "competência não existe no PJC"), m)

    # 4 — honorários e custas
    tt = res.get("totais") or {}
    bruto = None
    if tt.get("liquido_exequente") is not None:  # só no .PJC que traz o quadro de totais (2.14.0)
        bruto = round((tt.get("liquido_exequente") or 0) + (tt.get("inss_reclamante") or 0)
                      + (tt.get("imposto_de_renda") or 0), 2)
    # O FGTS a depositar (com a multa de 40%) não está no líquido. O PJE-Calc
    # ora o soma à base dos honorários, ora não, conforme o cálculo: as duas
    # bases são aceitas (caixa de melhorias, registro 15).
    bruto_com_fgts = None if bruto is None else round(bruto + (tt.get("fgts_a_depositar") or 0), 2)
    hon_previa = list(previa.get("honorarios") or [])
    numeros["honorarios"] = []
    for h in res.get("honorarios") or []:
        item = f"{h.get('descricao') or h.get('tipo')} ({h.get('devedor')})"
        numeros["honorarios"].append({"item": item, "base": h["base"], "aliquota_pct": h["aliquota_pct"],
                                      "valor": h["valor"], "base_para_apuracao": h["base_para_apuracao"]})
        mesmos = [x for x in hon_previa if _enum(x.get("tipo_devedor") or x.get("devedor")) == h.get("devedor")]
        par = next((x for x in mesmos if _enum(x.get("tipo_honorario") or x.get("tipo")) == h.get("tipo")),
                   mesmos[0] if mesmos else None)
        if par is not None:
            hon_previa.remove(par)
            if _enum(par.get("tipo_valor") or "CALCULADO") == "INFORMADO":
                vi = par.get("valor_informado_brl")
                if vi is not None and h["valor"] is not None and abs(float(vi) - h["valor"]) > TOLERANCIA:
                    _p("honorarios", item, "valor informado", round(float(vi), 2), h["valor"])
                for campo, rotulo in (("data_vencimento", "vencimento"), ("correcao_monetaria", "correção monetária"),
                                      ("outro_indice_correcao", "outro índice"), ("aplicar_juros", "aplicar juros")):
                    achado = h.get("vencimento" if campo == "data_vencimento" else campo)
                    if par.get(campo) is not None and par[campo] != achado:
                        _p("honorarios", item, rotulo, par[campo], achado)
                continue
            aliq = par.get("aliquota_pct", par.get("percentual"))
            if aliq is not None and h["aliquota_pct"] is not None:
                aliq = float(aliq) * (100 if float(aliq) <= 1 else 1)
                if abs(aliq - h["aliquota_pct"]) > 0.005:
                    _p("honorarios", item, "alíquota (%)", round(aliq, 2), h["aliquota_pct"])
            bp = par.get("base_para_apuracao") or par.get("base_apuracao")
            if bp and h["base_para_apuracao"] and _enum(bp) != h["base_para_apuracao"]:
                _p("honorarios", item, "base para apuração", _enum(bp), h["base_para_apuracao"])
        if h["tipo_valor"] == "CALCULADO" and h["base"] is not None and h["aliquota_pct"] is not None:
            esp = round(h["base"] * h["aliquota_pct"] / 100, 2)
            if h["valor"] is not None and abs(esp - h["valor"]) > TOLERANCIA:
                _p("honorarios", item, "valor (base × alíquota)", esp, h["valor"])
            if (h["base_para_apuracao"] == "BRUTO" and h["devedor"] == "RECLAMADO"
                    and bruto is not None and abs(bruto - h["base"]) > TOLERANCIA
                    and abs(bruto_com_fgts - h["base"]) > TOLERANCIA):
                _p("honorarios", item, "base (bruto devido ao reclamante)", bruto, h["base"])
    for x in hon_previa:
        _p("honorarios", f"{_enum(x.get('tipo_honorario') or x.get('tipo'))} ({_enum(x.get('tipo_devedor') or x.get('devedor'))})",
           "honorário", "previsto na prévia", "não existe no PJC")
    # 5 — multas e indenizações (página própria): a prévia que tem multa e o
    # PJC que não tem é pendência — a liquidação fecha sem erro do mesmo jeito.
    multas_pjc = list(res.get("multas") or [])
    numeros["multas"] = [{k: m.get(k) for k in ("descricao", "credor_devedor", "tipo_valor", "valor", "vencimento",
                                               "aliquota_pct", "tipo_base", "base", "aplicar_juros", "total")}
                         for m in multas_pjc]
    resto = list(multas_pjc)
    for mp in previa.get("multas_indenizacoes") or []:
        if not isinstance(mp, dict):
            continue
        desc = str(mp.get("descricao") or "")
        ch = _chave(desc)[:60]
        par = next((m for m in resto if _chave(m.get("descricao"))[:60] == ch), None) or next(
            (m for m in resto if ch and (_chave(m.get("descricao")).startswith(ch[:40]))), None)
        if par is None:
            _p("multas", desc, "multa/indenização", "prevista na prévia", "não existe no PJC")
            continue
        resto.remove(par)
        if _enum(mp.get("credor_devedor") or "RECLAMANTE_RECLAMADO") != (par.get("credor_devedor") or ""):
            _p("multas", desc, "credor/devedor", _enum(mp.get("credor_devedor")), par.get("credor_devedor"))
        tv = _enum(mp.get("tipo_valor") or "INFORMADO")
        if tv != (par.get("tipo_valor") or ""):
            _p("multas", desc, "valor (calculado/informado)", tv, par.get("tipo_valor"))
        if tv == "INFORMADO":
            if mp.get("valor_brl") is not None and par.get("valor") is not None \
                    and abs(float(mp["valor_brl"]) - par["valor"]) > TOLERANCIA:
                _p("multas", desc, "valor informado", round(float(mp["valor_brl"]), 2), par["valor"])
            if mp.get("data_vencimento") and par.get("vencimento") and mp["data_vencimento"] != par["vencimento"]:
                _p("multas", desc, "vencimento", mp["data_vencimento"], par["vencimento"])
            if mp.get("aplicar_juros") is not None and par.get("aplicar_juros") is not None \
                    and bool(mp["aplicar_juros"]) != par["aplicar_juros"]:
                _p("multas", desc, "aplicar juros", bool(mp["aplicar_juros"]), par["aplicar_juros"])
        else:
            if mp.get("aliquota_pct") is not None and par.get("aliquota_pct") is not None \
                    and abs(float(mp["aliquota_pct"]) - par["aliquota_pct"]) > 0.005:
                _p("multas", desc, "alíquota (%)", round(float(mp["aliquota_pct"]), 2), par["aliquota_pct"])
            if mp.get("tipo_base") and par.get("tipo_base") and _enum(mp["tipo_base"]) != par["tipo_base"]:
                _p("multas", desc, "base", _enum(mp["tipo_base"]), par["tipo_base"])
    for m in resto:
        _p("multas", m.get("descricao") or "multa", "multa/indenização", "não prevista na prévia", "existe no PJC")
    # honorário cuja sentença exclui as multas da base: valor ≈ alíquota da
    # sentença × (bruto − multas). A alíquota do PJE-Calc só tem 2 casas, daí a
    # folga de 0,005% da base.
    m_base = multas_na_base_do_bruto(multas_pjc)
    for x in previa.get("honorarios") or []:
        if not (isinstance(x, dict) and x.get("excluir_multas_da_base")) or _enum(x.get("tipo_valor") or "CALCULADO") != "CALCULADO":
            continue
        aliq_s = x.get("aliquota_sentenca_pct") or x.get("aliquota_pct")
        h = next((y for y in res.get("honorarios") or [] if y.get("devedor") == _enum(x.get("tipo_devedor"))
                  and y.get("tipo_valor") == "CALCULADO"), None)
        if h is None or aliq_s is None or h.get("base") is None or h.get("valor") is None:
            continue
        aliq_s = float(aliq_s) * (100 if float(aliq_s) <= 1 else 1)
        esp = round((h["base"] - m_base) * aliq_s / 100, 2)
        if abs(esp - h["valor"]) > max(TOLERANCIA, h["base"] * 0.00005 + 0.01):
            _p("honorarios", f"{h.get('descricao') or h.get('tipo')} ({h.get('devedor')})",
               f"valor sem as multas na base ({aliq_s:g}% de {round(h['base'] - m_base, 2)})", esp, h["valor"])
    cu = res.get("custas")
    if cu:
        numeros["custas"] = {"base": cu["base"], "base_para_calculadas": cu["base_para_calculadas"],
                             "conhecimento_reclamado": cu["conhecimento_reclamado"]["valor"]}
        cp = previa.get("custas_judiciais") or previa.get("custas") or {}
        if cp.get("base_para_calculadas") and _enum(cp["base_para_calculadas"]) != cu["base_para_calculadas"]:
            _p("custas", "Custas", "base para custas calculadas", _enum(cp["base_para_calculadas"]), cu["base_para_calculadas"])
        tipo_p = _enum(cp.get("custas_conhecimento_reclamado"))
        cr = cu["conhecimento_reclamado"]
        if tipo_p and cr["tipo"] and tipo_p != cr["tipo"]:
            _p("custas", "Custas de conhecimento (reclamado)", "tipo", tipo_p, cr["tipo"])
        # Custas em valor fixo: o valor da prévia tem de estar no PJC (registro 7).
        vi = cp.get("valor_conhecimento_reclamado_brl")
        if tipo_p == "INFORMADA" and vi is not None and abs(float(vi) - (cr["valor"] or 0.0)) > TOLERANCIA:
            _p("custas", "Custas de conhecimento (reclamado)", "valor informado", round(float(vi), 2), cr["valor"])
        if cr["tipo"] == "CALCULADA_2_POR_CENTO" and cu["base"] is not None and cr["valor"] is not None:
            esp = cu["base"] * 0.02
            if cr["piso"]:
                esp = max(esp, cr["piso"])
            if cr["teto"]:
                esp = min(esp, cr["teto"])
            if abs(round(esp, 2) - cr["valor"]) > TOLERANCIA:
                _p("custas", "Custas de conhecimento (reclamado)", "valor (2% da base)", round(esp, 2), cr["valor"])
            if (cu["base_para_calculadas"] == "BRUTO_DEVIDO_AO_RECLAMANTE" and bruto is not None
                    and abs(bruto - cu["base"]) > TOLERANCIA
                    and abs(bruto_com_fgts - cu["base"]) > TOLERANCIA):
                _p("custas", "Custas", "base (bruto devido ao reclamante)", bruto, cu["base"])
    if bruto is not None:
        numeros["bruto_devido_ao_reclamante"] = bruto
    numeros["totais"] = {k: v for k, v in tt.items() if k not in ("honorarios", "nota")}
    return {"ok": not pend, "pendencias": pend, "numeros": numeros}


# ── histórico de execuções da sessão ─────────────────────────────────────────

_RUN = re.compile(r"^===== RUN (\S+) =====")
_TS_NOME = re.compile(r"_(\d{8})_(\d{6})\.pjc$", re.I)


def _hora_brt(txt: str | None) -> str | None:
    """Horário do servidor (o container roda em UTC) → horário de Brasília,
    que é o que o usuário vê no nome do arquivo do PJE-Calc e na conversa."""
    try:
        d = _dt.datetime.strptime((txt or "")[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return txt
    return d.astimezone(_BRT).strftime("%Y-%m-%d %H:%M:%S")


def execucoes_do_registro(caminho_log: Path) -> list[dict]:
    """Execuções que GERARAM .PJC, em ordem, lidas do registro da sessão
    (`===== RUN <iso> =====` … `PJC_GERADO:<arquivo>` / `RELATORIO_PDF_GERADO:`).
    Só entram arquivos que ainda existem. O PDF é o do registro ou o vizinho
    do .PJC (mesmo nome, `.pdf`)."""
    try:
        linhas = _cofre.texto_de_linhas(caminho_log).splitlines()
    except OSError:
        return []
    out, inicio, atual = [], None, None

    def _fechar():
        if atual and atual.get("pjc"):
            out.append(atual)

    for ln in linhas:
        m = _RUN.match(ln)
        if m:
            _fechar()
            inicio, atual = m.group(1), {"inicio": _hora_brt(m.group(1))}
            continue
        if atual is None:
            atual = {"inicio": None}
        if ln.startswith("PJC_GERADO:"):
            atual["pjc"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("RELATORIO_PDF_GERADO:"):
            atual["pdf"] = ln.split(":", 1)[1].strip()
    _fechar()
    validas = []
    for e in out:
        pjc = Path(e["pjc"])
        if not pjc.is_file():
            continue
        pdf = Path(e.get("pdf") or pjc.with_suffix(".pdf"))
        try:
            e["pdf"] = str(pdf) if pdf.is_file() and _cofre.bytes_de(pdf)[:4] == b"%PDF" else None
        except OSError:
            e["pdf"] = None
        m = _TS_NOME.search(pjc.name)
        if m:
            d, h = m.groups()
            e["gerado"] = _hora_brt(f"{d[:4]}-{d[4:6]}-{d[6:]} {h[:2]}:{h[2:4]}:{h[4:]}")
        else:
            e["gerado"] = _dt.datetime.fromtimestamp(pjc.stat().st_mtime, tz=_BRT).strftime("%Y-%m-%d %H:%M:%S")
        validas.append(e)
    for i, e in enumerate(validas, 1):
        e["n"] = i
    return validas


def execucoes_da_sessao(sessao_id: str, pjc_atual: str | None = None) -> list[dict]:
    """Histórico da sessão. Se o registro não trouxer o .PJC vinculado ao
    cálculo (sessão anterior ao registro persistido), ele entra como única execução."""
    from modules.webapp_v2 import _STORE_DIR
    execs = execucoes_do_registro(Path(_STORE_DIR) / "logs" / f"{sessao_id}_automation.log")
    for e in execs:
        e["fuso"] = "horário de Brasília"
    if pjc_atual and Path(pjc_atual).is_file() and all(e["pjc"] != pjc_atual for e in execs):
        pjc = Path(pjc_atual)
        pdf = pjc.with_suffix(".pdf")
        execs.append({"inicio": None, "pjc": str(pjc), "pdf": str(pdf) if pdf.is_file() else None,
                      "gerado": _dt.datetime.fromtimestamp(pjc.stat().st_mtime, tz=_BRT).strftime("%Y-%m-%d %H:%M:%S"),
                      "n": len(execs) + 1})
    return execs


def escolher_execucao(execs: list[dict], qual) -> dict | None:
    """`qual`: vazio = a última; número de ordem ("2"); ou horário ("16:13",
    "2026-12-11 16:13") do início ou da gravação do .PJC."""
    if not execs:
        return None
    q = str(qual or "").strip()
    if not q or q.lower() in ("ultima", "última"):
        return execs[-1]
    if q.isdigit():
        return next((e for e in execs if e["n"] == int(q)), None)
    q = q.replace("T", " ").replace("h", ":")
    achados = [e for e in execs if q in (e.get("gerado") or "") or q in (e.get("inicio") or "")]
    if achados:
        return achados[-1]
    # só "HH:MM": a gravação mais próxima, até 3 minutos (o relógio do nome do
    # arquivo do PJE-Calc e o do servidor diferem em segundos)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", q)
    if not m:
        return None
    alvo = int(m.group(1)) * 60 + int(m.group(2))
    perto = [(abs(int(e["gerado"][11:13]) * 60 + int(e["gerado"][14:16]) - alvo), e)
             for e in execs if e.get("gerado")]
    perto = [t for t in perto if t[0] <= 3]
    return min(perto, key=lambda t: (t[0], -t[1]["n"]))[1] if perto else None


# ── relatório PDF ────────────────────────────────────────────────────────────

def texto_do_pdf(caminho: Path) -> list[str]:
    """Texto de cada página do relatório (pdfplumber, com layout de colunas)."""
    import pdfplumber
    with _cofre.aberto(caminho) as legivel, pdfplumber.open(str(legivel)) as pdf:
        return [(p.extract_text(layout=True) or p.extract_text() or "").rstrip() for p in pdf.pages]


_RE_ULTIMA_TAXA = re.compile(r"[ÚU]ltima taxa\s+'?([^'\n]+?)'?\s+relativa a\s+(\d{2})/(\d{4})", re.I)
_RE_DATA_LIQ = re.compile(r"Data\s+Liquida[çc][ãa]o:\s*(\d{2})/(\d{2})/(\d{4})", re.I)


def taxas_do_relatorio(paginas: list[str], hoje: _dt.date | None = None) -> dict | None:
    """Última taxa de cada índice citada no relatório × data da liquidação.

    As tabelas do PJE-Calc do servidor não se atualizam sozinhas (20/12/2026:
    paradas em 02/2026, liquidação em 12/2026 → correção 1,0 e juros 0 nas
    parcelas vencidas depois). Os índices são pós-fixados: o do mês corrente
    nunca existe e o do mês anterior pode ainda não ter saído; por isso a
    folga de dois meses antes de avisar.
    """
    texto = "\n".join(paginas or [])
    taxas: dict[str, tuple[int, int]] = {}
    for nome, mes, ano in _RE_ULTIMA_TAXA.findall(texto):
        taxas[" ".join(nome.split())] = max(taxas.get(" ".join(nome.split()), (0, 0)), (int(ano), int(mes)))
    m = _RE_DATA_LIQ.search(texto)
    if not taxas or not m:
        return None
    liq = _dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    ref = min(liq, hoje or _dt.date.today())
    limite = ref.year * 12 + ref.month - 1 - 2  # mês de referência − 2, em meses corridos
    atrasadas = {n: c for n, c in taxas.items() if c[0] * 12 + c[1] - 1 < limite}
    out = {"data_liquidacao": liq.strftime("%d/%m/%Y"),
           "ultimas_taxas": [{"indice": n, "competencia": f"{c[1]:02d}/{c[0]}"} for n, c in sorted(taxas.items())],
           "desatualizado": bool(atrasadas)}
    if atrasadas:
        lista = ", ".join(f"{n} até {c[1]:02d}/{c[0]}" for n, c in sorted(atrasadas.items()))
        out["aviso"] = (f"tabelas de índices do PJE-Calc desatualizadas ({lista}; liquidação em "
                        f"{out['data_liquidacao']}): as parcelas vencidas depois da última taxa saem sem "
                        "correção e sem juros. Atualize as tabelas (Tabelas > Atualização de Tabelas e Índices) "
                        "e reexecute.")
    return out


def faixa_de_paginas(spec, total: int) -> list[int]:
    """"3", "2-5", "1,4-6" → índices (base 0) válidos, em ordem."""
    out: list[int] = []
    for parte in str(spec or "").replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", parte)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out.extend(i - 1 for i in range(a, b + 1) if 1 <= i <= total and i - 1 not in out)
    return out
