"""Classificação das regras aprendidas (19/12/2026).

Problema medido em produção: 494 regras ativas presas a 246 NOMES de verba (o
nome do caso em que cada uma nasceu), e é o nome que decidia se a regra
chegava à extração — a lição aprendida numa "DIFERENÇA SALARIAL - CCT 2023"
não alcançava outra diferença salarial.

Cada regra ganha uma `classe` (guardada em `exemplos_json[0]["classe"]`, sem
mudança de schema — reversível):

    nivel         geral | familia | verba
    familia       uma de FAMILIAS
    verba_canonica  nome canônico (nível verba)
    periodicidade como a parcela vence na vida real (PERIODICIDADES) — não é o
                  campo do PJE-Calc; reúne as dinâmicas das parcelas atípicas
    atributos     parâmetros em que a regra se apoia

A classe decide o que é CONSIDERADO num cálculo; a conferência das condições
(`regras_aplicaveis_ao_caso`) continua decidindo o que é APLICADO. Regra sem
classe segue pela seleção antiga, pelo nome da verba.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Optional

logger = logging.getLogger(__name__)

PERIODICIDADES = (
    "mensal", "diaria_ou_por_jornada", "semanal", "trimestral", "semestral", "anual",
    "mes_especifico", "unica_no_desligamento", "por_periodo_aquisitivo", "unica_eventual",
    "nao_se_aplica",
)

# família → sinais (regex sobre texto sem acento, minúsculo) de que o CASO tem
# verba dela. Famílias sem sinais valem para qualquer cálculo.
FAMILIAS: dict[str, tuple[str, ...]] = {
    "geral_do_calculo": (),
    "historico_salarial": (),
    "fgts": (),
    "honorarios_custas": (),
    "correcao_juros": (),
    "tributos_ir_cs": (),
    "reflexos": (r"reflex",),     # presença decidida em familias_do_texto
    "rescisorias": (r"saldo de salario", r"aviso[ -]previo", r"\b477\b", r"\b467\b", r"rescis"),
    "decimo_terceiro": (r"13[ºo°]?\s*salario", r"decimo terceiro", r"gratificacao natalina"),
    "ferias": (r"ferias",),
    "duracao_do_trabalho": (r"hora[s]? extra", r"intervalo", r"intrajornada", r"interjornada",
                            r"adicional noturno", r"sobreaviso", r"domingo", r"feriado",
                            r"in itinere", r"cartao de ponto", r"banco de horas", r"jornada"),
    "adicionais": (r"insalubridade", r"periculosidade", r"adicional de transferencia"),
    "diferencas_salariais": (r"diferenca[s]? salaria", r"equiparacao", r"desvio de funcao",
                             r"acumulo de funcao", r"piso (salarial|normativo|da categoria)",
                             r"reajuste"),
    "parcelas_variaveis": (r"comiss", r"gorjeta", r"premi", r"producao", r"\bpeca\b", r"tarefa"),
    "beneficios_normativos": (r"vale[ -](transporte|refeicao|alimentacao)", r"cesta", r"\bplr\b",
                              r"participacao nos lucros", r"abono", r"multa normativa",
                              r"multa convencional", r"kit natalino", r"ticket"),
    "indenizacoes_valor_fixo": (r"dano[s]? mora", r"dano[s]? materia", r"dano[s]? estetic",
                                r"restitui", r"indenizacao por"),
    "pos_contratuais": (r"estabilidade", r"reintegra", r"limbo", r"indenizacao substitutiva",
                        r"gestante", r"\bcipa\b", r"acidentaria"),
    "deducoes": (r"valor pago", r"deducao", r"deduz", r"compensa", r"devolucao", r"\btrct\b"),
    "outra": (),
}
_SEMPRE = frozenset(f for f, s in FAMILIAS.items() if not s and f != "outra")
ATRIBUTOS = (
    "valor_calculado", "valor_informado", "base_de_calculo", "base_composta", "divisor",
    "multiplicador", "quantidade", "quantidade_do_cartao", "valor_pago", "periodo",
    "ocorrencia_de_pagamento", "ocorrencias_mensais", "incidencias", "reflexos",
    "comportamento_do_reflexo", "historico_evolucao", "aba_ferias", "cartao_de_ponto",
    "dados_do_calculo", "estrutura_de_verbas", "nome_da_verba",
)


def _norm(s) -> str:
    t = "".join(c for c in unicodedata.normalize("NFD", str(s or ""))
                if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", t.lower()).strip()


# Principal × reflexo (regra do usuário, 19/12/2026): "uma coisa é a condenação
# em férias + 1/3, 13º ou FGTS; outra é o reflexo das horas extras nessas
# parcelas — não basta a menção à verba, tem que entender se ela é principal ou
# reflexa". Quase toda sentença cita férias, 13º e aviso como DESTINO de
# reflexos; contá-los como verba do caso punha 15 das 18 famílias "presentes".
_RE_CLAUSULA = re.compile(r"[;\n]|\.(?=\s+[A-Za-z(\-])")
_RE_REFLEXO = re.compile(r"reflex|repercuss|integra(cao|coes|r|ndo)\b[^,;.]{0,25}\b(em|na|no|nas|nos|ao|aos)\b"
                         r"|incid(encia|encias|ir|indo)\b[^,;.]{0,25}\b(em|na|no|nas|nos|sobre)\b")


_RE_TITULO_DISP = re.compile(r"(?m)^[\W\dIVX]{0,10}DISPOSITIVO\W{0,6}$")
_RE_NEGA = re.compile(r"improced|indefer|rejeit|nao\s+conhe|julgo extint")


# Fórmulas com que o dispositivo começa quando não há o título (regra do
# usuário, 19/12/2026: "isso posto, isto posto, decide a vara tal, decide o
# juízo condenar — geralmente na parte final da sentença").
_RE_FORMULA_DISP = re.compile(
    r"(?i)\b(is[st]o\s+posto|posto\s+isso|ante\s+(o|todo\s+o)\s+exposto|diante\s+do\s+exposto"
    r"|pelo\s+exposto|em\s+face\s+do\s+exposto|face\s+ao\s+exposto|ex\s+positis"
    r"|por\s+(tais|esses|estes)\s+fundamentos|em\s+conclus[aã]o"
    r"|decid[eo]\s+(a|o|esta|este)\s+[^.\n]{0,80}(vara|ju[ií]zo)"
    r"|(resolve|decide)\s+(a|o|esta|este)\s+[^.\n]{0,80}(vara|ju[ií]zo))")


def trecho_decisorio(texto: str) -> str:
    """Do início do DISPOSITIVO em diante (dispositivo + o resumo e as
    correções que vêm depois dele no contexto). A fundamentação cita férias,
    13º e aviso a todo momento — medido em 12 sentenças: no texto inteiro
    NENHUMA família ficava só como destino de reflexo.

    O início é o título "DISPOSITIVO" (o último); sem ele, a ÚLTIMA fórmula de
    fecho ("isto posto", "ante o exposto", "decide a … Vara") — a última,
    porque capítulos da fundamentação também concluem com "ante o exposto".
    Sem nenhum dos dois, o texto todo (comportamento anterior)."""
    t = str(texto or "")
    m = None
    for m in _RE_TITULO_DISP.finditer(t):
        pass
    if m is None:
        for m in _RE_FORMULA_DISP.finditer(t):
            pass
    return t[m.start():] if m is not None else t


def mencoes_do_texto(texto: str) -> tuple[set[str], set[str]]:
    """(famílias citadas como verba PRINCIPAL, famílias citadas só como DESTINO
    de reflexo). Numa cláusula, o que vem depois de "reflexos em…/repercussão
    em…/integração em…" é destino de reflexo; "<verba> sobre <outra>" também."""
    principais: set[str] = set()
    reflexas: set[str] = set()
    for cl in _RE_CLAUSULA.split(_norm(trecho_decisorio(texto))):
        if not cl.strip() or _RE_NEGA.search(cl):      # pedido negado não é verba do caso
            continue
        m = _RE_REFLEXO.search(cl)
        corte = m.start() if m else len(cl)
        for fam, sinais in FAMILIAS.items():
            if not sinais or fam == "reflexos":
                continue
            for p in sinais:
                for x in re.finditer(p, cl):
                    reflexo = x.start() >= corte or bool(
                        re.match(r"[^,;]{0,25}\bsobre\b", cl[x.end():x.end() + 40]))
                    (reflexas if reflexo else principais).add(fam)
    return principais, reflexas - principais


