"""Guia de montagem do JSON em TEMAS — fase 2 do conector MCP (06/12/2026).

O prompt da extração (`SYSTEM_PROMPT_V2`, ~120 mil caracteres) é a fonte única
das regras e NÃO é editado nem copiado aqui: os temas são FATIAS calculadas na
leitura, pelos títulos de seção que o texto já tem. Assim toda correção do
prompt aparece nos temas no mesmo deploy, e a concatenação dos temas reproduz
o prompt caractere a caractere (`tests/test_guia_temas.py`).

Serve ao modo em que a IA do PRÓPRIO usuário faz a extração: em vez de receber
tudo de uma vez, o assistente lê o índice e busca cada tema quando precisa.
"""
from __future__ import annotations

import re

# (prefixo do título da seção, id do tema, nome para o índice) — na ordem do prompt
_MAPA = (
    ("REGRAS ABSOLUTAS", "geral", "Regras gerais, formato dos tipos e estrutura do JSON"),
    ("FORMATO DE TIPOS", "geral", ""),
    ("ESTRUTURA TOP-LEVEL", "geral", ""),
    ("1. PROCESSO", "processo", "Dados do processo e das partes"),
    ("2. PARAMETROS_CALCULO", "parametros", "Parâmetros do cálculo: datas, prescrição, aviso, períodos"),
    ("3. HISTORICO_SALARIAL", "historico_salarial", "Histórico salarial e suas incidências"),
    ("4. VERBAS_PRINCIPAIS", "verbas", "Verbas principais: campos e regras gerais"),
    ("4.1", "verbas_estrategia", "Estratégia de preenchimento: Expresso direto, adaptado ou Manual"),
    ("4.2", "verbas_incidencias", "Incidências por tipo de verba; característica e ocorrência"),
    ("4.3", "verbas_incidencias", ""),
    ("4.4", "verbas_valor", "Valor informado × calculado: fórmula, quantidade, mensalização, tabela por verba"),
    ("4.5", "reflexos", "Reflexos"),
    ("5. CARTAO_DE_PONTO", "cartao_de_ponto", "Cartão de ponto e jornada"),
    ("6. FALTAS", "faltas_ferias", "Faltas e férias"),
    ("7. FGTS", "fgts_inss_ir_honorarios", "FGTS, contribuição social, IR, honorários, custas, correção e juros"),
    ("8. SEÇÕES OPCIONAIS", "opcionais", "Seções opcionais: salário-família, seguro-desemprego, pensão, multas"),
    ("CHECKLIST FINAL", "checklist", "Checklist final antes de entregar o JSON"),
)


def _prompt() -> str:
    from modules.extraction_v2 import SYSTEM_PROMPT_V2
    return SYSTEM_PROMPT_V2


def _tema_do_titulo(titulo: str) -> tuple[str, str] | None:
    for prefixo, tema, nome in _MAPA:
        if titulo.startswith(prefixo):
            return tema, nome
    return None


def temas() -> dict[str, dict]:
    """{id: {"titulo", "texto"}} na ordem do prompt. Os cortes são os títulos
    `# ` e, dentro da seção 4 (a maior), também os `## `. Trecho sem tema
    próprio fica com o tema anterior — nada se perde."""
    src = _prompt()
    ini4 = src.find("\n# 4. ")
    fim4 = src.find("\n# 5. ")
    cortes = [0]
    for m in re.finditer(r"^(#{1,2}) (.+)$", src, re.M):
        if m.group(1) == "#" or (ini4 != -1 and ini4 < m.start() < fim4):
            if _tema_do_titulo(m.group(2)) is not None and m.start() > 0:
                cortes.append(m.start())
    cortes.append(len(src))
    out: dict[str, dict] = {}
    atual = "geral"
    for a, b in zip(cortes, cortes[1:]):
        trecho = src[a:b]
        m = re.match(r"#{1,2} (.+)", trecho)
        achado = _tema_do_titulo(m.group(1)) if m else None
        if achado:
            atual = achado[0]
        t = out.setdefault(atual, {"titulo": "", "texto": ""})
        if achado and achado[1] and not t["titulo"]:
            t["titulo"] = achado[1]
        t["texto"] += trecho
    return out


def indice() -> list[dict]:
    return [{"tema": k, "titulo": v["titulo"], "caracteres": len(v["texto"])}
            for k, v in temas().items()]


def texto_do_tema(tema: str) -> str | None:
    t = temas().get(tema)
    return t["texto"] if t else None
