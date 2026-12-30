# learning/pjc_conflito.py — Plano 3, FATIA 4: diálogo de CONFLITO de aprendizado
#
# Fluxo EXCEPCIONAL (pedido do usuário, 04/07/2026): quando uma correção de um
# novo PJC definitivo CONTRADIZ uma regra já CONSOLIDADA (ativa, confiança ≥
# 0.6, mesma verba+campo, valor divergente), a máquina NÃO cria uma regra
# concorrente às cegas nem sobrescreve a antiga — abre uma PENDÊNCIA DE
# EXPLICAÇÃO e pergunta ao usuário qual a particularidade do caso.
#
# O diálogo é iterativo: o Claude avalia cada explicação e (a) declara a
# explicação PLENAMENTE COMPREENDIDA — refinando a CONDIÇÃO da regra antiga e
# criando a nova regra com o gatilho que as distingue — ou (b) faz UMA nova
# pergunta específica. O fluxo só termina na compreensão plena.
#
# Persistência: arquivos JSON em data/calculations/aprendizado_pjc/conflitos/
# (mesmo padrão de store do Plano 3). Best-effort: falha aqui nunca quebra o
# upload/análise — no pior caso a regra conflitante simplesmente não é criada
# (a consolidada permanece intocada até o usuário explicar).

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_CONFLITOS_DIR = Path("data/calculations/aprendizado_pjc/conflitos")

# Regra "consolidada" = já qualificada para injeção
LIMIAR_CONSOLIDADA = 0.6

_PERGUNTA_INICIAL = (
    "Neste cálculo você corrigiu «{campo}» da verba {verba} para «{para}», mas o "
    "aprendizado consolidado (visto em {n} caso(s) anterior(es)) prescreve "
    "«{para_antigo}» — condição registrada: {condicao_antiga}. "
    "Qual a particularidade deste caso que justifica o valor diferente? "
    "(ex.: jornada, categoria, período, determinação específica da sentença)"
)

_SYSTEM_DIALOGO = """Você é um especialista em Direito do Trabalho e no PJE-Calc,
refinando o aprendizado de máquina de um sistema de liquidação de sentenças.

Há um CONFLITO: uma regra CONSOLIDADA prescreve um valor para (verba, campo),
mas um novo cálculo revisado pelo calculista usou valor DIVERGENTE. O
calculista está explicando a particularidade. Avalie a explicação.

Responda APENAS JSON válido (sem markdown):
{
  "compreendida": true | false,
  "pergunta": "se compreendida=false: UMA pergunta específica e objetiva que falta responder",
  "refinamento": {   // OBRIGATÓRIO se compreendida=true
    "condicao_regra_existente": "condição REFINADA da regra antiga (delimitando quando ELA vale)",
    "nova_regra": {   // ou null, se a explicação mostrar que a regra antiga estava ERRADA
      "condicao": "quando aplicar o NOVO valor (a particularidade explicada)",
      "acao": "o que fazer (com o novo valor)",
      "generalizavel": true
    },
    "corrigir_regra_existente": null,  // ou {"acao": "..."} se a antiga estava ERRADA e deve mudar
    "observacao": "síntese em 1 frase do que foi compreendido"
  }
}

Critérios:
- compreendida=true SOMENTE se a explicação permite formular condições que
  DISTINGUEM objetivamente os dois cenários (sinais observáveis na sentença),
  OU se ela demonstra que a regra antiga estava simplesmente errada.
- Se a explicação for vaga ("foi diferente", "o caso pediu"), pergunte o
  critério objetivo. UMA pergunta por vez, direta.
- Nunca invente particularidade que o calculista não afirmou."""


# ── Detecção ──────────────────────────────────────────────────────────────────

def _norm(s: str) -> str:
    import unicodedata
    nfkd = unicodedata.normalize("NFKD", str(s or ""))
    sem = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(sem.lower().split())


def detectar_conflito(regra_existente, reg_nova: dict) -> bool:
    """True se a regra nova (candidata) CONTRADIZ a existente consolidada:
    mesma (verba, campo), `para` divergente, existente ativa e consolidada."""
    if regra_existente is None:
        return False
    if not regra_existente.ativa or (regra_existente.confianca or 0) < LIMIAR_CONSOLIDADA:
        return False
    try:
        exs = json.loads(regra_existente.exemplos_json or "[]")
    except (json.JSONDecodeError, TypeError):
        return False
    if not exs:
        return False
    e0 = exs[0]
    return (
        _norm(e0.get("verba")) == _norm(reg_nova.get("verba"))
        and _norm(e0.get("campo")) == _norm(reg_nova.get("campo"))
        and _norm(str(e0.get("para"))) != _norm(str(reg_nova.get("para")))
    )