def familias_do_texto(texto: str) -> set[str]:
    """Famílias com verba PRINCIPAL no caso (resumo, sentença ou lista de
    verbas), mais `reflexos` quando há reflexo, mais as gerais do cálculo."""
    principais, reflexas = mencoes_do_texto(texto)
    out = set(_SEMPRE) | principais
    if reflexas or re.search(r"reflex|\bsobre\b", _norm(texto)):
        out.add("reflexos")
    return out


def classe_valida(c) -> Optional[dict]:
    """Normaliza a classe vinda da IA; None se não der para aproveitar."""
    if not isinstance(c, dict):
        return None
    nivel = _norm(c.get("nivel"))
    fam = _norm(c.get("familia")).replace(" ", "_")
    if nivel not in ("geral", "familia", "verba") or fam not in FAMILIAS:
        return None
    per = _norm(c.get("periodicidade")).replace(" ", "_")
    return {
        "nivel": nivel, "familia": fam,
        "verba_canonica": str(c.get("verba_canonica") or "").strip()[:120],
        "periodicidade": per if per in PERIODICIDADES else "nao_se_aplica",
        "dinamica": str(c.get("dinamica") or "").strip()[:200],
        "atributos": [a for a in (c.get("atributos") or []) if a in ATRIBUTOS][:10],
        "assunto": _norm(c.get("assunto"))[:80],
    }


