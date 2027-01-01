"""Retificar cálculo: corrigir um cálculo já liquidado quando a decisão de
embargos de declaração muda um ponto dele.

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

CAMPOS = {"quantidade": "Quantidade", "valor_devido": "Devido", "valor_pago": "Pago", "ativa": "Ativa"}
_RE_RID = re.compile(r"r\d{14}[a-f0-9]{4}")
_RE_COMP = re.compile(r"(0[1-9]|1[0-2])/(\d{4})")
_RE_DATA = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
_RE_VALOR = re.compile(r"(?<![\d.,])-?\d{1,3}(?:\.\d{3})*,\d{2}(?![\d,])")
_RE_NUM_CALC = re.compile(r"C[áa]lculo:\s*(\d+)", re.I)
_RE_LIQ = re.compile(r"Data\s+(?:da\s+)?Liquida[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})(?:\s+(?:[àa]s\s+)?(\d{2}:\d{2}))?", re.I)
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

def _data_br(txt) -> str:
    m = _RE_DATA.search(str(txt or ""))
    return m.group(0) if m else ""


def identidade_do_relatorio(paginas: list[str]) -> dict:
    """Número do cálculo, data e hora da liquidação impressos no relatório.
    A hora só vem quando o relatório a imprime."""
    texto = "\n".join(paginas or [])
    n, liq = _RE_NUM_CALC.search(texto), _RE_LIQ.search(texto)
    return {"numero_calculo": n.group(1) if n else None,
            "data_liquidacao": liq.group(1) if liq else None,
            "hora_liquidacao": liq.group(2) if liq and liq.group(2) else None}


def valores_do_rotulo(paginas: list[str], rotulo: str) -> list[float]:
    """Valores em reais nas linhas do relatório que trazem o rótulo."""
    palavras, out = _chave(rotulo).split(), []
    if not palavras:
        return out
    # Só o valor que vem LOGO DEPOIS do rótulo: a mesma linha do quadro-resumo traz
    # outros rótulos e valores ("Bruto Devido ao Reclamante 1.309,34   IRPF ... 0,00").
    pad = re.compile(r"(?<![A-Z0-9])" + r"\s+".join(re.escape(w) for w in palavras) + r"[\s:(]*")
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
            totais[str(rot).strip()] = round(float(v), 2)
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

def montar_plano(pjc_bytes: bytes, ajustes) -> list[dict]:
    """Valida cada ajuste contra o .PJC e devolve antes → depois.
    Versão 1: só Ocorrências de verba, por competência."""
    if not isinstance(ajustes, list) or not ajustes:
        raise Recusa("Informe em `ajustes` o que a decisão de embargos mudou: verba, competencia (MM/AAAA), "
                     "campo (quantidade, valor_devido, valor_pago ou ativa), valor e motivo (o trecho da decisão).")
    verbas = ocorrencias_do_pjc(pjc_bytes)
    plano, vistos = [], set()
    for i, a in enumerate(ajustes, 1):
        if not isinstance(a, dict):
            raise Recusa(f"Ajuste {i}: formato inválido.")
        campo = str(a.get("campo") or "").strip().lower()
        if campo not in CAMPOS:
            raise Recusa(f"Ajuste {i}: \"{a.get('campo')}\" não é um ajuste que esta função faz. Ela altera, nas "
                         "Ocorrências de uma verba, a quantidade, o valor devido, o valor pago ou a marca Ativa "
                         "de uma competência. Mudança de outro tipo (período, base, reflexo, índice, honorários, "
                         "data) pede novo cálculo pela prévia.")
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
                valor = round(float(a.get("valor")), 4 if campo == "quantidade" else 2)
            except (TypeError, ValueError):
                raise Recusa(f"Ajuste {i}: valor \"{a.get('valor')}\" não é número.")
            if valor < 0:
                raise Recusa(f"Ajuste {i}: valor negativo.")
        motivo = " ".join(str(a.get("motivo") or "").split())
        if not motivo:
            raise Recusa(f"Ajuste {i}: falta o motivo (o trecho da decisão de embargos que manda a mudança).")
        k = (_chave(v["nome"]), comp, campo)
        if k in vistos:
            raise Recusa(f"Ajuste {i}: repetido ({v['nome']}, {comp}, {campo}).")
        vistos.add(k)
        if not linhas[0]["ativa"] and campo != "ativa":
            raise Recusa(f"Ajuste {i}: a ocorrência de {comp} da verba \"{v['nome']}\" está inativa; alterar o valor "
                         "dela não muda o cálculo. Se a decisão a tornou devida, ajuste primeiro o campo ativa.")
        plano.append({"verba": v["nome"], "competencia": comp, "campo": campo,
                      "antes": linhas[0][campo], "depois": valor, "motivo": motivo[:500]})
    if all(p["antes"] == p["depois"] for p in plano):
        raise Recusa("Nenhum ajuste muda o cálculo: os valores pedidos são os que já estão no .PJC.")
    return plano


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
             sessao_de_origem: str | None = None, arquivo_original: str | None = None) -> dict:
    """Grava a retificação preparada (cópia do .PJC + plano). Não altera nada do cálculo."""
    from modules import cofre_sessao
    res = _ler_pjc(pjc_bytes)
    plano = montar_plano(pjc_bytes, ajustes)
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

    def valor(verbas, p):
        v = verbas.get(_chave(p["verba"]))
        ls = [o for o in (v or {}).get("ocorrencias", []) if o["competencia"] == p["competencia"]]
        return ls[0][p["campo"]] if len(ls) == 1 else "ausente"

    def igual(x, y):
        if isinstance(x, bool) or isinstance(y, bool) or x is None or y is None or isinstance(x, str):
            return x == y
        return abs(float(x) - float(y)) < 0.006
    for p in plano:
        rot = f"{p['verba']}, {p['competencia']}, {CAMPOS[p['campo']]}"
        if not igual(valor(c, p), p["depois"]):
            falhas.append(f"{rot}: pedido {_fmt(p['depois'])}, saiu {_fmt(valor(c, p)) if valor(c, p) != 'ausente' else 'ausente'}")
    return falhas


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
        res = {"estado": "concluida" if not falhas else "falhou", "falhas": falhas,
               "comparacao": comparar_abc(a, arqs["base"], arqs["retificado"], pdf("origem"), pdf("base"), pdf("retificado")),
               "sha256_retificado": codigo_de_conferencia(arqs["retificado"]),
               "tem_relatorio": pdf("retificado") is not None}
        if falhas:
            res["erro"] = "o cálculo exportado pelo PJE-Calc não traz os ajustes como pedidos"
    except Exception as e:  # noqa: BLE001
        logger.warning("retificacao(%s/%s): %s", sid, rid, e)
        res = {"estado": "falhou", "erro": str(e)[:400] or type(e).__name__}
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
        linhas.append(f"{i}. {a['verba']} — {a['competencia']} — {CAMPOS[a['campo']]}: "
                      f"de {_fmt(a['antes'])} para {_fmt(a['depois'])}. Motivo: {a['motivo']}")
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
        return ("A retificação NÃO foi concluída: " + (r.get("erro") or "falha")
                + ("\n" + "\n".join("- " + f for f in r.get("falhas") or []) if r.get("falhas") else "")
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