def abrir_conflito(sessao_id: str, regra_existente, reg_nova: dict,
                   contexto: str = "") -> dict:
    """Cria a pendência de explicação (arquivo JSON) e retorna o registro."""
    from learning import anonimo
    reg_nova, contexto = anonimo.limpa_obj(sessao_id, reg_nova), anonimo.limpa(sessao_id, contexto)
    _CONFLITOS_DIR.mkdir(parents=True, exist_ok=True)
    exs = json.loads(regra_existente.exemplos_json or "[]")
    e0 = exs[0] if exs else {}
    cid = uuid.uuid4().hex[:12]
    pergunta = _PERGUNTA_INICIAL.format(
        campo=reg_nova.get("campo") or "?",
        verba=reg_nova.get("verba") or "?",
        para=reg_nova.get("para"),
        n=len(exs),
        para_antigo=e0.get("para"),
        condicao_antiga=regra_existente.condicao,
    )
    registro = {
        "id": cid,
        "tipo": "correcao",
        "sessao_id": sessao_id,
        "criado_em": datetime.utcnow().isoformat() + "Z",
        "status": "aguardando_explicacao",
        "regra_existente": {
            "id": regra_existente.id,
            "condicao": regra_existente.condicao,
            "acao": regra_existente.acao,
            "confianca": regra_existente.confianca,
            "exemplo": e0,
        },
        "nova_correcao": {
            "verba": reg_nova.get("verba"),
            "campo": reg_nova.get("campo"),
            "de": reg_nova.get("de"),
            "para": reg_nova.get("para"),
            "condicao_sugerida": reg_nova.get("condicao"),
            "acao_sugerida": reg_nova.get("acao"),
            "justificativa_llm": reg_nova.get("justificativa"),
        },
        "contexto": contexto,
        "pergunta_atual": pergunta,
        "trocas": [],
        "resolucao": None,
    }
    (_CONFLITOS_DIR / f"{cid}.json").write_text(
        json.dumps(registro, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Plano 3 FATIA 4: conflito de aprendizado aberto (%s) — %s/%s",
                cid, reg_nova.get("verba"), reg_nova.get("campo"))
    return registro


def listar_conflitos(status: Optional[str] = "aguardando_explicacao") -> list[dict]:
    if not _CONFLITOS_DIR.exists():
        return []
    out = []
    for p in sorted(_CONFLITOS_DIR.glob("*.json")):
        try:
            reg = json.loads(p.read_text(encoding="utf-8"))
            if status is None or reg.get("status") == status:
                out.append(reg)
        except (json.JSONDecodeError, OSError):
            continue
    return out


def carregar_conflito(conflito_id: str) -> dict | None:
    p = _CONFLITOS_DIR / f"{conflito_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _salvar(registro: dict) -> None:
    (_CONFLITOS_DIR / f"{registro['id']}.json").write_text(
        json.dumps(registro, ensure_ascii=False, indent=2), encoding="utf-8")


def _evidencias_para_dialogo(reg: dict) -> str:
    evs = [e for e in reg.get("evidencias") or []]
    if not evs:
        return ""
    linhas = [f"- {_ROTULO_LADO.get(e.get('lado'), e.get('lado'))}"
              + (f" (valor {e['para']})" if e.get("para") else "")
              + (f"; condição apontada: {e['condicao']}" if e.get("condicao") else "")
              + (f"; contexto: {e['contexto'][:300]}" if e.get("contexto") else "")
              for e in evs[-12:]]
    return ("## Outros cálculos que tocaram o mesmo ponto depois (evidências)\n"
            "Use-os para conferir se a particularidade explicada separa de fato os casos.\n"
            + "\n".join(linhas) + "\n\n")


# ── Diálogo ───────────────────────────────────────────────────────────────────

def responder_conflito(conflito_id: str, explicacao: str, db,
                       orchestrator=None) -> dict:
    """Registra a explicação do usuário, avalia com o LLM e:
    - compreendida → aplica o refinamento (regra antiga + nova regra) e resolve;
    - não compreendida → devolve a próxima pergunta (loop continua).

    Retorna {"status": "resolvido"|"aguardando_explicacao"|"erro",
             "pergunta": str|None, "observacao": str|None}."""
    reg = carregar_conflito(conflito_id)
    if reg is None:
        return {"status": "erro", "pergunta": None,
                "observacao": "Conflito não encontrado"}
    if reg.get("status") == "resolvido":
        return {"status": "resolvido", "pergunta": None,
                "observacao": "Conflito já resolvido"}

    explicacao = (explicacao or "").strip()
    if not explicacao:
        return {"status": "aguardando_explicacao",
                "pergunta": reg.get("pergunta_atual"),
                "observacao": "Explicação vazia"}

    reg["trocas"].append({
        "pergunta": reg.get("pergunta_atual"),
        "resposta": explicacao,
        "em": datetime.utcnow().isoformat() + "Z",
    })

    try:
        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        from core.llm_orchestrator import TaskType

        historico = "\n".join(
            f"PERGUNTA: {t['pergunta']}\nRESPOSTA DO CALCULISTA: {t['resposta']}"
            for t in reg["trocas"]
        )
        prompt = (
            "## Regra CONSOLIDADA (aprendizado anterior)\n"
            f"- condição: {reg['regra_existente']['condicao']}\n"
            f"- ação: {reg['regra_existente']['acao']}\n"
            f"- valor prescrito: {reg['regra_existente']['exemplo'].get('para')}\n\n"
            "## Nova correção CONFLITANTE (PJC definitivo deste caso)\n"
            f"- verba: {reg['nova_correcao']['verba']}\n"
            f"- campo: {reg['nova_correcao']['campo']}\n"
            f"- valor usado: {reg['nova_correcao']['para']} (gerado era {reg['nova_correcao']['de']})\n\n"
            f"## Contexto do caso\n{reg.get('contexto') or '(indisponível)'}\n\n"
            + _evidencias_para_dialogo(reg) +
            f"## Diálogo com o calculista\n{historico}\n\n"
            "## Tarefa\nAvalie a(s) explicação(ões) conforme o formato. "
            "Responda APENAS JSON."
        )
        result = orchestrator.complete(
            TaskType.LEARNING_ANALYSIS,
            prompt,
            system_override=_SYSTEM_DIALOGO,
            inject_knowledge=False,
            inject_learned_rules=False,
            timeout=90,
        )
    except Exception as e:
        logger.warning("responder_conflito(%s): LLM falhou (%s)", conflito_id, e)
        _salvar(reg)  # preserva a troca mesmo com falha do LLM
        return {"status": "aguardando_explicacao",
                "pergunta": reg.get("pergunta_atual"),
                "observacao": f"Falha na análise ({e}); tente novamente."}

    if not isinstance(result, dict):
        _salvar(reg)
        return {"status": "aguardando_explicacao",
                "pergunta": reg.get("pergunta_atual"),
                "observacao": "Análise inconclusiva; reformule a explicação."}

    if not result.get("compreendida"):
        pergunta = str(result.get("pergunta") or
                       "Pode detalhar o critério objetivo que distingue este caso?")
        reg["pergunta_atual"] = pergunta
        _salvar(reg)
        return {"status": "aguardando_explicacao", "pergunta": pergunta,
                "observacao": None}

    # Compreensão plena → aplicar refinamento
    refin = result.get("refinamento") or {}
    obs = _aplicar_refinamento(db, reg, refin)
    reg["status"] = "resolvido"
    reg["pergunta_atual"] = None
    reg["resolucao"] = {
        "em": datetime.utcnow().isoformat() + "Z",
        "refinamento": refin,
        "aplicado": obs,
    }
    _salvar(reg)
    logger.info("Plano 3 FATIA 4: conflito %s RESOLVIDO — %s", conflito_id, obs)
    return {"status": "resolvido", "pergunta": None,
            "observacao": refin.get("observacao") or obs}


def _aplicar_refinamento(db, reg: dict, refin: dict) -> str:
    """Aplica o refinamento nas RegrasAprendidas. Retorna descrição do aplicado."""
    from infrastructure.database import RegrasAprendidas
    feitos = []
    try:
        antiga = None
        if reg["regra_existente"].get("id"):   # None = regra do SISTEMA (prompt)
            antiga = (db.query(RegrasAprendidas)
                      .filter_by(id=reg["regra_existente"]["id"]).first())
        if antiga is not None:
            cond_ref = refin.get("condicao_regra_existente")
            if cond_ref:
                antiga.condicao = str(cond_ref)
                feitos.append("condição da regra existente refinada")
            corr = refin.get("corrigir_regra_existente")
            if isinstance(corr, dict) and corr.get("acao"):
                antiga.acao = str(corr["acao"])
                feitos.append("ação da regra existente corrigida")
            antiga.atualizado_em = datetime.utcnow()

        nova = refin.get("nova_regra")
        ja_nova = None
        if reg.get("regra_nova_id"):
            ja_nova = (db.query(RegrasAprendidas)
                       .filter_by(id=reg["regra_nova_id"]).first())
        if ja_nova is not None:
            # a regra do "outro lado" já existe no estoque: a particularidade
            # explicada delimita a condição DELA (não se cria uma terceira)
            if isinstance(nova, dict) and nova.get("acao"):
                ja_nova.condicao = str(nova.get("condicao") or ja_nova.condicao)
                ja_nova.acao = str(nova["acao"])
                ja_nova.confianca = max(ja_nova.confianca or 0, 0.7)
                feitos.append("condição da regra aprendida delimitada ao caso específico")
            else:
                ja_nova.ativa = False
                feitos.append("regra aprendida desativada (a explicação não a sustenta)")
            ja_nova.atualizado_em = datetime.utcnow()
        elif isinstance(nova, dict) and nova.get("acao") and reg.get("tipo") != "aceito":
            nc = reg["nova_correcao"]
            exemplo = {
                "chave": f"{_norm(nc.get('verba'))}::{_norm(nc.get('campo'))}::"
                         f"{_norm(str(nc.get('para')))}",
                "sessao_id": reg.get("sessao_id"),
                "verba": nc.get("verba"), "campo": nc.get("campo"),
                "de": nc.get("de"), "para": nc.get("para"),
                "justificativa": f"explicação do calculista (conflito {reg['id']})",
            }
            db.add(RegrasAprendidas(
                tipo_regra="pjc_definitivo",
                condicao=str(nova.get("condicao") or "particularidade explicada"),
                acao=str(nova["acao"]),
                exemplos_json=json.dumps([exemplo], ensure_ascii=False),
                # nasce consolidada: a condição veio de explicação humana direta
                confianca=0.7,
                ativa=True,
            ))
            feitos.append("nova regra criada com o gatilho explicado")
        db.commit()
    except Exception as e:
        logger.warning("aplicar refinamento (%s): %s", reg.get("id"), e)
        try:
            db.rollback()
        except Exception:
            pass
        return f"falha ao aplicar ({e})"
    return "; ".join(feitos) or "nada a aplicar"


# ── Contradições no ESTOQUE e contra as regras do SISTEMA ─────────────────────
#
# Regra do usuário (06/12/2026): "devem ser detectadas as contradições, com
# alerta ao usuário para seleção: se ALTERA, se MANTÉM, ou se existe uma
# PARTICULARIDADE que torne o caso específico, eliminando a contradição".
#
# Três origens de contradição, uma só pendência (mesmo store e mesmo card):
#   tipo "correcao" — correção nova × regra consolidada (FATIA 4, acima);
#   tipo "regras"   — duas regras aprendidas do estoque que se contradizem;
#   tipo "sistema"  — regra aprendida × regra do próprio sistema (o prompt).
#
# Três saídas:
#   manter         → vale o lado ATUAL; o lado novo é descartado/desativado;
#   alterar        → vale o lado NOVO; o atual é desativado (regra aprendida)
#                    ou passa a ceder (regra do sistema — fica registrada a
#                    revisão do sistema como pendente);
#   particularidade→ `responder_conflito`: o usuário explica e as CONDIÇÕES
#                    são delimitadas, de modo que as duas convivam.

_LOTE_AUDITORIA = 80

_SYSTEM_AUDITORIA = """Você audita o aprendizado de máquina de um sistema de
liquidação de sentenças trabalhistas no PJE-Calc.

Você recebe (1) as REGRAS DO SISTEMA — o prompt que orienta a extração — e
(2) uma lista de REGRAS APRENDIDAS com correções de calculistas, cada uma com
um número.

Aponte APENAS as regras aprendidas que CONTRADIZEM uma regra do sistema:
seguir uma obriga a descumprir a outra, na MESMA situação. Não é contradição:
regra aprendida que detalha, complementa ou trata de hipótese que o sistema
não regula; nem regra cuja condição já delimita um caso distinto do da regra
do sistema.

Responda APENAS JSON válido (sem markdown):
{"contradicoes": [
  {"regra_id": 123,
   "regra_do_sistema": "transcrição curta (até 300 caracteres) do trecho do sistema contrariado",
   "explicacao": "em 1 frase, em linguagem de calculista, por que as duas não podem valer juntas"}
]}
Se não houver nenhuma: {"contradicoes": []}."""


def _generico(verba: str, campo: str) -> str:
    """Chave (verba, campo) tolerante a variações de escrita: sem percentuais
    na verba e só o último segmento do caminho do campo."""
    import re
    v = re.sub(r"\d+[.,]?\d*\s*%?", "", _norm(verba)).strip()
    c = re.sub(r"\[.*?\]", "", _norm(campo)).split(".")[-1].split("—")[-1].strip()
    return f"{v}::{c}"


# ── Evidências: os NOVOS cálculos ajudam a decidir a contradição (11/12/2026) ─
# Regra do usuário: o mais difícil do aprendizado é saber se a mudança é uma
# particularidade DAQUELE caso ou uma mudança geral na forma de calcular. Cada
# cálculo novo que toca a mesma (verba, campo) de uma pendência é anexado a ela
# como evidência — de que lado ficou e em que contexto. A decisão continua do
# usuário; a evidência só o informa (e ao diálogo que delimita as condições).

_MAX_EVIDENCIAS = 40
_ROTULO_LADO = {"atual": "seguiu a regra atual", "novo": "repetiu a correção nova",
                "outro": "usou um terceiro valor",
                "aceito_diferente": "foi aceito sem correção tendo feito diferente da regra",
                "sem_correcao": "saiu pela regra vigente e não foi corrigido"}


def _alvo(reg: dict) -> tuple[str, str, str, str]:
    """(chave genérica verba::campo, para_atual, para_novo, verba) da pendência."""
    nv = reg.get("nova_correcao") or {}
    e0 = (reg.get("regra_existente") or {}).get("exemplo") or {}
    verba = nv.get("verba") or e0.get("verba") or ""
    campo = nv.get("campo") or e0.get("campo") or ""
    return (_generico(verba, campo), _norm(str(e0.get("para"))),
            _norm(str(nv.get("para"))), verba)


def _anexar(reg: dict, ev: dict) -> bool:
    evs = reg.setdefault("evidencias", [])
    if ev["sessao_id"] == reg.get("sessao_id") or len(evs) >= _MAX_EVIDENCIAS:
        return False
    for i, e in enumerate(evs):
        if e.get("sessao_id") == ev["sessao_id"]:
            if e.get("lado") == "sem_correcao" and ev["lado"] != "sem_correcao":
                evs[i] = ev                     # correção explícita vale mais
                _salvar(reg)
                return True
            return False
    evs.append(ev)
    _salvar(reg)
    return True


def anexar_evidencia(sessao_id: str, verba: str, campo: str, para: str,
                     contexto: str = "", condicao: str = "", origem: str = "") -> int:
    """Um novo cálculo corrigiu (verba, campo) para `para`: anexa às pendências
    da mesma (verba, campo). Devolve quantas pendências receberam. Nunca levanta."""
    n = 0
    try:
        chave, p = _generico(verba, campo), _norm(str(para))
        for reg in listar_conflitos():
            ch, p_atual, p_novo, _v = _alvo(reg)
            if ch != chave:
                continue
            lado = "atual" if p == p_atual else "novo" if p == p_novo else "outro"
            n += _anexar(reg, {
                "sessao_id": sessao_id, "lado": lado, "para": str(para)[:200],
                "condicao": str(condicao or "")[:400], "contexto": str(contexto or "")[:700],
                "origem": origem, "em": datetime.utcnow().isoformat() + "Z"})
    except Exception as e:  # noqa: BLE001
        logger.warning("anexar_evidencia(%s/%s): %s", verba, campo, e)
    return n


def evidencias_sem_correcao(sessao_id: str, entidades: Optional[str],
                            campos_corrigidos: set, contexto: str = "") -> int:
    """PJC definitivo em que a verba da pendência estava no cálculo e o campo
    NÃO foi corrigido: o cálculo saiu pela regra vigente e o calculista aceitou."""
    n = 0
    try:
        if not entidades:
            return 0
        ents = _norm(entidades)
        corrigidos = set()
        for c in campos_corrigidos or ():
            v, _, cp = str(c).partition("::")
            corrigidos.add(_generico(v, cp))
        for reg in listar_conflitos():
            ch, _pa, _pn, verba = _alvo(reg)
            if not verba or _norm(verba) not in ents or ch in corrigidos:
                continue
            n += _anexar(reg, {
                "sessao_id": sessao_id, "lado": "sem_correcao", "para": "",
                "condicao": "", "contexto": str(contexto or "")[:700],
                "origem": "pjc_definitivo", "em": datetime.utcnow().isoformat() + "Z"})
    except Exception as e:  # noqa: BLE001
        logger.warning("evidencias_sem_correcao(%s): %s", sessao_id, e)
    return n


def resumo_evidencias(reg: dict, detalhes: int = 3) -> str:
    """Texto curto das evidências da pendência ('' se não houver)."""
    evs = reg.get("evidencias") or []
    if not evs:
        return ""
    cont: dict[str, int] = {}
    for e in evs:
        cont[e.get("lado")] = cont.get(e.get("lado"), 0) + 1
    partes = [f"{q} {_ROTULO_LADO[l]}" for l, q in cont.items() if l in _ROTULO_LADO]
    txt = f"Desde então, {len(evs)} cálculo(s) novo(s) tocaram este ponto: " + "; ".join(partes) + "."
    for e in [x for x in evs if x.get("lado") != "sem_correcao"][-detalhes:]:
        txt += (f"\n  · {_ROTULO_LADO.get(e.get('lado'), e.get('lado'))}"
                + (f" ({e['para']})" if e.get("para") else "")
                + (f" — quando: {e['condicao']}" if e.get("condicao") else ""))
    return txt


def conflitos_do_calculo(sessao_id: str) -> list[dict]:
    """Pendências que ESTE cálculo abriu ou às quais serviu de evidência."""
    return [r for r in listar_conflitos()
            if r.get("sessao_id") == sessao_id
            or any(e.get("sessao_id") == sessao_id for e in r.get("evidencias") or [])]


def _exemplo0(regra) -> dict:
    try:
        exs = json.loads(regra.exemplos_json or "[]")
        return exs[0] if exs else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _n_calculos(regra) -> int:
    try:
        return len({e.get("sessao_id") for e in json.loads(regra.exemplos_json or "[]")})
    except (json.JSONDecodeError, TypeError):
        return 0


def _pares_ja_tratados() -> set[str]:
    """Pares que já viraram pendência (em qualquer situação) — não reabrir o
    que o usuário já decidiu."""
    return {str(r.get("par")) for r in listar_conflitos(None) if r.get("par")}


def _lado(regra) -> dict:
    e0 = _exemplo0(regra)
    return {"id": regra.id, "condicao": regra.condicao, "acao": regra.acao,
            "confianca": regra.confianca, "exemplo": e0,
            "n_calculos": _n_calculos(regra)}


def _gravar_pendencia(registro: dict) -> dict:
    _CONFLITOS_DIR.mkdir(parents=True, exist_ok=True)
    registro.setdefault("id", uuid.uuid4().hex[:12])
    registro.setdefault("criado_em", datetime.utcnow().isoformat() + "Z")
    registro.setdefault("status", "aguardando_explicacao")
    registro.setdefault("trocas", [])
    registro.setdefault("resolucao", None)
    registro.setdefault("contexto", "")
    _salvar(registro)
    return registro


# ── Cálculo ACEITO que fez diferente de uma regra aplicável (19/12/2026) ─────
#
# Regra do usuário: quando ele passa a preferir outra forma de calcular, a
# regra antiga não pode seguir valendo calada. O cálculo aceito sem correção
# (ou o PJC definitivo que não mexeu no ponto) que NÃO fez o que uma regra
# aplicável manda abre o mesmo alerta das contradições: alterar (a regra sai),
# manter, ou particularidade (a condição da regra é delimitada).

_MAX_ACEITO_POR_CALCULO = 8


def abrir_aceito_diferente(db, sessao_id: str, detalhe: list, contexto: str = "") -> dict:
    """`detalhe` é o da conferência das condições (id, condicao_presente,
    calculo_seguiu, verificado, motivo). Só abre para o que a IA VERIFICOU na
    prévia. Uma pendência por regra, nunca reaberta depois de decidida; caso
    novo sobre pendência aberta entra como evidência. Nunca levanta."""
    out = {"abertas": 0, "evidencias": 0, "excedente": 0}
    try:
        from infrastructure.database import RegrasAprendidas
        alvo = [d for d in detalhe or [] if isinstance(d, dict) and d.get("condicao_presente")
                and not d.get("calculo_seguiu") and d.get("verificado")]
        if not alvo:
            return out
        regras = {r.id: r for r in db.query(RegrasAprendidas)
                  .filter(RegrasAprendidas.id.in_([d["id"] for d in alvo]),
                          RegrasAprendidas.ativa == True).all()}  # noqa: E712
        todos = listar_conflitos(None)
        abertos = {str(r.get("par")): r for r in todos
                   if r.get("par") and r.get("status") == "aguardando_explicacao"}
        tratados = {str(r.get("par")) for r in todos if r.get("par")}
        alvo.sort(key=lambda d: -(getattr(regras.get(d["id"]), "confianca", 0) or 0))
        for d in alvo:
            r = regras.get(d["id"])
            if r is None or (r.confianca or 0) < LIMIAR_CONSOLIDADA:
                continue
            par, motivo = f"aceito:{r.id}", str(d.get("motivo") or "")[:300]
            if par in abertos:
                out["evidencias"] += int(_anexar(abertos[par], {
                    "sessao_id": sessao_id, "lado": "aceito_diferente", "para": motivo[:200],
                    "contexto": (contexto or "")[:700], "condicao": "",
                    "origem": "aceito", "em": datetime.utcnow().isoformat() + "Z"}))
                continue
            if par in tratados:
                continue                      # o usuário já decidiu este ponto
            if out["abertas"] >= _MAX_ACEITO_POR_CALCULO:
                out["excedente"] += 1
                continue
            e0 = _exemplo0(r)
            _gravar_pendencia({
                "tipo": "aceito", "par": par, "sessao_id": sessao_id,
                "regra_existente": _lado(r),
                "nova_correcao": {"verba": e0.get("verba"), "campo": e0.get("campo"),
                                  "de": e0.get("para"), "para": motivo,
                                  "condicao_sugerida": None, "acao_sugerida": None,
                                  "justificativa_llm": None},
                "contexto": (contexto or "")[:1500],
                "explicacao_contradicao": ("Um cálculo aceito sem correção neste ponto fez "
                                           "diferente do que esta regra aprendida manda."),
                "pergunta_atual": ("O cálculo aceito fez diferente desta regra. A forma nova passa a "
                                   "valer (a regra sai), a regra continua valendo, ou este caso tem "
                                   "uma particularidade — qual?"),
            })
            tratados.add(par)
            out["abertas"] += 1
        if out["abertas"] or out["evidencias"]:
            logger.info("Cálculo aceito × regra (%s): %d alerta(s), %d evidência(s), %d além do limite",
                        sessao_id, out["abertas"], out["evidencias"], out["excedente"])
    except Exception as e:  # noqa: BLE001
        logger.warning("abrir_aceito_diferente(%s): %s", sessao_id, e)
    return out


def auditar_estoque(db) -> int:
    """Contradições ENTRE regras aprendidas: mesma (verba, campo), valores
    diferentes, ambas ativas e consolidadas. Determinístico (sem LLM).
    Retorna quantas pendências novas foram abertas."""
    from infrastructure.database import RegrasAprendidas
    regras = (db.query(RegrasAprendidas)
              .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                      RegrasAprendidas.ativa == True,  # noqa: E712
                      RegrasAprendidas.confianca >= LIMIAR_CONSOLIDADA)
              .order_by(RegrasAprendidas.id).all())
    grupos: dict[str, list] = {}
    for r in regras:
        e0 = _exemplo0(r)
        if not e0.get("verba") or not e0.get("campo"):
            continue
        grupos.setdefault(_generico(e0["verba"], e0["campo"]), []).append(r)
    tratados = _pares_ja_tratados()
    abertas = 0
    for itens in grupos.values():
        # o lado "atual" é o de mais evidência; empate → o mais antigo
        itens.sort(key=lambda r: (-_n_calculos(r), r.id))
        atual = itens[0]
        para_atual = _norm(str(_exemplo0(atual).get("para")))
        for outra in itens[1:]:
            e_o = _exemplo0(outra)
            para_outra = _norm(str(e_o.get("para")))
            # mesmo valor escrito de outro jeito ("30" × "OUTRO_VALOR / 30",
            # data × timestamp com a data entre parênteses) não é contradição
            if para_outra == para_atual or (
                    para_outra and para_atual
                    and (para_outra in para_atual or para_atual in para_outra)):
                continue
            par = f"regras:{atual.id}:{outra.id}"
            if par in tratados:
                continue
            e_a = _exemplo0(atual)
            _gravar_pendencia({
                "tipo": "regras", "par": par,
                "sessao_id": e_o.get("sessao_id") or "",
                "regra_existente": _lado(atual),
                "regra_nova_id": outra.id,
                "regra_nova": _lado(outra),
                "nova_correcao": {
                    "verba": e_o.get("verba"), "campo": e_o.get("campo"),
                    "de": e_o.get("de"), "para": e_o.get("para"),
                    "condicao_sugerida": outra.condicao,
                    "acao_sugerida": outra.acao,
                    "justificativa_llm": e_o.get("justificativa"),
                },
                "pergunta_atual": (
                    f"Duas regras aprendidas divergem sobre «{e_a.get('campo')}» de "
                    f"{e_a.get('verba')}: uma prescreve «{e_a.get('para')}» "
                    f"({_n_calculos(atual)} cálculo(s)) e a outra «{e_o.get('para')}» "
                    f"({_n_calculos(outra)} cálculo(s)). Qual vale — ou o que "
                    "distingue os casos em que cada uma se aplica?"),
            })
            tratados.add(par)
            abertas += 1
    if abertas:
        logger.info("Contradições no estoque de regras: %d pendência(s) aberta(s)", abertas)
    return abertas