def classe_da_regra(regra) -> Optional[dict]:
    try:
        exs = json.loads(regra.exemplos_json or "[]")
        c = exs[0].get("classe") if exs and isinstance(exs[0], dict) else None
        return c if isinstance(c, dict) and c.get("nivel") else None
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None


def gravar_classe(regra, classe: dict) -> bool:
    c = classe_valida(classe)
    if c is None:
        return False
    try:
        exs = json.loads(regra.exemplos_json or "[]") or [{}]
        if not isinstance(exs[0], dict):
            return False
        exs[0]["classe"] = c
        regra.exemplos_json = json.dumps(exs, ensure_ascii=False)
        return True
    except (json.JSONDecodeError, TypeError):
        return False


def relevancia(regra, verba_origem: str, tokens_caso: set, familias_caso: set,
               relevancia_por_nome) -> int:
    """3 = a verba da regra está no caso; 2 = regra da FAMÍLIA de uma verba do
    caso; 1 = regra geral do cálculo; 0 = não se aplica. Sem classe, vale a
    seleção antiga pelo nome (`relevancia_por_nome`: 2 → 3, 1 → 1)."""
    por_nome = relevancia_por_nome(verba_origem, tokens_caso)
    c = classe_da_regra(regra)
    if c is None:
        return 3 if por_nome == 2 else por_nome
    if c["nivel"] == "geral":
        return 1
    if por_nome == 2:
        return 3
    if c["nivel"] == "verba":
        can = c.get("verba_canonica") or ""
        return 3 if can and relevancia_por_nome(can, tokens_caso) == 2 else 0
    return 2 if c["familia"] in familias_caso or c["familia"] in _SEMPRE else 0


def afinidade(condicao: str, tokens_caso: set, tokenizar) -> int:
    """0–3: quanto da CONDIÇÃO da regra aparece no caso. O dispositivo diz
    QUAIS verbas há (famílias); a fundamentação diz COMO apurá-las — é nela que
    estão os termos da condição ("12x36", "divisor 180", "comissionista",
    "norma coletiva"). Dentro da família, a regra cuja condição o caso menciona
    vem antes da que só tem mais evidência."""
    toks = {t for t in tokenizar(condicao or "") if len(t) >= 5 or t.isdigit()}
    if len(toks) < 3:
        return 0
    return round(3 * sum(1 for t in toks if t in tokens_caso) / len(toks))


def selecionar(pontuadas: list, familias_caso: set, top_n: int) -> list:
    """Escolhe as `top_n` regras levadas à IA. `pontuadas` = [(rel,
    afinidade, n_ev, confiança, id, regra)], já só com rel > 0.

    Medido em produção (19/12/2026, 12 sentenças): o casamento pelo nome contra
    o texto inteiro considerava 188–389 das 484 regras "relevantes" e só 25
    entravam, por evidência e confiança — até 5 repetiam o mesmo ponto, até 11
    eram de família AUSENTE do caso e cobriam 7 das 15 famílias presentes; 293
    regras nunca tinham sido levadas à IA. Com a classe:
      1. regra de família ausente do caso sai (o nome casou por acaso);
      2. regras do mesmo ponto (família + assunto) contam uma vez — a melhor;
      3. as vagas são distribuídas entre as famílias do caso, em rodízio.
    Regra sem classe concorre numa fila própria, pelo critério antigo."""
    filas: dict[str, list] = {}
    vistos: set = set()
    for t in sorted(pontuadas, key=lambda t: t[:-1], reverse=True):
        c = classe_da_regra(t[-1])
        if c is None:
            filas.setdefault("(sem classe)", []).append(t)
            continue
        fam = c["familia"]
        if fam not in familias_caso and fam not in _SEMPRE and fam != "outra":
            continue
        ponto = (fam, c.get("assunto") or f"#{t[-2]}")
        if ponto in vistos:
            continue
        vistos.add(ponto)
        filas.setdefault(fam, []).append(t)
    # rodízio: a família com a regra mais forte primeiro
    ordem = sorted(filas, key=lambda f: filas[f][0][:-1], reverse=True)
    out: list = []
    while len(out) < top_n and any(filas[f] for f in ordem):
        for f in ordem:
            if filas[f] and len(out) < top_n:
                out.append(filas[f].pop(0))
    return [t[-1] for t in out]


