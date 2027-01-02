"""Retificar cálculo: qualquer ajuste ou correção num cálculo já liquidado (decisão de
embargos de declaração que muda um ponto dele, outra decisão, erro percebido depois).

Etapas (nenhuma altera o cálculo original):
1. `preparar`: compara a planilha juntada aos autos (número do cálculo, data e
   hora da liquidação, totais — lidos pelo conector de leitura do PJe e
   informados aqui) com o que o Agente guarda. Tudo igual → usa o .PJC do
   banco. Algo diferente, nada salvo, ou cálculo sigiloso já encerrado → pede
   ao usuário o .PJC e o PDF juntados. Monta o PLANO (antes → depois de cada
   ajuste) e devolve o código do plano. Só lê.
2. `executar`: só com o sim do usuário e o código do plano que ele viu. Entrega
   uma CÓPIA do .PJC ao acionador do PJE-Calc, que a importa, liquida sem
   alterar nada (B), aplica os ajustes e liquida de novo (C).
3. Comparação: A (original) × B = efeito de índice novo; B × C = efeito da
   correção.

O .PJC NUNCA é montado aqui: os dois arquivos de saída são exportados pelo
próprio PJE-Calc, por meio do acionador (`registrar_acionador`). Sem acionador
instalado, `executar` recusa.

Sigilo: os arquivos da retificação ficam na pasta da sessão, cifrados como os
demais, e são apagados no encerramento. O encerramento guarda só o código de
conferência (SHA-256) de cada .PJC — nenhum conteúdo do processo.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

logger = logging.getLogger(__name__)

CAMPOS = {"quantidade": "Quantidade", "valor_devido": "Devido", "valor_pago": "Pago", "ativa": "Ativa",
          "salario_pago": "Salário pago no mês (Contribuição Social)"}
SECAO_CS = "contribuicao_social"
SECAO_PARAMETRO = "parametro"
SECAO_JORNADA = "jornada"     # planilha de horários na Grade de Ocorrências do Cartão de Ponto
# TABELA DAS PÁGINAS — por seção da prévia: como o ajuste é feito num cálculo que já existe.
# Medido em 01/01/2027 reaplicando cada rotina do robô, sem mudança, sobre caso real importado:
#   "direto"  = a página regrava os próprios campos; sem mudança nada muda, com mudança só o pedido;
#   "limpar"  = a página é uma LISTA de registros e a rotina clica "Novo" (duplicaria): os registros
#               são excluídos antes e recriados pela prévia (o manual, §18/§19, só descreve "Novo" + Salvar;
#               Alterar e Excluir existem na listagem da tela, e foi com o Excluir que se mediu);
#   "previa"  = reaplicar duplica ou é recusado; vai pela prévia alterada + reexecução completa.
# `refaz` = o que o manual manda rever depois (§6, §9.9, §10.3, §14 e a ordem de preenchimento).
PAGINAS = {
    "processo":             dict(rota="previa", nome="Dados do Processo", fase="fase_processo", refaz=[]),
    "parametros_calculo":   dict(rota="previa", nome="Parâmetros do Cálculo", fase="fase_parametros_calculo",
                                 refaz=["Férias", "Histórico Salarial", "Verbas (Regerar)", "Cartão de Ponto",
                                        "FGTS", "Contribuição Social"]),
    "faltas":               dict(rota="previa", nome="Faltas", fase="fase_faltas",
                                 refaz=["Férias", "Verbas (Regerar)", "FGTS", "Contribuição Social"]),
    "ferias":               dict(rota="previa", nome="Férias", fase="fase_ferias", refaz=["Verbas (Regerar)"]),
    "historico_salarial":   dict(rota="previa", nome="Histórico Salarial", fase="fase_historico_salarial",
                                 refaz=["Verbas (Regerar)", "FGTS", "Contribuição Social"]),
    "verbas_principais":    dict(rota="previa", nome="Verbas", fase="fase_verbas",
                                 refaz=["Regerar Ocorrências", "FGTS", "Contribuição Social"]),
    "cartao_de_ponto":      dict(rota="previa", nome="Cartão de Ponto", fase="fase_cartao_de_ponto",
                                 refaz=["Visualizar Cartão: Excluir e Apurar", "vínculo da coluna em cada verba do cartão",
                                        "Verbas (Regerar)"]),
    "cartoes_de_ponto":     dict(rota="previa", nome="Cartão de Ponto", fase="fase_cartao_de_ponto",
                                 refaz=["Visualizar Cartão: Excluir e Apurar", "vínculo da coluna em cada verba do cartão",
                                        "Verbas (Regerar)"]),
    "planilha_cartao_ponto": dict(rota="previa", nome="Cartão de Ponto (planilha de quantidades)",
                                  fase="fase_cartao_de_ponto", refaz=["Verbas (Regerar)"]),
    "fgts":                 dict(rota="direto", nome="FGTS", fase="fase_fgts", refaz=[]),
    "contribuicao_social":  dict(rota="previa", nome="Contribuição Social", fase="fase_contribuicao_social",
                                 refaz=["Salários pagos das Ocorrências (o Confirmar os regera)"]),
    "empregador_cs":        dict(rota="previa", nome="Contribuição Social (empregador)",
                                 fase="fase_contribuicao_social",
                                 refaz=["Salários pagos das Ocorrências (o Confirmar os regera)"]),
    "imposto_de_renda":     dict(rota="direto", nome="Imposto de Renda", fase="fase_imposto_de_renda", refaz=[]),
    "multas_indenizacoes":  dict(rota="limpar", nome="Multas e Indenizações", fase="fase_multas_indenizacoes",
                                 menu="li_calculo_multas_e_indenizacoes", refaz=[]),
    "honorarios":           dict(rota="limpar", nome="Honorários", fase="fase_honorarios",
                                 menu="li_calculo_honorarios", refaz=[]),
    "custas_judiciais":     dict(rota="direto", nome="Custas Judiciais", fase="fase_custas_judiciais", refaz=[]),
    "correcao_juros_multa": dict(rota="direto", nome="Correção, Juros e Multa",
                                 fase="fase_correcao_juros_multa", refaz=[]),
}
PAGINAS_MEDIDAS = {k: (v["fase"], v["nome"]) for k, v in PAGINAS.items() if v["rota"] in ("direto", "limpar")}
_VIA_PREVIA = ("Este ponto entra pelo caminho geral, que alcança qualquer campo do cálculo: altere a prévia "
               "(pjecalc_alterar_previa), peça ao usuário que a confira e reexecute, e compare o resultado com o "
               "cálculo anterior (pjecalc_ler_pjc, modo=comparar). Esse caminho só vale quando o cálculo dos autos é "
               "o mesmo guardado no Agente; se o cálculo foi alterado à mão depois, o ajuste é feito no PJE-Calc "
               "sobre o .PJC dos autos e o arquivo corrigido é enviado para conferência.")
NOME_CS = "Contribuição Social"


def salarios_pagos_cs(pjc_bytes: bytes) -> dict[str, float]:
    """{MM/AAAA: salário pago lançado nas Ocorrências da Contribuição Social} (sem a linha do 13º)."""
    from modules import pjc_leitura as L
    cs = L.resumo(pjc_bytes).get("contribuicao_social") or {}
    return {o["competencia"]: float(o.get("salario_pago") or 0.0)
            for o in cs.get("competencias") or [] if not o.get("decimo_terceiro") and o.get("competencia")}
_RE_RID = re.compile(r"r\d{14}[a-f0-9]{4}")
_RE_COMP = re.compile(r"(0[1-9]|1[0-2])/(\d{4})")
_RE_DATA = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
_RE_VALOR = re.compile(r"(?<![\d.,])-?\d{1,3}(?:\.\d{3})*,\d{2}(?![\d,])")
_RE_NUM_CALC = re.compile(r"C[áa]lculo:\s*(\d+)", re.I)
_RE_LIQ = re.compile(r"Data\s+(?:da\s+)?Liquida[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})(?:\s+(?:[àa]s\s+)?(\d{2}:\d{2}))?", re.I)
_RE_ATO_LIQ = re.compile(r"liquidado\s+por\s+.{1,80}?\bem\s+\d{2}/\d{2}/\d{4}\s+[àa]s\s+(\d{2}:\d{2})", re.I)
_TOTAIS_DO_RELATORIO = ("Bruto Devido ao Reclamante", "Líquido Devido ao Reclamante", "Total Devido pelo Reclamado")


class Recusa(Exception):
    """Mensagem para o usuário, em linguagem natural."""


# ── acionador do PJE-Calc ───────────────────────────────────────────────────
# Contrato: acionador(pjc_copia: Path, ajustes: list[dict], data_liquidacao: str,
#                     pasta: Path, sessao_id: str, log) -> dict
#   devolve {"base": {"pjc": Path, "pdf": Path|None}, "retificado": {"pjc": Path, "pdf": Path|None}}
#   — os dois .PJC EXPORTADOS pelo PJE-Calc depois de importar `pjc_copia`:
#   "base" liquidado sem alteração alguma, com `data_liquidacao`; "retificado"
#   liquidado depois de aplicar `ajustes` nas Ocorrências das verbas.
_acionador: list = []
_em_curso: set = set()
_trava = threading.Lock()


def registrar_acionador(fn) -> None:
    _acionador[:] = [fn] if fn else []


def acionador():
    return _acionador[0] if _acionador else None


def calculos_deixados_no_pjecalc(sid: str) -> list[str]:
    """Números de cálculo que uma retificação desta sessão importou no PJE-Calc e não
    conseguiu excluir. O encerramento do sigiloso os exclui junto com os da execução."""
    out: list[str] = []
    for f in sorted(pasta_da_sessao(sid).glob("*/resultado.json")):
        try:
            out += [str(n) for n in (_ler_json(f).get("calculos_no_pjecalc") or [])]
        except Exception as e:  # noqa: BLE001
            logger.warning("retificacao(%s): resultado não lido: %s", sid, e)
    return sorted(set(out), key=lambda n: (len(n), n))


def _disparar(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


# ── utilidades ──────────────────────────────────────────────────────────────

def _chave(txt) -> str:
    s = unicodedata.normalize("NFD", str(txt or "").upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^A-Z0-9%/+ ]", " ", s).split())


def _moeda(txt: str) -> float:
    return float(txt.replace(".", "").replace(",", "."))


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "sim" if v else "não"
    return f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def codigo_de_conferencia(dados: bytes) -> str:
    """SHA-256 do .PJC como foi entregue ao usuário (em claro)."""
    return hashlib.sha256(dados).hexdigest()


def pasta_da_sessao(sid: str) -> Path:
    from modules.webapp_v2 import _STORE_DIR
    return Path(_STORE_DIR) / "retificacoes" / sid


def _pasta(sid: str, rid: str) -> Path:
    if not _RE_RID.fullmatch(rid or ""):
        raise Recusa("Retificação não encontrada nesta sessão.")
    d = pasta_da_sessao(sid) / rid
    if not (d / "plano.json").is_file():
        raise Recusa("Retificação não encontrada nesta sessão.")
    return d


def _gravar_json(arq: Path, sid: str, obj: dict) -> None:
    from modules import cofre_sessao
    cofre_sessao.grava(arq, sid, json.dumps(obj, ensure_ascii=False))


def _ler_json(arq: Path) -> dict:
    from modules import cofre_sessao
    return json.loads(cofre_sessao.le(arq))


# ── identidade da planilha (relatório) ──────────────────────────────────────

def _numero(v) -> float:
    """Número vindo da conversa: 5403.12, "5403.12" ou, em formato brasileiro, "5.403,12" e
    "R$ 5.403,12". Só há vírgula decimal quando o texto traz vírgula; "5.403" sem vírgula
    continua sendo cinco vírgula quatro zero três, como sempre foi. Recusa o que não for número."""
    if isinstance(v, bool):
        raise ValueError("booleano")
    if isinstance(v, (int, float)):
        return float(v)
    t = re.sub(r"(?i)r\$|\s", "", str(v or ""))
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})*,\d+|-?\d+,\d+", t):
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3}){2,}", t):          # 1.234.567: só pode ser milhar
        t = t.replace(".", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", t):
        raise ValueError(t)
    return float(t)


def _data_br(txt) -> str:
    m = _RE_DATA.search(str(txt or ""))
    return m.group(0) if m else ""


def identidade_do_relatorio(paginas: list[str]) -> dict:
    """Número do cálculo, data e hora da liquidação impressos no relatório.
    A hora só vem quando o relatório a imprime."""
    texto = "\n".join(paginas or [])
    n, liq = _RE_NUM_CALC.search(texto), _RE_LIQ.search(texto)
    ato = _RE_ATO_LIQ.search(texto)       # rodapé: "Cálculo liquidado por ... em dd/mm/aaaa às hh:mm:ss"
    return {"numero_calculo": n.group(1) if n else None,
            "data_liquidacao": liq.group(1) if liq else None,
            "hora_liquidacao": (liq.group(2) if liq and liq.group(2) else None) or (ato.group(1) if ato else None)}


def valores_do_rotulo(paginas: list[str], rotulo: str) -> list[float]:
    """Valores em reais nas linhas do relatório que trazem o rótulo."""
    palavras, out = _chave(rotulo).split(), []
    if not palavras:
        return out
    # Só o valor que vem LOGO DEPOIS do rótulo: a mesma linha do quadro-resumo traz
    # outros rótulos e valores ("Bruto Devido ao Reclamante 1.309,34   IRPF ... 0,00").
    pad = re.compile(r"(?<![A-Z0-9])" + r"[\s.]+".join(re.escape(w) for w in palavras) + r"[\s:(]*")
    for linha in "\n".join(paginas or []).splitlines():
        s = unicodedata.normalize("NFD", linha.upper())
        s = "".join(c for c in s if unicodedata.category(c) != "Mn")
        for m in pad.finditer(s):
            v = _RE_VALOR.match(s, m.end())
            if v:
                out.append(_moeda(v.group(0)))
    return out


def validar_autos(autos) -> dict:
    """O que o conector de leitura do PJe leu da planilha juntada aos autos."""
    if not isinstance(autos, dict):
        raise Recusa("Informe em `autos` o que está na planilha juntada ao processo: numero_calculo, "
                     "data_liquidacao (dd/mm/aaaa), hora_liquidacao (se o relatório trouxer) e totais "
                     "(rótulo do relatório → valor). Leia a planilha com o conector de leitura do PJe.")
    num = re.sub(r"\D", "", str(autos.get("numero_calculo") or ""))
    data = _data_br(autos.get("data_liquidacao"))
    hora = re.search(r"\d{2}:\d{2}", str(autos.get("hora_liquidacao") or ""))
    totais = {}
    for rot, v in (autos.get("totais") or {}).items():
        try:
            totais[str(rot).strip()] = round(_numero(v), 2)
        except (TypeError, ValueError):
            raise Recusa(f"autos.totais: o valor de \"{rot}\" não é número.")
    faltam = [n for n, v in (("numero_calculo", num), ("data_liquidacao", data), ("totais", totais)) if not v]
    if faltam:
        raise Recusa("Para comparar com o cálculo guardado faltam, da planilha dos autos: " + ", ".join(faltam)
                     + ". Sem esses dados não é possível afirmar que é o mesmo cálculo.")
    return {"numero_calculo": num, "data_liquidacao": data,
            "hora_liquidacao": hora.group(0) if hora else None, "totais": totais}


def comparar_com_autos(autos: dict, paginas_banco: list[str], data_liq_pjc: str | None) -> dict:
    """Planilha dos autos × relatório guardado. Coincide só se TUDO o que foi
    informado dos autos for encontrado igual no banco; a hora só é comparada
    quando os dois lados a trazem."""
    ident = identidade_do_relatorio(paginas_banco)
    itens = [{"item": "número do cálculo", "autos": autos["numero_calculo"],
              "banco": ident["numero_calculo"], "igual": autos["numero_calculo"] == ident["numero_calculo"]},
             {"item": "data da liquidação", "autos": autos["data_liquidacao"],
              "banco": ident["data_liquidacao"], "igual": autos["data_liquidacao"] == ident["data_liquidacao"]}]
    if data_liq_pjc and ident["data_liquidacao"]:
        itens.append({"item": "data da liquidação no .PJC guardado", "autos": autos["data_liquidacao"],
                      "banco": data_liq_pjc, "igual": autos["data_liquidacao"] == data_liq_pjc})
    if autos["hora_liquidacao"] and ident["hora_liquidacao"]:
        itens.append({"item": "hora da liquidação", "autos": autos["hora_liquidacao"],
                      "banco": ident["hora_liquidacao"], "igual": autos["hora_liquidacao"] == ident["hora_liquidacao"]})
    hora_nao_comparada = not (autos["hora_liquidacao"] and ident["hora_liquidacao"])
    for rot, v in autos["totais"].items():
        achados = valores_do_rotulo(paginas_banco, rot)
        igual = any(abs(a - v) < 0.005 for a in achados)
        itens.append({"item": f"total — {rot}", "autos": v,
                      "banco": v if igual else (achados[-1] if achados else None), "igual": igual})
    return {"coincide": all(i["igual"] for i in itens), "itens": itens, "hora_nao_comparada": hora_nao_comparada}


# ── ocorrências do .PJC (com a quantidade) ──────────────────────────────────

def ocorrencias_do_pjc(pjc_bytes: bytes) -> dict[str, dict]:
    """{chave do nome: {"nome", "tipo", "ocorrencias": [{competencia, data, quantidade,
    valor_devido, valor_pago, ativa}]}} — só a versão vigente de cada ocorrência."""
    from modules import pjc_leitura as L
    _, xml = L.xml_do_pjc(pjc_bytes)
    root = ET.fromstring(xml)
    idx, vistos, out = L._indice(root, "OcorrenciaDeVerba", "dataInicial"), set(), {}
    for el in root.iter():
        if el.tag not in L._TAGS_VERBA or el.find("ocorrencias") is None:
            continue
        vid = el.findtext("id")
        nome = (el.findtext("nome") or el.findtext("descricao") or "").strip()
        if not nome or vid in vistos:
            continue
        vistos.add(vid)
        ocs = []
        for o in L._itens(el.find("ocorrencias"), "OcorrenciaDeVerba", idx):
            d = L._data(o.findtext("dataInicial"))
            ocs.append({"competencia": L._comp(d), "data": L._br(d),
                        "quantidade": L._n(o.findtext("quantidade"), 4),
                        "valor_devido": L._n(o.findtext("devido")), "valor_pago": L._n(o.findtext("pago")),
                        "ativa": o.findtext("ativo") != "false"})
        ocs.sort(key=lambda x: (x["data"] or "")[6:] + (x["data"] or "")[3:5] + (x["data"] or "")[:2])
        out.setdefault(_chave(nome), {"nome": nome, "tipo": el.tag, "ocorrencias": ocs})
    return out


def _ler_pjc(dados: bytes) -> dict:
    """Resumo do .PJC; recusa o que não é um cálculo liquidado do PJE-Calc."""
    from modules import pjc_leitura as L
    try:
        r = L.resumo(dados)
    except Exception as e:  # noqa: BLE001
        raise Recusa(f"O arquivo .PJC não pôde ser lido ({type(e).__name__}). Envie o arquivo exportado pelo "
                     "PJE-Calc, sem alteração.")
    if not r["calculo"].get("liquidado"):
        raise Recusa("O .PJC não está liquidado. A retificação parte do cálculo liquidado que foi juntado ao processo.")
    return r


# ── plano ───────────────────────────────────────────────────────────────────

def montar_plano(pjc_bytes: bytes, ajustes, previa: dict | None = None) -> list[dict]:
    """Valida cada ajuste contra o .PJC e devolve antes → depois.
    Três tipos: Ocorrências de verba ou de reflexo (por competência), salário pago na Contribuição
    Social (por competência) e parâmetro de página já medida (`parametro` = campo da prévia)."""
    if not isinstance(ajustes, list) or not ajustes:
        raise Recusa("Informe em `ajustes` o que muda no cálculo, com a razão no `motivo` (trecho da decisão, de embargos ou outra, ou o erro que se corrige). "
                     "Numa competência de verba ou de reflexo: verba, competencia (MM/AAAA), campo (quantidade, "
                     "valor_devido, valor_pago ou ativa) e valor. Salário já pago no mês, para a alíquota do INSS: "
                     "campo salario_pago, competencia e valor. FGTS, honorários, custas e correção, juros e multa: parametro "
                     "(campo da prévia, por exemplo honorarios.0.aliquota_pct) e valor. Horários de dias do cartão "
                     "de ponto: jornada (data e horarios de cada dia). " + _VIA_PREVIA)
    verbas = ocorrencias_do_pjc(pjc_bytes)
    plano, vistos = [], set()
    for i, a in enumerate(ajustes, 1):
        if not isinstance(a, dict):
            raise Recusa(f"Ajuste {i}: formato inválido.")
        if a.get("parametro"):
            plano.append(_item_parametro(previa, a, i, vistos))
            continue
        if a.get("jornada") is not None:
            plano.append(_item_jornada(pjc_bytes, verbas, a, i, vistos))
            continue
        campo = str(a.get("campo") or "").strip().lower()
        if campo == "salario_pago" or str(a.get("secao") or "").strip().lower() == SECAO_CS:
            plano.append(_item_cs(pjc_bytes, a, i, vistos))
            continue
        if campo not in CAMPOS:
            raise Recusa(f"Ajuste {i}: \"{a.get('campo')}\" não é um ajuste que esta função faz. Ela altera, nas "
                         "Ocorrências de uma verba ou de um reflexo, a quantidade, o valor devido, o valor pago ou "
                         "a marca Ativa de uma competência; o salário pago no mês, na Contribuição Social; e os "
                         "campos das páginas FGTS, Honorários, Custas e Correção, Juros e Multa. " + _VIA_PREVIA)
        v = verbas.get(_chave(a.get("verba")))
        if v is None:
            raise Recusa(f"Ajuste {i}: a verba \"{a.get('verba')}\" não existe neste cálculo. Verbas: "
                         + "; ".join(sorted(x["nome"] for x in verbas.values())) + ".")
        comp = str(a.get("competencia") or "").strip()
        if not _RE_COMP.fullmatch(comp):
            raise Recusa(f"Ajuste {i}: competência \"{comp}\" inválida (use MM/AAAA).")
        linhas = [o for o in v["ocorrencias"] if o["competencia"] == comp]
        if not linhas:
            raise Recusa(f"Ajuste {i}: a verba \"{v['nome']}\" não tem ocorrência em {comp}. Competências: "
                         + ", ".join(o["competencia"] or "?" for o in v["ocorrencias"]) + ".")
        if len(linhas) > 1:
            raise Recusa(f"Ajuste {i}: a verba \"{v['nome']}\" tem {len(linhas)} ocorrências em {comp}; esta função "
                         "só altera competência com uma ocorrência. Faça esse ajuste no PJE-Calc.")
        if campo == "ativa":
            if not isinstance(a.get("valor"), bool):
                raise Recusa(f"Ajuste {i}: para o campo ativa o valor é verdadeiro ou falso.")
            valor = a["valor"]
        else:
            try:
                valor = round(_numero(a.get("valor")), 4 if campo == "quantidade" else 2)
            except (TypeError, ValueError):
                raise Recusa(f"Ajuste {i}: valor \"{a.get('valor')}\" não é número.")
            if valor < 0:
                raise Recusa(f"Ajuste {i}: valor negativo.")
        motivo = " ".join(str(a.get("motivo") or "").split())
        if not motivo:
            raise Recusa(f"Ajuste {i}: falta o motivo (a razão do ajuste: o trecho da decisão que manda a mudança ou o erro que se corrige).")
        k = (_chave(v["nome"]), comp, campo)
        if k in vistos:
            raise Recusa(f"Ajuste {i}: repetido ({v['nome']}, {comp}, {campo}).")
        vistos.add(k)
        if not linhas[0]["ativa"] and campo != "ativa":
            raise Recusa(f"Ajuste {i}: a ocorrência de {comp} da verba \"{v['nome']}\" está inativa; alterar o valor "
                         "dela não muda o cálculo. Se a decisão a tornou devida, ajuste primeiro o campo ativa.")
        item = {"verba": v["nome"], "competencia": comp, "campo": campo,
                "antes": linhas[0][campo], "depois": valor, "motivo": motivo[:500]}
        if v["tipo"] == "Reflexo":
            item.update(reflexo=True, ordem=v["ocorrencias"].index(linhas[0]), n_ocorrencias=len(v["ocorrencias"]))
        plano.append(item)
    if all(p["antes"] == p["depois"] for p in plano):
        raise Recusa("Nenhum ajuste muda o cálculo: os valores pedidos são os que já estão no .PJC.")
    if isinstance(previa, dict):
        _validar_previa_alterada(previa, plano)
    return plano


def _no_da_previa(previa: dict, caminho: str):
    """(pai, chave) do campo `a.b.0.c` da prévia; Recusa se o caminho não existe."""
    partes = [x for x in str(caminho).split(".") if x != ""]
    no = previa
    for k in partes[:-1]:
        try:
            no = no[int(k)] if isinstance(no, list) else no[k]
        except (KeyError, IndexError, ValueError, TypeError):
            raise Recusa(f"O campo \"{caminho}\" não existe na prévia deste cálculo (parou em \"{k}\").")
    ult = partes[-1]
    if isinstance(no, list):
        try:
            ult = int(ult)
            no[ult]
        except (ValueError, IndexError):
            raise Recusa(f"O campo \"{caminho}\" não existe na prévia deste cálculo.")
    elif not isinstance(no, dict):
        raise Recusa(f"O campo \"{caminho}\" não existe na prévia deste cálculo.")
    return no, ult


def previa_com_parametros(previa: dict, plano: list[dict]) -> dict:
    """Cópia da prévia com os ajustes de parâmetro do plano aplicados."""
    import copy
    d = copy.deepcopy(previa)
    for it in plano:
        if it.get("secao") == SECAO_PARAMETRO:
            no, k = _no_da_previa(d, it["campo"])
            no[k] = it["depois"]
    return d


def _item_parametro(previa: dict | None, a: dict, i: int, vistos: set) -> dict:
    """Mudança num campo da prévia; a página correspondente é reaplicada no cálculo importado."""
    caminho = str(a.get("parametro") or "").strip()
    secao = caminho.split(".")[0]
    if secao not in PAGINAS_MEDIDAS:
        pg = PAGINAS.get(secao)
        onde = (f"\"{caminho}\" fica na página {pg['nome']}, que não é reaplicada direto num cálculo que já existe"
                + (f"; pelo manual, depois dela é preciso refazer: {', '.join(pg['refaz'])}" if pg and pg["refaz"] else "")
                if pg else f"\"{caminho}\" não é um campo de página do cálculo")
        raise Recusa(f"Ajuste {i}: {onde}. " + _VIA_PREVIA)
    if not isinstance(previa, dict):
        raise Recusa(f"Ajuste {i}: para alterar \"{caminho}\" é preciso a prévia do cálculo guardada no Agente, e "
                     "esta retificação não tem uma (cálculo sem sessão no Agente ou já encerrado). O ajuste é feito "
                     "no PJE-Calc sobre o .PJC dos autos.")
    if "valor" not in a:
        raise Recusa(f"Ajuste {i}: falta o valor novo de \"{caminho}\".")
    motivo = " ".join(str(a.get("motivo") or "").split())
    if not motivo:
        raise Recusa(f"Ajuste {i}: falta o motivo (a razão do ajuste: o trecho da decisão que manda a mudança ou o erro que se corrige).")
    no, k = _no_da_previa(previa, caminho)
    antes = no.get(k) if isinstance(no, dict) else no[k]
    if isinstance(antes, (dict, list)) or isinstance(a["valor"], (dict, list)):
        raise Recusa(f"Ajuste {i}: informe um campo por ajuste (\"{caminho}\" é um grupo de campos).")
    if antes == a["valor"]:
        raise Recusa(f"Ajuste {i}: \"{caminho}\" já está com esse valor.")
    if (SECAO_PARAMETRO, caminho) in vistos:
        raise Recusa(f"Ajuste {i}: repetido ({caminho}).")
    vistos.add((SECAO_PARAMETRO, caminho))
    fase, pagina = PAGINAS_MEDIDAS[secao]
    return {"secao": SECAO_PARAMETRO, "verba": pagina, "competencia": "", "campo": caminho, "fase": fase,
            "limpar": PAGINAS[secao].get("menu") if PAGINAS[secao]["rota"] == "limpar" else None,
            "antes": antes, "depois": a["valor"], "motivo": motivo[:500]}


_RE_HORA = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_CAB_JORNADA = "Data;" + ";".join(f"Entrada{n};Saída{n}" for n in range(1, 7))


def _item_jornada(pjc_bytes: bytes, verbas: dict, a: dict, i: int, vistos: set) -> dict:
    """Horários de dias do Cartão de Ponto, no formato do modelo do próprio PJE-Calc
    (templateCartaoDePonto/ExemploJornadaCartaoDePonto.csv): data + até 6 pares entrada/saída."""
    from modules import pjc_leitura as L
    motivo = str(a.get("motivo") or "").strip()
    if not motivo:
        raise Recusa(f"Ajuste {i}: informe no `motivo` a razão do ajuste (o trecho da decisão que fixou a jornada ou o erro que se corrige).")
    if SECAO_JORNADA in vistos:
        raise Recusa(f"Ajuste {i}: informe todos os dias da jornada num único ajuste.")
    vistos.add(SECAO_JORNADA)
    if b"<ApuracaoDiariaCartao" not in L.xml_do_pjc(pjc_bytes)[1].encode("latin-1", "ignore"):
        raise Recusa(f"Ajuste {i}: este cálculo não tem jornada diária lançada no Cartão de Ponto (as quantidades "
                     "vieram de planilha ou foram informadas). Altere a quantidade do mês nas Ocorrências da verba: "
                     "verba, competencia, campo quantidade e valor.")
    dias = a.get("jornada")
    if not isinstance(dias, list) or not dias:
        raise Recusa(f"Ajuste {i}: `jornada` é a lista dos dias alterados: data (DD/MM/AAAA) e horarios "
                     "(entrada, saída, entrada, saída…; lista vazia = dia sem trabalho).")
    # O PJE-Calc ignora, sem aviso, dia importado que cai fora do período dos cartões (medido).
    import datetime as _dt
    _brt = _dt.timezone(_dt.timedelta(hours=-3))
    periodos = []
    for m in re.finditer(r"<ApuracaoCartaoDePonto><id>\d+</id><versao>\d+</versao><dataInicial>(\d+)</dataInicial>"
                         r"<dataFinal>(\d+)</dataFinal>", L.xml_do_pjc(pjc_bytes)[1]):
        periodos.append(tuple(_dt.datetime.fromtimestamp(int(g) / 1000, _brt).date() for g in m.groups()))
    linhas, datas = [], set()
    for d in dias:
        data, hs = str((d or {}).get("data") or "").strip(), list((d or {}).get("horarios") or [])
        try:
            time.strptime(data, "%d/%m/%Y")
        except ValueError:
            raise Recusa(f"Ajuste {i}: data \"{data}\" inválida (use DD/MM/AAAA).")
        if data in datas:
            raise Recusa(f"Ajuste {i}: o dia {data} aparece duas vezes.")
        datas.add(data)
        dia = _dt.datetime.strptime(data, "%d/%m/%Y").date()
        if periodos and not any(ini <= dia <= fim for ini, fim in periodos):
            raise Recusa(f"Ajuste {i}: o dia {data} está fora do período dos cartões de ponto deste cálculo ("
                         + "; ".join(f"{a:%d/%m/%Y} a {b:%d/%m/%Y}" for a, b in sorted(periodos)) + "). O PJE-Calc "
                         "ignoraria esse dia sem avisar. Para alcançar período novo é preciso criar ou ampliar o "
                         "cartão: " + _VIA_PREVIA)
        if len(hs) % 2 or len(hs) > 12 or any(not _RE_HORA.fullmatch(str(h)) for h in hs):
            raise Recusa(f"Ajuste {i}: os horários de {data} são pares entrada/saída em HH:MM (até 6 pares).")
        linhas.append(";".join([data, *map(str, hs), *[""] * (12 - len(hs))]))
    linhas.sort(key=lambda l: l[6:10] + l[3:5] + l[:2])
    principais = sorted(v["nome"] for v in verbas.values() if " SOBRE " not in _chave(v["nome"]))
    ligadas = set()
    for el in ET.fromstring(L.xml_do_pjc(pjc_bytes)[1]).iter():
        nome = (el.findtext("nome") or el.findtext("descricao") or "").strip()
        if el.tag in L._TAGS_VERBA and nome in principais and el.find(".//CartaoDePontoDaVerba") is not None:
            ligadas.add(nome)
    return {"secao": SECAO_JORNADA, "verba": "Cartão de Ponto", "competencia": "", "campo": "horários",
            "antes": "jornada atual", "depois": f"{len(linhas)} dia(s) com novos horários",
            "dias": [l.rstrip(";").replace(";", " ") for l in linhas], "verbas": sorted(ligadas) or principais,
            "verbas_do_cartao": sorted(ligadas),
            "csv": "\r\n".join([_CAB_JORNADA, *linhas]) + "\r\n", "motivo": motivo[:500]}


def _validar_previa_alterada(previa: dict, plano: list[dict]) -> None:
    if not any(it.get("secao") == SECAO_PARAMETRO for it in plano):
        return
    from modules.playwright_v2 import PreviaCalculoV2
    try:
        m = PreviaCalculoV2.model_validate(previa_com_parametros(previa, plano))
    except Exception as e:  # noqa: BLE001
        raise Recusa("Com esses ajustes a prévia deixa de ser válida: " + " ".join(str(e).split())[:400])
    falta = list(getattr(getattr(m, "meta", None), "campos_faltantes", None) or [])
    if falta:
        raise Recusa("Com esses ajustes a prévia fica incompleta: " + "; ".join(str(x) for x in falta)[:400])


def _item_cs(pjc_bytes: bytes, a: dict, i: int, vistos: set) -> dict:
    """Salário já pago no mês, nas Ocorrências da Contribuição Social (define a alíquota do segurado)."""
    pagos = salarios_pagos_cs(pjc_bytes)
    comp = str(a.get("competencia") or "").strip()
    if not _RE_COMP.fullmatch(comp):
        raise Recusa(f"Ajuste {i}: competência \"{comp}\" inválida (use MM/AAAA).")
    if comp not in pagos:
        raise Recusa(f"Ajuste {i}: a Contribuição Social deste cálculo não tem ocorrência em {comp}. Competências: "
                     + ", ".join(pagos) + ".")
    try:
        valor = round(_numero(a.get("valor")), 2)
    except (TypeError, ValueError):
        raise Recusa(f"Ajuste {i}: valor \"{a.get('valor')}\" não é número.")
    if valor < 0:
        raise Recusa(f"Ajuste {i}: valor negativo.")
    motivo = " ".join(str(a.get("motivo") or "").split())
    if not motivo:
        raise Recusa(f"Ajuste {i}: falta o motivo (a razão do ajuste: o trecho da decisão que manda a mudança ou o erro que se corrige).")
    k = (SECAO_CS, comp, "salario_pago")
    if k in vistos:
        raise Recusa(f"Ajuste {i}: repetido ({NOME_CS}, {comp}).")
    vistos.add(k)
    return {"secao": SECAO_CS, "verba": NOME_CS, "competencia": comp, "campo": "salario_pago",
            "antes": pagos[comp], "depois": valor, "motivo": motivo[:500]}


def codigo_do_plano(sha_origem: str, data_liquidacao: str, plano: list[dict]) -> str:
    base = json.dumps([sha_origem, data_liquidacao,
                       [[p["verba"], p["competencia"], p["campo"], p["antes"], p["depois"]] for p in plano]],
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:12]


# ── origem do .PJC ──────────────────────────────────────────────────────────

def codigos_guardados(sid: str) -> list[dict]:
    from infrastructure.database import SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        r = db.query(SessaoSigilo).filter_by(sessao_id=sid).first()
        return json.loads(r.codigos_pjc) if r is not None and r.codigos_pjc else []
    except ValueError:
        return []
    finally:
        db.close()


def escolher_origem(sid: str | None, autos, execs: list[dict], encerrada: bool, tem_arquivos: bool) -> dict:
    """Decide de onde vem o .PJC. {"origem": "banco", "execucao": e, "comparacao": c} ou
    {"origem": "arquivos"} ou {"origem": "pedir", "motivo": ..., "comparacao": c|None}."""
    from modules import cofre_sessao
    from modules import pjc_leitura as L
    if tem_arquivos:
        return {"origem": "arquivos"}
    if encerrada:
        return {"origem": "pedir", "comparacao": None,
                "motivo": "este cálculo é sigiloso e já foi encerrado: os arquivos foram apagados do servidor"}
    if not sid or not execs:
        return {"origem": "pedir", "comparacao": None, "motivo": "não há cálculo liquidado guardado para este caso"}
    autos = validar_autos(autos)
    ultima = None
    for e in reversed(execs):
        if not e.get("pdf"):
            c = {"coincide": False, "itens": [], "hora_nao_comparada": True, "sem_relatorio": True}
        else:
            data_pjc = L.resumo(cofre_sessao.bytes_de(e["pjc"]))["totais"].get("data_liquidacao")
            c = comparar_com_autos(autos, L.texto_do_pdf(Path(e["pdf"])), data_pjc)
        c["execucao"] = e["n"]
        ultima = ultima or c
        if c["coincide"]:
            return {"origem": "banco", "execucao": e, "comparacao": c}
    motivo = ("o relatório em PDF não está guardado, e sem ele não há como conferir" if ultima.get("sem_relatorio")
              else "a planilha dos autos não é igual à guardada no Agente")
    return {"origem": "pedir", "motivo": motivo, "comparacao": ultima}


# ── preparar ────────────────────────────────────────────────────────────────

def preparar(sid: str, origem: str, pjc_bytes: bytes, pdf_bytes: bytes | None, ajustes,
             comparacao: dict | None = None, execucao: int | None = None,
             sessao_de_origem: str | None = None, arquivo_original: str | None = None,
             previa: dict | None = None) -> dict:
    """Grava a retificação preparada (cópia do .PJC + plano). Não altera nada do cálculo."""
    from modules import cofre_sessao
    res = _ler_pjc(pjc_bytes)
    plano = montar_plano(pjc_bytes, ajustes, previa)
    data_liq = res["totais"].get("data_liquidacao")
    if not data_liq:
        raise Recusa("O .PJC não traz a data da liquidação.")
    sha = codigo_de_conferencia(pjc_bytes)
    conferencia = None
    guardados = codigos_guardados(sessao_de_origem or sid) if origem == "arquivos" else []
    if guardados:
        g = next((c for c in guardados if c.get("sha256") == sha), None)
        conferencia = {"confere": g is not None, "gerado": (g or {}).get("gerado")}
    rid = time.strftime("r%Y%m%d%H%M%S") + hashlib.sha256(f"{sid}{time.time()}".encode()).hexdigest()[:4]
    d = pasta_da_sessao(sid) / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "origem.pjc").write_bytes(cofre_sessao.fecha(sid, pjc_bytes))
    if pdf_bytes:
        (d / "origem.pdf").write_bytes(cofre_sessao.fecha(sid, pdf_bytes))
    if any(it.get("secao") == SECAO_PARAMETRO for it in plano):
        (d / "previa.json").write_bytes(cofre_sessao.fecha(
            sid, json.dumps(previa_com_parametros(previa, plano), ensure_ascii=False).encode("utf-8")))
    p = {"id": rid, "estado": "preparada", "origem": origem, "execucao": execucao,
         "sessao_de_origem": sessao_de_origem, "arquivo_original": arquivo_original,
         "sha256_origem": sha, "data_liquidacao": data_liq, "plano": plano,
         "codigo": codigo_do_plano(sha, data_liq, plano), "comparacao": comparacao,
         "conferencia_codigo": conferencia, "preparada_em": time.strftime("%Y-%m-%d %H:%M:%S")}
    _gravar_json(d / "plano.json", sid, p)
    return p


def ler(sid: str, rid: str) -> dict:
    d = _pasta(sid, rid)
    p = _ler_json(d / "plano.json")
    if (d / "resultado.json").is_file():
        p["resultado"] = _ler_json(d / "resultado.json")
    return p


def listar(sid: str) -> list[dict]:
    d = pasta_da_sessao(sid)
    if not d.is_dir():
        return []
    out = []
    for x in sorted(d.iterdir()):
        if _RE_RID.fullmatch(x.name) and (x / "plano.json").is_file():
            try:
                out.append(_ler_json(x / "plano.json"))
            except Exception:  # noqa: BLE001 — cálculo encerrado: a chave não existe mais
                continue
    return out


def arquivos_retificados(sid: str) -> list[dict]:
    """Os cálculos retificados concluídos da sessão, do mais antigo ao mais novo: ficam guardados ao lado
    do cálculo, sem prazo, como o 2º .PJC e o 2º relatório (3º, 4º... se houver mais de uma retificação).
    Retificação que falhou ou mudou o que não foi pedido não entra."""
    out = []
    for p in listar(sid):
        d = pasta_da_sessao(sid) / p["id"]
        if p.get("estado") != "concluida" or not (d / "retificado.pjc").is_file():
            continue
        try:
            r = _ler_json(d / "resultado.json")
        except Exception:  # noqa: BLE001
            r = {}
        base = Path(p["arquivo_original"]).stem if p.get("arquivo_original") else "CALCULO"
        # O servidor grava em UTC; o usuário vê o horário de Brasília (na página, na conversa e no nome do arquivo).
        from modules.pjc_leitura import _hora_brt
        quando = _hora_brt(r.get("concluida_em")) if r.get("concluida_em") else None
        marca = re.sub(r"\D", "", quando or "")[:12] or p["id"][1:13]
        nome = f"{base}_RETIFICADO_{marca[:8]}_{marca[8:12]}"
        pdf = d / "retificado.pdf"
        out.append({"id": p["id"], "ordem": len(out) + 2, "concluida_em": quando,
                    "pjc": d / "retificado.pjc", "pdf": pdf if pdf.is_file() else None,
                    "nome_pjc": nome + ".PJC", "nome_pdf": nome + ".pdf"})
    return out


def arquivo_retificado(sid: str, rid: str, tipo: str) -> tuple[Path, str] | None:
    for a in arquivos_retificados(sid):
        if a["id"] == rid:
            if tipo == "pjc":
                return a["pjc"], a["nome_pjc"]
            if tipo == "pdf" and a["pdf"]:
                return a["pdf"], a["nome_pdf"]
    return None


def texto_dos_arquivos(sid: str, base_url: str, rid: str | None = None) -> str:
    """Onde estão os arquivos retificados. Os endereços pedem o login do site e não vencem."""
    arqs = [a for a in arquivos_retificados(sid) if rid is None or a["id"] == rid]
    if not arqs:
        return ""
    linhas = ["Arquivos retificados, guardados junto do cálculo, sem prazo (abrem com o login do site do Agente). "
              f"Página do cálculo: {base_url}/instrucoes/v2/{sid}"]
    for a in arqs:
        linhas.append(f"- {a['ordem']}º .PJC (retificado em {a['concluida_em'] or '?'}, horário de Brasília): "
                      f"{base_url}/download/{sid}/retificado/{a['id']}/pjc"
                      + (f" · {a['ordem']}º relatório em PDF: {base_url}/download/{sid}/retificado/{a['id']}/pdf"
                         if a["pdf"] else " · sem relatório em PDF"))
    return "\n".join(linhas)


def em_curso(sid: str) -> bool:
    return sid in _em_curso


# ── executar ────────────────────────────────────────────────────────────────

def autorizar(sid: str, rid: str, codigo, confirmado) -> dict:
    """Todas as recusas ANTES de qualquer ação. Devolve o plano."""
    if confirmado is not True:
        raise Recusa("A retificação altera e liquida uma cópia do cálculo, e só é feita com o sim do usuário. "
                     "Mostre a ele o plano (o que muda, de quanto para quanto) e, se ele disser que sim, chame de "
                     "novo com confirmado_pelo_usuario verdadeiro e o código do plano.")
    p = _ler_json(_pasta(sid, rid) / "plano.json")
    if str(codigo or "").strip() != p["codigo"]:
        raise Recusa("O código do plano não confere com o plano preparado. O sim do usuário vale para o plano que "
                     "ele viu: prepare de novo, mostre o plano e use o código devolvido.")
    if p["estado"] != "preparada":
        raise Recusa({"em_execucao": "Esta retificação já está em execução.",
                      "concluida": "Esta retificação já foi executada; veja o resultado. Para outro ajuste, prepare outra."}
                     .get(p["estado"], "Esta retificação falhou. Prepare outra para tentar de novo."))
    if acionador() is None:
        raise Recusa("A etapa dentro do PJE-Calc (abrir o .PJC, liquidar, aplicar o ajuste e liquidar de novo) "
                     "ainda não está instalada neste servidor. Nada foi alterado.")
    import webapp
    if sid in webapp._sessoes_automacao or sid in webapp._sessoes_processando or sid in webapp._fila_exec:
        raise Recusa("Este cálculo está em execução ou na fila: espere terminar.")
    with _trava:
        if sid in _em_curso:
            raise Recusa("Já há uma retificação deste cálculo em execução.")
        _em_curso.add(sid)
    try:
        p["estado"], p["iniciada_em"] = "em_execucao", time.strftime("%Y-%m-%d %H:%M:%S")
        _gravar_json(_pasta(sid, rid) / "plano.json", sid, p)
    except Exception:
        _em_curso.discard(sid)
        raise
    return p


def _conferir_ajustes(plano: list[dict], retificado: bytes) -> list[str]:
    """O .PJC retificado que saiu do PJE-Calc tem de trazer cada ajuste como pedido."""
    c, falhas = ocorrencias_do_pjc(retificado), []

    pagos = salarios_pagos_cs(retificado) if any(p.get("secao") == SECAO_CS for p in plano) else {}

    def valor(verbas, p):
        if p.get("secao") == SECAO_CS:
            return pagos.get(p["competencia"], "ausente")
        v = verbas.get(_chave(p["verba"]))
        ls = [o for o in (v or {}).get("ocorrencias", []) if o["competencia"] == p["competencia"]]
        return ls[0][p["campo"]] if len(ls) == 1 else "ausente"

    def igual(x, y):
        if isinstance(x, bool) or isinstance(y, bool) or x is None or y is None or isinstance(x, str):
            return x == y
        return abs(float(x) - float(y)) < 0.006
    for p in plano:
        if p.get("secao") in (SECAO_PARAMETRO, SECAO_JORNADA):   # conferido na tela (relido e salvo)
            continue
        rot = f"{p['verba']}, {p['competencia']}, {CAMPOS[p['campo']]}"
        if not igual(valor(c, p), p["depois"]):
            falhas.append(f"{rot}: pedido {_fmt(p['depois'])}, saiu {_fmt(valor(c, p)) if valor(c, p) != 'ausente' else 'ausente'}")
    return falhas


def mudancas_nao_pedidas(plano: list[dict], correcao: list[dict]) -> list[str]:
    """Ocorrências de verba que mudaram entre a cópia sem alteração e a retificada e que não
    são das verbas ajustadas nem de reflexo delas (nome "... SOBRE <verba ajustada>")."""
    pedidas = {_chave(p["verba"]) for p in plano if not p.get("secao")}
    for p in plano:
        if p.get("secao") == SECAO_JORNADA:
            pedidas |= {_chave(v) for v in p.get("verbas_do_cartao") or []}
    fora = []
    for d in correcao:
        if d.get("secao") != "Verba":
            continue
        k = _chave(d.get("item"))
        if any(k == v or (" SOBRE " + v) in k or k.endswith(" SOBRE " + v) for v in pedidas):
            continue
        fora.append(f"{d.get('item')}, {d.get('competencia')}, {d.get('campo')}: {_fmt(d.get('antes'))} → {_fmt(d.get('depois'))}")
    return fora


def _totais(res: dict, paginas: list[str] | None) -> dict:
    out = {}
    if res["totais"].get("bruto_devido_ao_reclamante") is not None:
        out["Bruto devido ao reclamante (.PJC)"] = res["totais"]["bruto_devido_ao_reclamante"]
    for rot in _TOTAIS_DO_RELATORIO:
        vs = valores_do_rotulo(paginas or [], rot)
        if vs:
            out[f"{rot} (relatório)"] = vs[-1]
    return out


def comparar_abc(a: bytes, b: bytes, c: bytes, pdf_a=None, pdf_b=None, pdf_c=None) -> dict:
    """A = original; B = cópia liquidada de novo sem alteração; C = com os ajustes.
    A×B: efeito de índice novo (tabelas atualizadas). B×C: efeito da correção."""
    from modules import pjc_leitura as L
    ra, rb, rc = L.resumo(a), L.resumo(b), L.resumo(c)
    pa, pb, pc = (L.texto_do_pdf(Path(x)) if x else None for x in (pdf_a, pdf_b, pdf_c))
    ta, tb, tc = _totais(ra, pa), _totais(rb, pb), _totais(rc, pc)
    quadro = [{"total": k, "original": ta.get(k), "sem_alteracao": tb.get(k), "retificado": tc.get(k),
               "efeito_indice": None if ta.get(k) is None or tb.get(k) is None else round(tb[k] - ta[k], 2),
               "efeito_correcao": None if tb.get(k) is None or tc.get(k) is None else round(tc[k] - tb[k], 2)}
              for k in dict.fromkeys(list(ta) + list(tb) + list(tc))]
    taxas = {n: (L.taxas_do_relatorio(p) or {}).get("ultimas_taxas") for n, p in (("original", pa), ("sem_alteracao", pb)) if p}
    return {"indice": L.comparar(ra, rb), "correcao": L.comparar(rb, rc), "totais": quadro, "ultimas_taxas": taxas}


def executar(sid: str, rid: str) -> dict:
    """Roda depois de `autorizar`. O original não é tocado: o acionador recebe uma cópia."""
    from modules import cofre_sessao
    d = _pasta(sid, rid)
    p = _ler_json(d / "plano.json")
    registro: list[str] = []
    res: dict = {"estado": "falhou"}
    sobras = None
    original = Path(p["arquivo_original"]) if p.get("arquivo_original") else None
    antes = hashlib.sha256(original.read_bytes()).hexdigest() if original and original.is_file() else None
    trabalho = d / "trabalho"
    try:
        a = cofre_sessao.bytes_de(d / "origem.pjc")
        if codigo_de_conferencia(a) != p["sha256_origem"]:
            raise Recusa("a cópia do .PJC guardada para esta retificação não é a que foi preparada")
        trabalho.mkdir(exist_ok=True)
        copia = trabalho / "origem.pjc"
        copia.write_bytes(a)
        if (d / "previa.json").is_file():
            (trabalho / "previa.json").write_bytes(cofre_sessao.bytes_de(d / "previa.json"))
        saida = acionador()(copia, p["plano"], p["data_liquidacao"], trabalho, sid, registro.append)
        sobras = saida.get("calculos_no_pjecalc")
        arqs = {}
        for nome in ("base", "retificado"):
            pjc = Path(saida[nome]["pjc"])
            dados = pjc.read_bytes()
            if not _ler_pjc(dados)["calculo"]["liquidado"]:
                raise Recusa(f"o .PJC \"{nome}\" não saiu liquidado")
            shutil.move(str(pjc), str(d / f"{nome}.pjc"))
            arqs[nome] = dados
            pdf = saida[nome].get("pdf")
            if pdf and Path(pdf).is_file() and Path(pdf).read_bytes()[:4] == b"%PDF":
                shutil.move(str(pdf), str(d / f"{nome}.pdf"))
        for f in d.glob("*.p*"):
            cofre_sessao.cifra_no_lugar(f, sid)
        falhas = _conferir_ajustes(p["plano"], arqs["retificado"])

        def pdf(nome):
            return d / f"{nome}.pdf" if (d / f"{nome}.pdf").is_file() else None
        comparacao = comparar_abc(a, arqs["base"], arqs["retificado"], pdf("origem"), pdf("base"), pdf("retificado"))
        if not falhas and any(x.get("secao") == SECAO_JORNADA for x in p["plano"]) and len(p["plano"]) == 1 \
                and not comparacao["correcao"]:
            falhas = ["os horários foram importados e o cartão apurado, mas nenhuma quantidade mudou no cálculo "
                      "(os dias informados podem já ter essa jornada)"]
        fora = [] if falhas else mudancas_nao_pedidas(p["plano"], comparacao["correcao"])
        if fora:
            falhas = ["mudou sem ter sido pedido: " + f for f in fora]
        res = {"estado": "concluida" if not falhas else "falhou", "falhas": falhas,
               "comparacao": comparacao,
               "sha256_retificado": codigo_de_conferencia(arqs["retificado"]),
               "tem_relatorio": pdf("retificado") is not None}
        if fora:
            res["erro"] = ("o cálculo retificado mudou em verba que não depende dos ajustes pedidos; "
                           "confira antes de usar (os arquivos ficaram guardados, sem entrega)")
        elif falhas:
            res["erro"] = "o cálculo exportado pelo PJE-Calc não traz os ajustes como pedidos"
    except Exception as e:  # noqa: BLE001
        logger.warning("retificacao(%s/%s): %s", sid, rid, e)
        res = {"estado": "falhou", "erro": str(e)[:400] or type(e).__name__}
        if getattr(e, "passo", None):
            res["passo"] = str(e.passo)
        sobras = getattr(e, "calculos_no_pjecalc", sobras)
    finally:
        shutil.rmtree(trabalho, ignore_errors=True)
        _em_curso.discard(sid)
    depois = hashlib.sha256(original.read_bytes()).hexdigest() if original and original.is_file() else None
    res["original_intacto"] = antes == depois
    if not res["original_intacto"]:
        res["estado"], res["erro"] = "falhou", "o arquivo original do cálculo mudou durante a retificação"
    if sobras:
        res["calculos_no_pjecalc"] = [str(n) for n in sobras]
    res["registro"] = registro[-200:]
    res["concluida_em"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _gravar_json(d / "resultado.json", sid, res)
    p["estado"] = res["estado"]
    _gravar_json(d / "plano.json", sid, p)
    return res


# ── encerramento do sigiloso ────────────────────────────────────────────────

def codigos_para_o_encerramento(sid: str, pjcs: list[Path]) -> list[dict]:
    """Código de conferência de cada .PJC da sessão (execuções e retificações), lido
    ANTES de a chave ser apagada. Sem nome de arquivo: o nome traz o número do processo."""
    from modules import cofre_sessao
    out, vistos = [], set()
    for f, tipo in [(x, "execucao") for x in pjcs] + [
            (x, "retificacao") for x in sorted(pasta_da_sessao(sid).glob("*/retificado.pjc"))]:
        try:
            if not f.is_file():
                continue
            sha = codigo_de_conferencia(cofre_sessao.bytes_de(f))
            if sha in vistos:
                continue
            vistos.add(sha)
            out.append({"sha256": sha, "tipo": tipo,
                        "gerado": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime))})
        except Exception as e:  # noqa: BLE001
            logger.warning("retificacao(%s): código de conferência não calculado: %s", sid, type(e).__name__)
    return out


# ── texto para o usuário ────────────────────────────────────────────────────

def texto_da_comparacao(c: dict | None) -> str:
    if not c:
        return ""
    if c.get("sem_relatorio"):
        return "Comparação com os autos: não foi possível — o relatório em PDF do cálculo não está guardado."
    linhas = [f"Comparação da planilha dos autos com a guardada (execução {c.get('execucao')}):"]
    for i in c["itens"]:
        linhas.append(f"- {i['item']}: autos {_fmt(i['autos']) if isinstance(i['autos'], float) else i['autos']} · "
                      f"guardado {('não encontrado' if i['banco'] is None else _fmt(i['banco']) if isinstance(i['banco'], float) else i['banco'])}"
                      f" — {'igual' if i['igual'] else 'DIFERENTE'}")
    if c.get("hora_nao_comparada"):
        linhas.append("- hora da liquidação: não comparada (não consta dos dois lados).")
    return "\n".join(linhas)


def texto_do_plano(p: dict) -> str:
    linhas = [f"Plano da retificação {p['id']} (data da liquidação mantida: {p['data_liquidacao']}):"]
    for i, a in enumerate(p["plano"], 1):
        if a.get("secao") == SECAO_JORNADA:
            linhas.append(f"{i}. Cartão de Ponto — horários de {len(a['dias'])} dia(s): " + "; ".join(a["dias"][:40])
                          + (" …" if len(a["dias"]) > 40 else "") + f". Depois: nova apuração do cartão. Motivo: {a['motivo']}")
            continue
        onde = (f"{a['verba']} — campo {a['campo']}" if a.get("secao") == SECAO_PARAMETRO
                else f"{a['verba']} — {a['competencia']} — {CAMPOS[a['campo']]}")
        linhas.append(f"{i}. {onde}: de {_fmt(a['antes'])} para {_fmt(a['depois'])}. Motivo: {a['motivo']}")
    linhas.append(f"Código do plano: {p['codigo']}")
    return "\n".join(linhas)


def _texto_da_sobra(r: dict) -> str:
    ns = r.get("calculos_no_pjecalc") or []
    if not ns:
        return ""
    return ("\nATENÇÃO: a cópia importada ficou no PJE-Calc do servidor (cálculo nº " + ", ".join(ns)
            + "), porque a exclusão automática falhou. Ela é excluída no encerramento do cálculo sob sigilo; "
              "fora do sigilo, exclua-a pelo PJE-Calc.")


def texto_do_resultado(p: dict) -> str:
    r = p.get("resultado")
    if p["estado"] == "preparada":
        return "Retificação preparada; ainda não executada. Nada foi alterado."
    if p["estado"] == "em_execucao" or r is None:
        return "Retificação em execução no PJE-Calc. Consulte de novo em alguns minutos."
    if r["estado"] != "concluida":
        fim = [str(x)[:300] for x in (r.get("registro") or [])[-12:]]
        return ("A retificação NÃO foi concluída: " + (r.get("erro") or "falha")
                + ("\n" + "\n".join("- " + f for f in r.get("falhas") or []) if r.get("falhas") else "")
                + ("\nParou no passo: " + r["passo"] + "." if r.get("passo") else "")
                + ("\nÚltimas linhas do registro da execução:\n" + "\n".join("  " + x for x in fim) if fim else "")
                + "\nO cálculo original " + ("está intacto." if r.get("original_intacto") else "PODE TER MUDADO: confira.")
                + _texto_da_sobra(r))
    c = r["comparacao"]
    linhas = ["Retificação concluída. O cálculo original está intacto; o retificado é um arquivo novo, exportado pelo PJE-Calc.",
              "", "Totais (original → liquidado de novo sem alteração → retificado):"]
    for t in c["totais"]:
        linhas.append(f"- {t['total']}: {_fmt(t['original'])} → {_fmt(t['sem_alteracao'])} → {_fmt(t['retificado'])} "
                      f"(índice novo: {_fmt(t['efeito_indice'])}; correção: {_fmt(t['efeito_correcao'])})")
    if not c["totais"]:
        linhas.append("- não lidos (o .PJC não guarda o quadro de totais e o relatório não veio).")
    linhas += ["", f"Efeito de índice novo (original × liquidado de novo sem alteração): {len(c['indice'])} valor(es) mudaram."
               + ("" if c["indice"] else " As tabelas não mudaram o cálculo."),
               f"Efeito da correção (sem alteração × retificado): {len(c['correcao'])} valor(es) mudaram."]
    for nome, lista in (("ÍNDICE NOVO", c["indice"]), ("CORREÇÃO", c["correcao"])):
        for dif in lista[:40]:
            linhas.append(f"[{nome}] " + json.dumps(dif, ensure_ascii=False, separators=(",", ":")))
        if len(lista) > 40:
            linhas.append(f"[{nome}] … mais {len(lista) - 40}")
    for nome, taxas in (c.get("ultimas_taxas") or {}).items():
        if taxas:
            linhas.append(f"Última taxa de cada índice ({nome}): "
                          + ", ".join(f"{t['indice']} {t['competencia']}" for t in taxas))
    linhas.append(f"Código de conferência do .PJC retificado: {r['sha256_retificado']}")
    return "\n".join(linhas) + _texto_da_sobra(r)