def auditar_contra_sistema(db, orchestrator=None, ids: Optional[list] = None) -> int:
    """Contradições entre regras aprendidas e as regras do SISTEMA (o prompt
    da extração). `ids` restringe às regras recém-criadas; sem ele, audita o
    estoque injetável inteiro, em lotes. Retorna as pendências abertas."""
    from infrastructure.database import RegrasAprendidas
    q = (db.query(RegrasAprendidas)
         .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                 RegrasAprendidas.ativa == True))  # noqa: E712
    if ids is not None:
        q = q.filter(RegrasAprendidas.id.in_(list(ids)))
    else:
        q = q.filter(RegrasAprendidas.confianca >= LIMIAR_CONSOLIDADA)
    tratados = _pares_ja_tratados()
    regras = [r for r in q.order_by(RegrasAprendidas.id).all()
              if f"sistema:{r.id}" not in tratados]
    if not regras:
        return 0
    if orchestrator is None:
        from core.llm_orchestrator import LLMOrchestrator
        from infrastructure.config import get_settings
        orchestrator = LLMOrchestrator(settings=get_settings())
    from core.llm_orchestrator import TaskType
    from modules.extraction_v2 import SYSTEM_PROMPT_V2

    por_id = {r.id: r for r in regras}
    abertas = 0
    for i in range(0, len(regras), _LOTE_AUDITORIA):
        lote = regras[i:i + _LOTE_AUDITORIA]
        prompt = (
            "## REGRAS DO SISTEMA (prompt da extração)\n" + SYSTEM_PROMPT_V2
            + "\n\n## REGRAS APRENDIDAS\n"
            + "\n".join(f"#{r.id} — QUANDO {r.condicao.strip()}: {r.acao.strip()}"
                        for r in lote)
            + "\n\n## Tarefa\nAponte as contradições. Responda APENAS JSON."
        )
        try:
            result = orchestrator.complete(
                TaskType.LEARNING_ANALYSIS, prompt,
                system_override=_SYSTEM_AUDITORIA, inject_knowledge=False,
                inject_learned_rules=False, timeout=240, max_tokens=8000)
        except Exception as e:
            logger.warning("auditar_contra_sistema: LLM falhou (%s)", e)
            continue
        achados = result.get("contradicoes") if isinstance(result, dict) else None
        if not isinstance(achados, list):
            continue
        for a in achados:
            if not isinstance(a, dict):
                continue
            try:
                rid = int(str(a.get("regra_id")).lstrip("#"))
            except (TypeError, ValueError):
                continue
            r = por_id.get(rid)
            par = f"sistema:{rid}"
            if r is None or par in tratados:
                continue
            trecho = str(a.get("regra_do_sistema") or "").strip()[:600]
            e0 = _exemplo0(r)
            _gravar_pendencia({
                "tipo": "sistema", "par": par,
                "sessao_id": e0.get("sessao_id") or "",
                "regra_existente": {
                    "id": None, "condicao": "regra geral do sistema (prompt da extração)",
                    "acao": trecho, "confianca": None,
                    "exemplo": {"para": trecho},
                },
                "regra_nova_id": r.id,
                "regra_nova": _lado(r),
                "nova_correcao": {
                    "verba": e0.get("verba"), "campo": e0.get("campo"),
                    "de": e0.get("de"), "para": e0.get("para") or r.acao,
                    "condicao_sugerida": r.condicao, "acao_sugerida": r.acao,
                    "justificativa_llm": e0.get("justificativa"),
                },
                "explicacao_contradicao": str(a.get("explicacao") or ""),
                "pergunta_atual": (
                    "Uma regra aprendida contraria uma regra do sistema. "
                    + str(a.get("explicacao") or "")
                    + " Qual vale — ou em que situação específica a regra "
                      "aprendida se aplica?"),
            })
            tratados.add(par)
            abertas += 1
    if abertas:
        logger.info("Contradições regra aprendida × sistema: %d pendência(s)", abertas)
    return abertas