_SYSTEM = """Você organiza o estoque de regras aprendidas de um sistema de liquidação trabalhista que
preenche o PJE-Calc. Cada regra nasceu de uma correção num caso e está amarrada ao NOME da verba daquele
caso. Classifique cada regra para que ela chegue aos casos certos. Responda SÓ JSON:
{"regras":[{"id":<id>,"nivel":"geral|familia|verba","familia":"<uma da lista>",
"verba_canonica":"<nome canônico curto da verba, ou vazio>","periodicidade":"<uma da lista>",
"dinamica":"<vazio, ou até 15 palavras sobre COMO a parcela é lançada no PJE-Calc quando a periodicidade
real não é a mensal comum>","atributos":["..."],"assunto":"<3 a 6 palavras, minúsculas, que identifiquem
O PONTO tratado, igual para regras que tratam do mesmo ponto>"}]}

NIVEL — geral: vale para qualquer cálculo (correção, juros, honorários, custas, FGTS como seção, dados do
processo, histórico salarial em geral, IR, contribuição social). familia: vale para todas as verbas de uma
família. verba: depende daquela verba específica (ou daquela norma coletiva/caso). NA DÚVIDA entre
família e verba, escolha verba: generalizar demais leva a regra a casos em que ela não vale.

FAMILIA (escolha uma): """ + " | ".join(FAMILIAS) + """

PERIODICIDADE REAL da parcela de que a regra trata (como ela vence na vida real, não o campo do
PJE-Calc): """ + " | ".join(PERIODICIDADES) + """

ATRIBUTOS em que a regra se apoia (zero ou mais): """ + " | ".join(ATRIBUTOS)

_LOTE = 45


def classificar_pendentes(db, orchestrator=None, ids: Optional[list] = None) -> int:
    """Classifica pela IA as regras ativas ainda SEM classe (ou só `ids`).
    Best-effort: devolve quantas foram classificadas; nunca levanta."""
    try:
        from infrastructure.database import RegrasAprendidas
        q = db.query(RegrasAprendidas).filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                                              RegrasAprendidas.ativa == True)  # noqa: E712
        if ids is not None:
            q = q.filter(RegrasAprendidas.id.in_(list(ids)))
        regras = [r for r in q.order_by(RegrasAprendidas.id).all() if classe_da_regra(r) is None]
        if not regras:
            return 0
        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        from core.llm_orchestrator import TaskType
        feitas = 0
        for i in range(0, len(regras), _LOTE):
            lote = regras[i:i + _LOTE]
            linhas = []
            for r in lote:
                try:
                    e = (json.loads(r.exemplos_json or "[]") or [{}])[0]
                except (json.JSONDecodeError, TypeError):
                    e = {}
                linhas.append(f"#{r.id} | verba de origem: {str(e.get('verba') or '')[:90]} | campo: "
                              f"{str(e.get('campo') or '')[:90]} | QUANDO {r.condicao.strip()[:330]} "
                              f"| FAZ {r.acao.strip()[:330]}")
            try:
                res = orchestrator.complete(
                    TaskType.LEARNING_ANALYSIS, "## Regras\n" + "\n".join(linhas),
                    system_override=_SYSTEM, inject_knowledge=False,
                    inject_learned_rules=False, timeout=300, max_tokens=16000)
            except Exception as e:  # noqa: BLE001
                logger.warning("classificar_pendentes: IA falhou (%s)", e)
                continue
            itens = res.get("regras") if isinstance(res, dict) else None
            por_id = {r.id: r for r in lote}
            for x in itens if isinstance(itens, list) else []:
                try:
                    r = por_id.get(int(str(x.get("id")).lstrip("#")))
                except (TypeError, ValueError, AttributeError):
                    continue
                if r is not None and gravar_classe(r, x):
                    feitas += 1
            db.commit()
        if feitas:
            logger.info("Classificação do aprendizado: %d regra(s) classificada(s)", feitas)
        return feitas
    except Exception as e:  # noqa: BLE001
        logger.warning("classificar_pendentes: %s", e)
        try:
            db.rollback()
        except Exception:
            pass
        return 0
