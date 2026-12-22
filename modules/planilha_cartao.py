"""Planilha do Cartão de Ponto — quantidades mensais importadas por CSV.

PJE-Calc: Cartão de Ponto > Visualizar Cartão > "Importar - Gerar os Valores de
Cartão de Ponto a Partir de Arquivo Externo" (manual §10.3). Cada coluna do CSV
vira uma coluna do cartão, que a verba usa em Quantidade/Divisor = "Importar do
Cartão de Ponto". Comportamento medido na 2.16.0 (22/12/2026):

- a importação APAGA os critérios e as jornadas já lançados;
- a verba usa a quantidade da competência como veio: sem proporcionalizar e sem
  descontar férias ou faltas; mês ausente vale zero, sem aviso;
- célula vazia: "Arquivo de Cartão de Ponto Inválido"; `10.5` é lido como 105.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_FERIADOS = Path(__file__).resolve().parent.parent / "knowledge" / "pje_calc_official" / "feriados.json"
_DIAS = ("SEG", "TER", "QUA", "QUI", "SEX", "SAB", "DOM")
MAX_COLUNAS = 15   # 16 no arquivo, contando a da competência


def _sa(s: Any) -> str:
    t = unicodedata.normalize("NFD", str(s or ""))
    return re.sub(r"\s+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn")).strip().upper()


def _data(s: Any) -> date | None:
    try:
        return datetime.strptime(str(s or "").strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _ordem(mes: str) -> int:
    return int(mes[3:]) * 12 + int(mes[:2])


def meses_entre(ini: date, fim: date) -> list[str]:
    a, b = ini.year * 12 + ini.month - 1, fim.year * 12 + fim.month - 1
    return [f"{k % 12 + 1:02d}/{k // 12}" for k in range(a, b + 1)]


# ── dias reais ────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _tabela_feriados() -> dict:
    return json.loads(_FERIADOS.read_text(encoding="utf-8"))


def feriados(ini: date, fim: date, *, uf: str = "", municipio: str = "",
             estadual: bool = True, municipal: bool = True) -> set[date]:
    """Feriados do período pela tabela do próprio PJE-Calc (nacionais, estaduais,
    municipais e os pontos facultativos: Carnaval, Sexta-feira Santa e Corpus
    Christi)."""
    t, out = _tabela_feriados(), set()
    for f in t["fixos"]:
        if f["municipio"]:
            if not municipal or _sa(f["uf"]) != _sa(uf) or _sa(f["municipio"]) != _sa(municipio):
                continue
        elif f["uf"] and (not estadual or _sa(f["uf"]) != _sa(uf)):
            continue
        for ano in range(ini.year, fim.year + 1):
            d = date(ano, f["mes"], f["dia"])
            if ini <= d <= fim and (not f["inicio"] or d.isoformat() >= f["inicio"]) \
                    and (not f["fim"] or d.isoformat() <= f["fim"]):
                out.add(d)
    for datas in t["moveis"].values():
        out |= {d for d in map(date.fromisoformat, datas) if ini <= d <= fim}
    return out


def _dias_afastados(data: dict) -> set[date]:
    """Dias sem trabalho: faltas e gozo de férias. PA gozado sem gozo declarado:
    vale o que o PJE-Calc lança sozinho (fim do concessivo − (prazo − 1))."""
    p = data.get("parametros_calculo") or {}
    demissao = _data(p.get("data_demissao"))
    faixas = [(_data(f.get("data_inicio")), _data(f.get("data_fim")))
              for f in data.get("faltas") or [] if isinstance(f, dict)]
    for pa in (data.get("ferias") or {}).get("periodos") or []:
        if not isinstance(pa, dict) or str(pa.get("situacao") or "").upper() not in ("GOZADAS", "PARCIAL_GOZADAS"):
            continue
        gozos = [(_data(g.get("data_inicio")), _data(g.get("data_fim")))
                 for g in (pa.get(k) for k in ("gozo_1", "gozo_2", "gozo_3"))
                 if isinstance(g, dict) and g.get("data_inicio")]
        if not gozos and str(pa.get("situacao")).upper() == "GOZADAS":
            fc = _data(pa.get("periodo_concessivo_fim"))
            if fc and (not demissao or fc <= demissao):
                gozos = [(fc - timedelta(days=int(pa.get("prazo_dias") or 30) - 1), fc)]
        faixas += gozos
    out: set[date] = set()
    for a, b in faixas:
        if a and b and a <= b:
            out |= {a + timedelta(days=i) for i in range((b - a).days + 1)}
    return out


def quantidades_por_dia(data: dict, regras: list[dict], ini: date, fim: date) -> dict[str, float]:
    """Horas por dia × dias reais de cada mês, no período [ini, fim]. Regra do
    usuário (22/12/2026): "X horas extras por dia" conta os dias efetivamente
    trabalháveis, não 22 fixos."""
    p = data.get("parametros_calculo") or {}
    adm, dem = _data(p.get("data_admissao")), _data(p.get("data_demissao"))
    lim_i, lim_f = max(filter(None, (ini, adm))), min(filter(None, (fim, dem)))
    fer = feriados(ini, fim, uf=p.get("estado_uf") or "", municipio=p.get("municipio") or "",
                   estadual=p.get("considerar_feriado_estadual") is not False,
                   municipal=p.get("considerar_feriado_municipal") is not False)
    fora = _dias_afastados(data)
    padrao = _DIAS[:6] if p.get("sabado_dia_util") else _DIAS[:5]
    tot = {m: 0.0 for m in meses_entre(ini, fim)}
    for r in regras:
        a, b = max(_data(r.get("inicio")) or lim_i, lim_i), min(_data(r.get("fim")) or lim_f, lim_f)
        dias = {_sa(x)[:3] for x in r.get("dias_semana") or []} or set(padrao)
        modo = str(r.get("feriados") or "EXCLUIR").upper()
        horas = float(r.get("horas") or 0)
        while a <= b:
            conta = (a in fer) if modo == "SOMENTE" else (
                _DIAS[a.weekday()] in dias and (modo == "INCLUIR" or a not in fer))
            if conta and a not in fora:
                tot[a.strftime("%m/%Y")] += horas
            a += timedelta(days=1)
    return {m: round(q, 4) for m, q in tot.items()}


# ── normalização (antes da prévia) ────────────────────────────────────────────

def _tem_jornada(data: dict) -> bool:
    """Cartão com período lançado (a tela da prévia cria um objeto vazio)."""
    cs = [data.get("cartao_de_ponto"), *(data.get("cartoes_de_ponto") or [])]
    return any(isinstance(c, dict) and c.get("data_inicial") for c in cs)


def _vinculo(v: dict, campo: str) -> dict | None:
    """`quantidade`/`divisor` da verba quando importado do cartão de ponto."""
    q = (((v.get("parametros") or {}).get("formula_calculado") or {}).get(campo))
    return q if isinstance(q, dict) and q.get("tipo") == "IMPORTADA_DO_CARTAO" else None


def _verbas_da_coluna(data: dict, nome: str, campos=("quantidade", "divisor")) -> list[dict]:
    return [v for v in data.get("verbas_principais") or [] if isinstance(v, dict)
            and any(_sa((_vinculo(v, c) or {}).get("tipo_cartao_ponto")) == _sa(nome) for c in campos)]


def _periodo(verbas: list[dict], data: dict) -> tuple[date, date] | None:
    ps = [v.get("parametros") or {} for v in verbas] or [
        {"periodo_inicio": (data.get("parametros_calculo") or {}).get("data_inicio_calculo"),
         "periodo_fim": (data.get("parametros_calculo") or {}).get("data_demissao")}]
    a = [d for d in (_data(p.get("periodo_inicio")) for p in ps) if d]
    b = [d for d in (_data(p.get("periodo_fim")) for p in ps) if d]
    return (min(a), max(b)) if a and b and min(a) <= max(b) else None


def _valores(col: dict) -> dict[str, float]:
    out = {}
    for it in col.get("valores") or []:
        if isinstance(it, dict) and it.get("quantidade") is not None and it.get("mes"):
            out[str(it["mes"]).strip()] = round(float(it["quantidade"]), 4)
    return out


def _lista(vals: dict[str, float]) -> list[dict]:
    return [{"mes": m, "quantidade": vals[m]} for m in sorted(vals, key=_ordem)]


def normalizar(data: dict[str, Any]) -> None:
    """Preenche os meses das colunas com regra por dia, vincula a verba à coluna
    única e, se o cálculo também tem jornada (que a importação apagaria), passa
    as quantidades para as Ocorrências das verbas. Idempotente: coluna corrigida
    na revisão não é recalculada."""
    pl = data.get("planilha_cartao_ponto")
    if not isinstance(pl, dict):
        return
    cols = [c for c in pl.get("colunas") or [] if isinstance(c, dict)
            and (c.get("valores") or c.get("por_dia") or str(c.get("nome") or "").strip())]
    if not cols:
        data["planilha_cartao_ponto"] = None
        return
    pl["colunas"] = cols
    for c in cols:
        nome = re.sub(r"[;\"'\r\n]+", " ", str(c.get("nome") or ""))
        nome = nome.encode("latin-1", "ignore").decode("latin-1")
        nome = re.sub(r"\s+", " ", nome).strip()[:120]
        for v in _verbas_da_coluna(data, c.get("nome")):
            for campo in ("quantidade", "divisor"):
                q = _vinculo(v, campo)
                if q and _sa(q.get("tipo_cartao_ponto")) == _sa(c.get("nome")):
                    q["tipo_cartao_ponto"] = nome
        c["nome"] = nome
    tem_jornada = _tem_jornada(data)
    if len(cols) == 1 and not tem_jornada:
        for v in data.get("verbas_principais") or []:
            q = _vinculo(v, "quantidade") if isinstance(v, dict) else None
            if q and not q.get("tipo_cartao_ponto"):
                q["tipo_cartao_ponto"] = cols[0]["nome"]
    for c in cols:
        regras = [r for r in c.get("por_dia") or [] if isinstance(r, dict)]
        atuais = _valores(c)
        if regras and (not atuais or atuais == {k: round(float(x), 4) for k, x in (c.get("valores_da_regra") or {}).items()}):
            per = _periodo(_verbas_da_coluna(data, c["nome"]), data)
            if per:
                novos = quantidades_por_dia(data, regras, *per)
                if novos != atuais:
                    logger.info("Planilha do cartão: coluna '%s' calculada por dias reais — %s", c["nome"], novos)
                atuais, c["valores_da_regra"] = novos, novos
        c["valores"] = _lista(atuais)
    if tem_jornada:
        _passar_para_ocorrencias(data, pl)


def _passar_para_ocorrencias(data: dict, pl: dict) -> None:
    """Jornada e planilha não convivem no PJE-Calc: a importação apaga a jornada.
    A jornada fica no cartão e as quantidades vão para as Ocorrências da verba."""
    restam = []
    for c in pl["colunas"]:
        verbas = _verbas_da_coluna(data, c["nome"], ("quantidade",))
        vals = _valores(c)
        if _verbas_da_coluna(data, c["nome"], ("divisor",)) or not vals:
            restam.append(c)      # divisor não tem lançamento por ocorrência: fica pendente
            continue
        for v in verbas:
            p = v["parametros"]
            a, b = _data(p.get("periodo_inicio")), _data(p.get("periodo_fim"))
            meses = meses_entre(a, b) if a and b else sorted(vals, key=_ordem)
            if any(m not in vals for m in meses):
                restam.append(c)  # mês sem quantidade: o schema aponta
                break
            ov = v.get("ocorrencias_override")
            itens = {str(o.get("mes")): o for o in (ov or {}).get("valores_mensais") or [] if isinstance(o, dict)}
            for m in meses:
                itens.setdefault(m, {"mes": m, "valor_devido": None, "valor_pago": 0.0})["quantidade"] = vals[m]
            v["ocorrencias_override"] = {"modo": "valores_mensais",
                                         "valores_mensais": [itens[m] for m in sorted(itens, key=_ordem)]}
            q = _vinculo(v, "quantidade")
            maior = max((vals[m] for m in meses), default=0.0)
            q.update(tipo="INFORMADA", valor=maior or 1.0, tipo_cartao_ponto=None, proporcionalizar=False)
            logger.info("Planilha do cartão: cálculo com jornada — quantidades de '%s' vão para as Ocorrências",
                        v.get("nome_pjecalc"))
    pl["colunas"] = restam
    if not restam:
        data["planilha_cartao_ponto"] = None


# ── validação ─────────────────────────────────────────────────────────────────

def pendencias(data: dict[str, Any]) -> list[str]:
    """O que falta na planilha, em linguagem de revisor. `data` é a prévia em dict."""
    pl = data.get("planilha_cartao_ponto")
    if not isinstance(pl, dict) or not pl.get("colunas"):
        return []
    out, nomes = [], [c.get("nome") or "" for c in pl["colunas"]]
    if len(nomes) > MAX_COLUNAS:
        out.append(f"Planilha do cartão de ponto: {len(nomes)} colunas — o PJE-Calc aceita no máximo {MAX_COLUNAS}.")
    for n in {n for n in nomes if [_sa(x) for x in nomes].count(_sa(n)) > 1}:
        out.append(f"Planilha do cartão de ponto: há duas colunas com o nome '{n}'.")
    if any(not n for n in nomes):
        out.append("Planilha do cartão de ponto: há coluna sem nome.")
    if _tem_jornada(data):
        out.append("O cálculo tem jornada no Cartão de Ponto e também a planilha de quantidades: ao importar a "
                   "planilha, o PJE-Calc apaga a jornada. Mantenha só uma das duas.")
    existentes = {_sa(n) for n in nomes}
    for v in data.get("verbas_principais") or []:
        for campo in ("quantidade", "divisor"):
            q = _vinculo(v, campo)
            if q and _sa(q.get("tipo_cartao_ponto")) not in existentes:
                out.append(f"'{v.get('nome_pjecalc')}': o campo {campo} é importado do cartão de ponto, mas a coluna "
                           f"'{q.get('tipo_cartao_ponto') or '(não indicada)'}' não existe na planilha "
                           f"(colunas: {', '.join(nomes)}).")
    for c in pl["colunas"]:
        vals = {}
        for it in c.get("valores") or []:
            m = str(it.get("mes") or "")
            if not re.fullmatch(r"(0[1-9]|1[0-2])/\d{4}", m):
                out.append(f"Planilha do cartão de ponto, coluna '{c.get('nome')}': mês inválido '{m}' (use MM/AAAA).")
            elif m in vals:
                out.append(f"Planilha do cartão de ponto, coluna '{c.get('nome')}': mês {m} repetido.")
            elif it.get("quantidade") is not None:
                vals[m] = float(it["quantidade"])
                if vals[m] < 0:
                    out.append(f"Planilha do cartão de ponto, coluna '{c.get('nome')}': quantidade negativa em {m}.")
        verbas = _verbas_da_coluna(data, c.get("nome"))
        per = _periodo(verbas, data) if verbas else None
        falta = [m for m in meses_entre(*per) if m not in vals] if per else []
        if falta:
            out.append(f"Planilha do cartão de ponto, coluna '{c.get('nome')}': falta a quantidade de "
                       f"{', '.join(falta[:12])}{' e outros' if len(falta) > 12 else ''} (informe 0 se nada é devido no mês).")
    return out


# ── CSV e conferência ─────────────────────────────────────────────────────────

def tabela(planilha: Any) -> tuple[list[str], dict[str, list[float]]]:
    """(nomes das colunas, {MM/AAAA: [quantidades]}) — meses de todas as colunas."""
    pl = planilha if isinstance(planilha, dict) else planilha.model_dump()
    cols = [(c["nome"], _valores(c)) for c in pl["colunas"]]
    meses = sorted({m for _, v in cols for m in v}, key=_ordem)
    return [n for n, _ in cols], {m: [v.get(m, 0.0) for _, v in cols] for m in meses}


def gerar_csv(planilha: Any) -> bytes:
    """Arquivo no formato do PJE-Calc: `;`, decimal com vírgula, ISO-8859-1 (o
    leitor usa a codificação do servidor, `-Dfile.encoding=ISO-8859-1`)."""
    nomes, linhas = tabela(planilha)
    txt = ";".join(["DATAS", *nomes]) + "\r\n"
    for m, qs in linhas.items():
        txt += ";".join([m, *(f"{q:.4f}".replace(".", ",") for q in qs)]) + "\r\n"
    return txt.encode("latin-1")


def comparar(planilha: Any, lido: dict[str, dict[str, float]]) -> list[dict]:
    """Planilha × colunas lidas (`{coluna: {MM/AAAA: quantidade}}`, da tela ou do .PJC)."""
    nomes, linhas = tabela(planilha)
    por_nome = {_sa(k): v for k, v in lido.items()}
    out = []
    for i, n in enumerate(nomes):
        col = por_nome.get(_sa(n))
        if col is None:
            out.append({"coluna": n, "competencia": "—", "previa": "coluna", "pjc": "não existe"})
            continue
        for m, qs in linhas.items():
            if abs(col.get(m, 0.0) - qs[i]) > 0.00006:
                out.append({"coluna": n, "competencia": m, "previa": qs[i], "pjc": col.get(m)})
    return out


def conferir_pjc(planilha: Any, verbas: list, root) -> list[dict]:
    """Planilha × .PJC (READ-ONLY): quantidades das colunas do cartão e, em cada
    verba, só a coluna da prévia — com duas vinculadas o PJE-Calc soma."""
    from datetime import timezone
    fuso = timezone(timedelta(hours=-3))
    lido, ids = {}, {}
    for cp in root.iter("CartaoDePonto"):
        nome = cp.findtext("nome")
        if not nome:
            continue  # referência a um cartão já definido
        ids[cp.findtext("id")] = nome
        lido[nome] = {
            datetime.fromtimestamp(int(o.findtext("dataOcorrencia")) / 1000, tz=fuso).strftime("%m/%Y"):
                float(o.findtext("valor") or 0)
            for o in cp.findall("ocorrencias/List/OcorrenciaDoCartaoDePonto")}
    out = comparar(planilha, lido)
    usadas: dict[str, set] = {}
    for vin in root.iter("CartaoDePontoDaVerba"):
        if vin.findtext("tipoVinculoCartao") != "QUANTIDADE":
            continue
        v, c = vin.find("verbaDeCalculo/*"), vin.find("cartaoDePonto/CartaoDePonto")
        if v is not None and c is not None:
            usadas.setdefault(v.findtext("internalRef") or v.findtext("id"), set()).add(
                c.findtext("nome") or ids.get(c.findtext("internalRef")) or "?")
    nomes_v = {}
    for tag in ("Calculada", "Informada"):
        for el in root.iter(tag):
            if el.findtext("id") and el.findtext("nome"):
                nomes_v[el.findtext("id")] = el.findtext("nome")
    quant: dict[str, dict[str, float]] = {}
    for el in root.iter("Calculada"):
        if not (el.findtext("id") and el.findtext("nome")):
            continue
        for oc in el.findall("ocorrencias/*/*"):
            if oc.findtext("quantidade") and oc.findtext("dataInicial") and oc.findtext("ativo") != "false":
                mes = datetime.fromtimestamp(int(oc.findtext("dataInicial")) / 1000, tz=fuso).strftime("%m/%Y")
                quant.setdefault(_sa(el.findtext("nome"))[:50], {})[mes] = float(oc.findtext("quantidade"))
    colunas = (planilha if isinstance(planilha, dict) else planilha.model_dump())["colunas"]
    por_verba = {_sa(nomes_v.get(i, i)): cs for i, cs in usadas.items()}
    for v in verbas:
        f = getattr(v.parametros, "formula_calculado", None)
        q = getattr(f, "quantidade", None)
        if q is None or str(getattr(q.tipo, "value", q.tipo)) != "IMPORTADA_DO_CARTAO":
            continue
        cs = por_verba.get(_sa(v.nome_pjecalc)[:50]) or por_verba.get(_sa(v.nome_pjecalc)) or set()
        if {_sa(c) for c in cs} != {_sa(q.tipo_cartao_ponto)}:
            out.append({"coluna": v.nome_pjecalc, "competencia": "—", "previa": f"coluna {q.tipo_cartao_ponto}",
                        "pjc": ", ".join(sorted(cs)) or "nenhuma coluna"})
            continue
        # Coluna certa e grade antiga: o Regerar não rodou e a verba liquida com a
        # quantidade anterior, em geral zero (0001718-95, 22/12/2026).
        _, linhas = tabela({"colunas": [c for c in colunas if _sa(c["nome"]) == _sa(q.tipo_cartao_ponto)]})
        for comp, usada in sorted(quant.get(_sa(v.nome_pjecalc)[:50], {}).items(), key=lambda x: _ordem(x[0])):
            certa = linhas.get(comp, [0.0])[0]
            if abs(usada - certa) > 0.00006:
                out.append({"coluna": f"{v.nome_pjecalc}, quantidade", "competencia": comp,
                            "previa": certa, "pjc": round(usada, 4)})
    return out