def auditar_contradicoes(db, orchestrator=None, com_sistema: bool = True) -> dict:
    """Varredura completa do estoque. Best-effort."""
    out = {"entre_regras": 0, "com_sistema": 0}
    try:
        out["entre_regras"] = auditar_estoque(db)
    except Exception as e:
        logger.warning("auditar_estoque: %s", e, exc_info=True)
        out["erro"] = str(e)
    if com_sistema:
        try:
            out["com_sistema"] = auditar_contra_sistema(db, orchestrator)
        except Exception as e:
            logger.warning("auditar_contra_sistema: %s", e, exc_info=True)
            out["erro"] = str(e)
    return out


def auditar_contradicoes_em_background(com_sistema: bool = True) -> None:
    try:
        from infrastructure.database import SessionLocal
        db = SessionLocal()
        try:
            auditar_contradicoes(db, com_sistema=com_sistema)
        finally:
            db.close()
    except Exception as e:
        logger.warning("auditar_contradicoes_em_background: %s", e)


def decidir_conflito(conflito_id: str, decisao: str, db) -> dict:
    """Decisão direta do usuário, sem diálogo: 'manter' (vale o lado atual) ou
    'alterar' (vale o lado novo). A terceira via — particularidade — é
    `responder_conflito`."""
    from infrastructure.database import RegrasAprendidas
    reg = carregar_conflito(conflito_id)
    if reg is None:
        return {"status": "erro", "observacao": "Pendência não encontrada"}
    if reg.get("status") == "resolvido":
        return {"status": "resolvido", "observacao": "Pendência já resolvida"}
    if decisao not in ("manter", "alterar"):
        return {"status": "erro", "observacao": "Decisão inválida"}

    agora = datetime.utcnow()
    tipo = reg.get("tipo") or "correcao"
    feitos: list[str] = []
    try:
        atual = nova = None
        if reg["regra_existente"].get("id"):
            atual = db.query(RegrasAprendidas).filter_by(
                id=reg["regra_existente"]["id"]).first()
        if reg.get("regra_nova_id"):
            nova = db.query(RegrasAprendidas).filter_by(id=reg["regra_nova_id"]).first()

        if tipo == "aceito":
            # cálculo aceito que fez diferente da regra: não há regra nova a criar
            if decisao == "manter":
                feitos.append("regra mantida; o cálculo aceito fica como caso isolado")
            elif atual is not None:
                atual.ativa, atual.atualizado_em = False, agora
                feitos.append("regra desativada: deixa de orientar as próximas extrações")
            else:
                feitos.append("a regra já não existia")
        elif decisao == "manter":
            if nova is not None:
                nova.ativa, nova.atualizado_em = False, agora
                feitos.append("regra divergente desativada")
            else:
                feitos.append("correção divergente não virou regra")
        else:  # alterar
            if atual is not None:
                atual.ativa, atual.atualizado_em = False, agora
                feitos.append("regra anterior desativada")
            if tipo == "correcao":
                nc = reg["nova_correcao"]
                exemplo = {
                    "chave": f"{_norm(nc.get('verba'))}::{_norm(nc.get('campo'))}::"
                             f"{_norm(str(nc.get('para')))}",
                    "sessao_id": reg.get("sessao_id"),
                    "verba": nc.get("verba"), "campo": nc.get("campo"),
                    "de": nc.get("de"), "para": nc.get("para"),
                    "justificativa": f"decisão do calculista (contradição {reg['id']})",
                }
                db.add(RegrasAprendidas(
                    tipo_regra="pjc_definitivo",
                    condicao=str(nc.get("condicao_sugerida")
                                 or f"Verba {nc.get('verba')} presente no cálculo"),
                    acao=str(nc.get("acao_sugerida")
                             or f"usar {nc.get('para')} em {nc.get('campo')}"),
                    exemplos_json=json.dumps([exemplo], ensure_ascii=False),
                    confianca=0.7, ativa=True))
                feitos.append("nova regra criada no lugar")
            elif nova is not None:
                nova.confianca = max(nova.confianca or 0, 0.7)
                nova.atualizado_em = agora
                if tipo == "sistema":
                    exs = json.loads(nova.exemplos_json or "[]") or [{}]
                    exs[0]["prevalece_sobre_sistema"] = True
                    nova.exemplos_json = json.dumps(exs, ensure_ascii=False)
                    reg["revisao_sistema_pendente"] = True
                    feitos.append("regra aprendida passa a prevalecer na extração; "
                                  "revisão da regra do sistema registrada como pendente")
                else:
                    feitos.append("regra divergente confirmada")
        db.commit()
    except Exception as e:
        logger.warning("decidir_conflito(%s): %s", conflito_id, e)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "erro", "observacao": f"Falha ao aplicar ({e})"}

    reg["status"] = "resolvido"
    reg["pergunta_atual"] = None
    reg["resolucao"] = {"em": agora.isoformat() + "Z", "decisao": decisao,
                        "aplicado": "; ".join(feitos)}
    _salvar(reg)
    logger.info("Contradição %s decidida (%s): %s", conflito_id, decisao, "; ".join(feitos))
    return {"status": "resolvido", "observacao": "; ".join(feitos)}
