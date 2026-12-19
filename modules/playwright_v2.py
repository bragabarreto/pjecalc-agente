"""Automação PJE-Calc v2 — consume JSON v2 direto, sem inferências.

Princípios:
1. **Sem inferência**: nenhum default em código. Tudo vem da prévia v2.
2. **Sem auto-correção**: se a Liquidação falha, é porque a prévia tinha erro.
   Pydantic já validou antes — falhas devem ser raras.
3. **1:1 com schema**: cada campo da prévia mapeia para uma chamada DOM específica.
4. **Falha rápido**: campo ausente → erro imediato (não silencioso).
5. **Logs estruturados**: cada fase loga seu progresso para o SSE stream.

Substitui o monólito `playwright_pjecalc.py` (12500 linhas) por uma arquitetura
modular onde cada fase é uma função compacta com responsabilidade única.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable

# Importar models v2
_SCHEMA_PATH = Path(__file__).parent.parent / "docs" / "schema-v2"
if str(_SCHEMA_PATH) not in sys.path:
    sys.path.insert(0, str(_SCHEMA_PATH))

import importlib.util as _il_util

_spec = _il_util.spec_from_file_location(
    "pydantic_models_v2", _SCHEMA_PATH / "99-pydantic-models.py"
)
_pm = _il_util.module_from_spec(_spec)
_spec.loader.exec_module(_pm)

PreviaCalculoV2 = _pm.PreviaCalculoV2
TipoValor = _pm.TipoValor
EstrategiaPreenchimento = _pm.EstrategiaPreenchimento
EstrategiaReflexa = _pm.EstrategiaReflexa
TipoBaseCalculo = _pm.TipoBaseCalculo

logger = logging.getLogger(__name__)


# ─── Helpers ────────────────────────────────────────────────────────────────


def _fmt_br(valor: float | int) -> str:
    """Formata número como BR: 1234.56 → '1.234,56'."""
    return f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_br_prec(valor: float | int, casas: int = 8) -> str:
    """#80-EH: multiplicador/divisor com até `casas` decimais (sem zeros à
    direita, mínimo 2) — o PJE-Calc aceita 8 (mascara_precisao_decimal(this,19,8));
    '1,33' em vez de 1,3333 nas FÉRIAS + 1/3 perdia 0,25 % do valor."""
    try:
        v = float(valor)
    except Exception:
        return _fmt_br(valor)
    txt = f"{v:.{casas}f}".rstrip("0")
    inteiro, _, dec = txt.partition(".")
    dec = (dec + "00")[:max(2, len(dec))]
    inteiro = f"{int(inteiro):,}".replace(",", ".")
    return f"{inteiro},{dec}"


def _split_cnj(numero_processo: str) -> dict:
    """Decompõe número CNJ em campos do form: NNNNNNN-DD.AAAA.J.RR.VVVV."""
    parts = numero_processo.replace("-", ".").split(".")
    return {
        "numero": parts[0],
        "digito": parts[1],
        "ano": parts[2],
        "justica": parts[3],
        "regiao": parts[4],
        "vara": parts[5],
    }


def _cnj_digito_esperado(cnj: dict) -> "str | None":
    """Dígito verificador do número CNJ (Res. CNJ 65/2008, módulo 97 base 10).
    None quando o número não é decomponível em dígitos."""
    try:
        base = cnj["numero"] + cnj["ano"] + cnj["justica"] + cnj["regiao"] + cnj["vara"]
        return f"{98 - (int(base + '00') % 97):02d}"
    except Exception:
        return None


# ─── Classe principal ──────────────────────────────────────────────────────


class FeriasPaginaMortaError(RuntimeError):
    """#80-ES (0001484-16, 06/12/2026): a página Férias virou "Erro Interno"
    no meio da edição (A4J da situação → 500 "row is unavailable"). A fase
    seguia editando uma página sem campos e não salvava nada. Agora a edição
    é interrompida e `_ferias_com_recuperacao` reabre a aba e refaz."""


class ParametrosVerbaAbortadosError(RuntimeError):
    """#80-BY (MARCELA 0000852-87, 23/07/2026) — NÃO REVERTER PARA `return`.

    Os aborts internos de `_configurar_parametros_pos_expresso` (form de
    Alteração não renderizou, verba não encontrada, recoveries esgotados)
    eram `return` SILENCIOSOS: a função retornava normal, o retry ×3 do
    `fase_verbas` (FIX #71) marcava `_cfg_ok=True` e o "🛑 NÃO configurada"
    nunca logava. A verba era PULADA sem ajuste de parâmetros → sem base
    histórico → liquidação bloqueada com "Falta selecionar pelo menos um
    Histórico Salarial" (run 451b187d: 5 verbas puladas nas 3 tentativas,
    todas via "⚠ form ainda não visível após recovery — abortando").

    Agora esses aborts LEVANTAM esta exceção, que o retry ×3 do caller já
    captura: re-ancora a listagem e re-executa a config do zero (F+R, gates
    #80-H, recoveries #80-G/Z/AA todos re-engajam numa conversa fresca).
    Após 3 falhas, o "🛑 NÃO configurada após 3 tentativas" finalmente loga.
    """


class PlaywrightAutomatorV2:
    """Automação PJE-Calc consumindo prévia v2.

    Uso:
        previa = PreviaCalculoV2.model_validate(json_data)
        with PlaywrightAutomatorV2(previa, log_fn=print) as bot:
            bot.run()
            pjc_path = bot.get_pjc_path()
    """

    def __init__(
        self,
        previa: PreviaCalculoV2,
        log_fn: Callable[[str], None] | None = None,
        pjecalc_url: str = "http://localhost:9257/pjecalc",
        sessao_id: str | None = None,
    ):
        self.previa = previa
        self.log = log_fn or (lambda m: logger.info(m))
        self.pjecalc_url = pjecalc_url
        # Sessão do app (UUID) — usado para nomear snapshots de listagem em
        # /tmp/pjecalc_snapshots/<sessao_id>_inicial.json para o endpoint
        # /api/correcao_manual_diff localizar depois.
        self.sessao_id: str | None = sessao_id
        self._page = None
        self._browser = None
        self._pw = None
        self._calculo_url_base: str | None = None
        self._calculo_conversation_id: str | None = None
        self._pjc_path: str | None = None
        # Relatório do Cálculo (Operações > Imprimir, PDF) gerado após a
        # liquidação e salvo ao lado do .PJC (mesmo nome, extensão .pdf).
        self._relatorio_pdf_path: str | None = None
        self._calculo_numero: str | None = None  # ID do cálculo extraído do DOM
        # Proteção do Regerar Sobrescrever (fix THAÍS 10/06/2026): True após a
        # primeira edição de ocorrências (valorDevido) — Regerar global passa
        # a usar somente Manter para não apagar edições.
        self._ocorrencias_editadas: bool = False
        # Modo teste: abre cálculo existente em vez de criar novo.
        # Lido de PJECALC_CALCULO_TESTE (número CNJ do processo, ex: "0000948-78.2021.5.07.0003").
        # Quando definido, `run()` pula `_criar_novo_calculo()` e abre o cálculo existente
        # via Recentes, evitando o problema de FlushMode.MANUAL no H2.
        self._calculo_teste_processo: str | None = os.environ.get("PJECALC_CALCULO_TESTE")
        self._modo_edicao_inicial: bool = False
        # Contexto da verba sendo configurada (usado pelo helper que escolhe
        # a coluna do cartão de ponto — Hs EXT para HE, etc.)
        self._verba_atual_nome: str | None = None
        # Diretório de download dedicado (padrão Calc Machine).
        # O Playwright usa esse path como destino dos downloads do navegador.
        import tempfile as _tempfile, pathlib as _pathlib, time as _time
        self._download_dir: _pathlib.Path = _pathlib.Path(_tempfile.gettempdir()) / f"pjecalc_dl_{int(_time.time())}"
        self._download_dir.mkdir(parents=True, exist_ok=True)

    # ─── Lifecycle ─────────────────────────────────────────────────────────

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        # Firefox preferences para download silencioso (sem dialog) no dir custom
        firefox_prefs = {
            "browser.download.folderList": 2,
            "browser.download.manager.showWhenStarting": False,
            "browser.download.dir": str(self._download_dir),
            "browser.helperApps.neverAsk.saveToDisk": (
                "application/zip,application/x-zip-compressed,application/octet-stream,"
                "application/pdf,application/x-pjc,application/x-download"
            ),
            "pdfjs.disabled": True,
            "browser.download.useDownloadDir": True,
        }
        self._browser = self._pw.firefox.launch(headless=True, firefox_user_prefs=firefox_prefs)
        ctx = self._browser.new_context(
            accept_downloads=True,
            viewport={"width": 1280, "height": 800},
        )
        self._page = ctx.new_page()
        # Auto-aceitar dialogs nativos (confirm/alert/prompt) — fallback caso
        # alguma página caia em window.confirm em vez do jConfirm modal.
        # Sem isso, o save fica pendente esperando interação humana.
        self._page.on("dialog", lambda d: d.accept())
        self.log(f"✓ Browser Firefox iniciado (download dir: {self._download_dir})")
        return self

    def __exit__(self, *args):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    # ─── Snapshot de campos para DOM-diff em correção manual ───────────────

    def capturar_snapshot_listagem_verbas(self) -> dict:
        """Captura o estado da listagem de Verbas no PJE-Calc.

        Usado para registrar o snapshot inicial antes de oferecer edição
        manual ao usuário e, depois, comparar com o estado final para
        gerar `CorrecaoUsuario` automaticamente (sem o usuário precisar
        descrever em texto livre).

        Retorna um dict serializável com:
          - `linhas`: lista de strings (texto completo de cada <tr> com
            input verbaSelecionada na listagem)
          - `reflexos_ativos`: lista de ids dos reflexos marcados
          - `valor_total`: texto do rodapé com o total da listagem (se houver)
          - `mensagens`: mensagens JSF visíveis no momento (pendências, erros)
          - `url`: URL atual (para verificação de contexto Seam)
        """
        try:
            return self._page.evaluate("""() => {
                const trs = [...document.querySelectorAll('tr')];
                const linhas = trs
                    .filter(tr => tr.querySelector('input[id*=":verbaSelecionada"]'))
                    .map(tr => (tr.textContent||'').replace(/\\s+/g,' ').trim())
                    .filter(t => t);
                const reflexos = [...document.querySelectorAll('input[id*=":listaReflexo:"][id$=":ativo"]')]
                    .filter(c => c.checked)
                    .map(c => c.id);
                const total_el = document.querySelector('[id*=":totalDevido"], [id*=":total"], [id$=":valorTotal"]');
                const total = total_el ? (total_el.value || total_el.textContent || '').trim() : null;
                const msgs = [...document.querySelectorAll('.rf-msgs-detail,.rf-msgs-sum,.rich-message-detail')]
                    .map(e => (e.textContent||'').trim()).filter(t => t).slice(0, 10);
                return {
                    linhas: linhas,
                    reflexos_ativos: reflexos,
                    valor_total: total,
                    mensagens: msgs,
                    url: location.href.split('#')[0]
                };
            }""")
        except Exception as e:
            self.log(f"  ⚠ Falha capturar snapshot de verbas: {e}")
            return {"erro": str(e), "linhas": [], "reflexos_ativos": [], "mensagens": []}

    # ─── Pipeline principal ────────────────────────────────────────────────

    def run(self) -> str | None:
        """Executa pipeline completo. Retorna caminho do .PJC ou None.

        Cada fase é envolvida em try/except — falha em uma fase não aborta
        o pipeline. Loga erro e continua para a próxima. Liquidação tenta
        rodar mesmo com fases anteriores parciais (PJE-Calc reporta
        pendências e o usuário corrige manualmente).
        """
        self.log("══ Iniciando automação v2 ══")
        self._abrir_pjecalc()

        # ── Inicialização do cálculo ───────────────────────────────────────────
        if self._calculo_teste_processo:
            self.log(f"  [TESTE] Abrindo cálculo existente: proc={self._calculo_teste_processo}")
            ok_teste = self._reabrir_calculo_via_recentes(
                processo_override=self._calculo_teste_processo
            )
            if ok_teste:
                self._modo_edicao_inicial = True
                self.log(f"  ✓ [TESTE] Modo edição ativo via Recentes — conv={self._calculo_conversation_id}")
            else:
                self.log("  ⚠ [TESTE] Não encontrado nos Recentes — tentando Buscar...")
                ok_buscar = self._reabrir_via_buscar(
                    processo_override=self._calculo_teste_processo
                )
                if ok_buscar:
                    self._modo_edicao_inicial = True
                    self.log(f"  ✓ [TESTE] Modo edição ativo via Buscar — conv={self._calculo_conversation_id}")
                else:
                    self.log("  ⚠ [TESTE] Cálculo teste não encontrado (Recentes + Buscar) — criando novo")
                    self._criar_novo_calculo()
        else:
            self._criar_novo_calculo()

        def _run_fase(nome, fn, condicao=True):
            if not condicao:
                return
            try:
                fn()
            except Exception as e:
                import traceback
                self.log(f"⚠ {nome} falhou: {type(e).__name__}: {str(e)[:200]}")
                self.log(f"   (continuando com próxima fase para tentar Liquidação)")

        # ── Sequência de fases — ordem crítica ────────────────────────────────
        # ARQUITETURA SEAM — DOIS MODOS DE CONVERSA:
        #
        # CRIAÇÃO (conv=6): criado por "Cálculo > Novo". Nesse modo:
        #   - Menu lateral mostra apenas itens globais (não per-seção).
        #   - URL nav para fgts.jsf, inss.jsf etc. retorna frame vazia (beans não init).
        #   - Apenas HistoricoSalarialMB e CalculoMB inicializam via URL nav.
        #   - calculoAberto.calculo = null → Export NPE.
        #
        # EDIÇÃO (conv=novo via Recentes): criado ao reabrir o cálculo da lista.
        #   - Menu lateral mostra TODOS os itens per-seção.
        #   - FgtsMB, InssMB, IrpfMB, HonorariosMB, ApresentadorExportacao todos ok.
        #   - calculoAberto.calculo corretamente populado → Export funciona.
        #
        # ESTRATÉGIA:
        #   1. Fase 1 salva o processo (cria registro no DB → aparece em Recentes).
        #   2. Reabrir via Recentes → troca para conv_edit (modo edição).
        #   3. Fases 2-3 em conv_edit (Parâmetros + Histórico).
        #   4. Fases 5-13 em conv_edit (FGTS/CS/IRPF/Honorários/Custas/Correção).
        #   5. Fase 4 (Verbas/Expresso) → Seam cria conv_expresso.
        #   6. Liquidação + Export em conv_expresso (calculoAberto ok via edit mode).
        _run_fase("Fase 1 (Processo)", self.fase_processo)
        _run_fase("Fase 2 (Parâmetros)", self.fase_parametros_calculo)

        # ── Reabrir via Recentes (criação → edição) ──────────────────────────
        # Após Fase 2 (segunda save) o H2 DB tem o cálculo commitado.
        # Navegamos para principal.jsf e tentamos reabrir via Recentes para
        # obter uma nova conv em modo edição onde TODOS os beans Seam inicializam.
        # Em sessões FRESCAS (sem calcs anteriores), Recentes pode estar vazio
        # mesmo após Fase 2 — nesse caso continuamos em modo criação e aceitamos
        # que FGTS/CS/IRPF/Honorários podem retornar frames vazias (graceful skip).
        # EXCEÇÃO: modo PJECALC_CALCULO_TESTE — já estamos em edição desde o início.
        if self._modo_edicao_inicial:
            self.log("  ℹ [TESTE] Já em modo edição — skip transição Recentes pós-Fase2")
        else:
            try:
                self.log("  → Tentando transição criação→edição via Recentes...")
                ok_recentes = self._reabrir_calculo_via_recentes()
                if ok_recentes:
                    self.log(f"  ✓ Modo edição ativo — conv={self._calculo_conversation_id}")
                else:
                    self.log("  ⚠ Recentes vazio — continuando em modo criação")
            except Exception as e_rec:
                self.log(f"  ⚠ Recentes erro: {e_rec} — continuando")

        # ORDEM CONFORME MANUAL OFICIAL PJE-Calc (§"Sequencia de Preenchimento
        # Recomendada"): 1.Dados → **2.Faltas → 3.Férias** → 4.Histórico →
        # 5.Verbas → 6.Cartão → … → FGTS → CS → IRPF → Honorários → Custas →
        # Correção → Liquidar
        #
        # ⚠ #80-DH — FALTAS e FÉRIAS foram MOVIDAS para cá (antes do Histórico),
        # que é onde o manual as coloca. Estavam como fases 6 e 7, DEPOIS das
        # Verbas, e o comentário antigo afirmava seguir o manual — não seguia.
        #
        # Por que a ordem importa, e não é preciosismo:
        #  • as ocorrências da verba de FÉRIAS são geradas na fase de Verbas a
        #    partir do que a ABA diz naquele momento. Ajustar a aba DEPOIS deixa
        #    as ocorrências com o gozo antigo, e a liquidação bloqueia com "Os
        #    períodos de gozo de férias gravados nas ocorrências das verbas não
        #    podem divergir dos registros de férias gozadas constantes da página
        #    Férias" (0000763-64 e 0000382-56, 09–10/09/2026);
        #  • as FALTAS injustificadas mudam o PRAZO de cada período aquisitivo
        #    (manual §7: 5 faltas→30 dias, 14→24, 23→18, 32→12, >32→perdidas),
        #    logo têm de estar lançadas antes de a aba ser conferida;
        #  • a aba é derivada de admissão/desligamento (fase 1) — não depende de
        #    verba alguma, então nada obriga a deixá-la para o fim. Rodá-la cedo
        #    ainda pega uma conversa Seam nova, em vez da 5ª reabertura.
        #
        # Verbas vêm ANTES de FGTS/CS/IRPF porque essas fases precisam que a base de
        # cálculo (verbas + reflexos) esteja populada — sem isso o PJE-Calc não
        # inicializa os beans dependentes e renderiza as páginas sem campos.
        #
        # Como Verbas muda o conv_id (cada Expresso cria nova conv), reabrir via
        # Recentes APÓS verbas para restaurar conv estável com tudo populado.
        # #80-DH: Faltas e Férias ANTES do Histórico/Verbas (manual §"Sequência")
        _run_fase("Fase 2a (Faltas)", self.fase_faltas, bool(self.previa.faltas))
        _run_fase("Fase 2b (Férias)", self._ferias_com_recuperacao,
                  bool(self.previa.ferias.periodos))
        _run_fase("Fase 3 (Histórico)", self.fase_historico_salarial)
        # CARTÃO DE PONTO ANTES DE VERBAS (reordenação 18/05/2026):
        # O manual oficial CSJT (§9.7) sugere Verbas antes de Cartão, mas
        # para verbas com `quantidade.tipo=IMPORTADA_DO_CARTAO` (HE, intervalo
        # intrajornada/interjornada, adicional noturno), o dropdown de
        # colunas (Hs EXT, Hs Intrajornada, etc.) só popula APÓS o cartão
        # estar criado E APURADO. Por isso reordenamos: criar cartão +
        # apurar PRIMEIRO, depois criar verbas — assim na Fase 5 Verbas o
        # bot pode setar IMPORTADA_DO_CARTAO + Hs EXT diretamente no
        # formulário Parâmetros, sem precisar "revisitar".
        _run_fase("Fase 4 (Cartão Ponto)", self.fase_cartao_de_ponto,
                  bool(self.previa.cartao_de_ponto) or bool(getattr(self.previa, "cartoes_de_ponto", None)))
        # #80-R (MARIA THAYSNARA 0000632-89, 27/06/2026): apuração de cartão
        # pesado (130+ overrides × 61 meses 12x36) executa Drools que leva
        # >60s na VM pequena, segurando o @Synchronized apresentadorVerbaDeCalculo.
        # Se o bot inicia a Fase 5 antes do Drools terminar, TODA a listagem de
        # verbas vem vazia (LockTimeout → conversa Seam morta → NPE em
        # carregarBasesParaPrincipal:559). Gate aqui garante servidor ocioso
        # antes de navegar a verba-calculo.xhtml. ciclos=80 → até ~2min de espera.
        _tem_cartao = bool(self.previa.cartao_de_ponto) or bool(getattr(self.previa, "cartoes_de_ponto", None))
        if _tem_cartao:
            self._aguardar_servidor_ocioso("pós-apuração cartão (#80-R)", ciclos=80)
        _run_fase("Fase 5 (Verbas)", self.fase_verbas)
        # Fechar+Reabrir pós-Verbas: força @End da outer conv para commit
        # dos saves em DB. Sem isso, os dados ficam presos na transação Seam
        # e Liquidar (em conv fresca) lê estado stale.
        try:
            self._fechar_e_reabrir_calculo("pós-Verbas")
        except Exception as e:
            self.log(f"  ⚠ Fechar+Reabrir pós-Verbas falhou: {e}")
        # Correções pós-Recentes que dependem da listagem (modo edição):
        # - Editar histórico default p/ CS + proporcionalizarINSS
        # - Fixar valorDevido em verbas INFORMADO
        _run_fase("Fase 5.5 (Correções pós-Recentes)", self.fase_pos_recentes_correcoes)
        # Fechar+Reabrir pós-Correções: commit das edições de histórico CS +
        # valorDevido em verbas INFORMADO ao DB antes de prosseguir
        try:
            self._fechar_e_reabrir_calculo("pós-Correções")
        except Exception as e:
            self.log(f"  ⚠ Fechar+Reabrir pós-Correções falhou: {e}")
        _run_fase("Fase 8 (FGTS)", self.fase_fgts)
        _run_fase("Fase 9 (CS/INSS)", self.fase_contribuicao_social)
        _run_fase("Fase 10 (IRPF)", self.fase_imposto_de_renda)
        # Fases das 5 seções com schema novo (skip por omissão — JSON null = pula)
        _run_fase("Fase 10a (Salário-Família)", self.fase_salario_familia, bool(self.previa.salario_familia))
        _run_fase("Fase 10b (Seguro-Desemprego)", self.fase_seguro_desemprego, bool(self.previa.seguro_desemprego))
        _run_fase("Fase 10c (Previdência Privada)", self.fase_previdencia_privada, bool(self.previa.previdencia_privada))
        _run_fase("Fase 10d (Pensão Alimentícia)", self.fase_pensao_alimenticia, bool(self.previa.pensao_alimenticia))
        _run_fase("Fase 11 (Honorários)", self.fase_honorarios, bool(self.previa.honorarios))
        _run_fase("Fase 11b (Multas/Indenizações)", self.fase_multas_indenizacoes, bool(self.previa.multas_indenizacoes))
        _run_fase("Fase 12 (Custas)", self.fase_custas_judiciais)
        _run_fase("Fase 13 (Correção/Juros)", self.fase_correcao_juros_multa)

        # Fechar+Reabrir pré-Liquidar: força @End de toda a outer conv para
        # commit de TODAS as saves de fases 6-13 (Faltas/Férias/FGTS/CS/IRPF/
        # Custas/Honorários/Correção). Sem isso, Liquidar abre conv fresca
        # que lê DB stale.
        try:
            self._fechar_e_reabrir_calculo("pré-Liquidar")
        except Exception as e:
            self.log(f"  ⚠ Fechar+Reabrir pré-Liquidar falhou: {e}")

        # Liquidação — tenta mesmo com fases parciais
        try:
            return self.fase_liquidar_e_exportar()
        except Exception as e:
            self.log(f"⚠ Liquidação falhou: {e}")
            return None

    # ─── Helpers DOM ───────────────────────────────────────────────────────

    def _preencher(self, dom_id: str, valor: Any, obrigatorio: bool = True) -> None:
        """Preenche input por DOM ID (sufixo). Falha se obrigatório e DOM ausente.

        Pula silenciosamente se o elemento está `disabled` (campo já auto-preenchido
        pelo JSF, ex.: `justica` que é sempre "5" / Justiça do Trabalho).

        Para campos `*InputDate` ou `competencia*InputDate`: usa padrão especial
        focus → type sequencial → press Tab para disparar o blur do RichFaces
        Calendar e garantir que o backing bean receba o valor. Sem isso, o save
        falha com "Campo obrigatório: <data>" porque o calendar aceita o input
        mas não submete o valor ao server (bug documentado 12/05/2026).
        """
        if valor is None or valor == "":
            if obrigatorio:
                raise ValueError(f"Campo obrigatório vazio: {dom_id}")
            return
        sel = f"[id$='{dom_id}']"
        loc = self._page.locator(sel)
        if loc.count() == 0:
            if obrigatorio:
                raise RuntimeError(f"DOM ID não encontrado: {dom_id}")
            self.log(f"  ⚠ {dom_id} não existe — pulando")
            return
        # Pular se elemento está disabled (auto-preenchido pelo JSF)
        try:
            el = loc.first
            if not el.is_enabled():
                # Verifica se valor atual já casa com o desejado
                try:
                    valor_atual = el.input_value(timeout=1000)
                except Exception:
                    valor_atual = None
                if str(valor) == str(valor_atual):
                    self.log(f"  ⊙ {dom_id} = {valor} (já preenchido / disabled)")
                    return
                self.log(
                    f"  ⚠ {dom_id} disabled — atual={valor_atual!r}, desejado={valor!r} (pulando)"
                )
                return
        except Exception:
            pass

        # ⚠ #80-O (0000712-53, 27/06/2026): RESPEITAR o maxlength do campo.
        # _preencher seta via JS `el.value=...` (abaixo), que BYPASSA o maxlength
        # que o browser normalmente impõe ao digitar. Campos como `descricao`
        # (Nome) têm maxlength=50; verbas expresso_adaptado com nome longo (>50,
        # ex.: "INDENIZAÇÃO — INTERVALO INTRAJORNADA (45 MIN/PLANTÃO + 50%)" = 59)
        # eram setadas INTEIRAS → o servidor REJEITAVA o SAVE por validação de
        # tamanho, de forma SILENCIOSA (o rich:message do campo não entra no
        # re-render) → form sem sucesso E sem erro → bot Cancelava → base e
        # parâmetros DESCARTADOS → liquidação "Falta histórico"/"valor zero".
        # Truncar ao maxlength resolve (é o que o PJE-Calc aceita no campo).
        try:
            _maxlen = loc.first.get_attribute("maxlength")
            if _maxlen and str(_maxlen).strip().isdigit():
                _ml = int(_maxlen)
                if _ml > 0 and len(str(valor)) > _ml:
                    _orig = str(valor)
                    valor = str(valor)[:_ml]
                    self.log(f"  ✂ #80-O {dom_id} truncado a maxlength={_ml}: {_orig!r} → {valor!r}")
        except Exception:
            pass

        # Detectar campo de data RichFaces Calendar
        is_data_field = dom_id.lower().endswith("inputdate") or "data" in dom_id.lower()
        if is_data_field:
            self._preencher_data_richfaces(loc.first, dom_id, str(valor))
        else:
            # CRÍTICO (descoberto 19/05/2026 via teste manual no PJE-Calc):
            #
            # Playwright `fill()` + `press("Tab")` NÃO persiste inputs text em
            # certos contextos JSF a4j. Estado pós-save:
            #   descricao escrito 'INDENIZAÇÃO SUBSTITUTIVA DE REFEIÇÃO'
            #   → persistido no DB como 'RESTITUIÇÃO / INDENIZAÇÃO DE DESPESA' (canonical)
            #   → o backing bean NUNCA recebeu o valor escrito
            #
            # Mas via JS direto (el.value=...; dispatch input/change/blur) +
            # click salvar → PERSISTE corretamente.
            #
            # Por quê? Hipóteses (descobertas observacionais):
            #   - fill() do Playwright muda o value mas só dispara `input` event
            #   - press("Tab") dispara keydown trusted, mas o `blur` natural pode
            #     ser interceptado por algum handler intermediário (modais? popups?)
            #   - JSF a4j em alguns inputs (descricao tem onblur listener) precisa
            #     do `change` event dispatch explícito, não apenas blur
            #
            # SOLUÇÃO comprovada: JS direto setando value + dispatch events
            # explícitos (input, change, blur). É o mesmo que o navegador faz
            # mas garantido.
            real_id = None
            try:
                real_id = loc.first.get_attribute("id")
            except Exception:
                pass
            ok = False
            if real_id:
                try:
                    ok = self._page.evaluate(
                        """({id, valor}) => {
                            const el = document.getElementById(id);
                            if (!el) return false;
                            el.focus();
                            // Para inputs com mascara (currencyMask), o focus
                            // pode ativar listener — aguardar 1 tick antes de setar.
                            el.value = valor;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('blur', {bubbles: true}));
                            return true;
                        }""",
                        {"id": real_id, "valor": str(valor)},
                    )
                except Exception as e:
                    self.log(f"  ⚠ {dom_id} via JS: {e}")
            if not ok:
                # Fallback para fill() + Tab (caso JS falhe)
                try:
                    loc.first.focus()
                    loc.first.fill(str(valor))
                    loc.first.press("Tab")
                except Exception as e:
                    self.log(f"  ⚠ {dom_id} fallback: {e}")
            self.log(f"  ✓ {dom_id} = {valor}")

    def _preencher_data_richfaces(self, locator, dom_id: str, valor: str) -> None:
        """Preenche um campo `<rich:calendar>` corretamente.

        Em RichFaces 3.3.x o calendar tem um InputDate visível + hidden inputs.
        O backing bean só recebe o valor se o `onchange` AJAX for disparado.
        Setar `value` via JavaScript + dispatch nativo de `change` é mais
        confiável que keyboard events (que podem ser interceptados pelo popup).
        """
        # Resolver elemento element handle do locator
        try:
            locator.scroll_into_view_if_needed(timeout=2000)
        except Exception:
            pass

        # Capturar id real do elemento
        try:
            real_id = locator.get_attribute("id")
        except Exception:
            real_id = None
        if not real_id:
            self.log(f"  ⚠ data {dom_id}: id não obtido — fallback fill")
            try:
                locator.fill(valor)
            except Exception:
                pass
            return

        # Estratégia JS: setar value + disparar evento change que o RichFaces escuta
        # No RichFaces 3.3.x, o calendar tem um listener .onchange registrado no input
        # InputDate. Setar value + disparar change + blur faz o handler rodar.
        ok = self._page.evaluate(
            """({id, valor}) => {
                const el = document.getElementById(id);
                if (!el) return 'no-element';
                // Setar valor diretamente
                el.value = valor;
                // Disparar todos os eventos relevantes em sequência
                ['focus','input','keyup','change','blur'].forEach(evt => {
                    try {
                        el.dispatchEvent(new Event(evt, {bubbles: true, cancelable: true}));
                    } catch (e) {}
                });
                // Tentar API RichFaces se disponível (calendar component)
                try {
                    if (typeof RichFaces !== 'undefined' && RichFaces.calendar) {
                        // O hidden input pode estar em id_input ou similar
                        const hid = document.getElementById(id.replace(/InputDate$/, ''));
                        if (hid) {
                            hid.value = valor;
                            hid.dispatchEvent(new Event('change', {bubbles: true}));
                        }
                    }
                } catch (e) {}
                return 'ok';
            }""",
            {"id": real_id, "valor": valor},
        )
        # Aguardar AJAX a4j que o onchange dispara
        self._aguardar_ajax(3000)
        self._page.wait_for_timeout(500)
        # Verificar se valor está realmente no DOM
        try:
            valor_atual = locator.input_value(timeout=1000)
            if valor_atual == valor:
                self.log(f"  ✓ {dom_id} = {valor} (data: js+events, confirmed)")
                return
            else:
                self.log(f"  ⚠ data {dom_id}: setou={valor!r} mas DOM tem={valor_atual!r}")
        except Exception:
            pass

        # Fallback: tentar fill + Tab — e VERIFICAR (#80-EL: o "✓ fallback"
        # era logado às cegas; no 0001484-16 o DOM seguiu com o default).
        try:
            locator.fill(valor)
            locator.press("Tab")
            self._aguardar_ajax(3000)
            try:
                _apos = locator.input_value(timeout=1000)
            except Exception:
                _apos = None
            if _apos == valor:
                self.log(f"  ✓ {dom_id} = {valor} (data: fallback fill+Tab, confirmed)")
            else:
                self.log(f"  ⚠ data {dom_id}: fallback fill+Tab NÃO confirmou "
                         f"(desejado={valor!r}, DOM={_apos!r})")
        except Exception as e:
            self.log(f"  ⚠ {dom_id}: fallback falhou: {e}")

    def _marcar_radio(self, dom_id: str, valor: str, obrigatorio: bool = False) -> None:
        """Marca um radio JSF simulando ação humana real.

        CRÍTICO (descoberto 18/05/2026 sessão cecf7937): JSF a4j:support
        diferencia eventos `isTrusted=true` (gerados pelo navegador real) de
        eventos sintéticos `dispatchEvent(new Event(...))`. Em verbas
        EXPRESSO_ADAPTADO com transição `valor=CALCULADO→INFORMADO`, o
        backing bean Seam IGNORA mudanças disparadas por click(force=True) +
        dispatchEvent, mantendo `valorDaVerba=CALCULADO` no servidor enquanto
        o cliente vê INFORMADO → save silenciosamente rejeitado (URL fica em
        verba-calculo.jsf sem mensagem de sucesso, sem erro JSF visível).

        SOLUÇÃO: simular ação humana com scroll → hover → click SEM force.
        Playwright aguarda o elemento ficar `actionable` e dispara eventos
        TRUSTED que o a4j:support aceita corretamente.

        Fallback com force=True + dispatchEvent só como último recurso
        (cenários onde o radio está coberto por overlay invisível).
        """
        # Tentar id*= primeiro (radios com id fixo); fallback name*= (JSF com IDs dinâmicos j_id*)
        for sel in (
            f"input[type='radio'][id*='{dom_id}'][value='{valor}']",
            f"input[type='radio'][name*='{dom_id}'][value='{valor}']",
        ):
            loc = self._page.locator(sel)
            if loc.count() == 0:
                continue
            target = loc.first
            # Estratégia 1: click humano (scroll → hover → click sem force).
            # Gera evento isTrusted=true que o JSF aceita.
            try:
                target.scroll_into_view_if_needed(timeout=3000)
                self._page.wait_for_timeout(100)
                target.hover(timeout=3000)
                self._page.wait_for_timeout(80)
                target.click(timeout=5000)
                self.log(f"  ✓ radio {dom_id} = {valor}")
                return
            except Exception as e:
                self.log(f"  ⚠ radio {dom_id}={valor}: click humano falhou ({e}) — tentando fallback")
            # Estratégia 2: fallback JS por SELETOR — robusto a detachment.
            # ⚠ #80-H (GEOVANA): quando o A4J re-renderiza o radio, o
            # `target.click(force=True)` do locator dava TIMEOUT 30s ("element
            # detached from the DOM") e ENGOLIA o dispatchEvent que vinha
            # depois → multaDoFgts=40%, geraReflexo, tipoDaQuantidade do reflexo
            # ficavam sem setar. Fix: consultar o radio por SELETOR via
            # page.evaluate (não pelo locator preso ao handle antigo) e setar
            # checked + change — funciona mesmo com o elemento re-renderizado.
            # NÃO regride o radio `valor` (CALCULADO/INFORMADO, que exige evento
            # trusted): a Estratégia 1 (human click) continua sendo a 1ª
            # tentativa; este fallback só roda se ela falhar — caso em que era
            # falha total de qualquer forma.
            try:
                _ok_js = self._page.evaluate(
                    """(args) => {
                        const dom_id = args[0], valor = args[1];
                        const r = document.querySelector(
                            "input[type=radio][id*='"+dom_id+"'][value='"+valor+"'], "+
                            "input[type=radio][name*='"+dom_id+"'][value='"+valor+"']"
                        );
                        if (!r) return false;
                        r.checked = true;
                        r.dispatchEvent(new Event('change', {bubbles: true}));
                        return true;
                    }""",
                    [dom_id, valor],
                )
                if _ok_js:
                    self._aguardar_ajax(3000)
                    self.log(f"  ✓ radio {dom_id} = {valor} (fallback JS dispatchEvent)")
                    return
                self.log(f"  ⚠ radio {dom_id}={valor}: fallback JS não achou o radio")
            except Exception as e:
                self.log(f"  ⚠ radio {dom_id}={valor}: fallback também falhou ({e})")
        if obrigatorio:
            raise RuntimeError(f"Radio não encontrado: {dom_id}={valor}")
        self.log(f"  ⚠ radio {dom_id}={valor} não encontrado — pulando")

    def _marcar_checkbox(self, dom_id: str, marcado: bool) -> None:
        """Marca checkbox JSF — pula silenciosamente se disabled e usa click humano.

        Disabled checkboxes (ex.: aplicarProporcionalidadeAoValorDevido para
        verbas onde isPermiteAplicarPropocionalidadeAoValorDevido()=false)
        com click(force=True) ainda alteravam o DOM, mas o backing bean
        REJEITAVA a alteração — silenciosamente fazendo o save falhar sem
        mensagem de erro visível (observado em 18/05/2026 sessão cecf7937,
        v06 INDENIZAÇÃO REFEIÇÃO).
        """
        for sel in (
            f"input[type='checkbox'][id='formulario:{dom_id}']",
            f"input[type='checkbox'][id$=':{dom_id}']",
            f"input[type='checkbox'][id$='{dom_id}']",
        ):
            loc = self._page.locator(sel)
            if loc.count() == 0:
                continue
            try:
                target = loc.first
                # Pular se disabled — JSF não atualiza o bean para checkboxes
                # disabled mesmo se o DOM mudar via click(force)
                try:
                    if not target.is_enabled():
                        atual = target.is_checked()
                        if atual == marcado:
                            self.log(f"  ⊙ checkbox {dom_id} = {marcado} (disabled, valor atual coincide)")
                        else:
                            self.log(
                                f"  ⊙ checkbox {dom_id} disabled — atual={atual}, desejado={marcado} (não aplicável a esta verba, pulando)"
                            )
                        return
                except Exception:
                    pass
                # Click humano (trusted) — mesmo padrão dos radios
                if target.is_checked() != marcado:
                    try:
                        target.scroll_into_view_if_needed(timeout=2000)
                        self._page.wait_for_timeout(80)
                        target.click(timeout=4000)
                    except Exception:
                        target.click(force=True)  # fallback overlay
                self.log(f"  ✓ checkbox {dom_id} = {marcado}")
                return
            except Exception as e:
                self.log(f"  ⚠ checkbox {dom_id}: {e} — tentando próximo seletor")
                continue
        self.log(f"  ⚠ checkbox {dom_id} não existe ou não é checkbox — pulando")

    def _selecionar(self, dom_id: str, valor: str, obrigatorio: bool = False) -> None:
        loc = self._page.locator(f"select[id$='{dom_id}']")
        if loc.count() == 0:
            if obrigatorio:
                raise RuntimeError(f"Select não encontrado: {dom_id}")
            self.log(f"  ⚠ select {dom_id} não encontrado — pulando")
            return
        try:
            loc.first.select_option(value=valor)
        except Exception:
            try:
                loc.first.select_option(label=valor)
            except Exception as e:
                # #80-BH (0000556-65, 13/07/2026) — match NORMALIZADO (sem
                # acento/caixa/espaços duplicados). A prévia traz nomes ASCII
                # ("ULTIMA REMUNERACAO") mas o PJE-Calc lista o histórico
                # default ACENTUADO ("ÚLTIMA REMUNERAÇÃO") — o match exato
                # falhava, a base da verba nunca era selecionada e a
                # liquidação bloqueava com "Falta selecionar pelo menos um
                # Histórico Salarial". Só seleciona se o match for ÚNICO.
                try:
                    alvo_val = self._page.evaluate(
                        """(args) => {
                            const [suf, alvo] = args;
                            const norm = s => (s||'').normalize('NFD')
                                .replace(/[\\u0300-\\u036f]/g,'')
                                .replace(/\\s+/g,' ').trim().toUpperCase();
                            const sel = [...document.querySelectorAll('select')]
                                .find(s => (s.id||'').endsWith(suf));
                            if (!sel) return null;
                            const m = [...sel.options].filter(o =>
                                norm(o.label || o.textContent) === norm(alvo) ||
                                norm(o.value) === norm(alvo));
                            return m.length === 1 ? m[0].value : null;
                        }""",
                        [dom_id, valor],
                    )
                except Exception:
                    alvo_val = None
                if alvo_val is not None:
                    try:
                        loc.first.select_option(value=alvo_val)
                        self.log(f"  ✓ select {dom_id} = {valor} (#80-BH match normalizado → value={alvo_val!r})")
                        return
                    except Exception as e2:
                        e = e2
                self.log(f"  ⚠ select {dom_id}={valor}: {e} — pulando")
                return
        self.log(f"  ✓ select {dom_id} = {valor}")

    # ─── Helpers comparativos (espelho fiel do JSON) ──────────────────────
    # Princípio (CLAUDE.md): a prévia é espelho do PJE-Calc. O bot lê o estado
    # atual do DOM e só dispara mudança quando difere do JSON. Evita AJAX
    # desnecessário que pode resetar o backing bean Seam (mudarCaracteristica
    # etc.) e funciona uniformemente para Expresso ou Manual.

    def _setar_text_se_diferente(self, dom_id: str, valor_desejado: Any, obrigatorio: bool = False) -> bool:
        """Preenche input text só se valor atual != desejado. Retorna True se mudou."""
        if valor_desejado is None or valor_desejado == "":
            return False
        try:
            loc = self._page.locator(f"[id$='{dom_id}']")
            if loc.count() == 0:
                if obrigatorio:
                    raise RuntimeError(f"DOM ID não encontrado: {dom_id}")
                return False
            atual = loc.first.input_value(timeout=1500)
            if str(atual).strip() == str(valor_desejado).strip():
                return False
            self._preencher(dom_id, valor_desejado, obrigatorio=False)
            return True
        except Exception as e:
            self.log(f"  ⚠ {dom_id} comparativo: {e}")
            return False

    def _marcar_radio_se_diferente(self, name_suffix: str, valor_desejado: str, obrigatorio: bool = False) -> bool:
        """Marca radio só se o atualmente checked != valor_desejado.

        Procura todos os inputs[type=radio][id*=name_suffix] e verifica qual
        está checked. Se for o desejado, skip. Senão, clica via _marcar_radio
        (que usa click humano + jConfirm silenciado).
        """
        try:
            atual = self._page.evaluate(
                """(nameSuf) => {
                    const radios = [...document.querySelectorAll('input[type="radio"]')]
                        .filter(r => (r.id || '').indexOf(nameSuf) >= 0 || (r.name || '').indexOf(nameSuf) >= 0);
                    const checked = radios.find(r => r.checked);
                    return checked ? checked.value : null;
                }""",
                name_suffix,
            )
            if atual == valor_desejado:
                return False
            self._marcar_radio(name_suffix, valor_desejado, obrigatorio=obrigatorio)
            return True
        except Exception as e:
            self.log(f"  ⚠ radio {name_suffix} comparativo: {e}")
            return False

    def _marcar_checkbox_se_diferente(self, dom_id: str, marcado_desejado: bool) -> bool:
        """Marca/desmarca checkbox só se estado atual != desejado."""
        try:
            loc = self._page.locator(
                f"input[type='checkbox'][id$=':{dom_id}'], input[type='checkbox'][id$='{dom_id}']"
            )
            if loc.count() == 0:
                return False
            atual = loc.first.is_checked()
            if atual == bool(marcado_desejado):
                return False
            self._marcar_checkbox(dom_id, marcado_desejado)
            return True
        except Exception as e:
            self.log(f"  ⚠ checkbox {dom_id} comparativo: {e}")
            return False

    def _selecionar_se_diferente(self, dom_id: str, valor_desejado: str, obrigatorio: bool = False) -> bool:
        """Seleciona option só se o valor atual do <select> != desejado."""
        if not valor_desejado:
            return False
        try:
            loc = self._page.locator(f"select[id$='{dom_id}']")
            if loc.count() == 0:
                if obrigatorio:
                    raise RuntimeError(f"Select não encontrado: {dom_id}")
                return False
            atual = loc.first.input_value()
            if str(atual) == str(valor_desejado):
                return False
            self._selecionar(dom_id, valor_desejado, obrigatorio=obrigatorio)
            return True
        except Exception as e:
            self.log(f"  ⚠ select {dom_id} comparativo: {e}")
            return False

    def _clicar(self, dom_id: str, timeout_ms: int = 8000) -> None:
        """Clica botão por sufixo de DOM ID. Aguarda elemento ficar visível
        antes de clicar (timeout 8s default). Padrão Calc Machine: tenta
        cascata de seletores quando o ID exato não existe.
        """
        # Cascata de seletores: input[id$=':NAME'], input[id$='NAME'], a[id$=...]
        selectors = [
            f"input[id$=':{dom_id}']",
            f"input[id$='{dom_id}']",
            f"a[id$=':{dom_id}']",
            f"button[id$=':{dom_id}']",
            f"[id$=':{dom_id}']",
            f"[id$='{dom_id}']",
        ]
        for sel in selectors:
            loc = self._page.locator(sel)
            if loc.count() > 0:
                try:
                    loc.first.wait_for(state="visible", timeout=timeout_ms)
                    loc.first.click()
                    self.log(f"  ✓ click {dom_id}")
                    return
                except Exception as e:
                    # Tenta próximo seletor
                    continue
        raise RuntimeError(f"Botão não encontrado: {dom_id}")

    def _aguardar_ajax(self, timeout_ms: int = 10000) -> None:
        try:
            self._page.wait_for_load_state("networkidle", timeout=timeout_ms)
        except Exception:
            pass

    def _aguardar_servidor_ocioso(self, contexto: str = "", ciclos: int = 14) -> None:
        """#80-H (GEOVANA 0000627-04, causa raiz comum — escolha do usuário
        27/06/2026): PREVENIR a "listagem fantasma".

        A listagem de verbas vinha vazia por DOIS modos (LockTimeout no
        @Synchronized apresentadorVerbaDeCalculo OU morte da conversa Seam →
        redirect principal.jsf, com Recentes VAZIO = cálculo irreabrível). A
        causa COMUM dos dois: o bot NAVEGA para a listagem enquanto o servidor
        ainda finaliza a operação PESADA da verba anterior (save Expresso c/
        reflexos + Regerar gerando ocorrências mensais via Drools, que na VM
        pequena segura o lock 20–40s). O LockTimeout no render da nova
        navegação MATA a conversa (irrecuperável). Logo: NÃO navegar enquanto
        ocupado.

        Este gate espera o servidor ESTABILIZAR antes de qualquer navegação à
        listagem: exige `ciclos_estaveis` rodadas consecutivas em que o
        networkidle retorna IMEDIATAMENTE (sem requisições em voo) — sinal de
        que a operação pesada terminou. Não navega (zero risco de matar a
        conversa); só observa a página corrente.
        """
        import time as _t80h
        ciclos_estaveis = 0
        ALVO = 2  # 2 rodadas consecutivas idle (~estável)
        for _i in range(ciclos):
            _ini = _t80h.monotonic()
            try:
                # janela curta: se há request em voo, networkidle SÓ retorna
                # quando ela termina → _dur grande. Se idle, retorna em ~0.5s.
                self._page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            _dur = _t80h.monotonic() - _ini
            if _dur < 1.2:
                ciclos_estaveis += 1
                if ciclos_estaveis >= ALVO:
                    if _i >= ALVO:  # só loga se houve espera real
                        self.log(f"    ✓ #80-H servidor ocioso ({contexto}) após {_i+1} ciclo(s)")
                    return
            else:
                ciclos_estaveis = 0
                if _i == 0 or _i % 3 == 0:
                    self.log(
                        f"    ⏳ #80-H aguardando servidor terminar op pesada "
                        f"({contexto}) — ciclo {_i+1}/{ciclos} (req em voo {_dur:.0f}s)"
                    )
            self._page.wait_for_timeout(1500)
        self.log(f"    ⚠ #80-H servidor ainda ocupado após {ciclos} ciclos ({contexto}) — prosseguindo mesmo assim")

    def _selecionar_menu_por_rotulo(self, rotulo: str, valor: str) -> bool:
        """#80-ET: seleciona `valor` (value do enum; fallback pelo texto da opção)
        no <select> SEM id que segue o <label> de texto `rotulo`, e confirma
        relendo o DOM. False se o select não existe ou o valor não fixou."""
        sel = self._page.locator(
            f"xpath=//label[normalize-space()='{rotulo}']/following::select[1]"
        )
        try:
            if sel.count() == 0:
                self.log(f"    ⚠ #80-ET menu '{rotulo}' não encontrado no form")
                return False
            sel = sel.first
            try:
                sel.select_option(value=valor, timeout=5000)
            except Exception:
                alvo = valor.replace("_", " ").lower()
                opcoes = sel.locator("option").all_text_contents()
                txt = next((o for o in opcoes if o.strip().lower() == alvo), None) or next(
                    (o for o in opcoes if o.strip().lower().startswith(alvo.split(" ")[0])), None)
                if txt is None:
                    self.log(f"    ⚠ #80-ET menu '{rotulo}': opção '{valor}' inexistente (opções: {opcoes})")
                    return False
                sel.select_option(label=txt, timeout=5000)
            self._page.wait_for_timeout(300)
            atual = sel.evaluate("e => [e.value, (e.selectedOptions[0] || {}).textContent || '']")
            ok = atual[0] == valor or atual[1].strip().lower().startswith(valor.split("_")[0].lower())
            self.log(f"    {'✓' if ok else '⚠'} #80-ET menu '{rotulo}' = {atual[1].strip() or atual[0]}"
                     + ("" if ok else f" (desejado {valor})"))
            return ok
        except Exception as e:
            self.log(f"    ⚠ #80-ET menu '{rotulo}': {str(e).splitlines()[0][:100]}")
            return False

    def _preencher_prazo_aviso_informado(self, dias: int) -> None:
        """Preenche o campo 'prazoAvisoInformado' que aparece condicionalmente
        após selecionar 'APURACAO_INFORMADA' no campo apuracaoPrazoDoAvisoPrevio.

        O JSF re-renderiza o componente via AJAX, então precisamos aguardar
        explicitamente a visibilidade do input antes de tentar preencher.
        Cascata de seletores: id literal, id sufixo, name sufixo, name parcial.
        Tooltip de erro indica que o id real é `formulario:prazoAvisoInformado`.
        """
        seletores = [
            "input#formulario\\:prazoAvisoInformado",
            "input[id='formulario:prazoAvisoInformado']",
            "input[id$=':prazoAvisoInformado']",
            "input[id$='prazoAvisoInformado']",
            "input[name$=':prazoAvisoInformado']",
            "input[name$='prazoAvisoInformado']",
        ]
        encontrado = None
        for sel in seletores:
            try:
                self._page.wait_for_selector(sel, state="visible", timeout=4000)
                loc = self._page.locator(sel)
                if loc.count() > 0:
                    encontrado = loc.first
                    self.log(f"  ✓ prazoAvisoInformado encontrado via {sel!r}")
                    break
            except Exception:
                continue

        if encontrado is None:
            # Fallback JS: localizar pelo id contendo 'prazoAviso' E type number/text
            real_id = self._page.evaluate(
                """() => {
                    const inputs = [...document.querySelectorAll('input')];
                    const cand = inputs.find(i =>
                        (i.id||'').toLowerCase().includes('prazoaviso') &&
                        !(i.id||'').toLowerCase().includes('erro') &&
                        (i.type === 'text' || i.type === 'number') &&
                        i.offsetParent !== null
                    );
                    return cand ? cand.id : null;
                }"""
            )
            if real_id:
                escaped_id = real_id.replace(":", "\\:")
                encontrado = self._page.locator(f"#{escaped_id}")
                self.log(f"  ✓ prazoAvisoInformado via JS scan: id={real_id}")
            else:
                self.log("  ⚠ prazoAvisoInformado não renderizado — radio APURACAO_INFORMADA pode não ter disparado AJAX")
                return

        try:
            encontrado.scroll_into_view_if_needed(timeout=2000)
        except Exception:
            pass
        try:
            encontrado.fill(str(dias))
            try:
                encontrado.dispatch_event("change")
            except Exception:
                pass
            try:
                encontrado.press("Tab")
            except Exception:
                pass
            self._aguardar_ajax(2000)
            self.log(f"  ✓ prazoAvisoInformado = {dias}")
        except Exception as e:
            self.log(f"  ⚠ falha ao preencher prazoAvisoInformado: {e}")

    # ─── Helpers críticos inspirados no Calc Machine ──────────────────────
    # Padrão observado em 12/05/2026 via Chrome MCP no calcmachine.ensinoplus.com.br:
    # após cada save crítico, aguardar `.rf-msgs-sum` com "Operação realizada
    # com sucesso." e extrair o número do cálculo do DOM como prova de persistência.

    def _clicar_salvar_flex(self, timeout_ms: int = 8000) -> bool:
        """Tenta clicar botão de save em cascata flexível.

        Sub-formulários JSF podem nomear o submit como `salvar`, `confirmar`,
        `gravar`, `aplicar` ou `atualizar`. Este helper varre essa cascata por
        sufixo de DOM ID e clica o primeiro visível. Retorna True se clicou.

        Silencia preventivamente o jConfirm modal de checarValor antes do
        click — sem custo se a função não existir nessa página, mas evita
        save bloqueado em verba-calculo.jsf quando valor mudou CALCULADO↔INFORMADO.
        """
        self._silenciar_dialog_confirma_valor()
        nomes = ["salvar", "confirmar", "gravar", "aplicar", "atualizar"]
        for nome in nomes:
            seletores = [
                f"input[type='submit'][id$=':{nome}']",
                f"input[type='button'][id$=':{nome}']",
                f"input[id$=':{nome}']",
                f"input[id$='{nome}']",
                f"button[id$=':{nome}']",
            ]
            for sel in seletores:
                loc = self._page.locator(sel)
                if loc.count() > 0:
                    try:
                        target = loc.first
                        target.wait_for(state="visible", timeout=timeout_ms)
                        # Click humano (trusted event) — necessário para JSF
                        # a4j:commandButton aceitar a submission. force=True
                        # pode gerar evento isTrusted=false e o JSF a4j
                        # silenciosamente ignora a submissão (form fica em
                        # edit mode sem mensagem de sucesso/erro).
                        try:
                            target.scroll_into_view_if_needed(timeout=2000)
                            self._page.wait_for_timeout(100)
                            target.hover(timeout=2000)
                            self._page.wait_for_timeout(80)
                            # ⚠ #80-CQ — RE-NEUTRALIZAR IMEDIATAMENTE ANTES DO
                            # CLICK. NÃO REMOVER. O silenciamento no topo deste
                            # helper É DESFEITO: medido no 0000977-55
                            # (08/09/2026), no momento do save `checarValor` era
                            # de novo a função ORIGINAL do PJE-Calc — o
                            # re-render A4J re-executa o <script> do xhtml e
                            # apaga a sobrescrita. Com a original no ar e
                            # `valor` alterado, ela chama confirma(), que abre
                            # modal e devolve FALSE: o onclick devolve false e
                            # NADA é submetido — sem sucesso, sem erro, campos
                            # com o que foi digitado e bean intacto (exatamente
                            # o quadro do SALDO DE SALÁRIO, #80-CN/#80-CO).
                            self._silenciar_dialog_confirma_valor()
                            target.click(timeout=timeout_ms)
                            self.log(f"  ✓ click {nome} humano (cascata flex via {sel!r})")
                        except Exception as _eh:
                            # Fallback: click com force (overlay invisível)
                            target.click(force=True)
                            self.log(f"  ✓ click {nome} fallback-force (cascata flex via {sel!r})")
                        return True
                    except Exception:
                        continue
        # Último recurso: qualquer input value="Salvar"|"Confirmar"|"Gravar"
        try:
            clicou = self._page.evaluate(
                """() => {
                    const norm = s => (s||'').trim().toUpperCase();
                    const alvos = ['SALVAR','CONFIRMAR','GRAVAR','APLICAR','ATUALIZAR'];
                    const inputs = [...document.querySelectorAll('input[type=submit],input[type=button],button')];
                    for (const v of inputs) {
                        const t = norm(v.value || v.textContent);
                        if (alvos.includes(t)) { v.click(); return 'value:'+t; }
                    }
                    return null;
                }"""
            )
            if clicou:
                self.log(f"  ✓ click salvar (cascata flex via value: {clicou})")
                return True
        except Exception:
            pass
        self.log("  ⚠ Nenhum botão Salvar/Confirmar/Gravar encontrado (cascata flex)")
        return False

    def _aguardar_operacao_sucesso(self, timeout_ms: int = 30000, bloqueante: bool = False) -> bool:
        """Aguarda a mensagem JSF "Operação realizada com sucesso" aparecer no DOM.

        Retorna True se a mensagem apareceu, False se houve timeout (ou erro
        capturado). Por padrão NÃO é bloqueante — emite aviso no log e prossegue,
        igual ao comportamento do Calc Machine durante a Liquidação.

        Use `bloqueante=True` em fases onde a persistência é crítica (ex.: Fase 1+2).
        """
        try:
            # Esperar mensagem aparecer em qualquer elemento com class rf-msgs-sum,
            # rf-msgs-detail, ou texto "Operação realizada com sucesso"
            self._page.wait_for_function(
                """() => {
                    const body = document.body?.textContent || '';
                    return body.includes('Operação realizada com sucesso') ||
                           body.includes('Operacao realizada com sucesso');
                }""",
                timeout=timeout_ms,
            )
            self.log(f"  ✓ Operação realizada com sucesso.")
            return True
        except Exception as e:
            msg = f"⚠ Mensagem de sucesso não detectada em {timeout_ms/1000:.0f}s ({type(e).__name__})"
            if bloqueante:
                raise RuntimeError(msg)
            self.log(f"  {msg} — prosseguindo")
            return False

    def _extrair_numero_calculo(self) -> str | None:
        """Extrai o número do cálculo do DOM após save da Fase 2.

        O PJE-Calc exibe o número do cálculo no header/breadcrumb após o save
        bem-sucedido (ex.: "Cálculo: 976"). Esse é o sinal definitivo de
        persistência no H2/PostgreSQL.

        Retorna o número como string (ex.: "976") ou None se não encontrado.
        """
        try:
            num = self._page.evaluate(
                """() => {
                    // Procurar por padrões "Cálculo: NNN" ou "Cálculo NNN" no DOM
                    const body = document.body?.textContent || '';
                    let m = body.match(/C[áa]lculo\\s*:?\\s*(\\d{1,8})/i);
                    if (m) return m[1];
                    // Procurar no breadcrumb explícito
                    const bc = document.querySelector('.breadcrumb, [class*="breadcrumb"]');
                    if (bc) {
                        m = (bc.textContent || '').match(/(\\d{2,8})/);
                        if (m) return m[1];
                    }
                    // Procurar campo input com value numérico (id do calc)
                    const inputs = [...document.querySelectorAll('input[id*="idCalculo"], input[name*="idCalculo"]')];
                    for (const i of inputs) {
                        if (i.value && /^\\d+$/.test(i.value)) return i.value;
                    }
                    return null;
                }"""
            )
            if num:
                self._calculo_numero = num
                self.log(f"  ✓ NÚMERO DO CÁLCULO: {num}")
            return num
        except Exception as e:
            self.log(f"  ⚠ Falha ao extrair número do cálculo: {e}")
            return None

    def _verificar_erro_jsf(self) -> str | None:
        """Verifica se há mensagem de erro JSF visível na página (rf-msgs-err
        ou texto "Erro inesperado", "Campo obrigatório", etc.).

        Retorna a mensagem se houver erro, None se a página está OK.
        """
        try:
            err = self._page.evaluate(
                """() => {
                    // Mensagens de erro do RichFaces
                    const errEls = [...document.querySelectorAll('.rf-msgs-err, .rf-msg-err, .messageError, [class*="error"]')];
                    for (const el of errEls) {
                        const txt = (el.textContent || '').trim();
                        if (txt && txt.length > 5) return txt.slice(0, 300);
                    }
                    // Erro 500/NPE
                    const body = document.body?.textContent || '';
                    if (body.includes('HTTP Status 500')) return 'HTTP Status 500';
                    if (body.includes('NullPointerException')) return 'NullPointerException no servidor';
                    if (body.includes('Erro inesperado')) return 'Erro inesperado JSF';
                    return null;
                }"""
            )
            return err
        except Exception:
            return None

    def _diagnostico_pagina(self, contexto: str = "") -> None:
        """Captura forense completa da página após save (para depurar quando
        save não recebe confirmação esperada).

        Lista TODAS as mensagens visíveis (rf-msgs-*, rich-message, ui-message,
        .alert, etc.) + classes invalid em inputs + erros 500/NPE + URL atual.
        """
        try:
            diag = self._page.evaluate(
                """() => {
                    const out = {
                        url: location.href,
                        title: document.title,
                        msgs: [],
                        invalids: [],
                        h_tags: [],
                        breadcrumb: '',
                    };
                    // Coletar TODAS as mensagens visíveis (qualquer rf-msg* ou .rich-message*)
                    const sels = [
                        '.rf-msgs', '.rf-msg', '.rf-msgs-sum', '.rf-msgs-detail',
                        '.rf-msgs-err', '.rf-msgs-info', '.rf-msgs-ok', '.rf-msgs-warn',
                        '.rich-message', '.rich-messages',
                        '.ui-message', '.messageError', '.messageSuccess', '.alert',
                        '[class*="message"]', '[class*="msg"]',
                    ];
                    const seen = new Set();
                    for (const s of sels) {
                        for (const el of document.querySelectorAll(s)) {
                            const txt = (el.textContent || '').replace(/\\s+/g,' ').trim();
                            if (txt && txt.length > 3 && txt.length < 500 && !seen.has(txt)) {
                                seen.add(txt);
                                out.msgs.push({sel: s, txt: txt.slice(0, 200)});
                            }
                        }
                    }
                    // Inputs com classe invalid
                    for (const el of document.querySelectorAll('input.invalid, input.rf-im-inv, [aria-invalid="true"]')) {
                        out.invalids.push({id: el.id, name: el.name, value: (el.value || '').slice(0, 40)});
                    }
                    // H tags (geralmente trazem contexto da página)
                    for (const h of document.querySelectorAll('h1, h2, h3')) {
                        const t = (h.textContent || '').trim().slice(0, 100);
                        if (t) out.h_tags.push(t);
                    }
                    // Breadcrumb
                    const bc = document.querySelector('.breadcrumb, [class*="breadcrumb"]');
                    if (bc) out.breadcrumb = (bc.textContent || '').replace(/\\s+/g,' ').trim().slice(0, 200);
                    return out;
                }"""
            )
            self.log(f"  📋 DIAGNÓSTICO {contexto}:")
            self.log(f"     url: {diag.get('url', '')[:100]}")
            self.log(f"     title: {diag.get('title')}")
            if diag.get('breadcrumb'):
                self.log(f"     breadcrumb: {diag['breadcrumb']}")
            if diag.get('h_tags'):
                self.log(f"     h: {diag['h_tags'][:3]}")
            for m in diag.get('msgs', [])[:8]:
                self.log(f"     msg [{m['sel']}]: {m['txt']}")
            for inv in diag.get('invalids', [])[:5]:
                self.log(f"     INVALID: {inv['id']} = '{inv['value']}'")
        except Exception as e:
            self.log(f"  ⚠ diagnóstico falhou: {e}")

    # Mapa li_id → texto visível do menu (para fallback por texto)
    _MENU_TEXT_MAP = {
        "li_calculo_dados_do_calculo": "Dados do Cálculo",
        "li_calculo_faltas": "Faltas",
        "li_calculo_ferias": "Férias",
        "li_calculo_historico_salarial": "Histórico Salarial",
        "li_calculo_verbas": "Verbas",
        "li_calculo_cartao_ponto": "Cartão de Ponto",
        "li_calculo_salario_familia": "Salário-família",
        "li_calculo_seguro_desemprego": "Seguro-desemprego",
        "li_calculo_fgts": "FGTS",
        "li_calculo_inss": "Contribuição Social",
        "li_calculo_previdencia_privada": "Previdência Privada",
        "li_calculo_pensao_alimenticia": "Pensão Alimentícia",
        "li_calculo_irpf": "Imposto de Renda",
        "li_calculo_multas_e_indenizacoes": "Multas e Indenizações",
        "li_calculo_honorarios": "Honorários",
        "li_calculo_custas_judiciais": "Custas Judiciais",
        "li_calculo_correcao_juros_multa": "Correção, Juros e Multa",
    }
    # Mapa li_id → jsf page path (para URL nav como fallback definitivo)
    _MENU_URL_MAP = {
        "li_calculo_dados_do_calculo": "calculo.jsf",
        "li_calculo_faltas": "falta.jsf",
        "li_calculo_ferias": "ferias.jsf",
        "li_calculo_historico_salarial": "historico-salarial.jsf",
        "li_calculo_verbas": "verba/verba-calculo.jsf",
        "li_calculo_cartao_ponto": "../cartaodeponto/apuracao-cartaodeponto.jsf",
        "li_calculo_salario_familia": "salario-familia.jsf",
        "li_calculo_seguro_desemprego": "seguro-desemprego.jsf",
        "li_calculo_fgts": "fgts.jsf",
        "li_calculo_inss": "inss/inss.jsf",
        "li_calculo_previdencia_privada": "previdencia-privada.jsf",
        "li_calculo_pensao_alimenticia": "pensao-alimenticia.jsf",
        "li_calculo_irpf": "irpf.jsf",
        "li_calculo_multas_e_indenizacoes": "multas-indenizacoes.jsf",
        "li_calculo_honorarios": "honorarios.jsf",
        "li_calculo_custas_judiciais": "custas-judiciais.jsf",
        "li_calculo_correcao_juros_multa": "parametros-atualizacao/parametros-atualizacao.jsf",
    }

    def _navegar_menu_via_click(self, li_id: str) -> bool:
        """Navega clicando no <a> do menu sidebar — necessário para Seam init.

        Diferente de _navegar_menu (que faz goto URL direta), este método
        SEMPRE clica no menu lateral, o que dispara o handler JSF que invoca
        @PostConstruct do bean Seam. Essencial para FGTS/CS/IRPF/Correção,
        que requerem init() do bean para renderizar campos.

        Returns True se conseguiu clicar.
        """
        try:
            _tok = f"nav{id(self)}_{__import__('time').monotonic_ns()}"
            clicou = self._page.evaluate("""([liId, tok]) => {
                // #80-DX: marca o documento ATUAL — some quando o novo comita
                window.__pjcNavTok = tok;
                const li = document.getElementById(liId);
                if (li) { const a = li.querySelector('a'); if (a) { a.click(); return true; } }
                // Fallback: id por sufixo (alguns menus têm prefixo)
                const tail = liId.replace('li_', '');
                const matches = document.querySelectorAll(`li[id$="${tail}"]`);
                for (const l of matches) {
                    const a = l.querySelector('a');
                    if (a) { a.click(); return true; }
                }
                return false;
            }""", [li_id, _tok])
            if clicou:
                self._aguardar_documento_trocar(_tok, li_id)
                self._aguardar_ajax(10000)
                self._capturar_conversation_id()
                self.log(f"  → navegou para {li_id} via click sidebar (Seam init)")
                return True
            self.log(f"  ⚠ menu {li_id} não encontrado no sidebar")
            return False
        except Exception as e:
            self.log(f"  ⚠ _navegar_menu_via_click({li_id}): {e}")
            return False

    def _aguardar_documento_trocar(self, tok: str, contexto: str = "",
                                   timeout_ms: int = 20000) -> bool:
        """#80-DX (0000348-36, 29/09/2026): esperar o NOVO documento comitar.

        O click no sidebar é um A4J cuja resposta manda o browser a outra
        página. `_aguardar_ajax` (networkidle) volta NA HORA — o load state
        do documento antigo já foi atingido — e a página de Verbas tem
        ~1,2 MB: o Firefox da VM leva segundos para trocar de documento.
        O próximo click caía no documento ANTIGO e era descartado. Access
        log do Tomcat: `POST principal.jsf → GET verba-calculo.jsf` e, 2s
        depois, o Liquidar postado DE NOVO por `principal.jsf` (inerte) —
        3 tentativas + Recentes, cálculo sem PJC.

        Sinal: a marca `window.__pjcNavTok` gravada antes do click só some
        quando o novo documento substitui o antigo. Sem troca no prazo,
        segue (click inerte — o chamador verifica o destino)."""
        import time as _tdx
        fim = _tdx.monotonic() + timeout_ms / 1000
        while _tdx.monotonic() < fim:
            try:
                ainda = self._page.evaluate("(t) => window.__pjcNavTok === t", tok)
            except Exception:
                ainda = True  # contexto trocando no meio do evaluate
            if not ainda:
                try:
                    self._page.wait_for_load_state("domcontentloaded", timeout=30000)
                except Exception:
                    pass
                return True
            self._page.wait_for_timeout(250)
        self.log(f"    ℹ #80-DX click em {contexto} não trocou a página em {timeout_ms//1000}s")
        return False

    def _navegar_menu(self, li_id: str) -> None:
        """Navega para item do menu lateral.

        Estratégia: URL nav PRIMEIRO (mais confiável quando temos conversationId),
        click em li/texto como fallback. Texto-match é ambíguo (há "Verbas" em
        tabelas e em cálculo) então URL é mais seguro.
        """
        # 0. PREFERIDO: URL nav direto se temos conversationId
        jsf_page = self._MENU_URL_MAP.get(li_id)
        if jsf_page and self._calculo_conversation_id:
            url = (
                f"{self.pjecalc_url}/pages/calculo/{jsf_page}"
                f"?conversationId={self._calculo_conversation_id}"
            )
            try:
                self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
                self._aguardar_ajax(15000)
                # Defensive: Seam pode redirect para conversation atualizada
                self._capturar_conversation_id()
                self.log(f"  → navegou para {li_id} via url-nav direto")
                return
            except Exception as e:
                self.log(f"  ⚠ URL nav falhou ({e}) — tentando menu click")

        texto = self._MENU_TEXT_MAP.get(li_id, "")
        tail = li_id.replace("li_", "", 1)

        clicou = self._page.evaluate(
            """([liId, tail, texto]) => {
                // 1. ID exato
                let li = document.getElementById(liId);
                if (li) {
                    const a = li.querySelector('a');
                    if (a) { a.click(); return 'id-exact:'+liId; }
                }
                // 2. ID por sufixo (tail)
                if (tail) {
                    const lis = document.querySelectorAll(`li[id$="${tail}"]`);
                    for (const l of lis) {
                        const a = l.querySelector('a');
                        if (a) { a.click(); return 'id-tail:'+l.id; }
                    }
                }
                // 3. <a> com texto exato dentro de <li>
                if (texto) {
                    const links = [...document.querySelectorAll('li a')];
                    for (const a of links) {
                        if ((a.textContent||'').trim() === texto) {
                            a.click();
                            return 'text-li:'+texto;
                        }
                    }
                    // 4. <a> com texto exato em qualquer lugar
                    const all = [...document.querySelectorAll('a')];
                    for (const a of all) {
                        if ((a.textContent||'').trim() === texto) {
                            a.click();
                            return 'text-any:'+texto;
                        }
                    }
                }
                return null;
            }""",
            [li_id, tail, texto],
        )
        if not clicou:
            # 5. Fallback definitivo: URL nav direto (sem depender do menu).
            jsf_page = self._MENU_URL_MAP.get(li_id)
            if jsf_page and self._calculo_conversation_id:
                url = (
                    f"{self.pjecalc_url}/pages/calculo/{jsf_page}"
                    f"?conversationId={self._calculo_conversation_id}"
                )
                self.log(f"  ↪ Menu não encontrado — URL nav: {jsf_page}")
                try:
                    self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    self._aguardar_ajax(15000)
                    self.log(f"  → navegou para {li_id} via url-nav")
                    return
                except Exception as e:
                    raise RuntimeError(
                        f"Menu '{li_id}' falhou em todos os fallbacks (incluindo URL nav). "
                        f"Erro: {e}"
                    )
            raise RuntimeError(
                f"Menu não encontrado: {li_id} (texto='{texto}'). "
                f"Verifique se a página tem o menu lateral renderizado."
            )
        self._aguardar_ajax(15000)
        self.log(f"  → navegou para {li_id} via {clicou}")

    # ─── Fases ─────────────────────────────────────────────────────────────

    def _capturar_conversation_id(self) -> bool:
        """Re-captura o conversationId atual da URL.

        CRÍTICO: o PJE-Calc/Seam pode emitir um novo conversationId após
        certas ações (Expresso save, redirects pós-Salvar, etc.). Se
        continuarmos usando o conversationId antigo nas URL nav seguintes,
        elas vão para uma conversation expirada → NPE/empty pages.

        Esta função extrai o conv_id da URL atual e atualiza o estado.
        v1 chama isso após cada save crítico (linha 4880 playwright_pjecalc.py).

        Returns True se o conv_id mudou.
        """
        import re
        try:
            url = self._page.url or ""
            m = re.search(r'conversationId=(\d+)', url)
            if m:
                novo = m.group(1)
                if novo != self._calculo_conversation_id:
                    antigo = self._calculo_conversation_id
                    self._calculo_conversation_id = novo
                    self.log(f"  ℹ conversationId atualizado: {antigo} → {novo}")
                    return True
                return False
        except Exception as e:
            self.log(f"  ⚠ _capturar_conversation_id: {e}")
        return False

    def _fechar_e_reabrir_calculo(self, contexto: str = "") -> bool:
        """Fluxo seguro de commit: clicar Fechar (sidebar) → @End outer conv
        → cálculo persiste no DB → Reabrir via Recentes → conv nova em edit
        mode com estado committed.

        Resolve o problema Seam EPC + H2: saves dentro de uma mesma conv
        ficam pendentes na transação até @End. Fechar é a ação UI que
        dispara @End de forma confiável.

        Args:
            contexto: tag p/ log (ex.: "pós-Verbas", "pós-CS")

        Returns True se reabertura via Recentes foi bem-sucedida.
        """
        tag = f" ({contexto})" if contexto else ""
        try:
            self.log(f"  → Fechar cálculo{tag} para commit Seam @End...")
            # ⚠ CRÍTICO (24/05/2026): se URL atual é verbas-para-calculo.jsf
            # (Expresso) ou principal.jsf, o sidebar NÃO tem li_operacoes_fechar.
            # Forçar nav para uma página com sidebar completo (verba-calculo.jsf)
            # antes de tentar o Fechar.
            try:
                url_atual = self._page.url
                precisa_nav = (
                    "verbas-para-calculo.jsf" in url_atual
                    or "principal.jsf" in url_atual
                    or "verba-calculo.jsf" not in url_atual
                )
                if precisa_nav and self._calculo_conversation_id:
                    self.log(f"    ℹ URL atual ({url_atual[-50:]}) não tem sidebar Operações — navegando para verba-calculo.jsf primeiro")
                    self._page.goto(
                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                        f"?conversationId={self._calculo_conversation_id}",
                        wait_until="domcontentloaded", timeout=20000,
                    )
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1500)
            except Exception as _e:
                self.log(f"    ⚠ Pre-Fechar nav: {_e}")
            # Tentar sidebar click li_operacoes_fechar
            clicou = self._navegar_menu_via_click("li_operacoes_fechar")
            if not clicou:
                # Fallback: procurar link com texto "Fechar" no sidebar
                clicou = self._page.evaluate(
                    """() => {
                        const links = [...document.querySelectorAll('li a')];
                        for (const a of links) {
                            if ((a.textContent||'').trim() === 'Fechar') {
                                if (a.onclick) { a.onclick(new Event('click')); }
                                else { a.click(); }
                                return true;
                            }
                        }
                        return false;
                    }"""
                )
            if not clicou:
                # ⚠ FALLBACK (23/05/2026): quando sidebar não tem
                # li_operacoes_fechar (estamos em principal.jsf ou outra page
                # sem o menu Operações), reabrir diretamente via Recentes —
                # navegar para principal.jsf abandona qualquer conv corrente
                # (Seam @End implícito quando não passa conversationId), e a
                # reabertura pegará o cálculo mais recente do DB.
                self.log(f"  ⚠ Fechar{tag}: link não encontrado — tentando reabrir direto via Recentes")
                ok = self._reabrir_calculo_via_recentes()
                if ok:
                    self.log(f"  ✓ Reabertura direta via Recentes{tag} ok: conv={self._calculo_conversation_id}")
                return ok
            self._aguardar_ajax(10000)
            self._page.wait_for_timeout(2500)
            self.log(f"  ✓ Fechar{tag} disparado (cálculo commitado ao DB)")
            # Reabrir via Recentes — com retry p/ cartão pesado (#80-S)
            ok = self._reabrir_calculo_via_recentes()
            if not ok:
                # #80-S (MARIA THAYSNARA 0000632-89, 27/06/2026): após apuração
                # pesada (130+ overrides × 61 meses 12x36), o PJE-Calc precisa de
                # tempo extra para estabilizar antes de aceitar nova conversa via
                # Recentes. O dblclick navega para principal.jsf mas Seam recusa
                # re-open — provavelmente ainda processando Hibernate flush ou Drools
                # side-effects. A mesma reabertura FUNCIONA minutos depois (post-Manual).
                # Fix: retry com delays crescentes (30s → 90s) antes de desistir.
                for _r80s, _delay_s in [(1, 30), (2, 90)]:
                    self.log(f"  ⏳ #80-S Reabrir falhou — aguardando {_delay_s}s para servidor estabilizar (retry {_r80s}/2)")
                    self._page.wait_for_timeout(_delay_s * 1000)
                    ok = self._reabrir_calculo_via_recentes()
                    if ok:
                        break
            if ok:
                self.log(f"  ✓ Reabertura pós-Fechar{tag} ok: conv={self._calculo_conversation_id}")
            else:
                self.log(f"  ⚠ Reabertura pós-Fechar{tag} falhou")
            return ok
        except Exception as e:
            self.log(f"  ⚠ _fechar_e_reabrir_calculo{tag}: {e}")
            return False

    def _reabrir_calculo_via_recentes(self, processo_override: str | None = None) -> bool:
        """Volta para principal e reabre cálculo via lista 'Recentes'.

        Workaround para NPE pós-Expresso: cria nova conversação Seam limpa
        atualizando self._calculo_conversation_id. Documentado em v1
        (playwright_pjecalc.py linha 3058).

        Args:
            processo_override: Número CNJ a buscar no Recentes em vez do processo
                da prévia atual. Usado por PJECALC_CALCULO_TESTE para achar o
                cálculo de teste sem que ele precise ter sido criado agora.
                Quando set, desativa o fallback por nome de reclamante e "1 item".

        Returns True se reabriu com sucesso.
        """
        try:
            self._page.goto(
                f"{self.pjecalc_url}/pages/principal.jsf",
                wait_until="domcontentloaded", timeout=15000,
            )
            self._page.wait_for_timeout(2000)
            self._aguardar_ajax(8000)

            # O select de Recentes tem ID dinâmico (ex: formulario:j_id92) e NÃO
            # tem class/name 'listaCalculosRecentes' — usar JS para localizá-lo.
            # Diagnóstico: logar todos os selects encontrados para debug
            _diag_selects = self._page.evaluate("""() => {
                const result = [];
                for (const s of document.querySelectorAll('select')) {
                    result.push({
                        id: s.id, name: s.name, size: s.size,
                        nOpts: s.options.length,
                        first: s.options.length > 0 ? (s.options[0].text || '').slice(0, 60) : '',
                        blob: [...s.options].map(o => o.text || '').join(' | ').slice(0, 100)
                    });
                }
                return result;
            }""")
            self.log(f"  [DIAG-recentes] selects={_diag_selects}")

            _SELECT_RECENTES_JS = """() => {
                const SKIP = new Set(['selAcheFacil']);
                // Tier 1: primeira opção começa com dígitos + "/" (padrão "ID / RECLAMANTE")
                for (const s of document.querySelectorAll('select')) {
                    if (SKIP.has(s.name) || SKIP.has(s.id)) continue;
                    if (s.options.length > 0 && /^\\d{4,}\\s*\\//.test(s.options[0].text || ''))
                        return s.name || s.id;
                }
                // Tier 2: blob contém padrão CNJ TRT (NNNNNNN-NN.NNNN.5.NN.NNNN)
                for (const s of document.querySelectorAll('select')) {
                    if (SKIP.has(s.name) || SKIP.has(s.id)) continue;
                    const blob = [...s.options].map(o => o.text || '').join(' | ');
                    if (/\\d{7}-\\d{2}\\.\\d{4}\\.5\\.\\d{2}\\.\\d{4}/.test(blob))
                        return s.name || s.id;
                }
                // Tier 3: listbox (size>1) com nome prefixado 'formulario:' e ≥1 opção
                for (const s of document.querySelectorAll('select')) {
                    if (SKIP.has(s.name) || SKIP.has(s.id)) continue;
                    const n = s.name || s.id || '';
                    if (s.size > 1 && n.startsWith('formulario:') && s.options.length > 0)
                        return n;
                }
                return null;
            }"""
            _select_id = self._page.evaluate(_SELECT_RECENTES_JS)
            # ⚠ #78 (FRANCISCA 0001858-66, 19/06/2026): logo após o Fechar da
            # PRIMEIRA verba Expresso, principal.jsf frequentemente ainda não
            # renderizou a lista 'Recentes' (a 1ª verba HE 50% auto-cria 5
            # reflexos → save mais lento → página demora a estabilizar). A
            # detecção rodava cedo demais → _select_id=None → reabertura falhava
            # → a verba recém-salva ficava órfã (perdida na liquidação). Fix:
            # retry do reload + detecção com espera crescente (em vez de desistir
            # na 1ª tentativa). Reproduzível na FRANCISCA; só sumia com retry.
            _tent_rec = 0
            while not _select_id and _tent_rec < 3:
                _tent_rec += 1
                self.log(
                    f"  ⟳ Recentes ainda não carregou — recarregando "
                    f"principal.jsf (retry {_tent_rec}/3)"
                )
                self._page.goto(
                    f"{self.pjecalc_url}/pages/principal.jsf",
                    wait_until="domcontentloaded", timeout=15000,
                )
                self._page.wait_for_timeout(3000 + _tent_rec * 2000)
                self._aguardar_ajax(8000)
                _select_id = self._page.evaluate(_SELECT_RECENTES_JS)
            if not _select_id:
                self.log("  ⚠ Lista de Cálculos Recentes não encontrada ou vazia — pulando reabrir")
                return False
            listbox = self._page.locator(f"select[name='{_select_id}'], select[id='{_select_id}']")
            if listbox.count() == 0:
                self.log("  ⚠ Lista de Cálculos Recentes não encontrada — pulando reabrir")
                return False
            self.log(f"  → select Recentes encontrado: {_select_id}")

            n_opts = listbox.first.locator("option").count()
            if n_opts == 0:
                return False

            # Achar pelo CNJ do processo (ou processo_override em modo TESTE)
            num = processo_override or self.previa.processo.numero_processo
            num_clean = num.replace(".", "").replace("-", "").replace("/", "")
            options = listbox.first.locator("option")

            # ⚠ CRÍTICO (23/05/2026): quando o mesmo CNJ aparece MÚLTIPLAS
            # vezes em Recentes (testes repetidos), precisamos pegar o
            # cálculo MAIS RECENTE — geralmente o de MAIOR ID. Formato:
            # 'NNN / CNJ / RECLAMANTE'. Coletar TODOS os índices que
            # casam, ordenar por ID descendente, pegar o primeiro.
            def _extract_id(text: str) -> int:
                """Extrai o ID numérico inicial do label Recentes."""
                import re as _re
                m = _re.match(r"\s*(\d+)\s*/", text or "")
                return int(m.group(1)) if m else -1

            matching_indices: list[tuple[int, int]] = []  # (id, idx)
            for i in range(n_opts):
                opt_text = (options.nth(i).text_content() or "")
                if num_clean in opt_text.replace(".", "").replace("-", "").replace("/", ""):
                    matching_indices.append((_extract_id(opt_text), i))

            found_idx: int | None = None
            if matching_indices:
                # ⚠ CRÍTICO (24/05/2026): PREFERIR o cálculo CORRENTE (capturado
                # no Fase 2 via _extrair_numero_calculo) por ID EXATO. Caso não
                # haja match exato, fallback para o de maior ID (mais recente).
                # Sem isso, em testes repetidos o bot pegava cálculos órfãos
                # antigos com mesmo CNJ → liquidava cálculo VAZIO → PJC sem verbas.
                calc_num_session = getattr(self, "_calculo_numero", None)
                if calc_num_session:
                    try:
                        calc_id_int = int(str(calc_num_session).strip())
                        for cid, idx in matching_indices:
                            if cid == calc_id_int:
                                found_idx = idx
                                self.log(
                                    f"  ℹ Match EXATO do cálculo da sessão "
                                    f"(ID={calc_id_int}) em Recentes"
                                )
                                break
                    except (ValueError, TypeError):
                        pass
                if found_idx is None:
                    # Fallback: maior ID primeiro (mais recente)
                    matching_indices.sort(key=lambda t: -t[0])
                    found_idx = matching_indices[0][1]
                    if len(matching_indices) > 1:
                        self.log(
                            f"  ℹ {len(matching_indices)} cálculos com mesmo CNJ — "
                            f"sem match exato (sessão={calc_num_session}), "
                            f"escolhendo ID={matching_indices[0][0]} (mais recente)"
                        )

            # Fallback: pelo nome do reclamante (só se NÃO estiver usando override de teste)
            if found_idx is None and processo_override is None:
                rec = (self.previa.processo.reclamante.nome or "").upper()
                if len(rec) >= 5:
                    matching_indices = []
                    for i in range(n_opts):
                        opt_text_up = (options.nth(i).text_content() or "").upper()
                        if rec in opt_text_up:
                            matching_indices.append((_extract_id(options.nth(i).text_content() or ""), i))
                    if matching_indices:
                        matching_indices.sort(key=lambda t: -t[0])
                        found_idx = matching_indices[0][1]

            # Último fallback: 1 item só na lista (só se NÃO for override de teste)
            if found_idx is None and n_opts == 1 and processo_override is None:
                found_idx = 0

            if found_idx is None:
                # Log all Recentes items for diagnostics
                all_texts = [
                    (options.nth(i).text_content() or "").strip()[:80]
                    for i in range(min(n_opts, 10))
                ]
                self.log(f"  ⚠ Processo {num} não encontrado nos Recentes ({n_opts} itens)")
                self.log(f"  ℹ Recentes items: {all_texts}")
                return False

            opt_text_chosen = (options.nth(found_idx).text_content() or "").strip()[:60]
            self.log(f"  → Recentes: tentando reabrir item {found_idx+1}/{n_opts}: '{opt_text_chosen}'")
            opt_el = options.nth(found_idx)
            opt_el.click()
            self._page.wait_for_timeout(300)
            try:
                opt_el.dblclick()
            except Exception as e:
                self.log(f"    ⚠ dblclick: {e}")
            self._aguardar_ajax(30000)
            self._page.wait_for_timeout(2000)

            url_after = self._page.url
            self.log(f"  → URL pós-reabrir: {url_after[-80:]}")
            if "calculo" in url_after and "conversationId=" in url_after:
                old_conv = self._calculo_conversation_id
                self._calculo_conversation_id = url_after.split("conversationId=")[1].split("&")[0]
                self.log(f"  ✓ Cálculo reaberto via Recentes (conv {old_conv} → {self._calculo_conversation_id})")
                # ⚠ CRÍTICO (24/05/2026): capturar/atualizar _calculo_numero a
                # partir do label do Recentes que foi reaberto. Isso permite
                # que CHAMADAS futuras de _reabrir_calculo_via_recentes filtrem
                # pelo cálculo CORRETO (match EXATO ID) em vez de "maior ID".
                # Crucial em sessões com testes acumulados em Recentes.
                try:
                    import re as _re
                    label_recente = (options.nth(found_idx).text_content() or "").strip()
                    m_id = _re.match(r"\s*(\d+)\s*/", label_recente)
                    if m_id:
                        novo_num = m_id.group(1)
                        if not self._calculo_numero:
                            self._calculo_numero = novo_num
                            self.log(f"  ℹ Cálculo da sessão capturado via Recentes: {novo_num}")
                        elif self._calculo_numero != novo_num:
                            self.log(f"  ⚠ ATENÇÃO: Recentes reabriu cálculo {novo_num} (sessão esperava {self._calculo_numero})")
                except Exception as _e:
                    self.log(f"  ⚠ Captura calc number Recentes: {_e}")
                # Tentar também via DOM (header "Cálculo: NNN")
                try:
                    self._extrair_numero_calculo()
                except Exception:
                    pass
                return True
            self.log(f"  ⚠ Reabrir não navegou para calculo.jsf — URL atual: {url_after[-80:]}")
            return False
        except Exception as e:
            import traceback
            self.log(f"  ⚠ _reabrir_calculo_via_recentes: {type(e).__name__}: {e}")
            return False

    def _reabrir_via_buscar(self, processo_override: str | None = None) -> bool:
        """Fallback: usa sidebar Buscar para pesquisar o cálculo e abri-lo em edit mode.

        Alternativa quando Recentes não inclui o calc atual (comum em sessões locais
        onde TBCALCULOSRECENTESUSUARIO não registrou o novo cálculo).

        Args:
            processo_override: Número CNJ a buscar em vez do processo da prévia.
                Usado por PJECALC_CALCULO_TESTE para localizar o cálculo de teste
                mesmo quando não está em Recentes.

        Fluxo:
        1. Click em li_calculo_buscar → calculo.jsf?conversationId=N (Buscar page)
        2. Preencher campos de busca com numero/digito/ano/regiao/vara do processo
        3. Click botão 'Buscar'
        4. Aguardar resultados e clicar no primeiro item correspondente
        5. Verificar se URL mudou para calculo.jsf em modo edição

        Returns True se reabriu com sucesso.
        """
        try:
            num_busca = processo_override or self.previa.processo.numero_processo
            self.log(f"  → Tentando Buscar como fallback de Recentes: {num_busca}")
            # Navegar para principal primeiro (garante sidebar disponível)
            self._page.goto(
                f"{self.pjecalc_url}/pages/principal.jsf",
                wait_until="domcontentloaded", timeout=15000,
            )
            self._aguardar_ajax(5000)

            # Click em Buscar no sidebar
            clicou = self._page.evaluate("""() => {
                const li = document.getElementById('li_calculo_buscar');
                if (li) { const a = li.querySelector('a'); if (a) { a.click(); return 'ok'; } }
                return null;
            }""")
            if not clicou:
                self.log("  ⚠ li_calculo_buscar não encontrado no sidebar")
                return False

            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)

            # Preencher campos de busca com CNJ do processo
            # IMPORTANTE: usar [id='...'] (attribute selector) e NÃO #id:campo
            # porque colons em IDs são inválidos em seletores CSS (#id:colon).
            cnj = _split_cnj(num_busca)
            for field_id, valor in [
                ("formulario:numeroProcessoBusca", cnj.get("numero", "")),
                ("formulario:digitoProcessoBusca", cnj.get("digito", "")),
                ("formulario:anoProcessoBusca", cnj.get("ano", "")),
                ("formulario:regiaoBusca", cnj.get("regiao", "")),
                ("formulario:varaProcessoBusca", cnj.get("vara", "")),
            ]:
                if not valor:
                    continue
                loc = self._page.locator(f"[id='{field_id}']")
                if loc.count() > 0:
                    loc.first.fill(valor)

            # Click Buscar — usar attribute selector (colons inválidos em CSS)
            btn_buscar = self._page.locator("[id='formulario:buscar']")
            if btn_buscar.count() == 0:
                self.log("  ⚠ Botão Buscar não encontrado")
                return False
            btn_buscar.first.click()
            self._aguardar_ajax(15000)
            self._page.wait_for_timeout(2000)

            # Procurar resultado na listagem
            # Os resultados geralmente aparecem em uma tabela com links "Abrir"
            num_cnj = num_busca  # usa processo_override se definido
            num_clean = num_cnj.replace(".", "").replace("-", "").replace("/", "")

            resultado_link = self._page.evaluate(
                f"""() => {{
                    // Procurar link/botão que abre o cálculo nos resultados
                    const links = [...document.querySelectorAll('a, input[type=button], input[type=submit]')];
                    // Procurar na tabela de resultados: linhas com o número do processo
                    const rows = [...document.querySelectorAll('tr')];
                    for (const row of rows) {{
                        const rowText = row.textContent.replace(/[\\s.\\-\\/]/g, '');
                        if (rowText.includes('{num_clean}')) {{
                            // Encontrou a linha — clicar no primeiro link/botão
                            const link = row.querySelector('a') || row.querySelector('input[type=button]');
                            if (link) {{
                                link.click();
                                return 'row-link: ' + (link.textContent || link.value || '').trim().slice(0,30);
                            }}
                        }}
                    }}
                    // Fallback: primeiro link após busca que contenha o número
                    for (const a of links) {{
                        if ((a.textContent || '').replace(/[\\s.\\-\\/]/g, '').includes('{num_clean}')) {{
                            a.click();
                            return 'direct-link';
                        }}
                    }}
                    return null;
                }}"""
            )

            if not resultado_link:
                # Log resultados disponíveis para diagnóstico
                resultados = self._page.evaluate("""() => {
                    return [...document.querySelectorAll('tr')]
                        .filter(r => r.cells && r.cells.length > 1)
                        .map(r => r.textContent.trim().slice(0, 80))
                        .filter(t => t)
                        .slice(0, 5);
                }""")
                self.log(f"  ⚠ Processo não encontrado na busca. Resultados: {resultados}")
                return False

            self.log(f"  → Busca abriu: {resultado_link}")
            self._aguardar_ajax(15000)
            self._page.wait_for_timeout(2000)

            url_after = self._page.url
            self.log(f"  → URL pós-buscar: {url_after[-80:]}")
            if "calculo" in url_after and "conversationId=" in url_after:
                old_conv = self._calculo_conversation_id
                self._calculo_conversation_id = url_after.split("conversationId=")[1].split("&")[0]
                self.log(f"  ✓ Cálculo reaberto via Buscar (conv {old_conv} → {self._calculo_conversation_id})")
                return True
            self.log(f"  ⚠ Buscar não navegou para calculo.jsf — URL: {url_after[-80:]}")
            return False
        except Exception as e:
            self.log(f"  ⚠ _reabrir_via_buscar: {type(e).__name__}: {e}")
            return False

    def _abrir_pjecalc(self) -> None:
        # CRÍTICO (23/05/2026): wait_until="load" (default) espera TODOS os
        # recursos (CSS, JS, imagens, AJAX-renderers). Em ARM cloud lento o
        # PJE-Calc serve principal.jsf demorando >30s para 'load' completar.
        # Sintoma: Page.goto: Timeout 30000ms exceeded.
        # Fix: usar "domcontentloaded" (HTML pronto, mais rápido) + retry
        # com timeout maior se primeira falhar.
        last_err = None
        for tentativa in range(3):
            try:
                self._page.goto(
                    f"{self.pjecalc_url}/pages/principal.jsf",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                break
            except Exception as e:
                last_err = e
                self.log(f"  ⚠ Tentativa {tentativa+1}/3 abrir principal.jsf: {type(e).__name__}")
                if tentativa < 2:
                    self._page.wait_for_timeout(3000)
        else:
            raise last_err  # type: ignore[misc]
        self._aguardar_ajax()
        self.log("✓ PJE-Calc home carregado")

    def _criar_novo_calculo(self) -> None:
        """Click em "Novo" no menu lateral do PJE-Calc Cidadão.

        IMPORTANTE: per CLAUDE.md, sempre usar "Novo" (não "Cálculo Externo").
        O Cidadão NÃO tem "Criar Novo Cálculo" — apenas "Novo" no menu lateral
        ou submenu de operações.

        Inclui retry automático para lidar com Tomcat recém-inicializado: o servlet
        pode responder na porta 9257 mas os beans JSF ainda não estarem prontos,
        causando navegação para principal.jsf sem transição para calculo.jsf.
        """
        _MAX_TENTATIVAS = 4
        _ESPERA_ENTRE_TENTATIVAS_MS = 15000

        for tentativa in range(1, _MAX_TENTATIVAS + 1):
            if tentativa > 1:
                self.log(f"  ⏳ Aguardando {_ESPERA_ENTRE_TENTATIVAS_MS // 1000}s para Tomcat inicializar (tentativa {tentativa}/{_MAX_TENTATIVAS})...")
                self._page.wait_for_timeout(_ESPERA_ENTRE_TENTATIVAS_MS)
                # Recarregar principal.jsf para garantir estado limpo
                try:
                    self._page.goto(
                        "http://localhost:9257/pjecalc/pages/principal.jsf",
                        wait_until="networkidle",
                        timeout=30000,
                    )
                except Exception:
                    pass

            # Tentar múltiplos seletores em ordem de robustez
            clicou = self._page.evaluate(
                """() => {
                    // 1. li id="li_novo" no menu lateral (Cidadão)
                    const liNovo = document.getElementById('li_novo');
                    if (liNovo) {
                        const a = liNovo.querySelector('a');
                        if (a) { a.click(); return 'li_novo'; }
                    }
                    // 2. Qualquer <a> com texto exato "Novo" dentro de menu
                    const links = [...document.querySelectorAll('a')];
                    for (const a of links) {
                        const t = (a.textContent||'').trim();
                        if (t === 'Novo' || t === 'Criar Novo Cálculo' || t === 'Novo Cálculo') {
                            a.click();
                            return 'text-match: '+t;
                        }
                    }
                    return null;
                }"""
            )
            if not clicou:
                self.log(f"  ⚠ Botão 'Novo' não encontrado (tentativa {tentativa}/{_MAX_TENTATIVAS})")
                if tentativa == _MAX_TENTATIVAS:
                    raise RuntimeError(
                        "Botão 'Novo' não encontrado na home do PJE-Calc após "
                        f"{_MAX_TENTATIVAS} tentativas. Verifique se está logado e em principal.jsf."
                    )
                continue

            self.log(f"  → Click via {clicou} (tentativa {tentativa}/{_MAX_TENTATIVAS})")
            self._aguardar_ajax(25000)
            # Esperar URL mudar para algo como calculo.jsf?conversationId=N
            try:
                self._page.wait_for_url("**/calculo*.jsf*", timeout=20000)
            except Exception:
                pass
            # Capturar conversationId
            url = self._page.url
            if "conversationId=" in url:
                self._calculo_conversation_id = url.split("conversationId=")[1].split("&")[0]

            if self._calculo_conversation_id:
                self.log(f"✓ Novo cálculo criado (conv={self._calculo_conversation_id}, url={url[-80:]})")
                return

            self.log(
                f"  ⚠ conversationId não capturado após click em 'Novo' "
                f"(tentativa {tentativa}/{_MAX_TENTATIVAS}). URL: {url[-80:]}"
            )

        raise RuntimeError(
            f"conversationId não capturado após {_MAX_TENTATIVAS} tentativas em 'Novo'. "
            f"URL atual: {self._page.url}. "
            f"Tomcat pode estar ainda inicializando ou beans JSF não prontos."
        )

    def fase_processo(self) -> None:
        self.log("Fase 1 — Dados do Processo")
        proc = self.previa.processo
        cnj = _split_cnj(proc.numero_processo)
        # O PJE-Calc recusa o save com "Dígito não confere" e o cálculo nunca
        # é gravado — todas as fases seguintes rodam no vazio. Parar aqui.
        _dv = _cnj_digito_esperado(cnj)
        if _dv is not None and _dv != cnj["digito"]:
            self.log(
                f"🛑 Número do processo {proc.numero_processo} com dígito verificador "
                f"inválido (o correto seria {_dv}) — o PJE-Calc recusa o cálculo. "
                f"Corrija o número na prévia e execute de novo."
            )
            raise RuntimeError(
                f"Número do processo com dígito verificador inválido: "
                f"{proc.numero_processo} (esperado {_dv})"
            )
        self._preencher("numero", cnj["numero"])
        self._preencher("digito", cnj["digito"])
        self._preencher("ano", cnj["ano"])
        self._preencher("justica", cnj["justica"], obrigatorio=False)
        self._preencher("regiao", cnj["regiao"])
        self._preencher("vara", cnj["vara"])
        self._preencher("valorDaCausa", _fmt_br(proc.valor_da_causa_brl))
        self._preencher("autuadoEm", proc.data_autuacao)

        # Reclamante / Reclamado — CPF/CNPJ das partes é OPCIONAL.
        # ⚠ INVARIANTE (caso Ariane 13/06/2026): o PJE-Calc NÃO exige
        # documento fiscal das partes para o cálculo (manual exige só para o
        # credor de honorários). A trava antiga (`_preencher obrigatorio=True`
        # default) abortava a Fase 1 com "Campo obrigatório vazio:
        # reclamanteNumeroDocumentoFiscal" quando a sentença não trazia o
        # CPF/CNPJ → cascata Seam: Dados do Processo não salvava, históricos
        # e verbas CALCULADO se perdiam, PJC saía só com a verba INFORMADA.
        # Quando o documento está vazio, NÃO marcar o radio nem preencher o
        # número (evita também o ValidatorException "tipo sem número" da
        # tarefa #30) — o PJE-Calc segue sem documento.
        self._preencher("reclamanteNome", proc.reclamante.nome)
        if (proc.reclamante.doc_fiscal.numero or "").strip():
            self._marcar_radio("documentoFiscalReclamante", proc.reclamante.doc_fiscal.tipo.value)
            self._preencher("reclamanteNumeroDocumentoFiscal", proc.reclamante.doc_fiscal.numero)
        else:
            self.log("  ℹ CPF/CNPJ da reclamante ausente — PJE-Calc não exige; seguindo sem documento")

        self._preencher("reclamadoNome", proc.reclamado.nome)
        if (proc.reclamado.doc_fiscal.numero or "").strip():
            self._marcar_radio("tipoDocumentoFiscalReclamado", proc.reclamado.doc_fiscal.tipo.value)
            self._preencher("reclamadoNumeroDocumentoFiscal", proc.reclamado.doc_fiscal.numero)
        else:
            self.log("  ℹ CPF/CNPJ da reclamada ausente — PJE-Calc não exige; seguindo sem documento")

        # Salvar Dados do Processo — OBRIGATÓRIO antes de fase_parametros_calculo
        # que chama _navegar_menu → page.goto(), descartando todo estado DOM não salvo.
        self.log("  → Salvando Dados do Processo...")
        self._clicar("salvar")
        self._aguardar_ajax(12000)
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=25000, bloqueante=False)
        if not sucesso:
            erro = self._verificar_erro_jsf()
            if erro:
                self.log(f"  ⚠ Erro JSF ao salvar Dados do Processo: {erro[:200]}")
        self._capturar_conversation_id()
        self.log("Fase 1 concluída")

    def fase_parametros_calculo(self) -> None:
        self.log("Fase 2 — Parâmetros do Cálculo")
        # Garantir que estamos em calculo.jsf (aba principal com Parâmetros).
        # Após Recentes reopen, calculo.jsf já é a página ativa, mas nav explícita
        # é necessária caso a função seja chamada de outra página.
        self._navegar_menu("li_calculo_dados_do_calculo")
        self._aguardar_ajax(5000)
        # Click na aba "Parâmetros do Cálculo"
        self._page.evaluate(
            """[...document.querySelectorAll('.rich-tab-header')].find(t =>
                t.textContent.trim() === 'Parâmetros do Cálculo')?.click()"""
        )
        self._aguardar_ajax()

        pc = self.previa.parametros_calculo
        # Estado/Município
        self._selecionar("estado", pc.estado_uf)
        self._aguardar_ajax(3000)
        self._selecionar("municipio", pc.municipio)

        # Datas
        self._preencher("dataAdmissaoInputDate", pc.data_admissao)
        if pc.data_demissao:  # contrato em curso: campo fica vazio; vale a Data Final
            self._preencher("dataDemissaoInputDate", pc.data_demissao)
        else:
            self.log("  ℹ contrato em curso — sem data de demissão; o cálculo vai até a Data Final")
        self._preencher("dataAjuizamentoInputDate", pc.data_ajuizamento)
        self._preencher("dataInicioCalculoInputDate", pc.data_inicio_calculo)
        self._preencher("dataTerminoCalculoInputDate", pc.data_termino_calculo)

        # Prescrição
        self._marcar_checkbox("prescricaoQuinquenal", pc.prescricao_quinquenal)
        self._marcar_checkbox("prescricaoFgts", pc.prescricao_fgts)

        # Remunerações
        self._selecionar("tipoDaBaseTabelada", pc.tipo_base_tabelada.value)
        self._preencher("valorMaiorRemuneracao", _fmt_br(pc.valor_maior_remuneracao_brl))
        self._preencher("valorUltimaRemuneracao", _fmt_br(pc.valor_ultima_remuneracao_brl))

        # Aviso prévio
        self._selecionar("apuracaoPrazoDoAvisoPrevio", pc.apuracao_aviso_previo.value)
        self._aguardar_ajax(3000)
        # Quando APURACAO_INFORMADA, o PJE-Calc renderiza o campo
        # 'prazoAvisoInformado' (obrigatório). Preencher com valor do JSON ou
        # calcular automaticamente conforme Lei 12.506/2011:
        #   30 dias base + 3 dias por ano completo trabalhado, máximo 90 dias.
        if pc.apuracao_aviso_previo.value == "APURACAO_INFORMADA":
            dias = getattr(pc, "prazo_aviso_previo_dias", None)
            if dias is None:
                # Auto-calcular: anos completos entre admissao e demissao
                try:
                    from datetime import datetime as _dt
                    d_adm = _dt.strptime(pc.data_admissao, "%d/%m/%Y")
                    d_dem = _dt.strptime(pc.data_demissao, "%d/%m/%Y")
                    anos = (d_dem - d_adm).days / 365.25
                    anos_completos = int(anos)
                    dias = min(30 + 3 * anos_completos, 90)
                    self.log(f"  ℹ prazo_aviso_previo_dias auto-calculado: {dias} (30 + 3×{anos_completos} anos)")
                except Exception as e:
                    dias = 30
                    self.log(f"  ⚠ falha auto-cálculo prazo aviso ({e}); usando 30")
            # O campo prazoAvisoInformado é renderizado condicionalmente via AJAX
            # após selecionar APURACAO_INFORMADA. Aguardar explicitamente a renderização.
            self._preencher_prazo_aviso_informado(dias)
        self._marcar_checkbox("projetaAvisoIndenizado", pc.projeta_aviso_indenizado)
        self._marcar_checkbox("limitarAvos", pc.limitar_avos)
        self._marcar_checkbox("zeraValorNegativo", pc.zerar_valor_negativo)

        # Feriados
        self._marcar_checkbox("consideraFeriadoEstadual", pc.considerar_feriado_estadual)
        self._marcar_checkbox("consideraFeriadoMunicipal", pc.considerar_feriado_municipal)

        # Carga horária
        self._preencher("valorCargaHorariaPadrao", _fmt_br(pc.carga_horaria.padrao_mensal))

        # Comentários JG — SOMENTE pc.comentarios_jg da prévia (fonte única).
        #
        # ⚠ INVARIANTE PERMANENTE — NÃO REVERTER (bug RODRIGO 0000447-51,
        # 11/06/2026): o fallback de auto-detecção de JG anterior assumia que o
        # DEVEDOR dos honorários sucumbenciais era o beneficiário da JG — sem
        # consultar `justica_gratuita`. Com devedor=RECLAMADO e JG só do
        # reclamante, o bot inventou "parte reclamado ... beneficiária da
        # Justiça Gratuita" (parte SEM deferimento + concordância errada).
        # A síntese correta (interseção JG ∩ devedor) é responsabilidade do
        # NORMALIZER (_norm_comentarios_jg) — ANTES da prévia, para o usuário
        # revisar. comentarios_jg=None na prévia significa "NÃO há suspensão
        # a anotar" e o bot deve respeitar (fidelidade prévia↔automação).
        jg_text = getattr(pc, "comentarios_jg", None)
        if jg_text:
            self._preencher("comentarios", jg_text, obrigatorio=False)

        # Salvar — validar persistência via padrão Calc Machine
        self.log("  → Clicando no botão salvar...")
        self._clicar("salvar")
        self.log("  → Aguardando processamento...")
        self._aguardar_ajax(15000)
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=30000, bloqueante=False)
        if not sucesso:
            erro = self._verificar_erro_jsf()
            if erro:
                self.log(f"  ⚠ Erro JSF detectado: {erro[:200]}")
            # Diagnóstico forense: o que o JSF está mostrando depois do save?
            self._diagnostico_pagina(contexto="pós-save Fase 2")
        # Extrair número do cálculo — prova de persistência no banco
        num = self._extrair_numero_calculo()
        if not num:
            self.log("  ⚠ Número do cálculo não detectado no DOM — persistência incerta")
            if sucesso:  # sucesso mas sem número = situação rara
                self._diagnostico_pagina(contexto="sucesso sem número")
        self._capturar_conversation_id()
        self.log("Fase 2 concluída")

    # Históricos auto-criados pelo PJE-Calc (não devem ser duplicados).
    #
    # ⚠ #80-Y (REGINALDO 0001876-87, 30/06/2026) — NÃO RE-ADICIONAR "SALÁRIO BASE":
    # o commit e41b4ab (04/05/2026) assumia que o PJE-Calc auto-cria um histórico
    # "SALÁRIO BASE". FALSO — o PJE-Calc só auto-cria "ÚLTIMA REMUNERAÇÃO" (é o
    # único citado nos alertas de liquidação). Quando a prévia traz um histórico
    # "SALÁRIO BASE" com valor real (REGINALDO: 1.594,11), pulá-lo deixava as
    # verbas CALCULADO (13º, FÉRIAS+1/3, HE) SEM base salarial → liquidação
    # bloqueada com "Falta selecionar pelo menos um Histórico Salarial" +
    # "Campo obrigatório: Histórico Salarial" no save dos parâmetros.
    # Removê-lo do skip faz o bot CRIAR o SALÁRIO BASE normalmente (fidelidade
    # prévia↔automação). Só afeta cálculos que listam SALÁRIO BASE explicitamente
    # — os que dependem de ÚLTIMA REMUNERAÇÃO seguem idênticos.
    _HISTORICOS_DEFAULT = {
        "ÚLTIMA REMUNERAÇÃO", "ULTIMA REMUNERACAO",
        "ADICIONAL DE INSALUBRIDADE PAGO",
    }

    def _expandir_evolucao_historico(self, historicos: list) -> list:
        """Expande HistoricoSalarial.evolucao em N entradas, cada uma cobrindo
        o período entre uma evolução e a seguinte. Bot processa o resultado
        igual ao caso N entradas separadas (comportamento estável).

        Estratégia (safe path):
        - Para cada hist com evolucao ≥ 2 steps: gera N entradas, cada uma
          com competencia_inicial = ev[i].competencia,
          competencia_final = (ev[i+1].competencia - 1mês) ou hist.competencia_final,
          valor_brl = ev[i].valor_brl,
          evolucao = None (já expandida).
        - hist sem evolucao: passa direto.

        Prévia continua mostrando 1 entrada consolidada para o usuário;
        bot cria N entradas no PJE-Calc (limitação arquitetural aceita).
        """
        def _comp_a_int(comp: str) -> int:
            m, a = comp.split("/")
            return int(a) * 12 + int(m)

        def _comp_anterior(comp: str) -> str:
            n = _comp_a_int(comp) - 1
            return f"{n % 12 or 12:02d}/{(n - 1) // 12}"

        expandido = []
        for h in historicos:
            ev = getattr(h, "evolucao", None)
            if not ev or len(ev) < 2:
                expandido.append(h)
                continue
            # Ordena por competência crescente
            steps = sorted(ev, key=lambda e: _comp_a_int(e.competencia))
            self.log(
                f"  ↪ Expandindo '{h.nome}' em {len(steps)} entradas (evolução)"
            )
            for i, s in enumerate(steps):
                comp_inicial = s.competencia
                if i + 1 < len(steps):
                    comp_final = _comp_anterior(steps[i + 1].competencia)
                else:
                    comp_final = h.competencia_final
                nova = h.model_copy(update={
                    "competencia_inicial": comp_inicial,
                    "competencia_final": comp_final,
                    "valor_brl": s.valor_brl,
                    "evolucao": None,
                })
                expandido.append(nova)
        return expandido

    def _aplicar_evolucao_ocorrencias_historico(self, hist) -> None:
        """#80-L (0000712-53): aplica a evolução de valores de UM histórico
        salarial às ocorrências MENSAIS já geradas (em vez de criar N históricos
        separados). Após "Gerar Ocorrências", a listagemMC tem 1 linha por mês
        (todas com o valor base). Aqui setamos o `valor` de cada mês conforme a
        evolução, em que cada step VIGORA da sua competência até a do próximo
        (formato step — vale tanto para evolução mensal completa quanto para
        poucos reajustes). O Save (full-form) persiste TODOS os valores das
        ocorrências de uma vez (não dependemos do a4j:support onchange por
        campo, evitando uma tempestade de AJAX em históricos longos)."""
        ev = getattr(hist, "evolucao", None) or []
        if not ev:
            return

        def _ci(comp: str) -> int:
            m, a = comp.split("/")
            return int(a) * 12 + int(m)

        steps = sorted(
            ((_ci(s.competencia), s.valor_brl) for s in ev), key=lambda t: t[0]
        )
        # #80-DJ: a `listagemMC` só existe DEPOIS do round-trip A4J do
        # `cmdGerarOcorrencias`. Ler na hora devolvia lista vazia e a evolução
        # era descartada com um aviso — o histórico ficava com o valor ÚNICO em
        # todas as competências.
        #
        # Efeito medido no 0000763-64 (10/09/2026): as férias de 2021/2022/2023
        # saíram com a base do ÚLTIMO salário (R$ 2.112,09) em vez da vigente em
        # cada período (1.800,43 / 1.883,61 / 1.977,79) — R$ 897 a mais que o
        # PJC do calculista. Atinge QUALQUER cálculo com progressão salarial, em
        # toda verba que use o histórico.
        for _t in range(1, 5):
            try:
                self._page.wait_for_selector(
                    "input[id*=':listagemMC:'][id$=':valor']",
                    state="attached", timeout=8000,
                )
                break
            except Exception:
                if _t == 1:
                    self.log(f"    ⏳ #80-DJ aguardando a listagem de ocorrências "
                             f"de '{hist.nome}' renderizar (A4J do Gerar)")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1200)

        # Ler o mês (coluna `data`) de cada linha de ocorrência da listagemMC.
        linhas = self._page.evaluate(
            r"""() => [...document.querySelectorAll("input[id*=':listagemMC:'][id$=':valor']")]
                .map(inp => {
                    const m = inp.id.match(/:listagemMC:(\d+):valor$/);
                    const idx = m ? m[1] : null;
                    let mes = '';
                    if (idx !== null) {
                        const pref = inp.id.slice(0, inp.id.lastIndexOf(':valor'));
                        const d = document.getElementById(pref + ':data');
                        mes = d ? (d.textContent || '').trim() : '';
                    }
                    return {id: inp.id, mes: mes};
                })"""
        )
        if not linhas:
            self.log(f"    ⚠ #80-L sem ocorrências geradas p/ '{hist.nome}' — evolução não aplicada")
            return
        mapping = {}
        for r in linhas:
            mes = (r.get("mes") or "").strip()
            if "/" not in mes:
                continue
            try:
                ci = _ci(mes)
            except Exception:
                continue
            val = steps[0][1]
            for sc, sv in steps:
                if sc <= ci:
                    val = sv
                else:
                    break
            mapping[r["id"]] = _fmt_br(val)
        if not mapping:
            self.log(f"    ⚠ #80-L não foi possível mapear meses das ocorrências de '{hist.nome}'")
            return
        n_set = self._page.evaluate(
            """(mapa) => {
                let n = 0;
                for (const id in mapa) {
                    const inp = document.getElementById(id);
                    if (!inp) continue;
                    inp.value = mapa[id];
                    n++;
                }
                return n;
            }""",
            mapping,
        )
        self.log(
            f"    ✓ #80-L evolução aplicada a {n_set}/{len(linhas)} ocorrência(s) "
            f"de '{hist.nome}' ({len(steps)} step(s))"
        )

    def fase_historico_salarial(self) -> None:
        self.log("Fase 3 — Histórico Salarial")
        self._navegar_menu("li_calculo_historico_salarial")

        def _norm(s: str) -> str:
            tabela = str.maketrans("ÁÉÍÓÚÇáéíóúç", "AEIOUCaeiouc")
            return (s or "").translate(tabela).upper().strip()

        defaults_norm = {_norm(n) for n in self._HISTORICOS_DEFAULT}

        # ⚠ #80-L (0000712-53, 27/06/2026): NÃO expandir a evolução em N
        # históricos separados (bug recorrente: "REMUNERACAO MENSAL" com 31
        # steps virava 31 históricos poluindo a listagem). O PJE-Calc suporta a
        # evolução de valores DENTRO de um único histórico: cria-se 1 histórico
        # cobrindo o período todo, clica "Gerar Ocorrências" e edita-se o valor
        # de cada mês na tabela de ocorrências (listagemMC, coluna `valor`
        # editável). Ver _aplicar_evolucao_ocorrencias_historico. A prévia já
        # traz 1 entrada consolidada por nome com .evolucao — iteramos direto.
        historicos_para_processar = list(self.previa.historico_salarial)
        for idx, hist in enumerate(historicos_para_processar):
            # Históricos default (PJE-Calc já criou em Fase 2): pulamos aqui
            # pois Seam está em modo criação — listagem inacessível. Edição
            # do default será feita em fase_pos_recentes_correcoes() após
            # reabertura via Recentes.
            if _norm(hist.nome) in defaults_norm:
                self.log(f"  ⏭ Pulando '{hist.nome}' — default do PJE-Calc (edição pós-Recentes)")
                continue

            # Reset de estado: após save anterior o form fica aberto em modo edição
            # (botões Confirmar/Salvar/Cancelar visíveis) — clicar Cancelar fecha
            # o form e retorna à listagem.
            try:
                cancelar = self._page.locator("input[id$=':cancelar'], input[id='formulario:cancelar']")
                if cancelar.count() > 0 and cancelar.first.is_visible():
                    cancelar.first.click(force=True)
                    self._aguardar_ajax(5000)
                    self._page.wait_for_timeout(1000)
            except Exception:
                pass
            # Navegar para listagem (com fallback double-hop se URL nav direto
            # re-render do mesmo estado).
            self._navegar_menu("li_calculo_historico_salarial")
            self._aguardar_ajax(10000)
            self._page.wait_for_timeout(1500)
            # Se botão incluir ainda não apareceu, fazer double-hop.
            if self._page.locator("input[id$=':incluir']").count() == 0:
                self._navegar_menu("li_calculo_dados_do_calculo")
                self._page.wait_for_timeout(1000)
                self._navegar_menu("li_calculo_historico_salarial")
                self._aguardar_ajax(10000)
                self._page.wait_for_timeout(1500)

            # Aguardar botão incluir aparecer (Tomcat pode demorar a renderizar
            # listing após save de outro histórico). Até 20s com retry.
            btn_incluir = None
            for tentativa in range(3):
                try:
                    self._page.wait_for_selector(
                        "input[type='button'][id$=':incluir'], input[id$=':incluir'][value]",
                        state="visible", timeout=10000
                    )
                    btn_incluir = self._page.locator(
                        "input[type='button'][id$=':incluir'], input[id$=':incluir'][value]"
                    ).first
                    break
                except Exception:
                    self.log(f"  ⚠ Botão 'incluir' não apareceu (tentativa {tentativa+1}/3) — re-navegando")
                    self._navegar_menu("li_calculo_historico_salarial")
                    self._aguardar_ajax(15000)
                    self._page.wait_for_timeout(2000)
            if not btn_incluir:
                # Diagnóstico
                _ids = self._page.evaluate(
                    """() => [...document.querySelectorAll('input[type=button],input[type=submit]')]
                        .filter(e => e.id && e.offsetParent)
                        .map(e => `${e.id}=${e.value}`).slice(0, 20)"""
                )
                self.log(f"  ⚠ Pulando '{hist.nome}' — botão 'incluir' não disponível. IDs: {_ids}")
                continue

            btn_incluir.click()
            self._aguardar_ajax(8000)

            # Espera o form aparecer — testa múltiplos seletores variantes
            form_pronto = False
            for sel in [
                "input[id='formulario:nome']",
                "input[id$=':nome'][type='text']",
                "[id$='nomeBase']",
                "input[name='formulario:nome']",
            ]:
                try:
                    self._page.wait_for_selector(sel, timeout=8000, state="visible")
                    form_pronto = True
                    self.log(f"  ✓ form Histórico aberto via selector: {sel}")
                    break
                except Exception:
                    continue
            if not form_pronto:
                # Diagnóstico: listar inputs visíveis na página
                _diag = self._page.evaluate(
                    """() => [...document.querySelectorAll('input,select,textarea')]
                        .filter(e => e.id && e.offsetParent)
                        .map(e => e.id).slice(0, 30)"""
                )
                self.log(f"  ⚠ form Histórico não abriu — IDs visíveis: {_diag}")
                # Pula esta entrada
                continue

            self._preencher("nome", hist.nome, obrigatorio=False)
            self._marcar_radio("tipoVariacaoDaParcela", hist.parcela.value)
            self._marcar_checkbox("fgts", hist.incidencias.fgts)
            self._marcar_checkbox("inss", hist.incidencias.cs_inss)
            # Quando CS=true, marcar proporcionalizarINSS para que as ocorrências
            # da Contribuição Social sejam auto-populadas com o valor da base.
            # Sem isso, a liquidação retorna "não possui valor cadastrado para
            # todas as ocorrências da Contribuição Social sobre Salários
            # Devidos" (descoberto 19/05/2026).
            if hist.incidencias.cs_inss:
                self._aguardar_ajax(2000)
                self._marcar_checkbox("proporcionalizarINSS", True)
            self._preencher("competenciaInicialInputDate", hist.competencia_inicial, obrigatorio=False)
            self._preencher("competenciaFinalInputDate", hist.competencia_final, obrigatorio=False)
            self._marcar_radio("tipoValor", hist.tipo_valor.value)

            # CRÍTICO: radio tipoValor dispara A4J.AJAX que re-renderiza o form
            # condicionalmente: INFORMADO mostra valorParaBaseDeCalculo;
            # CALCULADO mostra quantidade + baseDeReferencia. Sem esperar o
            # AJAX, o campo condicional não está no DOM e o _preencher/_selecionar
            # falham com "campo não existe — pulando" (bug Mikaely 28/05/2026:
            # histórico CALCULADO/SALARIO_MINIMO ficava sem quantidade nem base).
            self._aguardar_ajax(5000)
            self._page.wait_for_timeout(800)

            if hist.tipo_valor == TipoValor.INFORMADO:
                self._preencher("valorParaBaseDeCalculo", _fmt_br(hist.valor_brl), obrigatorio=False)
            else:
                # CALCULADO: quantidade + base_referencia. Aguardar campos
                # estarem visíveis antes de preencher (AJAX pode demorar).
                try:
                    self._page.wait_for_selector(
                        "input[id$=':quantidade']:not([type=hidden])",
                        state="visible", timeout=8000
                    )
                except Exception:
                    self.log("  ⚠ Campo 'quantidade' não apareceu em 8s após CALCULADO — tentando preencher mesmo assim")
                self._preencher("quantidade", _fmt_br(hist.calculado.quantidade_pct), obrigatorio=False)
                self._selecionar("baseDeReferencia", hist.calculado.base_referencia)
                # Dispatch change em baseDeReferencia também pode ter AJAX
                self._aguardar_ajax(3000)

            # CRÍTICO (descoberto via Calc Machine 12/05/2026): tanto INFORMADO
            # quanto CALCULADO precisam clicar "Gerar Ocorrências" antes do save.
            # Sem isso, PJE-Calc retorna 'Deve haver pelo menos um registro de Ocorrências.'
            try:
                self._clicar("cmdGerarOcorrencias")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                self.log(f"  ✓ Ocorrências geradas para '{hist.nome}'")
            except Exception as e:
                self.log(f"  ⚠ Falha ao gerar ocorrências '{hist.nome}': {e}")

            # ⚠ #80-L: aplicar a evolução de valores ÀS ocorrências mensais
            # (em vez de criar N históricos). Edita o valor de cada mês na
            # listagemMC conforme os steps da evolução.
            if getattr(hist, "evolucao", None):
                try:
                    self._aplicar_evolucao_ocorrencias_historico(hist)
                except Exception as e:
                    self.log(f"  ⚠ #80-L falha ao aplicar evolução em '{hist.nome}': {e}")

            self._clicar("salvar")
            self._aguardar_ajax(8000)
            # Padrão Calc Machine: aguardar "Operação realizada com sucesso"
            sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
            if not sucesso:
                erro = self._verificar_erro_jsf()
                if erro:
                    self.log(f"  ⚠ Erro ao salvar histórico '{hist.nome}': {erro[:200]}")
                self._diagnostico_pagina(contexto=f"pós-save histórico '{hist.nome}'")
            else:
                self.log(f"  ✓ Histórico '{hist.nome}' salvo")

        self.log("Fase 3 concluída")

    def fase_pos_recentes_correcoes(self) -> None:
        """Correções que só podem ser feitas após reabertura via Recentes
        (Seam em modo edição com listagens completas).

        Atualmente:
        - Históricos default com CS=true → editar para marcar
          proporcionalizarINSS e gerar ocorrências CS
        - Verbas INFORMADO → garantir valorDevido != 0 em ocorrências
        """
        def _norm(s: str) -> str:
            tabela = str.maketrans("ÁÉÍÓÚÇáéíóúç", "AEIOUCaeiouc")
            return (s or "").translate(tabela).upper().strip()
        defaults_norm = {_norm(n) for n in self._HISTORICOS_DEFAULT}

        # CRÍTICO: usar SIDEBAR click (não URL-nav) para preservar a mesma
        # conversação Seam em edit mode com dados populados. URL-nav cria
        # nova conv fresh sem o histórico/verbas já lançados.

        # 1) Editar históricos default com CS=true (passar valor para
        # preencher valorParaBaseDeCalculo — sem isso ocorrências CS ficam 0)
        for hist in self.previa.historico_salarial:
            if _norm(hist.nome) in defaults_norm and hist.incidencias.cs_inss:
                try:
                    if not self._navegar_menu_via_click("li_calculo_historico_salarial"):
                        self.log(f"  ⚠ Não conseguiu navegar via sidebar — skip '{hist.nome}'")
                        continue
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(2000)
                    valor = float(hist.valor_brl) if hist.tipo_valor.value == "INFORMADO" and hist.valor_brl else None
                    self._editar_default_historico_para_cs(
                        hist.nome,
                        valor_brl=valor,
                        competencia_inicial=hist.competencia_inicial,
                        competencia_final=hist.competencia_final,
                    )
                except Exception as e:
                    self.log(f"  ⚠ Erro pós-Recentes editar '{hist.nome}': {e}")

        # 1b) Default ÚLTIMA REMUNERAÇÃO SEM incidência (regra do usuário,
        # 10/11/2026: nunca CS nem FGTS nesse histórico). O PJE-Calc cria o
        # default com INSS marcado e a liquidação bloqueia ("não possui valor
        # cadastrado para todas as ocorrências da Contribuição Social"). A
        # prévia (normalizer) traz fgts=false/cs_inss=false quando o histórico
        # é listado; quando não é, ele existe mesmo assim e fica desmarcado.
        _ur = next((h for h in self.previa.historico_salarial
                    if _norm(h.nome) == "ULTIMA REMUNERACAO"), None)
        if _ur is None or not _ur.incidencias.cs_inss:
            try:
                if self._navegar_menu_via_click("li_calculo_historico_salarial"):
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(2000)
                    self._desmarcar_incidencias_default_historico(
                        "ÚLTIMA REMUNERAÇÃO",
                        fgts=bool(_ur.incidencias.fgts) if _ur else False,
                    )
            except Exception as e:
                self.log(f"  ⚠ Erro pós-Recentes desmarcar incidências do default: {e}")

        # Re-aplicar valorDevido em verbas INFORMADO pós-Recentes (defensivo:
        # se outer conv não @End'd, edits inline em fase_verbas podem ter
        # sido perdidas. Re-aplicar em conv pós-Recentes garante persistência).
        verbas_inf = [v for v in self.previa.verbas_principais
                       if getattr(v.parametros, "valor", None) == TipoValor.INFORMADO
                       and getattr(v.parametros.valor_devido, "valor_informado_brl", None)]
        for v in verbas_inf:
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    continue
                try:
                    self._page.wait_for_url("**/verba/verba-calculo.jsf**", timeout=15000)
                except Exception:
                    pass
                self._page.wait_for_load_state("networkidle", timeout=15000)
                self._page.wait_for_timeout(2000)
                self._configurar_ocorrencias_informado_inline(v)
            except Exception as e:
                self.log(f"  ⚠ Re-aplicar valorDevido '{v.nome_pjecalc}': {e}")

        # #80-EF: quantidade/valor MENSAL dos REFLEXOS (seção "Reflexos" da grade
        # de ocorrências da principal) — ex.: horas extras pagas por mês.
        for v in self.previa.verbas_principais:
            try:
                if self._reflexos_com_override_mensal(v):
                    self._aplicar_quantidades_mensais_reflexos(v)
            except Exception as e:
                self.log(f"  ⚠ #80-EF ocorrências dos reflexos de '{v.nome_pjecalc}': {e}")

        # #80-EH: verba CALCULADO MENSAL cuja grade ficou STALE (Regerar não
        # propagou quantidade INFORMADA / valor pago CALCULADO) — escrever na
        # grade exatamente a semântica da prévia. Só age quando Σ = 0.
        for v in self.previa.verbas_principais:
            try:
                self._garantir_ocorrencias_principal_calculado(v)
            except Exception as e:
                self.log(f"  ⚠ #80-EH ocorrências de '{v.nome_pjecalc}': {e}")

    def _garantir_ocorrencias_principal_calculado(self, v) -> bool:
        """#80-EH (0000448-36, 09/10/2026): garante que a grade de ocorrências
        de uma verba CALCULADO MENSAL reflete a prévia quando o Regerar
        pós-parâmetros NÃO regenerou (PJE-Calc deixou as ocorrências do
        Expresso: quantidade 0 e pago 0). Sintomas na liquidação: "O parâmetro
        Quantidade foi alterado após a geração das ocorrências", "Há divergência
        entre os valores gravados no campo valor pago das ocorrências e os
        valores resultantes das marcações" e "Todas as ocorrências ... foram
        salvas com quantidade igual a zero" — HE 50% e HE 100% liquidaram R$ 0
        com a fórmula correta (INFORMADA 24,5 / valor pago CALCULADO).

        Só age quando a grade está STALE (soma das quantidades = 0 com
        quantidade INFORMADA > 0 na prévia; soma do pago = 0 com valor pago
        CALCULADO sobre histórico que tem valores). Escreve na grade
        (`formulario:listagem:M:termoQuant` / `:valorPago`,
        parametrizar-ocorrencia.xhtml:247/296) exatamente a semântica da
        prévia: quantidade mensal INFORMADA proporcional aos dias do mês no
        período (como o PJE-Calc faz ao gerar — 1323c017: 8,67 × 14 meses =
        107,5) e o pago de cada competência lido do histórico (valor base +
        evolução, cada degrau vale até o próximo). Save verificado,
        `_ocorrencias_editadas=True`, Regerar Manter. IMPORTADA_DO_CARTAO com
        grade zerada → 🛑 (não se adivinha a coluna do cartão).
        """
        import re as _re
        from datetime import datetime as _dt, timedelta as _td
        import calendar as _cal
        p = v.parametros
        def _enum_nome(x):
            x = getattr(x, "value", x)
            return str(x or "").split(".")[-1]
        if _enum_nome(getattr(p, "valor", None)) != "CALCULADO":
            return True
        if _enum_nome(getattr(p, "ocorrencia_pagamento", None)) != "MENSAL":
            return True
        fc = getattr(p, "formula_calculado", None)
        q = getattr(fc, "quantidade", None) if fc else None
        q_tipo = _enum_nome(getattr(q, "tipo", None)) if q is not None else ""
        q_val = float(getattr(q, "valor", 0) or 0) if q is not None else 0.0
        vp = getattr(p, "valor_pago", None)
        vp_tipo = _enum_nome(getattr(vp, "tipo", None)) if vp is not None else ""
        vp_hist = getattr(vp, "base_historico_nome", None) if vp is not None else None
        quer_qtd = q_tipo in ("INFORMADA", "IMPORTADA_DO_CARTAO") and (q_tipo == "IMPORTADA_DO_CARTAO" or q_val > 0)
        quer_pago = vp_tipo == "CALCULADO" and bool(vp_hist)
        if not quer_qtd and not quer_pago:
            return True
        nome = v.nome_pjecalc
        cands = [c for c in {v.nome_pjecalc, getattr(v, "expresso_alvo", None)} if c]
        grid_ok = False
        for tent in range(1, 4):
            self._aguardar_servidor_ocioso(contexto=f"#80-EH pré-grade '{nome}'")
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._page.wait_for_function(
                    "() => document.querySelectorAll('a.linkOcorrencias').length > 0", timeout=20000,
                )
                self._page.wait_for_timeout(800)
            except Exception as _e:
                self.log(f"    ⚠ #80-EH listagem não ancorou (tent {tent}/3): {str(_e)[:80]}")
                continue
            link_id = self._page.evaluate(
                """(cands) => {
                    const norm = s => (s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toUpperCase().replace(/\s+/g,' ').trim();
                    const alvos = cands.map(norm);
                    const links = [...document.querySelectorAll('a.linkOcorrencias')]
                        .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                    for (const a of links) {
                        const tr = a.closest('tr'); if (!tr) continue;
                        for (const td of tr.querySelectorAll('td')) {
                            if (alvos.includes(norm(td.textContent.replace(/Exibir|Ocultar/gi,'')))) return a.id;
                        }
                    }
                    return null;
                }""",
                cands,
            )
            if not link_id:
                self.log(f"    ⚠ #80-EH linkOcorrencias de '{nome}' não encontrado (tent {tent}/3)")
                continue
            _esc = link_id.replace(":", "\\:")
            try:
                self._page.locator(f"a#{_esc}").click(force=True, timeout=8000)
            except Exception:
                try:
                    self._page.evaluate("(id) => { const a = document.getElementById(id); if (a) a.click(); }", link_id)
                except Exception:
                    pass
            self._aguardar_ajax(10000)
            try:
                self._page.wait_for_selector("input[id^='formulario:listagem:'][id$=':termoQuant']", timeout=20000)
                grid_ok = True
                break
            except Exception:
                self.log(f"    ⚠ #80-EH grade de '{nome}' sem linhas (tent {tent}/3)")
        if not grid_ok:
            self.log(f"    🛑 #80-EH grade de ocorrências de '{nome}' não abriu — ocorrências podem estar zeradas (quantidade/pago)")
            return False
        self._page.wait_for_timeout(800)

        def _ler():
            return self._page.evaluate(
                """() => {
                    const out = [];
                    for (const inp of document.querySelectorAll("input[id^='formulario:listagem:'][id$=':termoQuant']")) {
                        const m = inp.id.match(/^formulario:listagem:(\d+):termoQuant$/); if (!m) continue;
                        const M = +m[1];
                        const tr = inp.closest('tr');
                        // 5ª execução (09/10/2026): a data da linha vive no INPUT dataInicial
                        // (value), não no textContent do <tr> — sem ela o mês ficava vazio:
                        // fração 1,0 em todos os meses e pago nunca casado.
                        const re = /(\\d{2})\\/(\\d{2})\\/(\\d{4})/;
                        let data = '';
                        if (tr) {
                            const di = tr.querySelector('[id$=":dataInicial"], [id*=":dataInicial"]');
                            if (di) data = (di.value || di.textContent || '').trim();
                            if (!re.test(data)) {
                                for (const el of tr.querySelectorAll('td, input, span')) {
                                    const t = (el.value || el.textContent || '').trim();
                                    const mm0 = t.match(re);
                                    if (mm0) { data = mm0[0]; break; }
                                }
                            }
                        }
                        const mm = data.match(re);
                        const pg = document.getElementById(`formulario:listagem:${M}:valorPago`);
                        const cb = tr ? tr.querySelector("input[type=checkbox][id$=':ativo']") : null;
                        const num = s => parseFloat((s||'0').replace(/\./g,'').replace(',','.')) || 0;
                        out.push({M, data: mm ? mm[0] : '', mes: mm ? (mm[2] + '/' + mm[3]) : '',
                                  qtd: num(inp.value), pago: pg ? num(pg.value) : null,
                                  ativo: cb ? cb.checked : null});
                    }
                    return out.sort((a, b) => a.M - b.M);
                }"""
            ) or []
        linhas = _ler()
        if not linhas:
            self.log(f"    🛑 #80-EH grade de '{nome}' vazia")
            return False
        _pi0 = _re.match(r"\d{2}/(\d{2})/(\d{4})", getattr(p, "periodo_inicio", "") or "")
        if _pi0 and any(not r["mes"] for r in linhas):
            _b = int(_pi0.group(2)) * 12 + int(_pi0.group(1)) - 1
            for i2, r in enumerate(linhas):
                if not r["mes"]:
                    tot = _b + i2
                    r["mes"] = f"{tot % 12 + 1:02d}/{tot // 12}"
            self.log(f"    ℹ #80-EH grade de '{nome}' sem data nas linhas — meses derivados do período (início {getattr(p, 'periodo_inicio', '')})")
        soma_q = sum(r["qtd"] for r in linhas)
        soma_p = sum((r["pago"] or 0) for r in linhas)
        self.log(f"    ℹ #80-EH grade de '{nome}': {len(linhas)} linha(s), Σquantidade={soma_q:g}, Σpago={soma_p:.2f}")

        def _p(x):
            try:
                return _dt.strptime(x, "%d/%m/%Y")
            except Exception:
                return None
        pi, pf = _p(getattr(p, "periodo_inicio", "") or ""), _p(getattr(p, "periodo_fim", "") or "")

        def _frac_mes(mes):
            # fração do mês coberta pelo período da verba (dias no período / dias do mês)
            try:
                mm, aa = int(mes[:2]), int(mes[3:7])
            except Exception:
                return 1.0
            ndias = _cal.monthrange(aa, mm)[1]
            ini = _dt(aa, mm, 1); fim = _dt(aa, mm, ndias)
            if pi and pi > ini: ini = pi
            if pf and pf < fim: fim = pf
            if fim < ini: return 0.0
            return ((fim - ini).days + 1) / ndias

        # pago por competência a partir do histórico da prévia (valor base + evolução)
        pago_por_mes = {}
        if quer_pago:
            hist = None
            for h in (self.previa.historico_salarial or []):
                if self._norm_ascii(h.nome) == self._norm_ascii(vp_hist):
                    hist = h; break
            if hist is None:
                self.log(f"    ⚠ #80-EH histórico '{vp_hist}' do valor pago não está na prévia")
                quer_pago = False
            else:
                degraus = []
                ev = getattr(hist, "evolucao", None) or []
                for e in ev:
                    c = str(getattr(e, "competencia", "") or "")
                    try:
                        degraus.append((int(c[3:7]) * 12 + int(c[:2]) - 1, float(getattr(e, "valor_brl", 0) or 0)))
                    except Exception:
                        pass
                degraus.sort()
                base_val = float(getattr(hist, "valor_brl", 0) or 0)
                ci, cf = str(hist.competencia_inicial or ""), str(hist.competencia_final or "")
                def _ym(c):
                    try: return int(c[3:7]) * 12 + int(c[:2]) - 1
                    except Exception: return None
                ymi, ymf = _ym(ci), _ym(cf)
                for r in linhas:
                    ym = _ym(r["mes"]) if r["mes"] else None
                    if ym is None or (ymi is not None and ym < ymi) or (ymf is not None and ym > ymf):
                        pago_por_mes[r["M"]] = 0.0
                        continue
                    val = base_val
                    for d_ym, d_val in degraus:
                        if d_ym <= ym:
                            val = d_val
                    pago_por_mes[r["M"]] = val
        escritos = []
        if quer_qtd and soma_q == 0:
            if q_tipo == "IMPORTADA_DO_CARTAO":
                self.log(f"    🛑 #80-EH '{nome}': quantidade IMPORTADA_DO_CARTAO com grade ZERADA — o Regerar não propagou o cartão; conferir no PJE-Calc (não se adivinha a coluna)")
            else:
                for r in linhas:
                    qv = round(q_val * _frac_mes(r["mes"]), 4) if r["mes"] else q_val
                    escritos.append((f"formulario:listagem:{r['M']}:termoQuant", qv))
        if quer_pago and soma_p == 0 and any(x > 0 for x in pago_por_mes.values()):
            for r in linhas:
                escritos.append((f"formulario:listagem:{r['M']}:valorPago", pago_por_mes.get(r["M"], 0.0)))
        if not escritos:
            self.log(f"    ✓ #80-EH grade de '{nome}' já reflete a prévia — nada a fazer")
            return True
        for _id, val in escritos:
            self._page.evaluate(
                """([id, valor]) => {
                    const el = document.getElementById(id);
                    if (!el) return false;
                    el.value = valor;
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    return true;
                }""",
                [_id, _fmt_br(val)],
            )
        nq = sum(1 for i, _ in escritos if i.endswith(":termoQuant")); npg = len(escritos) - nq
        self.log(f"    → #80-EH '{nome}': {nq} quantidade(s) e {npg} valor(es) pago escritos na grade (grade estava stale)")
        self._aguardar_ajax(3000)
        salvo = False
        try:
            self._clicar_salvar_flex()
            salvo = bool(self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False))
        except Exception as _e:
            self.log(f"    ⚠ #80-EH salvar grade: {str(_e)[:80]}")
        if not salvo:
            self.log(f"    🛑 #80-EH save da grade de '{nome}' SEM confirmação — quantidade/pago podem seguir zerados")
            return False
        self._ocorrencias_editadas = True
        # releitura (ground truth do bean) — reabrir a grade
        try:
            self._navegar_menu("li_calculo_verbas"); self._aguardar_ajax(6000); self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                self.log(f"    ✓ Regerar (Manter) pós-grade de '{nome}'")
        except Exception as _e:
            self.log(f"    ⚠ #80-EH Regerar pós-grade: {_e}")
        self.log(f"    ✓ #80-EH ocorrências de '{nome}' gravadas: Σqtd={sum(v for i, v in escritos if i.endswith(':termoQuant')):g} Σpago={sum(v for i, v in escritos if i.endswith(':valorPago')):.2f}")
        return True

    def _reflexos_com_override_mensal(self, verba_principal) -> list:
        """#80-EF: reflexos da principal com `ocorrencias_override.valores_mensais`
        trazendo quantidade/valor por mês (ex.: horas extras pagas nos holerites)."""
        out = []
        for r in (getattr(verba_principal, "reflexos", None) or []):
            ov = getattr(r, "ocorrencias_override", None)
            if ov is None or getattr(ov, "modo", None) != "valores_mensais":
                continue
            vms = getattr(ov, "valores_mensais", None) or []
            if any(getattr(o, "quantidade", None) is not None
                   or getattr(o, "valor_devido", None) or getattr(o, "valor_pago", None)
                   for o in vms):
                out.append((r, vms))
        return out

    def _aplicar_quantidades_mensais_reflexos(self, verba_principal) -> bool:
        """#80-EF (0000725-37, 04/10/2026): aplica quantidade/valor MENSAL nos
        REFLEXOS pela seção "Reflexos" da grade de Ocorrências da PRINCIPAL.

        O calculista lançou as horas extras pagas (8,18 h em 05/2021, 10,40 h
        em 10/2021, 33,18 h em 11/2021, 32,16 h em 12/2021) linha a linha
        nessa seção; o bot só sabia a quantidade ÚNICA do form do reflexo
        (média 8,39 h). DOM (doc 07 §3): cada reflexo marcado tem uma
        subseção `formulario:reflexos:N:` com cabeçalho (nome do reflexo) e
        linhas `reflexos:N:listagem:M:termoQuantReflexo` /
        `valorDevidoReflexo` / `valorPagoReflexo`.

        Regras: seção ↔ reflexo casados pelo NOME no cabeçalho (nunca por
        índice; sem casamento → 🛑, não adivinha); mês da linha pela data no
        <tr>, senão período do reflexo + M; meses NÃO listados recebem
        quantidade 0 quando o override traz quantidades (semântica da Fase 5:
        "não listado = zero"); save verificado; `_ocorrencias_editadas=True`
        (Sobrescrever global proibido daí em diante); Regerar Manter.
        """
        pares = self._reflexos_com_override_mensal(verba_principal)
        if not pares:
            return True
        nome = verba_principal.nome_pjecalc
        self.log(f"  → #80-EF ocorrências dos reflexos de '{nome}': {len(pares)} reflexo(s) com valores mensais")
        import re as _re_ef
        grid_ok = False
        for tent in range(1, 4):
            self._aguardar_servidor_ocioso(contexto="#80-EF pré-grade dos reflexos")
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._page.wait_for_function(
                    "() => document.querySelectorAll('a.linkOcorrencias').length > 0", timeout=20000,
                )
                self._page.wait_for_timeout(1000)
            except Exception as _e:
                self.log(f"    ⚠ #80-EF listagem não ancorou (tent {tent}/3): {str(_e)[:80]}")
                continue
            link_id = self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                    const links = [...document.querySelectorAll('a.linkOcorrencias')]
                        .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                    for (const a of links) {
                        const tr = a.closest('tr');
                        if (!tr) continue;
                        for (const td of tr.querySelectorAll('td')) {
                            if (norm(td.textContent.replace(/Exibir|Ocultar/gi,'')) === norm(alvo)) return a.id;
                        }
                    }
                    return null;
                }""",
                nome,
            )
            if not link_id:
                self.log(f"    ⚠ #80-EF linkOcorrencias de '{nome}' não encontrado (tent {tent}/3)")
                continue
            _esc_ef = link_id.replace(":", "\\:")
            try:
                self._page.locator(f"a#{_esc_ef}").click(force=True, timeout=8000)
            except Exception as _e:
                self.log(f"    ⚠ #80-EF click linkOcorrencias: {str(_e)[:80]} — JS click")
                try:
                    self._page.evaluate("(id) => { const a = document.getElementById(id); if (a) a.click(); }", link_id)
                except Exception:
                    pass
            self._aguardar_ajax(10000)
            try:
                self._page.wait_for_selector(
                    "input[id*=':reflexos:'][id$=':termoQuantReflexo']", timeout=20000,
                )
                grid_ok = True
                break
            except Exception:
                self.log(f"    ⚠ #80-EF grade sem seção 'Reflexos' (tent {tent}/3)")
        if not grid_ok:
            self.log(f"    🛑 #80-EF grade de ocorrências de '{nome}' sem seção de reflexos — quantidades mensais NÃO aplicadas")
            return False
        self._page.wait_for_timeout(1000)
        secoes = self._page.evaluate(
            """() => {
                const secs = {};
                for (const el of document.querySelectorAll('[id^="formulario:reflexos:"]')) {
                    const m = el.id.match(/^formulario:reflexos:(\\d+):/); if (!m) continue;
                    secs[m[1]] = secs[m[1]] || {rows: new Set()};
                    const r = el.id.match(/:listagem:(\\d+):termoQuantReflexo$/);
                    if (r) secs[m[1]].rows.add(+r[1]);
                }
                const out = [];
                for (const n of Object.keys(secs)) {
                    // Run 5: o textContent do container vinha com o <script> do
                    // SimpleTogglePanel e o nome ficava fora dos 400 chars. O
                    // nome do reflexo é o <label class="labelOcorrencia"> do
                    // painel da seção (parametrizar-ocorrencia.xhtml:468,
                    // `<h:outputLabel styleClass="labelOcorrencia" value="#{reflexo.nome}"/>`).
                    let txt = '';
                    const painel = document.getElementById(`formulario:reflexos:${n}:panelReflexo`);
                    const lbl = painel ? painel.querySelector('.labelOcorrencia') : null;
                    if (lbl) txt = lbl.textContent || '';
                    if (!txt) {
                        let a = document.querySelector(`[id^="formulario:reflexos:${n}:"]`);
                        while (a && a !== document.body) {
                            const outros = [...a.querySelectorAll('[id^="formulario:reflexos:"]')]
                                .filter(e => !e.id.startsWith(`formulario:reflexos:${n}:`));
                            if (outros.length) break;
                            const l2 = a.querySelector('.labelOcorrencia');
                            if (l2) { txt = l2.textContent || ''; break; }
                            a = a.parentElement;
                        }
                    }
                    const rows = [...secs[n].rows].sort((x, y) => x - y).map(M => {
                        const inp = document.getElementById(`formulario:reflexos:${n}:listagem:${M}:termoQuantReflexo`);
                        const tr = inp ? inp.closest('tr') : null;
                        const mm = tr ? (tr.textContent || '').match(/(\\d{2})\\/(\\d{2})\\/(\\d{4})/) : null;
                        return {M, mes: mm ? (mm[2] + '/' + mm[3]) : ''};
                    });
                    out.push({n, header: txt.replace(/\\s+/g, ' ').trim().slice(0, 400), rows});
                }
                return out;
            }"""
        )
        def _norm(s):
            import unicodedata as _ud
            t = _ud.normalize("NFD", s or "").encode("ascii", "ignore").decode().upper()
            return _re_ef.sub(r"\s+", " ", t.replace("º", "").replace("ª", "")).strip()
        self.log(f"    ℹ #80-EF seções de reflexo na grade: " + "; ".join(
            f"{s['n']}:{s['header'][:60]}({len(s['rows'])} linhas)" for s in secoes))
        aplicados = 0
        usadas: set = set()
        for r, vms in pares:
            r_nome = (r.nome or r.expresso_reflex_alvo or "")
            # Run 6: o reflexo Manual é nomeado pelo `nome` da prévia ("HORAS
            # EXTRAS SOBRE…") e o alvo Expresso traz "HORAS EXTRAS 50%" — casar
            # pelo TIPO de qualquer um dos dois, por substring e por tokens
            # (sem o percentual), exigindo seção ÚNICA.
            def _tipo(s):
                s = (s or "").upper()
                return _norm(s.split(" SOBRE ")[0] if " SOBRE " in s else s)
            tipos = [t for t in {_tipo(r.nome), _tipo(r.expresso_reflex_alvo)} if t]
            def _toks(s):
                return {t for t in _re_ef.split(r"[^A-Z0-9]+", s) if len(t) > 2 and "%" not in t and not t.isdigit()}
            def _casa(header):
                h = _norm(header)
                if any(t in h for t in tipos):
                    return True
                ht = _toks(h.split(" SOBRE ")[0] if " SOBRE " in h else h)
                return any(_toks(t) and _toks(t) <= ht for t in tipos)
            cands = [s for s in secoes if s["n"] not in usadas and _casa(s["header"])]
            tipo = tipos[0] if tipos else ""
            if len(cands) != 1:
                self.log(f"    🛑 #80-EF reflexo '{r_nome[:45]}': {len(cands)} seção(ões) casam o tipo {tipos} — não aplicado (não se adivinha)")
                continue
            sec = cands[0]
            usadas.add(sec["n"])
            n = sec["n"]
            # mês base para linhas sem data no <tr>
            ov_r = getattr(r, "parametros_override", None)
            pi = (getattr(ov_r, "periodo_inicio", None) if ov_r else None) or getattr(verba_principal.parametros, "periodo_inicio", None) or ""
            _m0 = _re_ef.match(r"\d{2}/(\d{2})/(\d{4})", pi)
            base = (int(_m0.group(2)), int(_m0.group(1))) if _m0 else None
            por_mes = {}
            for o in vms:
                por_mes[str(o.mes).strip()] = o
            tem_qtd = any(getattr(o, "quantidade", None) is not None for o in vms)
            setados = []
            for i, row in enumerate(sec["rows"]):
                mes = row["mes"]
                if not mes and base is not None:
                    tot = base[0] * 12 + (base[1] - 1) + i
                    mes = f"{tot % 12 + 1:02d}/{tot // 12}"
                o = por_mes.get(mes)
                campos = []
                if tem_qtd:
                    q = float(getattr(o, "quantidade", None) or 0) if o is not None else 0.0
                    campos.append(("termoQuantReflexo", q))
                if o is not None and getattr(o, "valor_devido", None):
                    campos.append(("valorDevidoReflexo", float(o.valor_devido)))
                if o is not None and getattr(o, "valor_pago", None):
                    campos.append(("valorPagoReflexo", float(o.valor_pago)))
                for suf, val in campos:
                    ok = self._page.evaluate(
                        """([id, valor]) => {
                            const el = document.getElementById(id);
                            if (!el) return false;
                            el.value = valor;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('blur', {bubbles: true}));
                            return true;
                        }""",
                        [f"formulario:reflexos:{n}:listagem:{row['M']}:{suf}", _fmt_br(val)],
                    )
                    if ok and val:
                        setados.append(f"{mes}:{suf[:5]}={_fmt_br(val)}")
            self.log(f"    ✓ #80-EF seção {n} '{sec['header'][:40]}': {len(sec['rows'])} linha(s), valores: {setados or 'todos 0'}")
            aplicados += 1
        if not aplicados:
            return False
        self._aguardar_ajax(3000)
        salvo = False
        try:
            self._clicar_salvar_flex()
            salvo = bool(self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False))
        except Exception as _e:
            self.log(f"    ⚠ #80-EF salvar grade: {str(_e)[:80]}")
        if salvo:
            self.log(f"    ✓ #80-EF ocorrências dos reflexos de '{nome}' salvas")
            self._ocorrencias_editadas = True
        else:
            self.log(f"    🛑 #80-EF save das ocorrências dos reflexos de '{nome}' SEM confirmação")
        try:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                self.log("    ✓ Regerar pós-ocorrências dos reflexos")
        except Exception as _e:
            self.log(f"    ⚠ Regerar pós-ocorrências dos reflexos: {_e}")
        return salvo

    def _desmarcar_incidencias_default_historico(self, nome: str, fgts: bool = False) -> None:
        """Desmarca CS (inss) e FGTS do histórico default do PJE-Calc (#80-EI).

        O default "ÚLTIMA REMUNERAÇÃO" nasce com INSS marcado; sem valor nas
        ocorrências de CS a liquidação alerta/bloqueia. Aplica o que a prévia
        diz (incidências desmarcadas).

        #80-EQ (0001484-16, 05/12/2026 — NÃO REVERTER): o form de Alteração era
        aberto por click JS no link (inerte em a4j:commandLink — Invariante 3)
        logo após a navegação, sem esperar nem verificar: em 6 de 8 execuções o
        form não abriu ("✓ incideINSS desmarcado em 0 ocorrência(s)" +
        "Botão não encontrado: salvar") e o PJC saiu com incidenciaINSS=true —
        alerta "ÚLTIMA REMUNERAÇÃO não possui valor cadastrado para todas as
        ocorrências da Contribuição Social sobre Salários Devidos". Agora: gate
        #80-H, linha casada pela CÉLULA exata da `formulario:listagem`, click
        NATIVO no `alterarHistorico`, espera do checkbox `inss`, save
        verificado, retry ×3 re-navegando pelo sidebar; falha → 🛑 + pendência
        `historico_default_com_cs` no gate pós-PJC (nunca silencioso).
        """
        self.log(f"  → Desmarcar incidências do default '{nome}' (CS/FGTS)")
        ultimo = ""
        for tent in range(1, 4):
            try:
                if tent > 1:
                    self._aguardar_servidor_ocioso(f"#80-EQ retry '{nome}'")
                    if not self._navegar_menu_via_click("li_calculo_historico_salarial"):
                        ultimo = "sidebar Histórico Salarial não navegou"
                        continue
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1500)
                self._aguardar_servidor_ocioso(f"#80-EQ pré-form '{nome}'")
                link_id = self._page.evaluate(
                    """(nome) => {
                        const strip = s => (s||'').normalize('NFD')
                            .replace(/[\u0300-\u036f]/g,'').trim().toUpperCase();
                        const alvo = strip(nome);
                        for (const a of document.querySelectorAll(
                                "a[id*='listagem:'][id$=':alterarHistorico']")) {
                            const tr = a.closest('tr');
                            if (!tr) continue;
                            for (const td of tr.querySelectorAll('td')) {
                                if (strip(td.textContent) === alvo) return a.id;
                            }
                        }
                        return null;
                    }""",
                    nome,
                )
                if not link_id:
                    if tent == 1:
                        self.log(f"    ℹ '{nome}': não está na listagem — nada a desmarcar")
                        return
                    ultimo = "linha não encontrada na listagem"
                    continue
                esc = link_id.replace(":", "\\:")
                self._page.locator(f"a#{esc}").click(force=True)
                self._aguardar_ajax(8000)
                try:
                    self._page.wait_for_selector(
                        "input[type='checkbox'][id$=':inss']", state="visible", timeout=15000)
                except Exception:
                    ultimo = "form de Alteração não abriu"
                    self.log(f"    ⚠ #80-EQ tentativa {tent}/3: {ultimo}")
                    continue
                self._marcar_checkbox_se_diferente("inss", False)
                self._aguardar_ajax(2000)
                self._marcar_checkbox_se_diferente("proporcionalizarINSS", False)
                self._marcar_checkbox_se_diferente("fgts", bool(fgts))
                self._aguardar_ajax(1500)
                # Ocorrências já geradas: desmarcar incideINSS por linha (o
                # Salvar full-form envia o estado dos checkboxes).
                n = self._page.evaluate("""() => {
                    let n = 0;
                    document.querySelectorAll("input[id$=':incideINSS']").forEach(cb => {
                        if (!cb.disabled && cb.checked) {
                            cb.checked = false;
                            cb.dispatchEvent(new Event('change', {bubbles: true}));
                            n++;
                        }
                    });
                    return n;
                }""")
                self.log(f"    ✓ incideINSS desmarcado em {n} ocorrência(s)")
                inss_on = self._page.locator(
                    "input[type='checkbox'][id$=':inss']").first.is_checked()
                if inss_on:
                    ultimo = "checkbox CS (inss) não desmarcou"
                    self.log(f"    ⚠ #80-EQ tentativa {tent}/3: {ultimo}")
                    continue
                self._clicar("salvar")
                self._aguardar_ajax(8000)
                if self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False):
                    self.log(f"    ✓ #80-EQ '{nome}' salvo sem CS (tentativa {tent})")
                    return
                ultimo = "save sem confirmação"
                self.log(f"    ⚠ #80-EQ tentativa {tent}/3: {ultimo}")
            except Exception as e:
                ultimo = str(e)[:160]
                self.log(f"    ⚠ #80-EQ tentativa {tent}/3 '{nome}': {ultimo}")
        self.log(f"    🛑 #80-EQ '{nome}' NÃO desmarcado após 3 tentativas ({ultimo}) — "
                 f"CS segue marcada no histórico default; a liquidação acusará "
                 f"'não possui valor cadastrado ... Contribuição Social'")
        if not hasattr(self, "_pendencias_historico_default"):
            self._pendencias_historico_default = []
        self._pendencias_historico_default.append(f"{nome}: {ultimo}")

    def _editar_default_historico_para_cs(self, nome: str, valor_brl: float | None = None,
                                            competencia_inicial: str | None = None,
                                            competencia_final: str | None = None) -> None:
        """Edita entrada default do histórico salarial (criada pelo PJE-Calc)
        para marcar incidência CS + proporcionalizarINSS + setar valor base
        + atualizar competências + gerar ocorrências e salvar.

        valor_brl: valor a setar em valorParaBaseDeCalculo (tipo INFORMADO).
        competencia_inicial/final: período do histórico (formato MM/YYYY).
        Sem isso, default ÚLTIMA REMUNERAÇÃO tem período de 1 mês →
        ocorrências CS incompletas → liquidação bloqueia.
        """
        self.log(f"  → Editar default histórico '{nome}' para configurar CS")
        try:
            # Localizar linha pela nome e clicar linkAlterar
            clicou = self._page.evaluate(
                """(nome) => {
                    const linhas = document.querySelectorAll('table.rich-table tbody tr');
                    for (const tr of linhas) {
                        const txt = tr.textContent || '';
                        if (txt.toUpperCase().includes(nome.toUpperCase())) {
                            const link = tr.querySelector('a.linkAlterar');
                            if (link) { link.click(); return true; }
                        }
                    }
                    return false;
                }""",
                nome,
            )
            if not clicou:
                self.log(f"    ⚠ '{nome}': linkAlterar não encontrado — skip")
                return
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(1500)
            # Marcar inss (CS) + proporcionalizarINSS
            self._marcar_checkbox("inss", True)
            self._aguardar_ajax(2000)
            self._marcar_checkbox("proporcionalizarINSS", True)
            self._aguardar_ajax(1500)
            # Atualizar competências (período do histórico) se fornecidas
            if competencia_inicial:
                try:
                    self._preencher("competenciaInicialInputDate", competencia_inicial, obrigatorio=False)
                    self.log(f"    ✓ competenciaInicial = {competencia_inicial}")
                except Exception as e:
                    self.log(f"    ⚠ competenciaInicial erro: {e}")
            if competencia_final:
                try:
                    self._preencher("competenciaFinalInputDate", competencia_final, obrigatorio=False)
                    self.log(f"    ✓ competenciaFinal = {competencia_final}")
                except Exception as e:
                    self.log(f"    ⚠ competenciaFinal erro: {e}")
            # Setar valor base se fornecido (tipo INFORMADO)
            if valor_brl is not None:
                try:
                    self._preencher("valorParaBaseDeCalculo", _fmt_br(valor_brl), obrigatorio=False)
                    self.log(f"    ✓ valorParaBaseDeCalculo = {_fmt_br(valor_brl)}")
                except Exception as e:
                    self.log(f"    ⚠ valorParaBaseDeCalculo erro: {e}")
            # Garantir ocorrências geradas com CS
            try:
                self._clicar("cmdGerarOcorrencias")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1500)
            except Exception as e:
                self.log(f"    ⚠ cmdGerarOcorrencias erro: {e}")
            # Marcar CS em TODAS as ocorrências (incideINSS por linha):
            # selecionarTodos4 marca todos os checkboxes .labelInput4 de uma vez
            # ALTERNATIVA: iterar formulario:listagemMC:N:incideINSS
            try:
                marcados = self._page.evaluate("""() => {
                    // Estratégia 1: clicar selecionarTodos4 (select all CS)
                    const todos = document.getElementById('selecionarTodos4');
                    if (todos && !todos.checked) {
                        todos.click();
                        // Disparar o handler do prepararCheckAll
                        if (window.jQuery) {
                            window.jQuery('.labelInput4:enabled').prop('checked', true);
                            window.jQuery('.labelInput4:enabled').each(function(){
                                this.dispatchEvent(new Event('change', {bubbles: true}));
                            });
                        }
                    }
                    // Estratégia 2: marcar diretamente cada incideINSS
                    const checkboxes = document.querySelectorAll("input[id$=':incideINSS']");
                    let n = 0;
                    checkboxes.forEach(cb => {
                        if (!cb.disabled && !cb.checked) {
                            cb.checked = true;
                            cb.dispatchEvent(new Event('change', {bubbles: true}));
                            cb.dispatchEvent(new Event('click', {bubbles: true}));
                            n++;
                        }
                    });
                    return {todosClicked: !!todos, nCheckboxes: checkboxes.length, marcados: n};
                }""")
                self.log(f"    ✓ incideINSS marcado: {marcados}")
                self._aguardar_ajax(2000)
            except Exception as e:
                self.log(f"    ⚠ incideINSS erro: {e}")
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
            if sucesso:
                self.log(f"    ✓ '{nome}' editado com CS+proporcionalizarINSS")
            else:
                self.log(f"    ⚠ '{nome}' editado mas sem confirmação de save")
        except Exception as e:
            self.log(f"    ⚠ Erro ao editar '{nome}': {e}")

    def fase_verbas(self) -> None:
        self.log("Fase 4 — Verbas Principais")
        if not self.previa.verbas_principais:
            self.log("  ⏭ Sem verbas principais — pulando (condenação pode ser só FGTS via saldo a deduzir)")
            return
        # #80-AP (RODRIGO 0000905-05): INÍCIO LIMPO — remover verbas
        # pré-existentes do cálculo reaberto ANTES de lançar as novas. No-op em
        # cálculo fresco (0 verbas); só age quando se reabre um cálculo
        # ACUMULADO (re-run do MESMO processo — o PJE-Calc Cidadão não tem UI de
        # excluir cálculo, então cada run reusava o mesmo e acumulava reflexos/
        # verbas → duplicados/extras). Pulado em modo TESTE (reabre cálculo
        # existente de propósito).
        if not getattr(self, "_calculo_teste_processo", None):
            try:
                _n_limpas = self._limpar_verbas_do_calculo()
                if _n_limpas:
                    self.log(f"  🧹 #80-AP início limpo: {_n_limpas} verba(s) "
                             "pré-existente(s) do cálculo reaberto removida(s)")
            except Exception as _e:
                self.log(f"  ⚠ #80-AP limpeza pré-lançamento falhou: {str(_e)[:120]}")
        self._navegar_menu("li_calculo_verbas")

        # Estratégia: agrupar por tipo de preenchimento
        verbas_expresso = [
            v
            for v in self.previa.verbas_principais
            if v.estrategia_preenchimento
            in (EstrategiaPreenchimento.EXPRESSO_DIRETO, EstrategiaPreenchimento.EXPRESSO_ADAPTADO)
        ]
        verbas_manual = [
            v for v in self.previa.verbas_principais
            if v.estrategia_preenchimento == EstrategiaPreenchimento.MANUAL
        ]

        # ⚠ MP-1 H3 (25/05/2026, refinado 02/06/2026 — caso ALINE):
        # re-rotear INFORMADO+DESLIGAMENTO para Manual SELETIVAMENTE.
        #
        # Causa original: Expresso default ocorrencia_pagamento=MENSAL → bot
        # precisa mudar para DESLIGAMENTO → JSF flagueia "param alterado APÓS
        # geração" como erro blocking. Solução H3: criar via Manual desde T0.
        #
        # **DEFEITO CORRIGIDO (ALINE 02/06/2026)**: regra original re-roteava
        # qualquer verba INFORMADO+DESLIGAMENTO, mas várias verbas Expresso
        # **JÁ têm DESLIGAMENTO como default** (Multa 477, Saldo Salário,
        # Aviso Prévio). Para essas, não há "param alterado pós-geração" e
        # NÃO devem ser re-roteadas — o Expresso direto funciona perfeito.
        #
        # Re-rotear apenas as verbas cujo Expresso default é MENSAL:
        # INDENIZAÇÃO POR DANO MORAL / MATERIAL / ESTÉTICO / ADICIONAL / etc.
        # (default MENSAL no Expresso, mas a sentença pede DESLIGAMENTO).
        _VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO = {
            "MULTA DO ARTIGO 477 DA CLT",
            "MULTA 477",
            "SALDO DE SALÁRIO",
            "SALDO DE SALARIO",
            "AVISO PRÉVIO",
            "AVISO PREVIO",
            # ⚠ ORIENTAÇÃO DO USUÁRIO (juiz, 19/06/2026 — WASHINGTON 0000614-68):
            # a INDENIZAÇÃO POR DANO MORAL deve ser lançada via EXPRESSO (verba
            # canônica, CNJ 1855) com valor INFORMADO e ocorrência DESLIGAMENTO
            # (incidência única, não mensal) — NÃO re-rotear para Manual. O
            # fluxo Manual (MP-1 H3) NÃO persistia o save (Assunto CNJ via
            # fallback-by-text + Seam FlushMode.MANUAL). O fluxo Expresso +
            # _configurar_ocorrencias_informado_inline (que setou o SALDO março
            # INFORMADO no ONASSES) é estável. Súmula 439 TST fica "não"
            # (default do schema juros_aplicar_sumula_439=False).
            "INDENIZAÇÃO POR DANO MORAL",
            "INDENIZACAO POR DANO MORAL",
        }
        def _is_inf_desligamento(_v) -> bool:
            try:
                _p = _v.parametros
                _ocorr = str(getattr(_p, "ocorrencia_pagamento", "")).upper()
                _val = str(getattr(_p, "valor", "")).upper()
                if not ("DESLIGAMENTO" in _ocorr and "INFORMADO" in _val):
                    return False
                # Verbas cujo Expresso default já é DESLIGAMENTO → não re-rotear
                _alvo = (getattr(_v, "expresso_alvo", None) or "").strip().upper()
                _nome = (getattr(_v, "nome_pjecalc", None) or "").strip().upper()
                if _alvo in _VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO:
                    return False
                if _nome in _VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO:
                    return False
                return True
            except Exception:
                return False

        _reroute = [v for v in verbas_expresso if _is_inf_desligamento(v)]
        if _reroute:
            verbas_expresso = [v for v in verbas_expresso if v not in _reroute]
            verbas_manual = verbas_manual + _reroute
            for _v in _reroute:
                self.log(f"  ↪ Re-roteado para Manual (INFORMADO+DESLIGAMENTO): {_v.nome_pjecalc}")

        # 4a. Expresso (lote único)
        if verbas_expresso:
            self._lancar_expresso(verbas_expresso)

        # 4a-bis (#5). Fallback Manual para verbas Expresso que NÃO puderam ser
        # marcadas (página vazia mesmo após F+R, ou alvo ausente da grade).
        # Antes eram perdidas silenciosamente → faltavam na liquidação. Agora
        # são criadas via Manual (mesmo padrão do reroute INFORMADO+DESLIGAMENTO
        # inv8 e do fallback de reflexo inv31). Removidas de verbas_expresso para
        # o loop de parâmetros pós-Expresso não buscá-las na listagem.
        # #80-BY-12 (regra do usuário, 23/07/2026): duplicatas de alvo canônico
        # (2ª HE 50%, MULTA CONVENCIONAL 2022-2025) tentam PASSADA EXTRA de
        # Expresso ANTES do Manual — o PJE-Calc aceita criar 2ª verba do mesmo
        # canônico (rename diferencia depois). CNJ pré-populado, form Expresso
        # estável. Manual só como último recurso.
        _falhadas = getattr(self, "_verbas_expresso_falhadas", []) or []
        if _falhadas:
            _restantes_by12 = []
            for v in _falhadas:
                _criou = False
                # Erro transitório (página trocando sob o evaluate) não pode
                # mandar a verba para o Manual: sem Expresso ela nasce SEM os
                # checkboxes de reflexo (caso fictício 0000123-38: os 4
                # reflexos da "- OJ 394" sumiram do PJC).
                for _t12 in range(1, 4):
                    try:
                        if getattr(v, "expresso_alvo", None):
                            _criou = self._lancar_expresso_passada_extra(v)
                        break
                    except Exception as _e:
                        self.log(f"  ⚠ #80-BY-12 passada extra '{v.nome_pjecalc}' "
                                 f"(tentativa {_t12}/3): {str(_e)[:100]}")
                        self._page.wait_for_timeout(3000)
                if not _criou:
                    _restantes_by12.append(v)
            self._verbas_expresso_falhadas = _restantes_by12
        _falhadas = getattr(self, "_verbas_expresso_falhadas", []) or []
        if _falhadas:
            _ids_falhadas = {f.id for f in _falhadas}
            self.log(
                f"  ↪ {len(_falhadas)} verba(s) Expresso não-marcada(s) → "
                f"criando via Manual (fallback #5): "
                f"{[f.nome_pjecalc for f in _falhadas]}"
            )
            for v in _falhadas:
                try:
                    self._lancar_verba_manual(v)
                except Exception as e:
                    self.log(f"  ⚠ fallback Manual '{v.nome_pjecalc}' falhou: {e}")
            verbas_expresso = [v for v in verbas_expresso if v.id not in _ids_falhadas]

        # 4b. Manual (uma por vez)
        # ⚠ FIX #73 (ONASSES 0000495-10, 18/06/2026) — RETRY + RE-ANCHOR:
        # mesmo padrão do loop Expresso pós-parâmetros (#71). _lancar_verba_manual
        # navega para criar uma verba nova; se o save da verba Manual anterior
        # deixou navegação Seam EM VOO, o page.evaluate da próxima é destruído
        # ("Execution context was destroyed, most likely because of a navigation").
        # ANTES: este loop não tinha try/except → o crash de UMA verba abortava a
        # FASE INTEIRA de verbas (todas as restantes perdidas) e o bot seguia
        # liquidando/exportando um PJC FANTASMA sem nenhuma verba (~6KB),
        # reportando "sucesso". AGORA: re-ancorar a listagem (deixar a navegação
        # assentar) e RETENTAR até 3× por verba; o guard anti-PJC-fantasma em
        # fase_liquidar_e_exportar barra a exportação se mesmo assim faltarem.
        #
        # ⚠ #80-BT (0000198-03, 19/07/2026) — NÃO REVERTER: run 100% Manual
        # (todas as verbas re-roteadas INFORMADO+DESLIGAMENTO) NÃO passa pelo
        # Fechar+Reabrir pré-loop do #79 (que vive em _lancar_expresso) — as
        # verbas Manual eram criadas na CONVERSA SEAM INICIAL da Fase 1, onde
        # o save não commita (mesma raiz do #79), e MORRIAM no Fechar
        # pré-Liquidar: guard anti-fantasma abortou com 'verbas esperadas=3
        # listadas=0' apesar de 3× '✓ Manual criado'. Garantir conversa
        # reaberta ANTES do 1º Manual quando o Expresso não rodou.
        if verbas_manual and not verbas_expresso:
            try:
                if self._fechar_e_reabrir_calculo("pré-loop Manual (#80-BT)"):
                    self.log("  ✓ #80-BT conversa reaberta antes do loop Manual (sem Expresso)")
            except Exception as _e:
                self.log(f"  ⚠ #80-BT Fechar+Reabrir pré-Manual: {str(_e)[:120]}")
        # #80-BV (0000740-55, 20/07/2026): o batch Expresso (8 verbas c/
        # reflexos auto-gerados) deixa o Drools rodando por MINUTOS; a 1ª verba
        # Manual em seguida morria no A4J do form (LockTimeout → página de erro
        # → cascata de 'campo não encontrado'). O gate cliente não enxerga o
        # lock (rede ociosa, servidor ocupado) — 90s fixos + gate, mesmo
        # precedente do #80-V/#80-AG-6.
        if verbas_manual and verbas_expresso:
            self.log("  ⏳ #80-BV aguardando 90s (Drools pós-Expresso) antes das verbas Manual")
            self._page.wait_for_timeout(90000)
            self._aguardar_servidor_ocioso(contexto="#80-BV pré-loop Manual")
        for v in verbas_manual:
            _nome_v = getattr(v, "nome_pjecalc", None) or getattr(v, "expresso_alvo", "?")
            _man_ok = False
            for _tent in range(1, 4):
                try:
                    self._lancar_verba_manual(v)
                    _man_ok = True
                    break
                except Exception as e:
                    self.log(
                        f"  ⚠ Falha lançar Manual '{_nome_v}' "
                        f"(tentativa {_tent}/3): {str(e)[:160]}"
                    )
                    # deixar a navegação que destruiu o contexto assentar antes
                    # de retentar (re-anchor da listagem de verbas)
                    try:
                        self._page.wait_for_load_state("domcontentloaded", timeout=8000)
                    except Exception:
                        pass
                    # #80-BQ (0000771-41): a 1ª verba Manual pós-Expresso BATCH
                    # morre no A4J do form (Drools segurando o servidor por
                    # minutos) e as 3 tentativas caíam TODAS na mesma janela —
                    # '13 SALARIO' perdido em 2 runs seguidas. Esperar 90s
                    # (precedente #80-V/#80-AG-6) + gate antes de re-tentar.
                    if _tent < 3:
                        # #80-CA (0000127-78): 90s caía na MESMA janela Drools
                        # (13º 3× idêntico) — escalonar 120s/240s (cf. BY-18/20)
                        _esp_ca = 120 * _tent
                        self.log(f"    ⏳ #80-BQ aguardando {_esp_ca}s (Drools) antes da re-tentativa do Manual")
                        self._page.wait_for_timeout(_esp_ca * 1000)
                        self._aguardar_servidor_ocioso(contexto=f"#80-BQ retry Manual {_nome_v}")
                    try:
                        self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(800)
                    except Exception:
                        pass
            if not _man_ok:
                self.log(
                    f"  🛑 Verba Manual '{_nome_v}' NÃO criada após 3 tentativas "
                    f"— liquidação pode ficar incompleta (guard anti-fantasma ativo)"
                )

        # 4c. Pós-Expresso: verificar contexto Seam para ajuste de parâmetros de verbas.
        # Bug PJE-Calc 2.15.1: Expresso save muda conversationId (ex: 6→42).
        # Na nova conv, verba-calculo.jsf pode ter NPE em carregarBasesParaPrincipal.
        # NOTA: FGTS/CS/IRPF/Honorários/Custas/Correção já rodaram antes do Expresso
        # na conv=6 original — não precisamos mais nos preocupar com eles aqui.
        # Só precisamos de verba-calculo.jsf para configurar parâmetros pós-Expresso.
        if verbas_expresso:
            # CRÍTICO (descoberto 20/05/2026 via Chrome MCP diagnóstico):
            # Cada Expresso save cria uma nova conv Seam (6→42→48→...→86).
            # A conv da última save (86) só "vê" a última verba salva (HE 50%),
            # não as 4 anteriores. Quando o bot tenta `_configurar_parametros_pos_expresso`,
            # a listagem aparece com APENAS 1 verba e linkParametrizar falha.
            #
            # FIX: Fechar+Reabrir após os Expresso saves força @End da conv atual,
            # commita TODAS as 5 verbas ao DB, e a reabertura via Recentes cria
            # uma conv fresh com o cálculo completo (todas as verbas visíveis).
            # Test manual no Chrome confirmou: conv=192 via Recentes mostra 5 verbas
            # e linkParametrizar funciona perfeitamente.
            self._fechar_e_reabrir_calculo("pós-Expresso")

        # Histórico de F+R proativo no loop de ajuste:
        # - 12/05: F+R a cada verba (custo proibitivo)
        # - 23/05: F+R a cada N=3 verbas (HE 50% idx=2 falhava — não bastava)
        # - 23/05 noite: N=2 (resolveu para 5 verbas) — usado em test 24 (11/11)
        # - 24/05 manhã: REMOVIDO em test 27 → REGRESSÃO 11/11 → 3/11 verbas
        # - 24/05 tarde: REINTRODUZIDO com N=2. Recoveries reativos sozinhos
        #   não bastam — o Seam EPC degenera silenciosamente em formas que
        #   o recovery LEVE não detecta. Mantendo a regra do CLAUDE.md:
        #   safety nets preservados.
        #
        # Recoveries reativos COMPLEMENTARES (também não remover):
        # - Recovery LEVE (URL goto pre-conv) → commit 214ab89
        # - Recovery wrong-page (principal.jsf) → commit 48f503d
        # - Recovery listagem vazia (TRs=[]) → commit 7d07558
        # - Re-anchor pós-save → commit 8828144
        # - Auto-recovery Regerar+retry valorDevido INFORMADO → commit cc1f4e9
        # - Match EXATO calc_numero (evita cálculo errado) → commit 5b2c44f
        # #80-BY-12: com DUPLICATAS de alvo canônico, as ADAPTADAS (rename)
        # devem ser parametrizadas ANTES da irmã canônica (sem rename). O match
        # exact-cell da canônica pega a 1ª linha do nome; se a principal rodasse
        # primeiro, o rename da adaptada depois REBATIZARIA a linha já
        # parametrizada da principal (corrupção da classe inv2). Renomeando
        # primeiro, a principal fica com a linha canônica restante.
        try:
            from collections import defaultdict as _dd12
            _grupos12 = _dd12(list)
            for _v12 in verbas_expresso:
                _grupos12[(getattr(_v12, "expresso_alvo", "") or "").strip().upper()].append(_v12)
            if any(len(g) > 1 for g in _grupos12.values()):
                _ordenadas12, _vistos12 = [], set()
                for _v12 in verbas_expresso:
                    _k12 = (getattr(_v12, "expresso_alvo", "") or "").strip().upper()
                    if _k12 in _vistos12:
                        continue
                    _vistos12.add(_k12)
                    _g12 = _grupos12[_k12]
                    if len(_g12) > 1:
                        _adapt = [x for x in _g12
                                  if (x.nome_pjecalc or "").strip().upper() != _k12]
                        _direto = [x for x in _g12 if x not in _adapt]
                        _ordenadas12.extend(_adapt + _direto)
                        self.log(f"  ↪ #80-BY-12 ordem do grupo '{_k12}': "
                                 f"adaptadas primeiro ({len(_adapt)}), canônica depois")
                    else:
                        _ordenadas12.extend(_g12)
                verbas_expresso = _ordenadas12
        except Exception as _e12:
            self.log(f"  ⚠ #80-BY-12 ordenação: {_e12}")
        N_VERBAS_POR_BATCH_PARAM = 2
        for idx, v in enumerate(verbas_expresso):
            if idx > 0 and idx % N_VERBAS_POR_BATCH_PARAM == 0:
                self._fechar_e_reabrir_calculo(
                    f"pré-verba batch {idx+1}/{len(verbas_expresso)}"
                )
            # ⚠ INVARIANTE PERMANENTE — ORDEM DOS REFLEXOS (runs RODRIGO
            # v4–v9, 12/06/2026) — NÃO REVERTER:
            #
            # 1ª passada: params + SAVE + Regerar → ocorrências da VERBA
            #   corretas (divisor/quantidade aplicados).
            # 2ª passada (só se v.reflexos): marca os checkboxes DENTRO do
            #   helper (anchor de listagem validado — v7/v8: fora dele a
            #   listagem vem vazia pós-reabertura) e SALVA de novo (flush da
            #   conversa Seam — v4/v5: sem save posterior o checkbox morre
            #   no Fechar+Reabrir). O Regerar da 2ª passada gera as
            #   ocorrências do reflexo a partir das ocorrências JÁ CORRETAS
            #   da principal (v9: ativar reflexo antes do 1º save gerava
            #   ocorrência espúria de 100% no SALDO e base parcial no 13º).
            # ⚠ FIX #71 (processo 0000610-31, 17/06/2026) — RETRY + RE-ANCHOR:
            # a config de uma verba pode falhar com "Execution context was
            # destroyed" quando o page.evaluate corre contra a navegação Seam
            # ainda em curso (o sidebar click → li_calculo_verbas é navegação
            # real, não só AJAX; o Regerar da verba anterior deixa nav em voo).
            # ANTES: o except só logava e SEGUIA para a próxima verba → a verba
            # ficava sem base (13º CALCULADO sem histórico → liquidação
            # bloqueada, descoberto só no fim). AGORA: re-ancorar a listagem
            # (deixar a navegação assentar) e RETENTAR até 3×. A 2ª tentativa
            # parte de um contexto estável e aplica a base corretamente.
            _cfg_ok = False
            for _tent in range(1, 4):
                try:
                    self._configurar_parametros_pos_expresso(v)
                    _cfg_ok = True
                    break
                except Exception as e:
                    self.log(
                        f"  ⚠ Falha ajustar parâmetros "
                        f"'{v.nome_pjecalc or v.expresso_alvo}' "
                        f"(tentativa {_tent}/3): {e}"
                    )
                    # deixar a navegação que destruiu o contexto assentar antes
                    # de retentar (re-anchor da listagem de verbas)
                    try:
                        self._page.wait_for_load_state(
                            "domcontentloaded", timeout=8000
                        )
                    except Exception:
                        pass
                    # #80-BY-9 (MULTA 2021, run 6): save rejeitado por NPE no
                    # ApresentadorVerbaDeCalculo.salvar (bean da conversa
                    # quebrado) repetia nas 3 tentativas — re-ancorar a
                    # listagem NÃO renova a conversa Seam. A partir da 2ª
                    # tentativa, F+R para conversa fresca de verdade.
                    if _tent >= 2 or "save de parâmetros" in str(e):
                        try:
                            self._fechar_e_reabrir_calculo(
                                f"retry {_tent} pós-falha ({v.nome_pjecalc or v.expresso_alvo})"
                            )
                        except Exception:
                            pass
                    try:
                        self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(800)
                    except Exception:
                        pass
            if not _cfg_ok:
                self.log(
                    f"  🛑 '{v.nome_pjecalc or v.expresso_alvo}' NÃO configurada "
                    f"após 3 tentativas — pode liquidar sem base (verba CALCULADO)"
                )
            # (ajuste de período/base do reflexo do 13º movido para DEPOIS
            # do loop — run v12: fazê-lo no meio do loop corrompia o estado
            # Seam das verbas seguintes [AVISO/FÉRIAS falharam].)
            # Para verbas INFORMADO: setar valorDevido em pelo menos uma
            # ocorrência (PJE-Calc bloqueia liquidação se TODAS as ocorrências
            # estão com valorDevido=0).
            try:
                if getattr(v.parametros, "valor", None) == TipoValor.INFORMADO and \
                   getattr(v.parametros.valor_devido, "valor_informado_brl", None):
                    self._configurar_ocorrencias_informado_inline(v)
            except Exception as e:
                self.log(
                    f"  ⚠ Falha ocorrências INFORMADO '{v.nome_pjecalc or v.expresso_alvo}': {e}"
                )

        # ── Sub-fase: ajustes finos dos reflexos do 13º multi-ano ────────
        # ⚠ Executada APÓS o loop de verbas (run v12: no meio do loop, as
        # navegações extras corrompiam o estado Seam das verbas seguintes).
        # (a) período do reflexo = período da principal (pega avos de anos
        #     anteriores) e (b) base da ocorrência do reflexo = 50% × devido
        #     total da principal (PJE-Calc só soma o mês da rescisão — v11).
        for v in verbas_expresso:
            try:
                carac = getattr(v.parametros, "caracteristica", None)
                carac_val = getattr(carac, "value", carac)
                if not (v.reflexos and carac_val == "DECIMO_TERCEIRO_SALARIO"):
                    continue
                from datetime import datetime as _dtp
                _pi = _dtp.strptime(v.parametros.periodo_inicio, "%d/%m/%Y")
                _pf = _dtp.strptime(v.parametros.periodo_fim, "%d/%m/%Y")
                if _pi.year == _pf.year:
                    continue
                _nomes_13 = {
                    (n or "").upper().strip()
                    for n in (v.nome_pjecalc, getattr(v, "expresso_alvo", None)) if n
                }
                for r in v.reflexos:
                    # #80-DY (0000348-36, 29/09/2026): só reflexo DO 13º
                    # ("<X> SOBRE 13º SALÁRIO"). "13º SALÁRIO SOBRE ADICIONAL"
                    # é reflexo do ADICIONAL (a prévia o repete sob o 13º) e já
                    # nasce 13º/Dezembro com o período do adicional; forçar o
                    # período do 13º (anterior ao do adicional) fazia o save
                    # ser RECUSADO em silêncio e prendia o apresentador no
                    # form → listagem "vazia" → Fase 14 abortava sem PJC.
                    _alvo_r = (r.expresso_reflex_alvo or "").upper().strip()
                    if not any(_alvo_r.endswith("SOBRE " + n) for n in _nomes_13):
                        self.log(f"    ℹ #80-DY '{_alvo_r[:50]}' não é reflexo do 13º — ajuste multi-ano não se aplica")
                        continue
                    self._ajustar_periodo_reflexo(v, r)
            except Exception as _e:
                self.log(f"  ⚠ ajuste fino reflexo 13º: {_e}")

        # ── Sub-fase #80-ED: overrides de reflexos CHECKBOX (comportamento
        # MÉDIA / período da média / fração de mês / incidências) ──────────
        # Também após o loop (mesma razão do v12). Antes era um stub "MVP"
        # que só logava "Aplicando overrides" e não fazia nada.
        for v in list(getattr(self.previa, "verbas_principais", None) or []):
            for r in list(getattr(v, "reflexos", None) or []):
                try:
                    if self._reflexo_override_aplicavel(r):
                        self._aplicar_override_reflexo_checkbox(v, r)
                except Exception as _e:
                    self.log(f"  ⚠ #80-ED override do reflexo '{getattr(r, 'nome', '?')}': {_e}")

        # CRÍTICO (descoberto 12/05/2026 via diagnóstico de pendências):
        # após alterar parâmetros das verbas, é OBRIGATÓRIO clicar "Regerar"
        # na LISTAGEM (botão regerarOcorrencias com rendered=emModoListagem).
        # Sem isso a liquidação retorna:
        #   "O parâmetro Ocorrência de Pagamento foi alterado na página
        #    Verbas, após a geração das ocorrências da verba X"
        if verbas_expresso:
            # ⚠ REVERTIDO #72 (inv41, 17/06/2026): a tentativa de SOBRESCREVER no
            # Regerar final quando há CALCULADO período-curto NÃO resolve o 13º
            # proporcional do ano da rescisão — validado em 3 runs do LUCAS
            # 0000610-31: a característica DECIMO_TERCEIRO_SALARIO força a
            # ocorrência para DEZEMBRO independentemente do período/ocorrência e
            # do Sobrescrever, então o erro 'ocorrências devem estar contidas no
            # período' persiste IDÊNTICO. Pior, o Sobrescrever global arrisca
            # regredir RODRIGO (13º multi-ano, inv26) e outros CALCULADO
            # período-curto. Mantido Manter (sobrescrever=False). O fix real do
            # #72 é modelar o 13º proporcional-rescisão como INFORMADO (ou edição
            # manual). _regerar_ocorrencias_verbas mantém o parâmetro
            # sobrescrever (default False = sem mudança de comportamento).
            self._regerar_ocorrencias_verbas()
            # ATENÇÃO: _fixar_valordevido_ocorrencias_informadas() não pode
            # rodar aqui — Seam está em modo criação, listagem inacessível.
            # Será chamado em fase_pos_recentes_correcoes após reabertura.

            # ── #72/#80-CM: o filtro de ESCOPO DEFERIDO NÃO roda mais aqui ──
            # Rodava no fim da Fase 4 e era SEMPRE desfeito: os Regerar
            # Ocorrências globais das fases seguintes (que marcam
            # `selecionarTodos` desde o #76c) recriam as ocorrências do 13º e
            # reativam as competências não deferidas. Comprovado por sondas
            # (0000772-26): ativo=False no fim da Fase 4 → ativo=True no
            # início da Fase 14. Agora é aplicado em 14.0b, imediatamente
            # antes do Liquidar, onde nenhum Regerar o alcança.
            self._sonda_escopo("A-pos-filtro")

        self.log("Fase 4 concluída")

    def _fixar_valordevido_ocorrencias_informadas(self, verbas) -> None:
        """Para cada verba com valor=INFORMADO, navega para Ocorrências e
        garante que ao menos a primeira linha tenha valorDevido != 0.

        Estratégia: distribuir valor_informado_brl entre TODAS as linhas
        (equal split). Se proporcionalizar=False, só preenche a primeira.
        """
        verbas_inf = [v for v in verbas if getattr(v.parametros, "valor", None) == TipoValor.INFORMADO
                       and getattr(v.parametros.valor_devido, "valor_informado_brl", None)]
        if not verbas_inf:
            return
        self.log(f"  → Fixar valorDevido em {len(verbas_inf)} verba(s) INFORMADO")
        for v in verbas_inf:
            nome = v.nome_pjecalc or v.expresso_alvo
            valor_total = float(v.parametros.valor_devido.valor_informado_brl)
            try:
                # Re-navegar via sidebar se já saímos da listagem (após processar
                # uma verba, o link Ocorrências leva para parametrizar-ocorrencia)
                if v != verbas_inf[0]:
                    self._navegar_menu_via_click("li_calculo_verbas")
                    try:
                        self._page.wait_for_url("**/verba/verba-calculo.jsf**", timeout=15000)
                    except Exception:
                        pass
                    self._page.wait_for_load_state("networkidle", timeout=15000)
                    self._page.wait_for_timeout(2000)
                # Diagnóstico: dump da URL atual + dismiss alerta se houver
                url_atual = self._page.url
                self.log(f"    ℹ URL atual antes de buscar linkOcorrencias: {url_atual}")
                # Dismiss "Alerta. Foram realizadas alterações" se aparecer
                # (pode estar bloqueando a listagem)
                try:
                    dismiss = self._page.evaluate("""() => {
                        // Procura botões OK/Continuar em divs de alerta
                        const btns = [...document.querySelectorAll('input[value="OK"], input[value="Continuar"], button')].filter(b => {
                            const t = (b.value || b.textContent || '').trim();
                            return t === 'OK' || t === 'Continuar' || t === 'Sim';
                        });
                        if (btns.length > 0) {
                            btns[0].click();
                            return {ok: true, n: btns.length};
                        }
                        return {ok: false};
                    }""")
                    if dismiss.get("ok"):
                        self.log(f"    ✓ Alerta dismiss: {dismiss}")
                        self._page.wait_for_timeout(2000)
                except Exception as e:
                    self.log(f"    ⚠ Tentativa dismiss alerta: {e}")
                # Localizar linha pela nome e clicar linkOcorrencias. Estratégia
                # robusta: procurar todos `.linkOcorrencias` na página e checar
                # o TR pai pelo nome da verba.
                res = self._page.evaluate(
                    """(nome) => {
                        const norm = (s) => (s||'').toUpperCase().normalize('NFD').replace(/[̀-ͯ]/g, '').trim();
                        const alvo = norm(nome);
                        // Estratégia robusta: iterar por todos .linkOcorrencias
                        const links = document.querySelectorAll('.linkOcorrencias, a[title*="Ocorr"]');
                        for (const link of links) {
                            let parent = link.closest('tr');
                            if (!parent) continue;
                            // Subir TRs irmãos até encontrar a row com o nome
                            // (em rich:dataTable às vezes nome está em row separado)
                            let txt = norm(parent.textContent || '');
                            if (txt.includes(alvo)) {
                                link.click();
                                return {ok: true, via: 'closest-tr', total: links.length};
                            }
                            // Tenta TR imediatamente seguinte (caso layout split)
                            let next = parent.nextElementSibling;
                            if (next && norm(next.textContent || '').includes(alvo)) {
                                link.click();
                                return {ok: true, via: 'next-tr', total: links.length};
                            }
                            // Tenta TR imediatamente anterior
                            let prev = parent.previousElementSibling;
                            if (prev && norm(prev.textContent || '').includes(alvo)) {
                                link.click();
                                return {ok: true, via: 'prev-tr', total: links.length};
                            }
                        }
                        // Diagnóstico: links totais + amostras
                        const sample = [...links].slice(0, 5).map(l => {
                            const tr = l.closest('tr');
                            return {
                                href: l.id || l.className,
                                trTxt: tr ? (tr.textContent || '').slice(0, 100) : '<no-tr>',
                            };
                        });
                        return {ok: false, totalLinks: links.length, sample};
                    }""",
                    nome,
                )
                if not res.get("ok"):
                    self.log(f"    ⚠ {nome}: linkOcorrencias não encontrado (diag={res.get('diag')[:3] if res.get('diag') else '[]'})")
                    continue
                self.log(f"    ✓ {nome}: linkOcorrencias clicado via {res.get('via')}")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                # Conta linhas com input valorDevido
                inputs = self._page.locator("input[id$=':valorDevido']")
                n = inputs.count()
                if n == 0:
                    self.log(f"    ⚠ {nome}: 0 ocorrências encontradas em parametrizar-ocorrencia")
                    continue
                proporcionalizar = bool(getattr(v.parametros.valor_devido, "proporcionalizar", False))
                # Estratégia: se proporcionalizar, distribuir igualmente; senão, total no primeiro
                if proporcionalizar:
                    por_linha = round(valor_total / n, 2)
                    valores = [por_linha] * n
                    # Ajuste de centavos no último item
                    diff = round(valor_total - por_linha * n, 2)
                    if diff:
                        valores[-1] = round(valores[-1] + diff, 2)
                else:
                    valores = [valor_total] + [0.0] * (n - 1)
                # Preenche cada linha via JS direto + dispatch blur
                for i in range(n):
                    val_br = _fmt_br(valores[i])
                    el = inputs.nth(i)
                    el_id = el.evaluate("e => e.id")
                    self._page.evaluate(
                        """([id, valor]) => {
                            const el = document.getElementById(id);
                            if (!el) return false;
                            el.value = valor;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('blur', {bubbles: true}));
                            return true;
                        }""",
                        [el_id, val_br],
                    )
                self._aguardar_ajax(3000)
                self.log(f"    ✓ {nome}: {n} ocorrência(s) preenchidas (total {valor_total} BRL)")
                # Salvar a página de ocorrências
                try:
                    self._clicar_salvar_flex()
                    sucesso = self._aguardar_operacao_sucesso(timeout_ms=12000, bloqueante=False)
                    if sucesso:
                        self.log(f"    ✓ {nome}: ocorrências salvas")
                    else:
                        self.log(f"    ⚠ {nome}: save sem confirmação")
                except Exception as e:
                    self.log(f"    ⚠ {nome}: erro ao salvar: {e}")
            except Exception as e:
                self.log(f"    ⚠ {nome}: erro geral: {e}")

    def _filtrar_ferias_por_periodo_aquisitivo(self, v) -> None:
        """#80-CX — zera as ocorrências de FÉRIAS cujo período aquisitivo NÃO
        é deferido. Roda ANTES do Liquidar; uma liquidação só.

        **Qual PA está em cada linha da grade?** Não se adivinha por fórmula: o
        conjunto de PAs que o PJE-Calc gera é exatamente o dos que têm DATA DE
        OCORRÊNCIA dentro do período da verba, e a grade os traz em ordem
        cronológica. Logo `linha[k] = k-ésimo PA elegível` (#80-DF).

            data da ocorrência = início do gozo (gozadas) | desligamento
            elegível ⟺ data ∈ [periodo_inicio, periodo_fim]        31/31
            gozo padrão = fim do concessivo − (prazo − 1) dias    151/151
            GOZADAS sem gozo na aba (concessivo termina APÓS a dispensa)
                               ⟹ ocorrência no DESLIGAMENTO            #80-DS

        ⚠ #80-DS (0001065-93, 16/09/2026): o PJE-Calc só pré-preenche o gozo
        quando o concessivo termina até a dispensa; GOZADAS marcada pelo
        revisor num PA cujo concessivo ainda corre fica SEM gozo e a
        ocorrência cai no desligamento — mesma data do PA proporcional. A
        cadeia antiga previa o "gozo padrão" (depois da dispensa, fora do
        período) e este filtro abortava com "1 PA elegível × 2 linhas";
        a ocorrência do PA gozado ficava ATIVA e valorada (R$ 2.717,80 a
        maior). A derivação vive em `_fer_data_ocorrencia` (normalizer).

        ⚠ A fórmula anterior (`1º PA = max(admissão, aniversário ≤ periodo_inicio
        − 1 ano)`; `PA[k] = 1º PA + k`) era um PROXY do gozo padrão. Ela ficou
        DESSINCRONIZADA quando o #80-CY passou a derivar o período pela data da
        ocorrência: no 0000228-38 (09/09/2026) previu a série começando em
        05/05/2023, com a grade tendo na verdade os PAs 2024 e 2025 — e zerou o
        PA 05/05/2024, **deferido**, R$ 13.300,00 a menos. Subcálculo é o erro
        que este filtro existe para não cometer.

        ⚠ Guardas: número de PAs elegíveis TEM de bater com o de linhas — se não
        bate, aborta (não adivinha); aborta se TODAS as linhas ficarem fora;
        `deferido` (direito) manda, não `situacao` (fato) — #80-DC; confirmação
        pelo re-render do bean, nunca pelo click (#80-CK).

        Caminhos refutados por medição: a seção Férias não filtra a verba
        (#80-CU/CV); a derivação por avos erra ±1; casar ocorrência por data é
        ambíguo (várias dividem a data do desligamento — #80-CW).
        """
        from datetime import datetime as _dt
        from modules.json_normalizer import _fer_data_ocorrencia, _fer_deferido
        pas = list(getattr(getattr(self.previa, "ferias", None), "periodos", None) or [])
        if not pas:
            return
        pc = self.previa.parametros_calculo
        pi = getattr(v.parametros, "periodo_inicio", None)
        pf = getattr(v.parametros, "periodo_fim", None)
        dem = getattr(pc, "data_demissao", None)
        if not pi or not pf or not dem:
            return

        def _p(x):
            try:
                return _dt.strptime(x, "%d/%m/%Y")
            except Exception:
                return None

        pi_d, pf_d, dem_d = _p(pi), _p(pf), _p(dem)
        if not pi_d or not pf_d or not dem_d:
            return

        # PAs elegíveis = os que o PJE-Calc gera, em ordem cronológica
        elegiveis = []
        for pa in pas:
            d = pa.model_dump() if hasattr(pa, "model_dump") else dict(pa)
            ini = _p(d.get("periodo_aquisitivo_inicio"))
            if not ini:
                continue
            ocor = _fer_data_ocorrencia(d, dem_d)
            if ocor and pi_d <= ocor <= pf_d:
                elegiveis.append((ini, _fer_deferido(d), ocor))
        elegiveis.sort(key=lambda x: x[0])
        if not elegiveis:
            return
        declarados = [e[0] for e in elegiveis if e[1]]
        if not declarados:
            return

        nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)
        self.log(f"    → #80-CX escopo das FÉRIAS de '{nome}': PAs deferidos "
                 f"{[d.strftime('%d/%m/%Y') for d in declarados]}")
        if not self._abrir_ocorrencias_da_verba(v):
            self.log(f"    🛑 #80-CX não abriu as ocorrências de '{nome}'")
            return
        linhas = sorted(self._ler_ocorrencias_da_grade(), key=lambda r: r["idx"])
        if not linhas:
            self.log(f"    🛑 #80-CX grade vazia em '{nome}'")
            return
        # #80-EG (0000448-36, 08–09/10/2026): o PJE-Calc NÃO remove, ao
        # regerar, a ocorrência de PA cuja data ficou ANTES do período
        # estreitado (#80-CY) — a grade continua com ela (21/05/2025 com
        # período 20/06/2025→01/04/2026, mesmo após Regerar SOBRESCREVER com a
        # modal confirmada). Com ela ATIVA a liquidação trava ("Todas as
        # ocorrências da verba FÉRIAS + 1/3 devem estar contidas no período");
        # ZERADA/INATIVA ela passa (6d8fdc29, 09/09/2026: linha 02/01/2026 <
        # período 03/01/2026 zerada pelo #80-CX → totalErros=0). Regerar global
        # aqui é PROIBIDO: reativa as ocorrências do 13º já filtradas (#80-CM)
        # e matou a conversa (500 LockTimeout) na reexecução de 09/10/2026.
        # Remédio: quando a contagem estrita não bate, casar a grade com a lista
        # AMPLA (PAs com ocorrência ≤ periodo_fim, inclusive antes do início);
        # PA antes do período nunca é deferido (o #80-CY só estreita para
        # excluir indevidos) → é zerado como os demais não deferidos.
        if len(elegiveis) != len(linhas):
            amplo = []
            for pa in pas:
                d = pa.model_dump() if hasattr(pa, "model_dump") else dict(pa)
                ini = _p(d.get("periodo_aquisitivo_inicio"))
                if not ini:
                    continue
                ocor = _fer_data_ocorrencia(d, dem_d)
                if ocor and ocor <= pf_d:
                    amplo.append((ini, _fer_deferido(d) and ocor >= pi_d, ocor))
            amplo.sort(key=lambda x: x[0])
            if len(amplo) == len(linhas):
                _antes = [e for e in amplo if e[2] < pi_d]
                self.log(
                    f"    ℹ #80-EG grade de '{nome}' com {len(linhas)} linha(s) × {len(elegiveis)} "
                    f"PA(s) no período — casando pela lista AMPLA ({len(amplo)} PA(s); "
                    f"{len(_antes)} anterior(es) ao período: "
                    f"{[(e[0].strftime('%d/%m/%Y'), e[2].strftime('%d/%m/%Y')) for e in _antes]} → zerados)"
                )
                elegiveis = amplo
        # #80-DF: linha k = k-ésimo PA elegível. Se as contagens não batem, o
        # modelo não descreve esta grade — abortar em vez de adivinhar (zerar a
        # linha errada é SUBCÁLCULO, o erro que este filtro existe p/ evitar).
        if len(elegiveis) != len(linhas):
            self.log(
                f"    🛑 #80-CX abortado em '{nome}': {len(elegiveis)} PA(s) "
                f"elegível(is) × {len(linhas)} linha(s) na grade — não casa; "
                f"elegíveis={[(e[0].strftime('%d/%m/%Y'), e[2].strftime('%d/%m/%Y')) for e in elegiveis]}"
                f" (PA, data prevista) × grade={[r.get('dataInicial') for r in linhas]}"
                " — as ocorrências de PA NÃO deferido ficam ATIVAS: zere-as no "
                "PJE-Calc antes de incorporar (#80-DS)"
            )
            return
        fora = []
        for k2, r in enumerate(linhas):
            pa, dentro, _ocor = elegiveis[k2]
            self.log(f"       linha {k2}: PA {pa.strftime('%d/%m/%Y')} → "
                     f"{'DEFERIDO' if dentro else 'NÃO deferido'} "
                     f"(oc {r.get('dataInicial')}, val '{r.get('valor')}')")
            if not dentro:
                fora.append(r)
        if not fora:
            self.log("    ✓ #80-CX todas as ocorrências são de PA deferido")
            return
        if len(fora) >= len(linhas):
            self.log(f"    🛑 #80-CX abortado: {len(fora)}/{len(linhas)} linhas fora — "
                     f"zeraria a verba inteira")
            return
        for r in fora:
            self._zerar_ocorrencia(r["idx"])
        try:
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1200)
            self._filtros_escopo_salvaram = True
        except Exception as e:
            self.log(f"    ⚠ #80-CX salvar: {str(e)[:110]}")
        rel = {r["idx"]: r for r in self._ler_ocorrencias_da_grade()}
        resist = [r for r in fora
                  if rel.get(r["idx"]) and rel[r["idx"]].get("ativo") is not False
                  and self._valor_nao_zerado(rel[r["idx"]]["valor"])]
        if resist:
            self.log(f"    🛑 #80-CX {len(resist)} ocorrência(s) resistiram em '{nome}'")
        else:
            self.log(f"    ✓ #80-CX {len(fora)} ocorrência(s) de PA não deferido "
                     f"zeradas e confirmadas no bean")

    def _abrir_ocorrencias_da_verba(self, v) -> bool:
        """Navega até a grade de Ocorrências da verba. True se abriu."""
        cands = [v.nome_pjecalc]
        if getattr(v, "expresso_alvo", None) and v.expresso_alvo != v.nome_pjecalc:
            cands.append(v.expresso_alvo)
        try:
            self._aguardar_servidor_ocioso(f"#80-CW '{v.nome_pjecalc}'")
        except Exception:
            pass
        self._navegar_menu("li_calculo_verbas")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1200)
        tid = self._page.evaluate(
            """(cs) => {
                const ls = [...document.querySelectorAll('a.linkOcorrencias')]
                    .filter(a => !a.id.includes(':listaReflexo:'));
                for (const a of ls) {
                    const tr = a.closest('tr'); if (!tr) continue;
                    for (const td of tr.querySelectorAll('td'))
                        if (cs.some(c => c && (td.textContent||'').trim() === c)) return a.id;
                }
                return null;
            }""",
            cands,
        )
        if not tid:
            return False
        try:
            self._page.locator(f"a#{tid.replace(':', chr(92) + ':')}").first.click(force=True)
            try:
                self._page.wait_for_url("**/parametrizar-ocorrencia.jsf**", timeout=12000)
            except Exception:
                pass
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1200)
            return True
        except Exception:
            return False

    def _sonda_escopo(self, tag: str) -> None:
        """#80-CL — DIAGNÓSTICO (gated por env DIAG_ESCOPO=1). READ-ONLY.

        Re-navega até a grade de Ocorrências de cada verba com janela deferida e
        registra o estado do checkbox `:ativo` de cada linha. Serve para achar
        EM QUE PONTO do fluxo a inativação feita pelo #80-CG se perde: o save
        não persiste? o Fechar+Reabrir descarta? a liquidação regenera?

        Fica desligada por padrão — cada sonda faz navegação extra, que em
        cálculo pesado pode provocar a contenção do #80-H.
        """
        import os as _os
        import pathlib as _pl
        _ligada = (
            _os.environ.get("DIAG_ESCOPO") == "1"
            or _pl.Path("/app/data/calculations/.diag_escopo").exists()
            or _pl.Path("data/calculations/.diag_escopo").exists()
        )
        if not _ligada:
            return
        alvos = [v for v in (self.previa.verbas_principais or [])
                 if getattr(v.parametros, "janela_ocorrencias_inicio", None)]
        if not alvos:
            return
        for v in alvos:
            nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)
            try:
                self._aguardar_servidor_ocioso(f"sonda[{tag}]")
                self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1000)
                cands = [v.nome_pjecalc]
                if getattr(v, "expresso_alvo", None) and v.expresso_alvo != v.nome_pjecalc:
                    cands.append(v.expresso_alvo)
                tid = self._page.evaluate(
                    """(cs) => {
                        const ls = [...document.querySelectorAll('a.linkOcorrencias')]
                            .filter(a => !a.id.includes(':listaReflexo:'));
                        for (const a of ls) {
                            const tr = a.closest('tr'); if (!tr) continue;
                            for (const td of tr.querySelectorAll('td'))
                                if (cs.some(c => c && (td.textContent||'').trim() === c)) return a.id;
                        }
                        return null;
                    }""", cands)
                if not tid:
                    self.log(f"  [SONDA {tag}] '{nome}': linkOcorrencias não encontrado")
                    continue
                self._page.locator(f"a#{tid.replace(':', chr(92) + ':')}").first.click(force=True)
                try:
                    self._page.wait_for_url("**/parametrizar-ocorrencia.jsf**", timeout=12000)
                except Exception:
                    pass
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1200)
                rows = self._ler_ocorrencias_da_grade()
                self.log(f"  [SONDA {tag}] '{nome}': " +
                         "; ".join(f"{r['dataInicial']} ativo={r['ativo']} val='{r['valor']}'"
                                   for r in rows))
            except Exception as e:
                self.log(f"  [SONDA {tag}] '{nome}': erro {str(e)[:110]}")

    def _filtrar_ocorrencias_por_janela(self, v) -> None:
        """#72 + #80-CG: aplica o ESCOPO DEFERIDO às ocorrências de uma verba
        cujo período foi EXPANDIDO ao contrato (13º/Férias com apuração nativa).

        ⚠ INVARIANTE PERMANENTE — ZERAR valorDevido, não apenas desmarcar ativo
        (#80-CG, auditoria 03/09/2026 sobre 13 PJCs + 6 PJCs definitivos):
        desmarcar o checkbox `:ativo` NÃO remove o valor da ocorrência no PJC
        exportado. Em 13 de 13 cálculos com janela o PJC saiu com as ocorrências
        de anos NÃO deferidos ainda valoradas — mesmo naqueles em que o log dizia
        "✓ desativada" (0000513-31: 20/12/2025 permaneceu com 3 avos e R$ 557,50).
        O remédio que o calculista aplica à mão no PJC definitivo é ZERAR o
        `devido` da ocorrência (0001107-45: 13º 2022/2023/2024 → devido=null,
        mantendo período e avos). Confirmado em R$ 25,6 mil de excesso.

        NÃO reverter para "apenas desmarcar ativo" — sem a zeragem a condenação
        sai a maior e a liquidação não obedece ao título executivo.
        """
        p = v.parametros
        ji = getattr(p, "janela_ocorrencias_inicio", None)
        jf = getattr(p, "janela_ocorrencias_fim", None)
        if not ji or not jf:
            return
        from datetime import datetime as _dt
        try:
            ji_d = _dt.strptime(ji, "%d/%m/%Y")
            jf_d = _dt.strptime(jf, "%d/%m/%Y")
        except Exception:
            return
        nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)
        self.log(f"    → Aplicar escopo deferido {ji}–{jf} nas ocorrências de '{nome}'")
        candidatos = [v.nome_pjecalc]
        if getattr(v, "expresso_alvo", None) and v.expresso_alvo != v.nome_pjecalc:
            candidatos.append(v.expresso_alvo)

        # ── retry ×3: o "filtro pulado" silencioso (#80-CG) custou 5 cálculos ──
        # Causa: navegar para a listagem enquanto o servidor ainda finaliza o
        # Regerar (Drools) → LockTimeout → listagem sem linkOcorrencias. O gate
        # #80-H (servidor ocioso) é a prevenção; o retry é a rede de segurança.
        for tentativa in range(1, 4):
            try:
                self._aguardar_servidor_ocioso(f"pré-escopo-deferido '{nome}' (t{tentativa})")
            except Exception:
                pass
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1200)
            target_id = self._page.evaluate(
                """(cands) => {
                    const links = [...document.querySelectorAll('a.linkOcorrencias')]
                        .filter(a => !a.id.includes(':listaReflexo:'));
                    for (const a of links) {
                        const tr = a.closest('tr'); if (!tr) continue;
                        for (const td of tr.querySelectorAll('td')) {
                            const t = (td.textContent || '').trim();
                            if (cands.some(c => c && t === c)) return a.id;
                        }
                    }
                    return null;
                }""",
                candidatos,
            )
            if target_id:
                break
            self.log(f"    ⚠ t{tentativa}/3: linkOcorrencias de '{nome}' não encontrado na listagem")
            if tentativa < 3:
                try:
                    self._fechar_e_reabrir_calculo()
                except Exception as _e:
                    self.log(f"      ⚠ F+R: {str(_e)[:100]}")
        if not target_id:
            # ⚠ NUNCA silencioso: o escopo deferido não foi aplicado → o PJC sai
            # com competências não condenadas. Registra pendência de fidelidade.
            self.log(f"    🛑 ESCOPO DEFERIDO NÃO APLICADO em '{nome}' — "
                     f"ocorrências fora de {ji}–{jf} permanecem valoradas no PJC")
            self._registrar_pendencia_escopo(nome, ji, jf, motivo="listagem sem linkOcorrencias")
            return

        esc = target_id.replace(":", "\\:")
        try:
            self._page.locator(f"a#{esc}").first.click(force=True)
            try:
                self._page.wait_for_url("**/parametrizar-ocorrencia.jsf**", timeout=12000)
            except Exception:
                pass
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1500)
        except Exception as e:
            self.log(f"    ⚠ click linkOcorrencias '{nome}': {str(e)[:120]}")
            self._registrar_pendencia_escopo(nome, ji, jf, motivo=f"click falhou: {str(e)[:80]}")
            return

        rows = self._ler_ocorrencias_da_grade()
        self.log(f"    ℹ escopo '{nome}': {len(rows)} ocorrência(s) lida(s): "
                 f"{[(r['dataInicial'], r['valor']) for r in rows][:8]}")
        if not rows:
            self.log(f"    🛑 grade de ocorrências VAZIA em '{nome}' — escopo não aplicado")
            self._registrar_pendencia_escopo(nome, ji, jf, motivo="grade vazia")
            return

        fora = []
        for r in rows:
            try:
                d = _dt.strptime(r["dataInicial"], "%d/%m/%Y")
            except Exception:
                continue
            if not (ji_d <= d <= jf_d):
                fora.append(r)
        if not fora:
            self.log("    ℹ todas as ocorrências estão dentro do escopo deferido")
            return

        # ── zerar valorDevido + desmarcar ativo, com verificação no re-render ──
        for passada in range(1, 3):
            for r in fora:
                self._zerar_ocorrencia(r["idx"])
            try:
                self._clicar("salvar")
                self._filtros_escopo_salvaram = True
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1200)
            except Exception as e:
                self.log(f"    ⚠ salvar pós-escopo '{nome}': {str(e)[:120]}")
            # ground truth: re-ler a grade re-renderizada pelo bean
            rows2 = self._ler_ocorrencias_da_grade()
            by_idx = {r["idx"]: r for r in rows2}
            # ⚠ GROUND TRUTH = o checkbox :ativo, NÃO o valorDevido (#80-CK).
            # Em verba CALCULADO (13º/férias com quantidade=AVOS) a coluna de
            # valor da grade vem VAZIA — o devido é computado na liquidação, não
            # digitado. Verificar "valor != 0" dava SUCESSO TRIVIAL para toda
            # ocorrência (o campo já era ''), e o log declarava
            # "✓ ZERADAS e confirmadas no bean" sem nada ter sido alterado —
            # foi o que aconteceu no piloto do 0000772-26 (04/09/2026): as 4
            # ocorrências saíram no PJC com os mesmos R$ 5.962,59.
            # A ocorrência só sai do cálculo se ficar INATIVA; no PJC do
            # calculista ela aparece com `devido=null` e os avos preservados.
            resistentes = []
            for r in fora:
                cur = by_idx.get(r["idx"])
                if cur is None:
                    continue  # linha sumiu da grade — nada a verificar
                inativa = cur.get("ativo") is False
                zerada = not self._valor_nao_zerado(cur["valor"]) and cur["valor"] != ""
                if not (inativa or zerada):
                    resistentes.append(r)
            if not resistentes:
                _como = [(r["dataInicial"],
                          "inativa" if (by_idx.get(r["idx"]) or {}).get("ativo") is False
                          else "valor 0") for r in fora]
                self.log(f"    ✓ {len(fora)} ocorrência(s) fora do escopo REMOVIDA(S) do cálculo "
                         f"e confirmada(s) no bean: {_como}")
                return
            self.log(f"    ⚠ passada {passada}/2: {len(resistentes)} ocorrência(s) seguem ATIVAS "
                     f"{[(r['dataInicial'], 'ativo=' + str((by_idx.get(r['idx']) or {}).get('ativo'))) for r in resistentes][:6]}")
            fora = resistentes
        self.log(f"    🛑 ESCOPO DEFERIDO NÃO CONFIRMADO em '{nome}' — {len(fora)} "
                 f"ocorrência(s) seguem ATIVAS fora de {ji}–{jf}; o PJC vai liquidar "
                 f"competências não condenadas (zere-as no PJE-Calc)")
        self._registrar_pendencia_escopo(
            nome, ji, jf,
            motivo=f"{len(fora)} ocorrência(s) resistiram à zeragem: "
                   f"{[r['dataInicial'] for r in fora]}",
        )

    @staticmethod
    def _valor_nao_zerado(txt: str) -> bool:
        """True se o texto do campo representa um valor != 0 (BR ou US)."""
        if txt is None:
            return False
        s = str(txt).strip()
        if not s:
            return False
        s = s.replace("R$", "").replace(" ", "")
        # BR "1.234,56" → US "1234.56"; US "1234.56" fica igual
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        try:
            return abs(float(s)) > 0.004
        except Exception:
            return False

    def _ler_ocorrencias_da_grade(self) -> list:
        """Lê a grade de ocorrências (parametrizar-ocorrencia.jsf): índice, data,
        estado do checkbox :ativo e o valorDevido corrente. O valor é o GROUND
        TRUTH do bean após o re-render — é o que o PJC vai exportar."""
        try:
            return self._page.evaluate(
                """() => {
                    const re = /(\\d{2}\\/\\d{2}\\/\\d{4})/;
                    const out = [];
                    const vals = [...document.querySelectorAll('input[id*=":listagem:"][id$=":valorDevido"]')];
                    for (const inp of vals) {
                        const m = inp.id.match(/:listagem:(\\d+):valorDevido$/);
                        if (!m) continue;
                        const idx = parseInt(m[1]);
                        const tr = inp.closest('tr');
                        let data = '';
                        if (tr) {
                            const di = tr.querySelector('[id$=":dataInicial"], [id*=":dataInicial"]');
                            if (di) data = (di.value || di.textContent || '').trim();
                            if (!re.test(data)) {
                                for (const el of tr.querySelectorAll('td, input, span')) {
                                    const t = (el.value || el.textContent || '').trim();
                                    const mm = t.match(re);
                                    if (mm) { data = mm[1]; break; }
                                }
                            }
                        }
                        let ativo = null;
                        const cb = tr ? tr.querySelector('input[type="checkbox"][id$=":ativo"]') : null;
                        if (cb) ativo = cb.checked;
                        const pg = document.getElementById(inp.id.replace(/:valorDevido$/, ':valorPago'));
                        out.push({idx: idx, dataInicial: data, valor: (inp.value || '').trim(), ativo: ativo,
                                  pago: pg ? (pg.value || '').trim() : null});
                    }
                    return out;
                }"""
            ) or []
        except Exception as e:
            self.log(f"    ⚠ leitura da grade de ocorrências: {str(e)[:120]}")
            return []

    def _zerar_ocorrencia(self, idx: int) -> None:
        """Zera o valorDevido da linha `idx` e desmarca seu checkbox :ativo.

        O valor é setado via JS + eventos (change/blur) porque o input é
        `onchange` A4J; sem o evento o bean não recebe a zeragem (mesma classe
        de bug do _preencher). Desmarcar :ativo sozinho NÃO basta (#80-CG)."""
        try:
            self._page.evaluate(
                """(idx) => {
                    const inp = [...document.querySelectorAll('input[id*=":listagem:"][id$=":valorDevido"]')]
                        .find(x => new RegExp(':listagem:' + idx + ':valorDevido$').test(x.id));
                    if (inp) {
                        inp.focus();
                        inp.value = '0,00';
                        inp.dispatchEvent(new Event('input',  {bubbles: true}));
                        inp.dispatchEvent(new Event('change', {bubbles: true}));
                        inp.dispatchEvent(new Event('blur',   {bubbles: true}));
                    }
                    const cb = [...document.querySelectorAll('input[type="checkbox"][id$=":ativo"]')]
                        .find(x => new RegExp(':listagem:' + idx + ':ativo$').test(x.id));
                    if (cb && cb.checked) cb.click();
                }""",
                idx,
            )
            self._aguardar_ajax(3000)
            self._page.wait_for_timeout(400)
        except Exception as e:
            self.log(f"      ⚠ zerar ocorrência idx={idx}: {str(e)[:100]}")

    # ── Ocorrências por competência (devido/pago) da verba principal ──────
    @staticmethod
    def _num_br(txt) -> float | None:
        """'1.234,56' → 1234.56; vazio/None → None (campo em branco = calculado)."""
        s = str(txt or "").strip().replace("R$", "").replace(" ", "")
        if not s:
            return None
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        try:
            return float(s)
        except Exception:
            return None

    @staticmethod
    def _valores_mensais_da_verba(v) -> list:
        """Itens de `ocorrencias_override.valores_mensais` da verba PRINCIPAL que
        trazem devido e/ou pago por competência."""
        ov = getattr(v, "ocorrencias_override", None)
        if ov is None or getattr(ov, "modo", None) != "valores_mensais":
            return []
        return [o for o in (getattr(ov, "valores_mensais", None) or [])
                if str(getattr(o, "mes", "") or "").strip()]

    @staticmethod
    def _casar_ocorrencias_por_competencia(linhas: list, itens: list) -> tuple[list, list]:
        """Casa linha da grade ↔ item da prévia pela COMPETÊNCIA (MM/AAAA da
        data da ocorrência: 20/12 ou a rescisão no 13º; o gozo ou a dispensa nas
        férias). Competência repetida (duas férias na dispensa): k-ésima linha ↔
        k-ésimo item, na ordem. Devolve (pares, itens sem linha)."""
        por_mes: dict[str, list] = {}
        for r in sorted(linhas, key=lambda x: x["idx"]):
            por_mes.setdefault(r.get("mes") or "", []).append(r)
        usados: dict[str, int] = {}
        pares, faltantes = [], []
        for o in itens:
            mes = str(o.mes).strip()
            k = usados.get(mes, 0)
            usados[mes] = k + 1
            fila = por_mes.get(mes) or []
            if k < len(fila):
                pares.append((fila[k], o))
            else:
                faltantes.append(o)
        return pares, faltantes

    def _registrar_pendencia_ocorrencias(self, nome: str, competencia: str, motivo: str) -> None:
        if not hasattr(self, "_pendencias_ocorrencias"):
            self._pendencias_ocorrencias = []
        self._pendencias_ocorrencias.append(
            {"verba": nome, "competencia": competencia, "motivo": motivo})

    def _aplicar_valores_mensais_principal(self, v) -> bool:
        """Devido/Pago POR COMPETÊNCIA na grade de Ocorrências da verba
        (`ocorrencias_override.valores_mensais`) — verba CALCULADA ou INFORMADA,
        de qualquer periodicidade não única (mensal, 13º, férias, semestral).

        Antes só a verba INFORMADA tinha caminho (`_configurar_ocorrencias_
        informado_inline`); em verba CALCULADA o override era ignorado em
        silêncio e o PJC saía com `pago` 0 em todas as ocorrências (13º
        expresso_adaptado, reproduzido 3×, 11/12/2026).

        Roda na 14.0b, DEPOIS de todo Regerar (que é global e recria a grade —
        #80-CM) e dos filtros de escopo, e NÃO regera depois. Regras:
        - linha achada pela competência (nunca por índice cego);
        - Pago: sempre o do item; Devido: só se `valor_devido` veio preenchido —
          vazio/null mantém o calculado (o blur do Devido muda a ocorrência para
          valor informado: não se toca no campo sem valor);
        - verba INFORMADA: competência não listada = devido 0 (regra do #80-EE);
        - competência sem linha, linha inativa ou valor que não fixou ⇒ pendência;
        - releitura da grade após o save (ground truth do bean), retry ×3.
        """
        itens = self._valores_mensais_da_verba(v)
        if not itens:
            return True
        nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None) or "?"
        _val = getattr(v.parametros, "valor", None)
        informada = str(getattr(_val, "value", _val) or "").upper().endswith("INFORMADO")
        self.log(f"  → Ocorrências por competência de '{nome}': {len(itens)} item(ns) na prévia")

        def _ler():
            linhas = self._ler_ocorrencias_da_grade()
            for r in linhas:
                d = str(r.get("dataInicial") or "")
                r["mes"] = d[3:10] if len(d) == 10 else ""
            if linhas and all(not r["mes"] for r in linhas):
                # grade sem data nas linhas: ordem cronológica mensal a partir
                # do início do período (só vale para ocorrência MENSAL)
                import re as _re
                _m = _re.match(r"\d{2}/(\d{2})/(\d{4})", str(getattr(v.parametros, "periodo_inicio", "") or ""))
                _op = getattr(v.parametros, "ocorrencia_pagamento", None)
                if _m and str(getattr(_op, "value", _op) or "MENSAL").upper().endswith("MENSAL"):
                    base = int(_m.group(2)) * 12 + int(_m.group(1)) - 1
                    for i, r in enumerate(sorted(linhas, key=lambda x: x["idx"])):
                        r["mes"] = f"{(base + i) % 12 + 1:02d}/{(base + i) // 12}"
            return linhas

        def _esperado(linhas):
            """→ ({idx: {'devido': x|None, 'pago': y|None, 'mes': m}}, faltantes)"""
            pares, faltantes = self._casar_ocorrencias_por_competencia(linhas, itens)
            alvo = {}
            for r, o in pares:
                dv = getattr(o, "valor_devido", None)
                alvo[r["idx"]] = {
                    "mes": r["mes"], "ativo": r.get("ativo"),
                    "devido": float(dv) if dv is not None else None,
                    "pago": float(getattr(o, "valor_pago", 0) or 0),
                }
            if informada and pares:
                for r in linhas:
                    if r["idx"] not in alvo and r.get("ativo") is not False:
                        alvo[r["idx"]] = {"mes": r["mes"], "ativo": r.get("ativo"),
                                          "devido": 0.0, "pago": None}
            return alvo, faltantes

        def _diferencas(linhas, alvo):
            by = {r["idx"]: r for r in linhas}
            difs = []
            for idx, a in alvo.items():
                cur = by.get(idx)
                if cur is None:
                    difs.append((idx, "linha", None, None)); continue
                for campo, chave in (("devido", "valor"), ("pago", "pago")):
                    if a[campo] is None:
                        continue
                    tem = self._num_br(cur.get(chave))
                    if abs((tem or 0.0) - a[campo]) > 0.005 or (tem is None and a[campo] > 0):
                        difs.append((idx, campo, a[campo], tem))
            return difs

        ultimo = "grade de ocorrências não abriu"
        for tent in range(1, 5):  # até 3 gravações; a 4ª passada só relê
            if not self._abrir_ocorrencias_da_verba(v):
                self.log(f"    ⚠ grade de '{nome}' não abriu (tent {tent}/4)")
                continue
            linhas = _ler()
            if not linhas:
                ultimo = "grade de ocorrências vazia"
                self.log(f"    ⚠ grade de '{nome}' vazia (tent {tent}/3)")
                continue
            alvo, faltantes = _esperado(linhas)
            difs = _diferencas(linhas, alvo)
            inativas = [(i, c, q, t) for i, c, q, t in difs if alvo[i]["ativo"] is False]
            difs = [d for d in difs if d not in inativas]
            if not difs:
                for o in faltantes:
                    self.log(f"    🛑 '{nome}': competência {o.mes} da prévia NÃO existe na grade "
                             f"(datas da grade: {[r['dataInicial'] for r in linhas][:14]})")
                    self._registrar_pendencia_ocorrencias(
                        nome, str(o.mes), "competência sem ocorrência na grade do PJE-Calc")
                for i, c, q, t in inativas:
                    self.log(f"    🛑 '{nome}': ocorrência de {alvo[i]['mes']} está INATIVA — {c} {_fmt_br(q)} não lançado")
                    self._registrar_pendencia_ocorrencias(
                        nome, alvo[i]["mes"], f"ocorrência inativa — {c} {_fmt_br(q)} não lançado")
                ok = not faltantes and not inativas
                self.log(f"    {'✓' if ok else '⚠'} ocorrências de '{nome}' conferidas na grade: "
                         + "; ".join(f"{a['mes']} devido={'calc.' if a['devido'] is None else _fmt_br(a['devido'])}"
                                     f" pago={'—' if a['pago'] is None else _fmt_br(a['pago'])}"
                                     for a in list(alvo.values())[:12]))
                return ok
            ultimo = "valor não fixou na grade após o save: " + "; ".join(
                f"{alvo[i]['mes']} {c} {_fmt_br(q)}" for i, c, q, _t in difs[:8] if c != "linha")
            if tent == 4:
                break
            # escrever: Devido primeiro (o blur re-renderiza a linha), depois Pago
            for idx, campo, quer, _tem in sorted(difs, key=lambda d: (d[0], d[1])):
                if campo == "linha":
                    continue
                try:
                    self._page.evaluate(
                        """([idx, suf, valor]) => {
                            const el = [...document.querySelectorAll('input[id*=":listagem:"][id$=":' + suf + '"]')]
                                .find(x => new RegExp(':listagem:' + idx + ':' + suf + '$').test(x.id));
                            if (!el || el.disabled) return false;
                            el.focus();
                            el.value = valor;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('blur', {bubbles: true}));
                            return true;
                        }""",
                        [idx, "valorDevido" if campo == "devido" else "valorPago", _fmt_br(quer)],
                    )
                    self._aguardar_ajax(3000)
                    self._page.wait_for_timeout(200)
                except Exception as _e:
                    self.log(f"      ⚠ {campo}[{alvo[idx]['mes']}]: {str(_e)[:90]}")
            self.log(f"    → '{nome}': {len(difs)} valor(es) escritos na grade (gravação {tent}/3): "
                     + "; ".join(f"{alvo[i]['mes']} {c}={_fmt_br(q)}" for i, c, q, _t in difs[:12] if c != 'linha'))
            try:
                self._clicar_salvar_flex()
                if not self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False):
                    self.log(f"    ⚠ save da grade de '{nome}' sem confirmação — relendo")
                self._filtros_escopo_salvaram = True
                self._ocorrencias_editadas = True
            except Exception as _e:
                self.log(f"    ⚠ salvar grade de '{nome}': {str(_e)[:90]}")
            try:
                self._aguardar_servidor_ocioso(contexto=f"pós-save ocorrências '{nome}'")
            except Exception:
                pass
        self.log(f"    🛑 OCORRÊNCIAS POR COMPETÊNCIA NÃO CONFIRMADAS em '{nome}': {ultimo}")
        self._registrar_pendencia_ocorrencias(nome, "—", ultimo)
        return False

    def _registrar_pendencia_escopo(self, nome: str, ji: str, jf: str, motivo: str) -> None:
        """#80-CG: acumula falhas de aplicação do escopo deferido para que
        apareçam no relatório final — nunca silenciosas."""
        if not hasattr(self, "_pendencias_escopo"):
            self._pendencias_escopo = []
        self._pendencias_escopo.append(
            {"verba": nome, "janela": f"{ji}–{jf}", "motivo": motivo}
        )

    def _configurar_ocorrencias_informado_inline(self, v) -> None:
        """Após salvar verba INFORMADO, navegar para suas Ocorrências (mesma
        conv Seam) e setar valorDevido em pelo menos uma linha.

        Usa o mesmo padrão A4J onclick-exec de _configurar_parametros_pos_expresso
        para invocar linkOcorrencias da linha da verba, que é confiável.
        """
        nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)
        valor_total = float(v.parametros.valor_devido.valor_informado_brl)
        proporcionalizar = bool(getattr(v.parametros.valor_devido, "proporcionalizar", False))
        candidatos = [v.nome_pjecalc]
        if hasattr(v, "expresso_alvo") and v.expresso_alvo and v.expresso_alvo != v.nome_pjecalc:
            candidatos.append(v.expresso_alvo)
        self.log(f"    → Ocorrências INFORMADO de '{nome}': valor={valor_total}, proporcionalizar={proporcionalizar}")

        # Voltar para listagem (URL-nav direto preservando conv)
        self._navegar_menu("li_calculo_verbas")
        self._aguardar_ajax(10000)
        self._page.wait_for_timeout(1500)

        # ⚠ PROATIVO (24/05/2026; refinado 25/05/2026): regerar ocorrências
        # ANTES de tentar linkOcorrencias. Para verbas INFORMADO+DESLIGAMENTO
        # com período curto (ex.: INDENIZAÇÃO POR DANO MORAL), o save de
        # parâmetros NÃO sincroniza automaticamente as ocorrências com o novo
        # período — ocorrências antigas (defaults Expresso) ficam fora do range.
        # Regerar antes força PJE-Calc a gerar com período corrente.
        #
        # ⚠ FIX 25/05/2026 (DOM forense, dump_pre_recovery): clicar
        # `regerarOcorrencias` abre `<rich:modalPanel>` "Confirmação" com
        # botões Ok/Cancelar. Bot anterior usava `page.once("dialog")` que
        # NÃO captura modal JSF (só dialogs nativos do browser). Modal ficava
        # aberta, bloqueava `linkOcorrencias` subsequente → 0 inputs valorDevido.
        # Helper `_regerar_com_modal_confirmacao` clica Ok no modal.
        #
        # sobrescrever=True para descartar ocorrências antigas (fora do
        # período curto) e gerar novas dentro do range.
        # #80-EE (0000725-37): o Regerar SOBRESCREVER proativo só faz sentido
        # para verba lançada pelo Expresso (ocorrências default do contrato
        # inteiro) com DESLIGAMENTO ou período curto. Nas 5 verbas Manual
        # (Kit Natalino + 4 multas normativas, MENSAL, período já certo desde
        # o T0) ele disparava o Drools e o click no linkOcorrencias logo em
        # seguida colidia com o lock (HTTP 500 — "NENHUMA das 4 strategies
        # navegou") → nenhum valor mensal aplicado em 5/5 verbas.
        _estrat_v = getattr(v, "estrategia_preenchimento", None)
        _estrat_v = getattr(_estrat_v, "value", _estrat_v)
        _ocorr_v = str(getattr(v.parametros, "ocorrencia_pagamento", "") or "").upper()
        # Run 2 do 0000725-37: a PLR (Expresso, MENSAL, período = cálculo)
        # ficou com a grade de 6 linhas sem o Regerar → só verba MANUAL
        # dispensa o proativo; Expresso mantém o comportamento original.
        # Run 3 do 0000725-37: o Sobrescrever proativo da PLR (Expresso, 2ª
        # passada) é GLOBAL e APAGOU os valores mensais do Kit Natalino recém-
        # salvos (voltou a 32 × R$ 336,58) — a mesma lição do THAÍS
        # (`_ocorrencias_editadas`). Regra: só Expresso com DESLIGAMENTO/período
        # curto, e NUNCA depois que alguma grade INFORMADO já foi editada.
        _precisa_proativo = (
            str(_estrat_v or "").lower() != "manual"
            and ("DESLIGAMENTO" in _ocorr_v or self._verba_periodo_curto(v))
            and not getattr(self, "_ocorrencias_editadas", False)
        )
        if _precisa_proativo:
            try:
                ok_regerar = self._regerar_com_modal_confirmacao(
                    sobrescrever=True,
                    log_prefix="    ",
                )
                if ok_regerar:
                    self.log(f"    ✓ Regerar Ocorrências proativo (pré linkOcorrencias)")
            except Exception as _e:
                self.log(f"    ⚠ Regerar proativo: {_e}")
        else:
            self.log("    ℹ #80-EE Regerar proativo dispensado (verba Manual/MENSAL ou grade INFORMADO já editada — Sobrescrever é global)")

        # FORENSE (25/05/2026 v2): dump DOM ANTES de clicar linkOcorrencias —
        # capturar estado real da listagem após PROATIVO Regerar.
        try:
            self._dump_dom_indenizacao(nome, fase="pre_click")
        except Exception as _ed:
            self.log(f"    ⚠ DOM dump pre_click: {_ed}")

        # Interceptar respostas HTTP durante o click linkOcorrencias para
        # diagnosticar se AJAX retornou rejeição/redirect/listagem
        _net_log: list = []
        def _on_response(resp):
            try:
                url = resp.url
                if "verba-calculo" in url or "parametrizar-ocorrencia" in url or ".jsf" in url:
                    _net_log.append({
                        "url": url[-100:],
                        "status": resp.status,
                        "method": resp.request.method,
                        "content_type": (resp.headers.get("content-type") or "")[:50],
                    })
            except Exception:
                pass
        self._page.on("response", _on_response)

        # Esperar msgAguarde sumir antes de clicar (PROATIVO Regerar pode
        # ainda estar processando server-side mesmo após networkidle).
        try:
            self._page.wait_for_function(
                """() => {
                    const m = document.getElementById('formulario:msgAguarde');
                    if (!m) return true;
                    const s = window.getComputedStyle(m);
                    return s.display === 'none' || s.visibility === 'hidden';
                }""",
                timeout=15000,
            )
        except Exception:
            self.log(f"    ⚠ msgAguarde ainda visível após 15s — prosseguindo mesmo assim")
        # #80-EE: o dump pre_click do 0000725-37 mostrou o modal
        # `formulario:msgAguardeContainer` ("Processando...") AINDA VISÍVEL —
        # o wait acima só olha `formulario:msgAguarde`. Esperar o container
        # sumir + servidor ocioso (#80-H) antes de clicar.
        try:
            self._page.wait_for_function(
                """() => {
                    const m = document.getElementById('formulario:msgAguardeContainer');
                    return !m || m.offsetParent === null
                        || window.getComputedStyle(m).display === 'none';
                }""",
                timeout=60000,
            )
        except Exception:
            self.log("    ⚠ msgAguardeContainer ainda visível após 60s — prosseguindo")
        self._aguardar_servidor_ocioso(contexto="#80-EE pré-linkOcorrencias")

        # Clicar linkOcorrencias usando MATCH EXATO POR TD + NATIVE Playwright click.
        # HISTÓRICO 25/05/2026:
        # - dump pre_click: matcher antigo tr.textContent.includes() casava TR
        #   de layout outermost → pegava row 0 (13º) em vez de INDENIZAÇÃO.
        #   Fix: match EXATO no td da MESMA linha do link.
        # - dump post_click: onclick-exec disparava A4J.AJAX.Submit mas servidor
        #   não navegava (mesmo padrão do bug linkParametrizar). Fix per CLAUDE.md:
        #   "Native Playwright click — respeita return false de A4J.AJAX.Submit,
        #   evita #irTopoPagina quebrar AJAX".
        # Estratégia: JS LOCALIZA id; Playwright CLICA via locator.click(force=True).
        target_id = self._page.evaluate(
            """(candidatos) => {
                const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim()
                                          .replace(/EXIBIR|OCULTAR/g, '').trim();
                const linksMain = [...document.querySelectorAll('a.linkOcorrencias')]
                    .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                for (const alvo of candidatos) {
                    const alvoN = norm(alvo);
                    for (const a of linksMain) {
                        const tr = a.closest('tr');
                        if (!tr) continue;
                        const tds = [...tr.querySelectorAll('td')];
                        for (const td of tds) {
                            if (norm(td.textContent) === alvoN) {
                                window.__lastLinkOcorrencias = {
                                    id: a.id, title: a.title || '',
                                    row_tds: tds.map(t => (t.textContent||'').trim().slice(0,30))
                                };
                                return a.id;
                            }
                        }
                    }
                }
                return null;
            }""",
            candidatos,
        )
        if not target_id:
            self.log(f"    ⚠ linkOcorrencias não encontrado para candidatos: {candidatos}")
            return
        meta_dbg = self._page.evaluate("() => window.__lastLinkOcorrencias")
        self.log(f"    → linkOcorrencias id={target_id} meta={meta_dbg}")

        # ⚠ CASCADE 25/05/2026: PJE-Calc Cidadão H2 local NÃO navega de
        # listagem→Ocorrências de forma confiável via onclick (limite arquitetural
        # documentado em CLAUDE.md p/ linkParametrizar; mesmo bug aqui em linkOcorrencias).
        # Estratégia: tentar 4 mecanismos em sequência. Success = inputs valorDevido > 0
        # após wait. Se A funcionar, continua normal. Se nenhum funcionar, cai no
        # recovery existente (Regerar+retry).
        def _try_strategy(strat: str) -> tuple[bool, int]:
            """Executa 1 strategy + aguarda + retorna (success, n_inputs)."""
            try:
                if strat == "A":
                    self._page.evaluate(
                        """(id) => {
                            const a = document.getElementById(id);
                            if (!a) return false;
                            const onclickStr = a.getAttribute('onclick') || '';
                            if (!onclickStr) return false;
                            const ev = new MouseEvent('click', {bubbles:true, cancelable:true, view:window});
                            try { Object.defineProperty(ev, 'target', {value:a, configurable:true}); } catch(_){}
                            try { Object.defineProperty(ev, 'currentTarget', {value:a, configurable:true}); } catch(_){}
                            try { new Function('event', onclickStr).call(a, ev); return true; }
                            catch(_){ return false; }
                        }""",
                        target_id,
                    )
                elif strat == "B":
                    esc = target_id.replace(":", "\\:")
                    self._page.locator(f"a#{esc}").first.click(force=True)
                elif strat == "C":
                    self._page.evaluate(
                        """(id) => {
                            if (typeof jsfcljs !== 'function') return false;
                            const f = document.getElementById('formulario');
                            if (!f) return false;
                            const params = {}; params[id] = id;
                            try { jsfcljs(f, params, ''); return true; } catch(_){ return false; }
                        }""",
                        target_id,
                    )
                elif strat == "D":
                    self._page.evaluate(
                        """(id) => {
                            const f = document.getElementById('formulario');
                            if (!f) return false;
                            const inp = document.createElement('input');
                            inp.type = 'hidden'; inp.name = id; inp.value = id;
                            f.appendChild(inp);
                            try { f.submit(); return true; } catch(_){ return false; }
                        }""",
                        target_id,
                    )
            except Exception as e:
                self.log(f"      strat {strat} exception: {str(e)[:80]}")
                return (False, 0)
            self._aguardar_ajax(15000)
            self._page.wait_for_timeout(2500)
            # msgAguarde sumir
            try:
                self._page.wait_for_function(
                    """() => {
                        const m = document.getElementById('formulario:msgAguarde');
                        if (!m) return true;
                        const s = window.getComputedStyle(m);
                        return s.display === 'none' || s.visibility === 'hidden';
                    }""",
                    timeout=15000,
                )
            except Exception:
                pass
            self._page.wait_for_timeout(1000)
            n_inputs = self._page.locator("input[id$=':valorDevido']").count()
            return (n_inputs > 0, n_inputs)

        success_strat: str | None = None
        n: int = 0
        for strat in ["A", "B", "C", "D"]:
            ok, n = _try_strategy(strat)
            self.log(f"    → Strategy {strat}: ok={ok} n_inputs={n}")
            if ok:
                success_strat = strat
                self.log(f"    ✓ linkOcorrencias navegou via Strategy {strat} ({n} inputs valorDevido)")
                break
            # Antes da próxima strategy, garantir que estamos na listagem
            # (strategies anteriores podem ter mudado o estado)
            if strat != "D":
                try:
                    url_now = self._page.url
                    if "verba-calculo.jsf" not in url_now:
                        self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(8000)
                        self._page.wait_for_timeout(1500)
                except Exception:
                    pass
        if success_strat is None:
            self.log(f"    ⚠ NENHUMA das 4 strategies (A/B/C/D) navegou para Ocorrências")
        clicou = {"ok": success_strat is not None, "via": f"cascade:{success_strat}"}

        # Desconectar listener network + log respostas capturadas
        try:
            self._page.remove_listener("response", _on_response)
        except Exception:
            pass
        if _net_log:
            self.log(f"    ℹ Net pós-cascade ({len(_net_log)} resp): {_net_log[:5]}")

        # FORENSE v2: dump pós-cascade
        try:
            self._dump_dom_indenizacao(nome, fase="post_click")
        except Exception as _ed:
            self.log(f"    ⚠ DOM dump post_click: {_ed}")

        # Re-checar inputs valorDevido (success_strat já garantiu n > 0)
        inputs = self._page.locator("input[id$=':valorDevido']")
        n = inputs.count()
        if n == 0:
            self.log(f"    ⚠ 0 inputs valorDevido encontrados — tentando Regerar Ocorrências + retry")
            # ⚠ FORENSE (25/05/2026): dump DOM completo pré-recovery para investigar
            # porque a página de Ocorrências está sem inputs valorDevido. Necessário
            # entender se é (A) página não navegou, (B) tabela vazia por filtro,
            # (C) IDs diferentes de :valorDevido, (D) inputs ocultos.
            try:
                self._dump_dom_indenizacao(nome, fase="pre_recovery")
            except Exception as _ed:
                self.log(f"    ⚠ DOM dump pre_recovery: {_ed}")
            # ⚠ RECOVERY (24/05/2026): para verbas INFORMADO+DESLIGAMENTO com
            # período curto (ex.: INDENIZAÇÃO POR DANO MORAL), o PJE-Calc
            # pode não ter gerado ocorrências (defaults Expresso usam período
            # diferente). Voltar à listagem, Regerar Ocorrências (botão da
            # listagem), depois re-navegar para linkOcorrencias dessa verba.
            try:
                self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                # FIX 25/05/2026: usar helper com modal handling correto
                clicou_regerar = self._regerar_com_modal_confirmacao(
                    sobrescrever=True,
                    log_prefix="    ",
                )
                if clicou_regerar:
                    self.log(f"    ✓ Regerar Ocorrências disparado — re-navegando para linkOcorrencias")
                    # Re-acionar linkOcorrencias
                    clicou_retry = self._page.evaluate(
                        """(candidatos) => {
                            const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                            const linksMain = [...document.querySelectorAll('a.linkOcorrencias')]
                                .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                            for (const alvo of candidatos) {
                                const alvoN = norm(alvo);
                                for (const a of linksMain) {
                                    const tr = a.closest('tr');
                                    if (!tr) continue;
                                    const tds = [...tr.querySelectorAll('td')];
                                    for (const td of tds) {
                                        const txt = norm(td.textContent.replace(/Exibir|Ocultar/gi,''));
                                        if (txt === alvoN) {
                                            const onclickStr = a.getAttribute('onclick') || '';
                                            if (onclickStr) {
                                                try { new Function('event', onclickStr).call(a, new MouseEvent('click',{bubbles:true})); return true; } catch(_){}
                                            }
                                            a.click(); return true;
                                        }
                                    }
                                }
                            }
                            return false;
                        }""",
                        candidatos,
                    )
                    if clicou_retry:
                        self._aguardar_ajax(8000)
                        self._page.wait_for_timeout(2000)
                        inputs = self._page.locator("input[id$=':valorDevido']")
                        n = inputs.count()
                        if n > 0:
                            self.log(f"    ✓ Recovery OK — {n} inputs valorDevido disponíveis")
                        else:
                            self.log(f"    ⚠ Recovery falhou — ainda 0 inputs após Regerar+retry")
                            try:
                                self._dump_dom_indenizacao(nome, fase="post_recovery")
                            except Exception as _ed:
                                self.log(f"    ⚠ DOM dump post_recovery: {_ed}")
                            return
                    else:
                        self.log(f"    ⚠ Recovery falhou: não conseguiu re-clicar linkOcorrencias")
                        return
                else:
                    self.log(f"    ⚠ Botão Regerar Ocorrências não encontrado — pulando recovery")
                    return
            except Exception as e:
                self.log(f"    ⚠ Recovery 0 inputs valorDevido falhou: {e}")
                return

        # ⚠ FILTRO DESLIGAMENTO (25/05/2026, portado de playwright_pjecalc.py v1):
        # PJE-Calc Cidadão gera ocorrências MENSAIS por todo o período do
        # contrato, IGNORANDO o ocorrencia_pagamento=DESLIGAMENTO (mesmo
        # com Sobrescrever=true em Regerar). Para 1-day DESLIGAMENTO (ex.
        # INDENIZAÇÃO POR DANO MORAL), restam N (ex 9) linhas onde apenas
        # a ÚLTIMA (mês de demissão) deveria estar ativa.
        #
        # Bot escrevendo 5000 em row[0] (mês mais antigo) → JSF reclama
        # "ocorrências fora do período". Solução: desmarcar :ativo de
        # TODAS exceto a última, depois escrever valor na última.
        ocorrencia_pagto = str(getattr(v.parametros, "ocorrencia_pagamento", "")).upper()
        is_desligamento = "DESLIGAMENTO" in ocorrencia_pagto

        # ⚠ DIAG (25/05/2026 v3): logar estrutura de TODAS as rows ANTES de
        # qualquer modificação. Bot precisa entender quais rows são quais
        # datas para escrever valor no lugar certo.
        try:
            row_diag = self._page.evaluate("""() => {
                const cbxs = [...document.querySelectorAll(
                    'input[type="checkbox"][id*=":listagem:"][id$=":ativo"]'
                )].filter(c => !c.id.includes('ativarTodos')
                             && !c.id.includes('selecionarTodos')
                             && !c.id.includes('listaReflexo'));
                return cbxs.map(c => {
                    const m = c.id.match(/:listagem:(\\d+):ativo$/);
                    const idx = m ? parseInt(m[1]) : -1;
                    const tr = c.closest('tr');
                    // Procurar inputs/spans com data nesta linha
                    const dInicial = tr ? tr.querySelector('[id$=":dataInicial"], [id*=":dataInicial"]') : null;
                    const dFinal   = tr ? tr.querySelector('[id$=":dataFinal"], [id*=":dataFinal"]') : null;
                    const vDevido  = tr ? tr.querySelector('input[id$=":valorDevido"]') : null;
                    // Textos da TR
                    const tds = tr ? [...tr.querySelectorAll('td')].map(t =>
                        (t.textContent||'').trim().replace(/\\s+/g,' ').slice(0,30)
                    ) : [];
                    return {
                        idx,
                        ativo_checked: c.checked,
                        ativo_id: c.id,
                        d_inicial: dInicial ? (dInicial.value || dInicial.textContent || '').trim() : '',
                        d_final: dFinal ? (dFinal.value || dFinal.textContent || '').trim() : '',
                        v_devido: vDevido ? vDevido.value : '',
                        tds: tds.filter(t => t),
                    };
                }).sort((a,b) => a.idx - b.idx);
            }""")
            self.log(f"    📋 Rows pré-filtro ({len(row_diag)}):")
            for r in row_diag:
                self.log(f"       row {r.get('idx')}: ativo={r.get('ativo_checked')} dI='{r.get('d_inicial')}' dF='{r.get('d_final')}' val='{r.get('v_devido')}' tds={r.get('tds')[:6]}")
        except Exception as _e_diag:
            self.log(f"    ⚠ Row diag: {_e_diag}")

        if is_desligamento and n > 1:
            try:
                r = self._page.evaluate("""() => {
                    const cbxs = [...document.querySelectorAll(
                        'input[type="checkbox"][id*=":listagem:"][id$=":ativo"]'
                    )].filter(c => !c.id.includes('ativarTodos')
                                 && !c.id.includes('selecionarTodos')
                                 && !c.id.includes('listaReflexo'));
                    const indexed = cbxs.map(c => {
                        const m = c.id.match(/:listagem:(\\d+):ativo$/);
                        return {cbx: c, idx: m ? parseInt(m[1]) : -1};
                    }).filter(x => x.idx >= 0).sort((a, b) => a.idx - b.idx);
                    if (indexed.length === 0) return {erro: 'no cbx'};
                    const ultimaIdx = indexed[indexed.length - 1].idx;
                    let desmarcados = 0, mantidos = 0;
                    indexed.forEach(({cbx, idx}) => {
                        if (idx === ultimaIdx) {
                            if (!cbx.checked) cbx.click();
                            mantidos++;
                        } else {
                            if (cbx.checked) { cbx.click(); desmarcados++; }
                        }
                    });
                    return {desmarcados, mantidos, total: indexed.length, ultimaIdx};
                }""")
                self.log(f"    ✓ Filtro DESLIGAMENTO: última={r.get('ultimaIdx')}, desmarcadas={r.get('desmarcados')}, total={r.get('total')}")
                if r.get("desmarcados", 0):
                    self._aguardar_ajax(5000)
                    self._page.wait_for_timeout(1000)
            except Exception as _e_des:
                self.log(f"    ⚠ Filtro DESLIGAMENTO: {_e_des}")

        # #80-C (0000715-08 DIFERENÇA SALARIAL): quando o JSON traz
        # ocorrencias_override.modo=valores_mensais (valor específico por mês —
        # ex.: dez 44,43 / jan 92 / fev 92 / jul 124,73), aplicar CADA valor na
        # ocorrência do mês correspondente (casado por dataInicial da linha), em
        # vez de jogar o total na 1ª linha (que produzia valor errado por mês).
        mes_to_valor = None
        mes_to_pago: dict = {}
        meses_usados: list = []
        ov = getattr(v, "ocorrencias_override", None)
        if ov is not None and getattr(ov, "modo", None) == "valores_mensais":
            vms = getattr(ov, "valores_mensais", None) or []
            if vms:
                mes_to_valor = {}
                for o in vms:
                    try:
                        mes_to_valor[str(o.mes).strip()] = float(o.valor_devido or 0)
                    except Exception:
                        pass
                    # #80-EE: valor PAGO do mês (deduções autorizadas — PLR
                    # 0000725-37: R$ 1.279,14 em 02/2025 etc.) vai no input
                    # valorPago da mesma linha; antes era descartado.
                    try:
                        _pg = float(getattr(o, "valor_pago", 0) or 0)
                        if _pg > 0:
                            mes_to_pago[str(o.mes).strip()] = _pg
                    except Exception:
                        pass

        # Distribuir valor
        if mes_to_valor:
            # Casar cada ocorrência ao seu mês. A grade inline de Ocorrências NÃO
            # expõe a data por linha (dataInicial vazio), mas as linhas vêm em
            # ORDEM CRONOLÓGICA mensal a partir do início do período da verba.
            # → mês da linha i = periodo_inicio + i meses.
            import re as _re_c
            def _add_meses(yy, mm, k):
                tot = yy * 12 + (mm - 1) + k
                return tot // 12, tot % 12 + 1
            pi = str(getattr(v.parametros, "periodo_inicio", "") or "")
            base = None
            _m = _re_c.match(r"\d{2}/(\d{2})/(\d{4})", pi) if pi else None
            if _m:
                base = (int(_m.group(2)), int(_m.group(1)))  # (ano, mês)
            # (fallback) tentar extrair data do DOM caso a grade exponha
            meses_dom = self._page.evaluate(
                """() => {
                    return [...document.querySelectorAll('input[id$=":valorDevido"]')].map(inp => {
                        const tr = inp.closest('tr'); if (!tr) return '';
                        for (const el of tr.querySelectorAll('[id*=":dataInicial"], td')) {
                            const t = (el.value || el.textContent || '');
                            const m = t.match(/(\\d{2})\\/(\\d{2})\\/(\\d{4})/);
                            if (m) return m[2] + '/' + m[3];
                        }
                        return '';
                    });
                }"""
            )
            valores = []
            meses_usados = []
            for i in range(n):
                mes = meses_dom[i] if i < len(meses_dom) and meses_dom[i] else ""
                if not mes and base is not None:
                    yy, mm = _add_meses(base[0], base[1], i)
                    mes = f"{mm:02d}/{yy}"
                meses_usados.append(mes)
                valores.append(mes_to_valor.get(mes, 0.0))
            _soma = round(sum(valores), 2)
            self.log(f"    → valores_mensais por ocorrência: {list(zip(meses_usados, valores))}")
            # ⚠ SALVAGUARDA: se o casamento por mês falhou (soma 0 mas há total a
            # distribuir), NÃO zerar a verba — cair na distribuição antiga.
            if _soma <= 0.01 and valor_total > 0.01:
                self.log(
                    f"    ⚠ casamento por mês falhou (soma {_soma}) — fallback: "
                    f"valor_total na 1ª ocorrência (preserva o valor da verba)"
                )
                valores = [valor_total] + [0.0] * (n - 1)
            elif abs(_soma - valor_total) > 0.01:
                self.log(
                    f"    ⚠ soma valores_mensais ({_soma}) ≠ valor_total "
                    f"({valor_total}) — alguns meses podem estar fora do período"
                )
        elif proporcionalizar:
            por_linha = round(valor_total / n, 2)
            valores = [por_linha] * n
            diff = round(valor_total - por_linha * n, 2)
            if diff:
                valores[-1] = round(valores[-1] + diff, 2)
        elif is_desligamento:
            # Para DESLIGAMENTO: valor vai na ÚLTIMA linha (mês de demissão),
            # outras = 0 (já foram desmarcadas com :ativo=false acima).
            valores = [0.0] * (n - 1) + [valor_total]
        else:
            valores = [valor_total] + [0.0] * (n - 1)

        for i in range(n):
            val_br = _fmt_br(valores[i])
            el = inputs.nth(i)
            try:
                el_id = el.evaluate("e => e.id")
                self._page.evaluate(
                    """([id, valor]) => {
                        const el = document.getElementById(id);
                        if (!el) return false;
                        el.value = valor;
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        el.dispatchEvent(new Event('blur', {bubbles: true}));
                        return true;
                    }""",
                    [el_id, val_br],
                )
                # #80-EE: valor PAGO da linha (se a prévia o informou)
                _mes_i = meses_usados[i] if i < len(meses_usados) else ""
                if _mes_i and mes_to_pago.get(_mes_i):
                    _pago_br = _fmt_br(mes_to_pago[_mes_i])
                    _ok_pg = self._page.evaluate(
                        """([id, valor]) => {
                            const el = document.getElementById(id.replace(/:valorDevido$/, ':valorPago'));
                            if (!el) return false;
                            el.value = valor;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('blur', {bubbles: true}));
                            return true;
                        }""",
                        [el_id, _pago_br],
                    )
                    self.log(f"      {'✓' if _ok_pg else '⚠'} valorPago[{_mes_i}] = {_pago_br}"
                             + ("" if _ok_pg else " — input valorPago não encontrado na linha"))
            except Exception as e:
                self.log(f"      ⚠ valorDevido[{i}] = {val_br}: {e}")
        self._aguardar_ajax(3000)
        self.log(f"    ✓ {n} ocorrência(s) preenchidas (total {valor_total} BRL)")

        # Salvar
        try:
            self._clicar_salvar_flex()
            sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
            if sucesso:
                self.log(f"    ✓ Ocorrências de '{nome}' salvas")
                # Flag de proteção (fix THAÍS 10/06/2026): a partir daqui o
                # Regerar global NÃO pode mais usar Sobrescrever — apagaria
                # os valorDevido recém-editados desta verba INFORMADO.
                self._ocorrencias_editadas = True
            else:
                self.log(f"    ⚠ Ocorrências de '{nome}': sem confirmação de save")
        except Exception as e:
            self.log(f"    ⚠ Erro ao salvar ocorrências: {e}")

        # REGRA OPERACIONAL (25/05/2026, usuário): toda alteração de
        # ocorrência exige Regerar para PJE-Calc recompute downstream.
        # sobrescrever=False — preservar os valorDevido que acabamos de
        # editar (apenas regera ocorrências cujo período está sem mensal).
        try:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(
                sobrescrever=False, log_prefix="    "
            ):
                self.log(f"    ✓ Regerar pós-ocorrências '{nome}'")
        except Exception as _e:
            self.log(f"    ⚠ Regerar pós-ocorrências: {_e}")

    def _dump_dom_indenizacao(self, verba_nome: str, fase: str) -> None:
        """Captura snapshot DOM completo da página de Ocorrências quando bot
        vê 0 inputs valorDevido. Salva JSON + screenshot em /tmp/pjecalc_snapshots/.
        Endpoint `/api/diag/list_dumps` permite recuperar.
        """
        import pathlib as _pl, os as _os, json as _json, re as _re
        sessao = self.sessao_id or _os.environ.get("PJECALC_SESSAO_ID") or "unknown"
        safe_nome = _re.sub(r"[^A-Za-z0-9]+", "_", verba_nome or "verba")[:40]
        snap_dir = _pl.Path("/tmp/pjecalc_snapshots")
        snap_dir.mkdir(parents=True, exist_ok=True)
        stem = f"diag_indenizacao_{sessao}_{safe_nome}_{fase}"
        # 1. Dump DOM info
        info = self._page.evaluate("""() => {
            const all_inputs = [...document.querySelectorAll('input,select,textarea')]
                .map(e => ({tag: e.tagName, type: e.type||'', id: e.id||'', name: e.name||'',
                            value: (e.value||'').slice(0,60), disabled: !!e.disabled,
                            hidden: e.offsetParent === null}));
            const tables = [...document.querySelectorAll('table')]
                .filter(t => t.id || (t.className||'').includes('list') || (t.className||'').includes('dataTable'))
                .map(t => ({id: t.id, class: (t.className||'').slice(0,80),
                            rows: t.querySelectorAll('tr').length,
                            colgroups: t.querySelectorAll('colgroup').length,
                            html_first_500: (t.outerHTML||'').slice(0, 500)}));
            const msgs = [...document.querySelectorAll('.rich-message,.rich-messages,.box-msg-livre,[class*="message"],[class*="msg"]')]
                .map(e => (e.textContent||'').trim().replace(/\\s+/g,' ').slice(0,300))
                .filter(Boolean);
            const selectsAll = [...document.querySelectorAll('select')]
                .map(s => ({id: s.id||'', name: s.name||'', value: s.value||'',
                            n_opts: s.options.length,
                            first_opts: [...s.options].slice(0,8).map(o => (o.text||'').slice(0,40))}));
            const filtros = [...document.querySelectorAll('input[type="text"],input[type="search"]')]
                .filter(i => /filtro|busca|search|mes|ano/i.test(i.id||i.name||''))
                .map(i => ({id: i.id, name: i.name, value: i.value}));

            // FORENSE v2 (25/05/2026): elementos-chave para entender bug INDENIZAÇÃO
            // (a) msgAguarde — modal "Processando..." do PJE-Calc
            const msgAguarde = (() => {
                const m = document.getElementById('formulario:msgAguarde');
                if (!m) return {present: false};
                const s = window.getComputedStyle(m);
                return {present: true, display: s.display, visibility: s.visibility,
                        offsetParent_null: m.offsetParent === null};
            })();
            // (b) Todos os linkOcorrencias da listagem (não-reflexo)
            const allLinkOcorr = [...document.querySelectorAll('a.linkOcorrencias')]
                .filter(a => !a.id.includes(':listaReflexo:'))
                .map(a => {
                    const tr = a.closest('tr');
                    const tds = tr ? [...tr.querySelectorAll('td')].map(t => (t.textContent||'').trim().slice(0,40)) : [];
                    return {
                        id: a.id || '',
                        title: a.title || '',
                        cls: (a.className||'').slice(0,60),
                        href: (a.href||'').slice(0,80),
                        onclick_len: (a.getAttribute('onclick')||'').length,
                        onclick_first_200: (a.getAttribute('onclick')||'').slice(0,200),
                        disabled_attr: a.hasAttribute('disabled'),
                        offset_null: a.offsetParent === null,
                        tr_tds: tds.slice(0,8),
                    };
                });
            // (c) RichFaces queue / AJAX in flight
            const a4jStatus = (() => {
                try {
                    if (typeof A4J !== 'undefined' && A4J.AJAX && A4J.AJAX.QUEUE) {
                        const q = A4J.AJAX.QUEUE;
                        return {has_queue: true, requestList_len: (q.requestList||[]).length};
                    }
                } catch(_) {}
                return {has_queue: false};
            })();
            // (d) Listar todos rich:modalPanel visíveis
            const visibleModals = [...document.querySelectorAll('[id*=":mp_"], div.rich-modalpanel, [class*="modal"]')]
                .filter(el => {
                    if (el.offsetParent === null) return false;
                    const s = window.getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden';
                })
                .map(el => ({id: el.id||'', cls: (el.className||'').slice(0,80),
                             text: (el.textContent||'').trim().replace(/\\s+/g,' ').slice(0,150)}));

            return {
                url: location.href,
                title: document.title,
                body_text_first_2000: (document.body.innerText||'').slice(0, 2000),
                msgAguarde,
                allLinkOcorr,
                a4jStatus,
                visibleModals,
                inputs_total: all_inputs.length,
                valorDevido_inputs: document.querySelectorAll('input[id$=":valorDevido"]').length,
                valorDevido_inputs_partial: document.querySelectorAll('input[id*="valorDevido"]').length,
                valorPago_inputs: document.querySelectorAll('input[id*="valorPago"]').length,
                hidden_inputs_valorDevido: [...document.querySelectorAll('input[id*="valorDevido"]')]
                    .filter(e => e.offsetParent === null).length,
                tables: tables.slice(0, 10),
                msgs: msgs.slice(0, 10),
                selects: selectsAll,
                filtros: filtros,
                inputs_sample: all_inputs.filter(i => i.id.includes('formulario:')).slice(0, 40),
                inputs_with_valor: all_inputs.filter(i => /valor/i.test(i.id||i.name)).slice(0, 30),
                body_html_first_4000: (document.body.innerHTML||'').slice(0, 4000),
            };
        }""")
        json_path = snap_dir / f"{stem}.json"
        json_path.write_text(_json.dumps({
            "sessao": sessao, "verba": verba_nome, "fase": fase,
            "info": info,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        # 2. Screenshot
        try:
            shot_path = snap_dir / f"{stem}.png"
            self._page.screenshot(path=str(shot_path), full_page=True)
        except Exception:
            pass
        self.log(f"    📸 DOM dump salvo: {json_path.name}")

    def _regerar_com_modal_confirmacao(
        self,
        sobrescrever: bool = False,
        timeout_modal_ms: int = 8000,
        timeout_ajax_ms: int = 15000,
        log_prefix: str = "  ",
    ) -> bool:
        """Click Regerar Ocorrências + handle rich:modalPanel "Confirmação".

        ⚠ INVARIANTE PERMANENTE — NÃO REVERTER (CLAUDE.md Invariante 1):
        NUNCA usar `self._page.once("dialog", ...)` para o Regerar — é modal
        rich:modalPanel (HTML overlay), NÃO dialog nativo do browser.
        Sempre localizar botão "Ok" no DOM e clicar.

        Fluxo descoberto via DOM dump forense (25/05/2026):
        1. Click `formulario:regerarOcorrencias` abre `<rich:modalPanel>` com
           título "Confirmação", texto "Deseja gerar novamente as ocorrências
           das verbas e/ou reflexos selecionados?" e botões "Ok" / "Cancelar".
        2. Modal é overlay HTML+CSS — NÃO é dialog do browser. `page.on("dialog")`
           NÃO captura. Bot precisa achar e clicar o botão "Ok" no DOM.
        3. Se modal não for confirmada, fica aberta e BLOQUEIA navegação
           (incluindo cliques em `linkOcorrencias` de outras linhas) —
           causando o sintoma "0 inputs valorDevido em INDENIZAÇÃO POR DANO MORAL".

        Args:
            sobrescrever: se True, pré-seleciona radio `tipoRegeracao:1`
                (Sobrescrever) antes de clicar Regerar. Necessário para
                INDENIZAÇÃO+DESLIGAMENTO+período curto onde ocorrências
                antigas (defaults Expresso) ficam fora do range.

        Returns:
            True se Regerar completou (modal confirmada + AJAX concluído).
            False em qualquer ponto de falha.
        """
        # 0. ⚠ CAUSA RAIZ #76c (WASHINGTON 0000614-68, 19/06/2026 — diag DOM
        # direto): o PJE-Calc EXIGE ≥1 verba SELECIONADA (checkbox) antes do
        # Regerar — senão retorna "Erro. É necessário selecionar pelo menos uma
        # Verba Principal ou Reflexo." e NÃO regenera nada. O bot nunca marcava
        # → TODO Regerar (Manter E Sobrescrever) falhava silenciosamente. Por
        # isso o carimbo "ocorrência alterada" do dano moral NUNCA limpava (o
        # Sobrescrever não rodava). As outras verbas funcionavam por não
        # dependerem do Regerar (nascem corretas do Expresso). Fix: marcar
        # 'selecionarTodos' (todas as verbas principais) antes do Regerar.
        try:
            self._page.evaluate(
                """() => {
                    // selecionarTodos cobre todas as verbas principais
                    let n = 0;
                    const all = document.querySelector("input[type=checkbox][id$=':selecionarTodos']");
                    if (all && !all.checked) {
                        all.click(); n++;
                    }
                    // fallback: marcar cada verbaSelecionada não-reflexo
                    if (n === 0) {
                        const cbs = [...document.querySelectorAll(
                            "input[type=checkbox][id*=':verbaSelecionada']"
                        )].filter(c => !c.id.includes(':listaReflexo:'));
                        for (const c of cbs) if (!c.checked) { c.click(); n++; }
                    }
                    return n;
                }"""
            )
            self._aguardar_ajax(3000)
            self._page.wait_for_timeout(400)
        except Exception:
            pass

        # 1. Pré-selecionar radio Sobrescrever se necessário
        if sobrescrever:
            try:
                _radio_ok = self._page.evaluate(
                    """() => {
                        const r = document.querySelector("input[id='formulario:tipoRegeracao:1']");
                        if (!r) return false;
                        r.checked = true;
                        r.dispatchEvent(new Event('change', {bubbles: true}));
                        r.dispatchEvent(new Event('click', {bubbles: true}));
                        // Também atualizar manterAlteracoes hidden (true=manter, false=sobrescrever)
                        const h = document.querySelector("input[id='formulario:manterAlteracoes']");
                        if (h) h.value = 'false';
                        return r.checked === true;
                    }"""
                )
                if not _radio_ok:
                    self.log(f"{log_prefix}⚠ radio 'Sobrescrever' (tipoRegeracao:1) não marcado — Regerar sairá como MANTER")
            except Exception:
                pass

        # 2. Click Regerar button
        btn_regerar = self._page.locator(
            "input[id$=':regerarOcorrencias'], input[id*=':regerarOcorrencias']"
        )
        if btn_regerar.count() == 0:
            btn_regerar = self._page.locator(
                "input[type='submit'][value='Regerar'], input[type='button'][value='Regerar']"
            )
        if btn_regerar.count() == 0:
            self.log(f"{log_prefix}⚠ Botão Regerar não encontrado na listagem")
            return False
        try:
            btn_regerar.first.click(force=True)
        except Exception as e:
            self.log(f"{log_prefix}⚠ Falha click Regerar: {e}")
            return False

        # 3. Aguardar modal aparecer (botão Ok visível)
        try:
            self._page.wait_for_function(
                """() => {
                    const btns = [...document.querySelectorAll(
                        'input[type=\"button\"], input[type=\"submit\"], button'
                    )];
                    for (const b of btns) {
                        const txt = (b.value || b.textContent || '').trim();
                        if (/^Ok$/i.test(txt) && b.offsetParent !== null) return true;
                    }
                    return false;
                }""",
                timeout=timeout_modal_ms,
            )
        except Exception:
            # Modal pode não aparecer se: (a) lista vazia, (b) já confirmado.
            # Aguardar AJAX caso tenha sido confirmação inline.
            # #80-EG: NUNCA silencioso — no 0000448-36 o Regerar Sobrescrever
            # pós-parâmetros das FÉRIAS "passou" sem regerar e a ocorrência do
            # PA fora do período estreitado travou a liquidação.
            self.log(f"{log_prefix}ℹ modal Confirmação do Regerar não apareceu em "
                     f"{timeout_modal_ms // 1000}s — o Regerar pode NÃO ter rodado")
            self._aguardar_ajax(timeout_ajax_ms)
            return True

        # 4. Click "Ok" dentro da modal
        clicou_ok = self._page.evaluate(
            """() => {
                const btns = [...document.querySelectorAll(
                    'input[type="button"], input[type="submit"], button'
                )];
                for (const b of btns) {
                    if (b.offsetParent === null) continue;
                    const txt = (b.value || b.textContent || '').trim();
                    if (/^Ok$/i.test(txt)) {
                        const onclickStr = b.getAttribute('onclick') || '';
                        if (onclickStr) {
                            try {
                                new Function('event', onclickStr).call(b, new MouseEvent('click',{bubbles:true}));
                                return 'onclick-exec';
                            } catch(_) {}
                        }
                        b.click();
                        return 'click';
                    }
                }
                return null;
            }"""
        )
        if not clicou_ok:
            self.log(f"{log_prefix}⚠ Botão Ok da modal Regerar não encontrado")
            return False

        # 5. Aguardar AJAX + modal fechar
        self._aguardar_ajax(timeout_ajax_ms)
        try:
            self._page.wait_for_function(
                """() => {
                    const btns = [...document.querySelectorAll(
                        'input[type="button"], input[type="submit"], button'
                    )];
                    for (const b of btns) {
                        const txt = (b.value || b.textContent || '').trim();
                        if (/^Ok$/i.test(txt) && b.offsetParent !== null) return false;
                    }
                    return true;
                }""",
                timeout=8000,
            )
        except Exception:
            self.log(f"{log_prefix}⚠ Modal Confirmação ainda visível após Ok — pode ter falhado")
            # Não fail hard — pode ter regenerado mesmo assim
        self._page.wait_for_timeout(1500)
        # #80-BY-18: carimbo p/ a janela de resfriamento do vínculo Manual —
        # o Drools do Regerar (todas as verbas selecionadas, inv48) segura o
        # lock por minutos DEPOIS da resposta A4J (invisível ao networkidle).
        import time as _t18
        self._ts_ultimo_regerar = _t18.time()
        return True

    def _regerar_ocorrencias_verbas(self, sobrescrever: bool = False) -> None:
        """Volta à listagem de Verbas e clica Regerar Ocorrências.

        Botão `formulario:regerarOcorrencias` (a4j:commandButton, only
        `rendered=emModoListagem`). Abre `<rich:modalPanel>` "Confirmação"
        com botões Ok/Cancelar — handler via `_regerar_com_modal_confirmacao`.

        sobrescrever=True (#72, LUCAS 0000610-31): descarta as ocorrências
        antigas e regenera a partir dos parâmetros atuais. Necessário quando há
        verba CALCULADO de PERÍODO-CURTO cuja ocorrência default caiu FORA do
        novo período (ex.: 13º proporcional do ano da rescisão — a ocorrência
        de dezembro do Expresso fica fora de [01/01–25/04]; Manter a preserva e
        a liquidação trava). O Sobrescrever global apagaria o valorDevido
        editado das verbas INFORMADO, MAS isso é restaurado logo depois por
        `_fixar_valordevido_ocorrencias_informadas` (fase_pos_recentes) — por
        isso é seguro aqui.
        """
        try:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(10000)
            self._page.wait_for_timeout(1500)
            ok = self._regerar_com_modal_confirmacao(
                sobrescrever=sobrescrever,
                log_prefix="  ",
            )
            if ok:
                self.log("  ✓ Ocorrências regeradas em todas as verbas")
            else:
                self.log("  ⚠ Regerar disparou mas sem confirmação")
        except Exception as e:
            self.log(f"  ⚠ Falha ao regerar ocorrências: {e}")

    def _lancar_expresso(self, verbas) -> None:
        """Lança verbas via página Expresso.

        Histórico:
        - 12/05/2026 — UMA POR VEZ (padrão Calc Machine), porque batch dava
          NPE em ApresentadorVerbaDeCalculo.carregarBasesParaPrincipal pós-save.
        - 23/05/2026 — voltou a BATCH para cálculos >2 verbas: o padrão
          one-by-one + Fechar+Reabrir entre cada satura a Hibernate session
          após 2 saves (verbasParaCalculo retorna lista vazia). NPE pós-batch
          é tolerável: as verbas FICAM salvas no DB, e Fechar+Reabrir recupera
          estado para fases seguintes.
        - Para 1-2 verbas, mantém one-by-one (sem trade-off de NPE).
        """
        # #5 — acumulador de verbas Expresso que NÃO puderam ser marcadas
        # (página vazia mesmo após F+R, ou alvo ausente da grade). fase_verbas
        # cria essas via Manual (fallback), em vez de perdê-las silenciosamente.
        self._verbas_expresso_falhadas = []
        # #79 (FRANCISCA HE 50%, 19/06/2026): verbas cujo save Expresso auto-gera
        # reflexos (HORAS EXTRAS 50% → RSR/AVISO/FÉRIAS/13º/MULTA477) têm save
        # PESADO que, quando feito na conversa Seam INICIAL (recém-criada na
        # Fase 1), NÃO commita o principal — só os reflexos órfãos (discriminador
        # R, ativo=N) sobram no DB. Comprovado: 1ª verba save sucesso=False +
        # listagem vazia já antes do Fechar; H2 final sem o principal. A 2ª verba
        # (save leve, em conversa REABERTA) persiste — e num teste o RE-SAVE da
        # HE 50% em conversa reaberta retornou sucesso=True.
        #
        # Fix PREVENTIVO (não corretivo): Fechar+Reabrir ANTES do loop Expresso,
        # de modo que mesmo a 1ª verba seja salva em conversa reaberta limpa
        # (igual à 2ª). Evita os reflexos órfãos na origem — um retry pós-falha
        # NÃO os removeria (duplicaria reflexos). Cálculos simples não regridem:
        # o Fechar+Reabrir é idempotente e já usado em todo o fluxo.
        try:
            _ok79 = self._fechar_e_reabrir_calculo("pré-loop Expresso (#79)")
        except Exception as _e79:
            self.log(f"  ⚠ #79 Fechar+Reabrir pré-Expresso: {_e79}")
            _ok79 = False
        if not _ok79:
            # #80-S (MARIA THAYSNARA 0000632-89, 27/06/2026): Reabrir falhou mesmo
            # após 2 retries com delays (#80-S em _fechar_e_reabrir_calculo). NÃO
            # prosseguir com Expresso BATCH — as verbas seriam salvas em conv órfã
            # não associada ao cálculo correto, deixando cálculo ID=X com 0 verbas.
            # Redirecionar todas para Manual fallback (#5) que cria cada verba
            # individualmente (e tem próprio recovery F+R).
            self.log(f"  ⚠ #80-S Reabrir pré-Expresso falhou definitivamente — redirecionando {len(verbas)} verba(s) para Manual (#5)")
            self._verbas_expresso_falhadas = list(verbas)
            return
        if len(verbas) <= 2:
            return self._lancar_expresso_individual(verbas)
        return self._lancar_expresso_batch(verbas)

    def _lancar_expresso_batch(self, verbas) -> None:
        """Versão BATCH: abre Expresso UMA vez, marca TODAS, salva UMA vez."""
        self.log(f"  → Lançamento Expresso BATCH ({len(verbas)} verba(s), single save)")
        from modules.expresso_verbas_canonicas import resolver_verba_expresso

        # Resolver alvos canônicos
        alvos: list[str] = []
        for v in verbas:
            alvo_raw = v.expresso_alvo or ""
            alvo_canonico = resolver_verba_expresso(alvo_raw)
            alvo = (alvo_canonico or alvo_raw).strip().upper()
            alvos.append(alvo)
        self.log(f"  → Alvos: {alvos}")

        # #80-W (REGINALDO 0001876-87, 30/06/2026): este Expresso roda logo após
        # o Fechar+Reabrir pré-loop (#79). Na VM pequena o servidor ainda pode
        # estar processando (Drools/Seam) quando navegamos — o botão
        # lancamentoExpresso (rendered=#{apresentador.emModoListagem}) ainda não
        # renderizou. Gate #80-H antes de navegar evita procurar o botão cedo demais.
        self._aguardar_servidor_ocioso(contexto="pré-Expresso BATCH (#80-W)")

        # Navegar para verba-calculo.jsf
        self._navegar_menu_via_click("li_calculo_verbas")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1000)
        try:
            if "verba-calculo.jsf" not in self._page.url and self._calculo_conversation_id:
                self._page.goto(
                    f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                    f"?conversationId={self._calculo_conversation_id}",
                    wait_until="domcontentloaded", timeout=20000,
                )
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1000)
        except Exception:
            pass

        # #80-W: aguardar o botão lancamentoExpresso ficar VISÍVEL (modo listagem
        # confirmado) ANTES de clicar — re-navegando via sidebar a cada retry
        # (o sidebar click invoca o método que reseta emModoListagem=true).
        # Sem esta espera, o batch procurava o botão cedo demais, não achava, e
        # fazia `return` SILENCIOSO — todas as verbas eram descartadas e a
        # listagem ficava vazia para sempre (REGINALDO: 8 verbas → 0 na listagem).
        def _expresso_visivel() -> bool:
            try:
                return bool(self._page.evaluate(
                    """() => { const el = document.querySelector("[id$='lancamentoExpresso']");
                               return !!(el && el.offsetParent !== null
                                         && getComputedStyle(el).display !== 'none'); }"""
                ))
            except Exception:
                return False

        _btn_ok = False
        for _retry in range(6):
            if _expresso_visivel():
                _btn_ok = True
                break
            self.log(f"    ⏳ #80-W aguardando lancamentoExpresso visível (retry {_retry+1}/6)")
            self._aguardar_servidor_ocioso(contexto="#80-W aguardando botão Expresso")
            self._navegar_menu_via_click("li_calculo_verbas")
            self._aguardar_ajax(5000)
            self._page.wait_for_timeout(1000)
            try:
                if "verba-calculo.jsf" not in self._page.url and self._calculo_conversation_id:
                    self._page.goto(
                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                        f"?conversationId={self._calculo_conversation_id}",
                        wait_until="domcontentloaded", timeout=20000,
                    )
                    self._aguardar_ajax(5000)
                    self._page.wait_for_timeout(800)
            except Exception:
                pass

        # Click Expresso (entrar na grade de checkboxes)
        try:
            if not _btn_ok:
                # última checagem direta antes de desistir
                _expresso_visivel()
            self._clicar("lancamentoExpresso")
        except Exception as e:
            # #80-W: NÃO descartar silenciosamente — rotear TODAS as verbas para
            # o fallback Manual (#5) para que ao menos sejam criadas. Um `return`
            # aqui (comportamento antigo) deixava a listagem vazia e bloqueava a
            # liquidação inteira (cálculo travado em "Confirmado", PJC inválido).
            self.log(f"  ⚠ click lancamentoExpresso falhou: {e} — roteando "
                     f"{len(verbas)} verba(s) para Manual (#80-W)")
            self._verbas_expresso_falhadas = list(verbas)
            return
        self._aguardar_ajax(10000)
        self._page.wait_for_timeout(2000)

        total_cbs = self._page.evaluate(
            """() => document.querySelectorAll('input[type="checkbox"][id$=":selecionada"]').length"""
        )
        self.log(f"    ℹ Página Expresso: {total_cbs} checkboxes")
        if total_cbs == 0:
            self.log(f"  ⚠ Expresso vazio — todas as {len(verbas)} verba(s) "
                     f"irão para fallback Manual (#5)")
            self._verbas_expresso_falhadas = list(verbas)
            return

        # Marcar TODAS as checkboxes alvo de uma vez (sem AJAX entre marks)
        res = self._page.evaluate(
            """(alvos) => {
                const norm = s => (s||'')
                    .normalize('NFC')
                    .replace(/[\\u00A0\\u200B\\u202F\\u2007\\uFEFF]/g, ' ')
                    .replace(/\\s+/g, ' ').trim().toUpperCase();
                const targets = alvos.map(norm);
                const cbs = [...document.querySelectorAll('input[type="checkbox"][id$=":selecionada"]')];
                const candidates = cbs.map(cb => {
                    const td = cb.closest('td');
                    return { cb, normTxt: norm(td ? td.textContent : '') };
                });
                const marcadas = [];
                const naoEncontradas = [];
                const naoEncontradasIdx = [];
                for (let i = 0; i < targets.length; i++) {
                    const tgt = targets[i];
                    let achou = false;
                    // 1. Exact match
                    for (const c of candidates) {
                        if (!c.cb.checked && c.normTxt === tgt) {
                            c.cb.click(); marcadas.push(c.normTxt.slice(0,80)); achou = true; break;
                        }
                    }
                    if (achou) continue;
                    // 2. Tighter match (remove espaços/hífens)
                    const tight = s => s.replace(/[\\s\\-]+/g, '');
                    const tgtTight = tight(tgt);
                    for (const c of candidates) {
                        if (!c.cb.checked && tight(c.normTxt) === tgtTight) {
                            c.cb.click(); marcadas.push(c.normTxt.slice(0,80)); achou = true; break;
                        }
                    }
                    if (!achou) { naoEncontradas.push(tgt); naoEncontradasIdx.push(i); }
                }
                return { marcadas, naoEncontradas, naoEncontradasIdx };
            }""",
            alvos,
        )
        self.log(f"  ✓ Marcadas {len(res.get('marcadas', []))}: {res.get('marcadas', [])}")
        if res.get("naoEncontradas"):
            self.log(f"  ⚠ Não encontradas: {res.get('naoEncontradas')} — fallback Manual (#5)")
            # #5: mapear índices → verbas e acumular para criação Manual
            try:
                _idx = res.get("naoEncontradasIdx") or []
                self._verbas_expresso_falhadas = [
                    verbas[i] for i in _idx if 0 <= i < len(verbas)
                ]
            except Exception:
                pass

        # Salvar UMA vez para todas
        try:
            self._clicar("salvar")
            # #80-R: Drools gera reflexos pra cada verba Expresso E processa
            # ocorrências de cartão pesado (130+ overrides × 61 meses) — pode
            # levar >60s na VM pequena. 30s era insuficiente → bot avançava com
            # servidor ainda computando → LockTimeout em toda a fase de verbas.
            self._aguardar_ajax(120000)
            self._aguardar_operacao_sucesso(timeout_ms=30000, bloqueante=False)
        except Exception as e:
            self.log(f"  ⚠ Batch save falhou: {e}")

        # Capturar nova conv pós-batch
        self._capturar_conversation_id()
        self.log(f"  ✓ Batch save concluído — conv={self._calculo_conversation_id}")

        # NÃO chamar Fechar+Reabrir aqui — o código de fase_verbas (linha
        # 2250) já faz pós-Expresso. Duplicar quebra o estado Seam (segunda
        # tentativa não acha li_operacoes_fechar no sidebar do calc aberto
        # via Recentes, e tudo desmorona pra frente). Deixar o caller decidir.

    def _lancar_expresso_passada_extra(self, v) -> bool:
        """#80-BY-12 (regra do usuário, 23/07/2026): duplicata de alvo canônico
        NÃO vai ao Manual — o PJE-Calc ACEITA marcar o mesmo canônico de novo e
        criar uma 2ª verba (diferencia-se depois pelo rename do adaptado). CNJ
        vem pré-populado e os parâmetros são ajustados via Expresso adaptado —
        sem a fragilidade do form Manual (CNJ obrigatório, NPEs).

        Passada extra: abre o Expresso, marca o canônico, salva, e confirma
        pelo AUMENTO da contagem de linhas do alvo na listagem."""
        from modules.expresso_verbas_canonicas import resolver_verba_expresso
        alvo_raw = v.expresso_alvo or ""
        alvo = (resolver_verba_expresso(alvo_raw) or alvo_raw).strip().upper()
        if not alvo:
            return False
        self.log(f"  ↪ #80-BY-12 passada extra Expresso p/ duplicata "
                 f"'{v.nome_pjecalc}' (alvo: {alvo})")

        def _contar_linhas_alvo() -> int:
            try:
                return int(self._page.evaluate(
                    """(alvo) => {
                        const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')
                            .toUpperCase().replace(/\\s+/g,' ').trim();
                        const a = norm(alvo);
                        let n = 0;
                        for (const link of document.querySelectorAll('a.linkParametrizar')) {
                            if (!link.id || link.id.includes(':listaReflexo:')) continue;
                            const tr = link.closest('tr');
                            if (!tr) continue;
                            for (const td of tr.querySelectorAll('td')) {
                                const t = norm(td.textContent.replace(/Exibir|Ocultar/gi,''));
                                if (t === a) { n++; break; }
                            }
                        }
                        return n;
                    }""",
                    alvo,
                ) or 0)
            except Exception:
                return 0

        self._aguardar_servidor_ocioso(contexto=f"#80-BY-12 pré-passada extra {alvo}")
        self._navegar_menu_via_click("li_calculo_verbas")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(1000)
        n_antes = _contar_linhas_alvo()
        try:
            self._clicar("lancamentoExpresso")
        except Exception as e:
            self.log(f"    ⚠ #80-BY-12 lancamentoExpresso: {e}")
            return False
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1500)
        marcado = self._page.evaluate(
            """(alvo) => {
                const norm = s => (s||'').normalize('NFC')
                    .replace(/[\\u00A0\\u200B\\u202F\\u2007\\uFEFF]/g, ' ')
                    .replace(/\\s+/g, ' ').trim().toUpperCase();
                const a = norm(alvo);
                for (const cb of document.querySelectorAll('input[type="checkbox"][id$=":selecionada"]')) {
                    const td = cb.closest('td');
                    if (td && norm(td.textContent) === a && !cb.checked) {
                        cb.click();
                        return true;
                    }
                }
                return false;
            }""",
            alvo,
        )
        if not marcado:
            self.log(f"    ⚠ #80-BY-12 checkbox '{alvo}' não marcável na grade")
            try:
                self._clicar("cancelar")
            except Exception:
                pass
            return False
        try:
            self._clicar("salvar")
            self._aguardar_ajax(60000)
            self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
        except Exception as e:
            self.log(f"    ⚠ #80-BY-12 save da passada extra: {e}")
        self._capturar_conversation_id()
        self._aguardar_servidor_ocioso(contexto=f"#80-BY-12 pós-save {alvo}")
        self._navegar_menu_via_click("li_calculo_verbas")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(1000)
        n_depois = _contar_linhas_alvo()
        ok = n_depois > n_antes
        self.log(f"    {'✓' if ok else '⚠'} #80-BY-12 linhas de '{alvo}': "
                 f"{n_antes} → {n_depois} ({'criada' if ok else 'NÃO criada'})")
        return ok

    def _lancar_expresso_individual(self, verbas) -> None:
        """Versão UMA POR VEZ (1-2 verbas — sem trade-off de NPE)."""
        self.log(f"  → Lançamento Expresso ({len(verbas)} verba(s), uma por vez)")

        # Resolver expresso_alvo de cada verba contra a lista canônica das 54
        # (módulo expresso_verbas_canonicas). Garante que nomes com trailing
        # spaces ou variações sutis do DB sejam encontrados.
        from modules.expresso_verbas_canonicas import resolver_verba_expresso

        for idx, v in enumerate(verbas):
            alvo_raw = v.expresso_alvo or ""
            # Resolver contra catálogo canônico (trata NBSP, trailing space, etc)
            alvo_canonico = resolver_verba_expresso(alvo_raw)
            if alvo_canonico:
                # Usar nome RAW canônico (com trailing space se houver) para match
                alvo = alvo_canonico.strip().upper()
                if alvo_canonico != alvo_raw:
                    self.log(f"  ℹ Expresso resolvido: '{alvo_raw}' → '{alvo_canonico.rstrip()}' (canônico)")
            else:
                alvo = alvo_raw.strip().upper()
                self.log(f"  ⚠ Verba '{alvo_raw}' não está nas 54 Expresso canônicas — tentando match aproximado")
            self.log(f"  → [{idx+1}/{len(verbas)}] Procurando e selecionando '{alvo}'...")

            # Garantir que estamos na listagem de verbas (li_calculo_verbas).
            # ⚠ CRÍTICO (22/05/2026): após salvar uma verba, apresentadorVerba pode
            # ficar em modo ALTERACAO/CONSULTA. O botão lancamentoExpresso tem
            # rendered="#{apresentador.emModoListagem}" — quando NÃO em listagem,
            # botão não renderiza e Expresso vem com 0 checkboxes (causa raiz
            # do bug Scarlette). Solução: SEMPRE navegar via sidebar (que invoca
            # o método correto para resetar emModoListagem=true) e aguardar
            # visibilidade real do botão antes de clicar.
            self._navegar_menu_via_click("li_calculo_verbas")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)

            # ⚠ CRÍTICO (23/05/2026): após Recentes reabertura, o sidebar click
            # às vezes NÃO transiciona para verba-calculo.jsf — fica em
            # calculo.jsf (Dados/Parâmetros). Forçar URL goto como fallback se
            # ainda não estamos na página correta. Sem isso, lancamentoExpresso
            # não é encontrado em iterações pós-Recentes (2/11+).
            try:
                _url_atual = self._page.url
                if "verba-calculo.jsf" not in _url_atual and self._calculo_conversation_id:
                    self.log(
                        f"  ℹ URL pós-click sidebar não é verba-calculo.jsf "
                        f"({_url_atual[-60:]}) — forçando URL goto"
                    )
                    self._page.goto(
                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                        f"?conversationId={self._calculo_conversation_id}",
                        wait_until="domcontentloaded",
                        timeout=20000,
                    )
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1000)
            except Exception as _e:
                self.log(f"  ⚠ Fallback URL goto verba-calculo.jsf: {_e}")

            def _verificar_modo_listagem() -> dict:
                """Inspeciona se o bean está em modo listagem (botão lancamentoExpresso
                realmente renderizado E visível, não fantasma)."""
                return self._page.evaluate(
                    """() => {
                        const el = document.querySelector("[id$='lancamentoExpresso']");
                        if (!el) return {existe: false, visivel: false, modo_listagem: false};
                        // rendered=false produz elemento ausente ou display:none
                        const visivel = !!(el.offsetParent) && getComputedStyle(el).display !== 'none';
                        return {existe: true, visivel: visivel, modo_listagem: visivel};
                    }"""
                )

            # Aguardar até modo listagem confirmado (timeout 10s, 5 retries)
            for _retry in range(5):
                _diag = _verificar_modo_listagem()
                if _diag.get("modo_listagem"):
                    break
                self.log(
                    f"    ⏳ Aguardando emModoListagem=true "
                    f"(lancamentoExpresso existe={_diag.get('existe')} "
                    f"visivel={_diag.get('visivel')})"
                )
                # Forçar sidebar click novamente — invoca método que reseta modo
                self._navegar_menu_via_click("li_calculo_verbas")
                self._aguardar_ajax(3000)
                self._page.wait_for_timeout(800)
            else:
                self.log(
                    f"    ⚠ apresentadorVerba não voltou para modo listagem em 5 tentativas "
                    f"— prosseguindo (lancamentoExpresso pode estar fantasma no DOM)"
                )

            # CRÍTICO (21/05/2026): após salvar várias verbas Expresso, o estado
            # Seam degenera e a página Expresso retorna 0 checkboxes (lista vazia).
            # Detectar isso e fazer Fechar+Reabrir antes de re-tentar.
            def _entrar_expresso_com_retry() -> int:
                """Entra na página Expresso e retorna count de checkboxes."""
                self._clicar("lancamentoExpresso")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                try:
                    return self._page.evaluate(
                        """() => document.querySelectorAll('input[type="checkbox"][id$=":selecionada"]').length"""
                    )
                except Exception:
                    return 0

            total_cbs = _entrar_expresso_com_retry()
            if total_cbs == 0:
                self.log(f"    ⚠ Página Expresso vazia (0 checkboxes) — Fechar+Reabrir + retry")
                self._fechar_e_reabrir_calculo(f"pré-Expresso retry {idx+1}/{len(verbas)}")
                # Pós-Fechar+Reabrir: sidebar click + URL fallback + aguardar modo listagem
                self._navegar_menu_via_click("li_calculo_verbas")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                # URL fallback: igual ao da entrada do loop — pós-Recentes
                # sidebar click às vezes não leva para verba-calculo.jsf
                try:
                    if "verba-calculo.jsf" not in self._page.url and self._calculo_conversation_id:
                        self.log(
                            "    ℹ URL pós-click sidebar (retry) não é verba-calculo.jsf "
                            "— forçando URL goto"
                        )
                        self._page.goto(
                            f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                            f"?conversationId={self._calculo_conversation_id}",
                            wait_until="domcontentloaded",
                            timeout=20000,
                        )
                        self._aguardar_ajax(8000)
                        self._page.wait_for_timeout(1000)
                except Exception as _e:
                    self.log(f"    ⚠ Fallback URL goto verba-calculo.jsf (retry): {_e}")
                for _r in range(3):
                    if _verificar_modo_listagem().get("modo_listagem"):
                        break
                    self._navegar_menu_via_click("li_calculo_verbas")
                    self._aguardar_ajax(3000)
                total_cbs = _entrar_expresso_com_retry()
            self.log(f"    ℹ Página Expresso: {total_cbs} checkboxes disponíveis")

            # Marcar checkbox da verba alvo
            # CRÍTICO (21/05/2026): DB tem MULTA 477 e outras verbas com
            # espaços trailing ou caracteres invisíveis (NBSP, ZWS) que quebram
            # match exato. norm agora trata: NFC unicode + NBSP/ZWS/NNBSP→space
            # + collapse whitespace + trim + uppercase.
            res = self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'')
                        .normalize('NFC')
                        .replace(/[\\u00A0\\u200B\\u202F\\u2007\\uFEFF]/g, ' ')
                        .replace(/\\s+/g, ' ')
                        .trim()
                        .toUpperCase();
                    const alvoN = norm(alvo);
                    const cbs = [...document.querySelectorAll('input[type="checkbox"][id$=":selecionada"]')];
                    const candidatos = cbs.map(cb => {
                        const td = cb.closest('td');
                        return { cb, txt: td ? td.textContent : '', norm: norm(td ? td.textContent : '') };
                    });
                    // 1. Match exato
                    for (const c of candidatos) {
                        if (c.norm === alvoN) { c.cb.click(); return {ok: true, via: 'exact', txt: c.norm.slice(0,80)}; }
                    }
                    // 2. Match igualdade após remover múltiplos espaços E hífens
                    const tighter = s => s.replace(/[\\s\\-]+/g, '');
                    for (const c of candidatos) {
                        if (tighter(c.norm) === tighter(alvoN)) { c.cb.click(); return {ok: true, via: 'tighter', txt: c.norm.slice(0,80)}; }
                    }
                    // 3. Match parcial: alvo CONTÉM ou está CONTIDO (último recurso)
                    for (const c of candidatos) {
                        if (c.norm && (c.norm.includes(alvoN) || alvoN.includes(c.norm))) {
                            c.cb.click(); return {ok: true, via: 'partial', txt: c.norm.slice(0,80)};
                        }
                    }
                    // Falha → retornar diagnóstico
                    return {ok: false, total: cbs.length, amostra: candidatos.slice(0,10).map(c => c.norm.slice(0,80))};
                }""",
                alvo,
            )
            marcou = res.get('ok') if isinstance(res, dict) else False
            if marcou:
                via = res.get('via', '?')
                txt = res.get('txt', '')
                self.log(f"    ✓ Verba Expresso marcada via '{via}': '{txt}'")
            else:
                amostra = res.get('amostra', []) if isinstance(res, dict) else []
                total = res.get('total', '?') if isinstance(res, dict) else '?'
                self.log(f"    ⚠ Verba Expresso não encontrada: '{alvo}' (total checkboxes: {total})")
                self.log(f"       Amostra dos primeiros 10 checkboxes do Expresso:")
                for nome in amostra:
                    self.log(f"         • '{nome}'")
                # #5: acumular para fallback Manual em vez de perder a verba
                self.log(f"    ↪ '{v.nome_pjecalc}' → fallback Manual (#5)")
                if not hasattr(self, "_verbas_expresso_falhadas"):
                    self._verbas_expresso_falhadas = []
                self._verbas_expresso_falhadas.append(v)
                # Voltar à listagem para próxima iteração
                try:
                    cancelar = self._page.locator("input[id$=':cancelar']")
                    if cancelar.count() > 0 and cancelar.first.is_visible():
                        cancelar.first.click(force=True)
                        self._aguardar_ajax(3000)
                except Exception:
                    pass
                continue

            # ── SAVE POR VERBA (corrigido 14/05/2026) ─────────────────────
            # Bug anterior: este bloco estava FORA do for, o que fazia o bot
            # marcar checkbox da verba N, voltar à listagem, re-entrar no Expresso
            # (zerando a marcação), marcar verba N+1, ... e só salvar a última.
            # Resultado: 7 das 8 verbas se perdiam.
            #
            # Comportamento correto (docstring do método + Calc Machine): marcar
            # uma checkbox, salvar imediatamente, voltar à listagem, retornar ao
            # Expresso para a próxima.
            _conv_pre_expresso = self._calculo_conversation_id
            try:
                self._clicar("salvar")
                self._aguardar_ajax(15000)
                sucesso = self._aguardar_operacao_sucesso(
                    timeout_ms=15000, bloqueante=False
                )
                self.log(
                    f"  ✓ Expresso salvo [{idx+1}/{len(verbas)}: {alvo}] sucesso={sucesso}"
                )
            except Exception as e:
                self.log(
                    f"  ⚠ Expresso save [{idx+1}/{len(verbas)}: {alvo}] falhou: {e}"
                )

            # CRITICO: re-capturar conversationId — Seam emite NOVO conv após
            # Expresso save. Sem isso, URL navs subsequentes vão para conv
            # expirada -> NPE/empty pages em todas as fases seguintes.
            mudou = self._capturar_conversation_id()
            try:
                _url_pos = self._page.url
                self.log(f"    ℹ URL pós-save [{idx+1}/{len(verbas)}]: {_url_pos[-80:]}")
            except Exception:
                pass

            # Guardar conv pré-Expresso como fallback se nova conv tiver NPE
            if mudou and _conv_pre_expresso:
                self._conv_pre_expresso = _conv_pre_expresso
            else:
                self._conv_pre_expresso = None

            # ⚠ CRÍTICO (22/05/2026) — OPÇÃO F: Goto verba-calculo.jsf após save,
            # depois Fechar+Reabrir, para reset Seam EPC + commit DB.
            #
            # Sem isso, a partir do 2º save o sidebar não tem
            # li_calculo_verbas (apresentador.emModoListagem=false) e o bot
            # falha em todas as iterações seguintes.
            #
            # Sequência: (1) goto verba-calculo.jsf?conversationId={new}
            # (página com sidebar completo); (2) _fechar_e_reabrir_calculo
            # (Fechar @End + commit DB + Reabrir via Recentes em conv fresh).
            #
            # NÃO fazer na ÚLTIMA verba — loop pós-Expresso já faz F+R.
            if idx < len(verbas) - 1 and self._calculo_conversation_id:
                try:
                    url_verba_listagem = (
                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                        f"?conversationId={self._calculo_conversation_id}"
                    )
                    self._page.goto(
                        url_verba_listagem,
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                    self._aguardar_ajax(10000)
                    self._page.wait_for_timeout(1000)
                except Exception as e:
                    self.log(f"  ⚠ Goto verba-calculo.jsf falhou: {e}")
                self._fechar_e_reabrir_calculo(
                    f"pós Expresso save [{idx+1}/{len(verbas)}: {alvo}]"
                )

    def _silenciar_dialog_confirma_valor(self) -> None:
        """Sobrescreve `checarValor` para evitar o jConfirm modal de mudança de valor.

        CRÍTICO (descoberto 18/05/2026 sessão cecf7937 inspecionando
        verba-calculo.xhtml linhas 1463-1474):

            function checarValor() {
                if (operacao != 'ALTERACAO') return true;
                valor = $('formulario:valor:0').checked ? 'CALCULADO' : 'INFORMADO';
                if (valor == valorAnterior) return true;
                return confirma('#{mensagens.MSG0025}', $('formulario:salvar'));
            }

        Quando estamos em modo ALTERACAO e mudamos `valor` (CALCULADO ↔
        INFORMADO), o onclick do botão Salvar dispara `confirma()` que
        renderiza um modal jQuery (jConfirm) pedindo confirmação. O bot
        não responde ao modal → save fica bloqueado, retornando false →
        cascata de falhas (próximas verbas perdem listagem, Fase 5b
        também perde HE 50%).

        Solução: sobrescrever `window.checarValor` para sempre retornar
        true. O save procede direto sem modal, e como o usuário JÁ
        explicitamente configurou valor=INFORMADO no JSON, não há razão
        legítima para pedir confirmação no bot.
        """
        try:
            _st = self._page.evaluate(
                """() => {
                    try { window.checarValor = function() { return true; }; } catch(_) {}
                    // Belt-and-suspenders: também marca como "já confirmado"
                    try {
                        if (typeof window.lista === 'undefined') { window.lista = []; }
                        if (window.lista.indexOf('formulario:salvar') === -1) {
                            window.lista.push('formulario:salvar');
                        }
                    } catch(_) {}
                    // #80-CQ: devolver o estado p/ o caller VERIFICAR. O
                    // re-render A4J do painel de fórmula (radio `valor`)
                    // re-executa o <script> do xhtml e pode REDEFINIR
                    // checarValor, desfazendo a sobrescrita em silêncio.
                    try {
                        return {
                            neutralizado: (typeof window.checarValor === 'function'
                                           && window.checarValor() === true),
                            fonte: (window.checarValor || '').toString().slice(0, 80)
                        };
                    } catch(e) { return {neutralizado: false, fonte: 'erro: ' + e}; }
                }"""
            )
            if isinstance(_st, dict) and not _st.get("neutralizado"):
                self.log(
                    f"    ⚠ #80-CQ checarValor NÃO neutralizado ({_st.get('fonte')!r}) — "
                    f"o modal de confirmação vai bloquear o save silenciosamente"
                )
        except Exception:
            pass

    def _preencher_valor_informado_devido(self, valor_brl: float) -> None:
        """Preenche o input 'Devido' do bloco INFORMADO.

        ID real DOM (confirmado em verba-calculo.xhtml linha 442):
            formulario:valorInformadoDoDevido

        O sufixo `valorDevido` aparece em código legado mas NÃO existe no
        DOM. Para evitar 8s de espera + fallback ruidoso, vamos direto no
        nome correto e — se faltar — caímos para o legado.
        """
        # Aguardar o campo aparecer (re-render JSF pós-radio valor=INFORMADO)
        try:
            self._page.wait_for_selector(
                "input[id$=':valorInformadoDoDevido']",
                state="visible",
                timeout=8000,
            )
        except Exception:
            self.log(f"    ⚠ Campo valorInformadoDoDevido não apareceu em 8s — tentando fallback")
        preenchido = False
        for sufixo in ("valorInformadoDoDevido", "valorDevido"):
            try:
                if self._page.locator(f"[id$=':{sufixo}']").count() > 0:
                    self._preencher(sufixo, _fmt_br(valor_brl), obrigatorio=False)
                    preenchido = True
                    self.log(f"    ✓ valor_informado_brl = {valor_brl} (via {sufixo})")
                    break
            except Exception:
                continue
        if not preenchido:
            self.log(f"    ⚠ Falha preencher valor_informado_brl={valor_brl}")

    def _configurar_quantidade_radio(self, q_tipo: str, q, v=None) -> None:
        """Configura o bloco Quantidade (radio + sub-campos) na verba-calculo.

        Decisões baseadas em pjecalc-fields-catalog.json:
          • radios DOM: INFORMADA, IMPORTADA_DO_CALENDARIO, IMPORTADA_DO_CARTAO
          • APURADA, AVOS são valores INTERNOS do bean (não há radio
            user-clickable) — usados para 13º/Férias/SaldoSalário onde o
            sistema computa automaticamente. Pulamos silenciosamente.
          • Para IMPORTADA_DO_CARTAO: além do radio, é necessário
            selecionar o cartão de ponto disponível no dropdown
            `tipoImportadadoDoCartaoDePontoQuantidade` e clicar
            `incluirCartaoDePontoQuantidade` para vincular.
        """
        if q_tipo in ("APURADA", "AVOS"):
            self.log(f"    ⊙ quantidade.tipo={q_tipo} (valor interno do bean — sem radio no DOM, pulando)")
            return
        # Esperar o painel de quantidade aparecer (a4j:region rendered=
        # isValorDevidoCalculado). Sem esse wait, racing AJAX falha o click.
        try:
            self._page.wait_for_selector(
                "input[type='radio'][id*='tipoDaQuantidade']",
                state="attached",
                timeout=8000,
            )
        except Exception:
            self.log(f"    ⚠ Radio tipoDaQuantidade não apareceu em 8s — pulando")
            return
        # Verificar se a OPÇÃO específica existe no DOM antes de tentar marcar.
        # Após reordenação 18/05/2026, Cartão de Ponto + Apuração rodam ANTES
        # de Verbas, então IMPORTADA_DO_CARTAO deve estar disponível. Se ainda
        # não estiver, é porque o cartão não foi apurado (erro na Fase 4).
        opcao_existe = self._page.locator(
            f"input[type='radio'][id*='tipoDaQuantidade'][value='{q_tipo}']"
        ).count() > 0
        if not opcao_existe:
            self.log(
                f"    ⚠ Opção tipoDaQuantidade={q_tipo} não disponível para '{getattr(v, 'nome_pjecalc', '?')}' "
                f"(provável: Cartão de Ponto não apurado na Fase 4)"
            )
            return
        # ⚠ CRÍTICO (GEOVANA 0000627-04, 27/06/2026): o radio tipoDaQuantidade
        # tem onchange=A4J.AJAX.Submit que renderiza CONDICIONALMENTE o campo
        # `valorInformadoDaQuantidade`. Dois problemas no native click:
        #  (a) quando INFORMADA já é o default (checked), o native click dá
        #      TIMEOUT (5s+30s) e a verba é pulada;
        #  (b) o onchange só dispara em interação real — sem ele, o A4J não roda
        #      e o campo de valor nunca renderiza ("não existe — pulando").
        # Resultado: HORAS EXTRAS 50% / ADICIONAL NOTURNO / INTERVALO saíam com
        # quantidade=0 → liquidavam R$0 (todo o capítulo Duração do Trabalho).
        # Fix: setar checked + disparar 'change' via JS (idempotente, dispara o
        # A4J de verdade) em vez de native click.
        try:
            _ok_radio = self._page.evaluate(
                """(tipo) => {
                    const r = document.querySelector(
                        "input[type=radio][id*='tipoDaQuantidade'][value='"+tipo+"']"
                    );
                    if (!r) return false;
                    r.checked = true;
                    r.dispatchEvent(new Event('change', {bubbles: true}));
                    return true;
                }""",
                q_tipo,
            )
            if not _ok_radio:
                self.log(f"    ⚠ radio tipoDaQuantidade={q_tipo} ausente — pulando")
                return
        except Exception as e:
            self.log(f"    ⚠ Falha disparar tipoDaQuantidade={q_tipo}: {e}")
            return
        self._aguardar_ajax(5000)
        self._page.wait_for_timeout(600)
        self.log(f"    ✓ quantidade.tipo = {q_tipo}")
        # Sub-blocos por tipo
        try:
            if q_tipo == "INFORMADA" and getattr(q, "valor", None) is not None:
                # Esperar o campo de valor RENDERIZAR (A4J condicional pós-radio).
                # Sem este wait o _preencher rodava antes do re-render → "não
                # existe — pulando" → quantidade 0.
                try:
                    self._page.wait_for_selector(
                        "input[id$=':valorInformadoDaQuantidade']",
                        state="visible", timeout=10000,
                    )
                except Exception:
                    self.log("    ⚠ valorInformadoDaQuantidade não renderizou em 10s — tentando assim mesmo")
                self._preencher(
                    "valorInformadoDaQuantidade",
                    _fmt_br(q.valor),
                    obrigatorio=False,
                )
                # Verificação: re-ler o campo p/ confirmar que o valor persistiu
                try:
                    _lido = self._page.evaluate(
                        """() => { const e=document.querySelector("input[id$=':valorInformadoDaQuantidade']"); return e ? e.value : null; }"""
                    )
                    self.log(f"    ✓ quantidade INFORMADA = {_fmt_br(q.valor)} (campo lê: {_lido})")
                except Exception:
                    pass
                if getattr(q, "proporcionalizar", False):
                    self._marcar_checkbox("aplicarProporcionalidadeAQuantidade", True)
            elif q_tipo == "IMPORTADA_DO_CALENDARIO":
                tipo_cal = getattr(q, "tipo_importada_calendario", None)
                if tipo_cal:
                    self._selecionar(
                        "tipoImportadaCalendario",
                        tipo_cal.value if hasattr(tipo_cal, "value") else str(tipo_cal),
                        obrigatorio=False,
                    )
            elif q_tipo == "IMPORTADA_DO_CARTAO":
                # Selecionar coluna do cartão (Hs EXT para HE) + clicar Incluir.
                # Sem este passo, a verba fica com `tipoDaQuantidade=IMPORTADA_DO_CARTAO`
                # mas sem nenhuma coluna vinculada → liquidação ignora as
                # horas apuradas no cartão (HE não soma nada).
                tipo_cp = getattr(q, "tipo_cartao_ponto", None)
                nome_v = getattr(self, "_verba_atual_nome", None)
                self._vincular_cartao_ponto_quantidade(tipo_cp, nome_verba=nome_v)
        except Exception as e:
            self.log(f"    ⚠ Falha sub-bloco quantidade: {e}")

    def _vincular_cartao_ponto_quantidade(self, tipo_cartao_ponto=None, nome_verba: str | None = None) -> None:
        """Após marcar tipoDaQuantidade=IMPORTADA_DO_CARTAO, seleciona a
        COLUNA do cartão no dropdown e clica Incluir.

        Pós-apuração do Cartão de Ponto, o dropdown lista as colunas
        apuradas (Hs EXT, Hs Trabalhadas, Hs Intrajornada, Dias Trabalhados).

        Heurística de seleção baseada em `nome_verba`:
          - HORAS EXTRAS / HE → "Hs EXT"
          - INTERVALO INTRAJORNADA → "Hs Intrajornada"
          - ADICIONAL NOTURNO → "Hs EXT" (caso sem coluna específica)
          - Default → primeira opção não-placeholder

        DOM (verba-calculo.xhtml linhas 1057-1075):
          • dropdown: formulario:...:tipoImportadadoDoCartaoDePontoQuantidade
          • botão:   formulario:...:incluirCartaoDePontoQuantidade
        """
        try:
            self._page.wait_for_selector(
                "select[id$=':tipoImportadadoDoCartaoDePontoQuantidade']",
                state="visible",
                timeout=6000,
            )
        except Exception:
            self.log(f"    ⚠ Dropdown cartão de ponto (Quantidade) não apareceu — IMPORTADA_DO_CARTAO sem vínculo")
            return
        # Heurística — qual coluna corresponde à verba
        import re as _re_eg
        preferir = None
        if nome_verba:
            n = nome_verba.upper()
            if "INTRAJORNADA" in n:
                preferir = "Intrajornada"
            elif "INTERJORNADA" in n:
                # #80-DK: INTERVALO INTERJORNADAS tem coluna própria
                # ("Hs Interjornadas"); antes caía em "Intrajornada".
                preferir = "Interjornada"
            elif _re_eg.search(r"100\s*%|DOMINGO|FERIADO|REPOUSO|\bDSR\b", n):
                # #80-EG (0000448-36): HE de DOMINGO/FERIADO com descanso
                # separado tem coluna própria "Hs Ext Diárias em Repousos";
                # "Hs EXT" fica só com as extras dos dias úteis (zero numa
                # programação de 8h) → HE 100% liquidava R$ 0.
                preferir = "em Repousos"
            elif "HORAS EXTRAS" in n or " HE " in f" {n} " or n.startswith("HE "):
                preferir = "Hs EXT"
            elif "INTERVALO" in n:
                preferir = "Intrajornada"
        sel = self._page.locator("select[id$=':tipoImportadadoDoCartaoDePontoQuantidade']").first
        sel_label = None
        try:
            if tipo_cartao_ponto:
                val = tipo_cartao_ponto.value if hasattr(tipo_cartao_ponto, "value") else str(tipo_cartao_ponto)
                try:
                    sel.select_option(value=val)
                    self.log(f"    ✓ cartão de ponto (Quantidade) = {val}")
                except Exception:
                    # #80-EG: a prévia declara a COLUNA pela LABEL (o value do
                    # <s:selectItems> é id de entidade). Preferir a declarada;
                    # heurística só se ela não existir no dropdown.
                    sel_label = self._selecionar_primeira_opcao_cartao(sel, preferir_label=val)
                    if not sel_label or self._norm_ascii(val) not in self._norm_ascii(sel_label):
                        self.log(f"    ⚠ coluna declarada na prévia '{val}' não existe no dropdown — "
                                 f"usando heurística '{preferir}'")
                        sel_label = self._selecionar_primeira_opcao_cartao(sel, preferir_label=preferir)
            else:
                sel_label = self._selecionar_primeira_opcao_cartao(sel, preferir_label=preferir)
        except Exception as e:
            self.log(f"    ⚠ Falha selecionar cartão (Quantidade): {e}")
            return
        # ⚠ Disparar change explícito no select (alguns a4j:support só populam o
        # campo dependente ao evento change real).
        try:
            self._page.evaluate(
                """() => {
                    const s = document.querySelector("select[id$=':tipoImportadadoDoCartaoDePontoQuantidade']");
                    if (s) s.dispatchEvent(new Event('change', {bubbles: true}));
                }"""
            )
            self._aguardar_ajax(1500)
        except Exception:
            pass
        # ⚠ CRÍTICO (#80-A, 0000715-08): o botão "Incluir" adiciona a coluna do
        # cartão ao bean (mini-crud A4J). onclick-exec (`new Function`) NÃO
        # dispara A4J.AJAX de forma confiável em headless Firefox + JSF 1.2
        # (mesma causa documentada de linkOcorrencias/linkParametrizar) → a
        # coluna nunca é incluída → o save persiste IMPORTADA_DO_CARTAO com
        # tipoImportadadoDoCartaoDePonto=null → quantidade=0 (HE 50% liquida R$0).
        # Fix: NATIVE Playwright click (dispara evento real do browser), com
        # onclick-exec só como fallback. + verificação de que a coluna entrou.
        def _label_presente() -> bool:
            if not sel_label:
                return False
            try:
                return self._page.evaluate(
                    """(lbl) => {
                        // após Incluir, a coluna aparece numa listagem (rich:dataTable)
                        // dentro do painel de Quantidade; varrer linhas de tabela.
                        const alvo = (lbl||'').trim().toLowerCase();
                        for (const td of document.querySelectorAll('td')) {
                            const t = (td.textContent||'').trim().toLowerCase();
                            if (t === alvo) {
                                // confirmar que NÃO é a option do select (que tem o mesmo texto)
                                if (!td.closest('select')) return true;
                            }
                        }
                        return false;
                    }""",
                    sel_label,
                )
            except Exception:
                return False

        incluido_ok = False
        for _tent in range(3):
            try:
                loc = self._page.locator(
                    "a[id$=':incluirCartaoDePontoQuantidade'], "
                    "input[id$=':incluirCartaoDePontoQuantidade']"
                ).first
                if loc.count() == 0:
                    self.log("    ⚠ Botão incluirCartaoDePontoQuantidade não encontrado")
                    break
                loc.click(force=True)  # NATIVE — dispara A4J de verdade
                self._aguardar_ajax(4000)
                self._page.wait_for_timeout(600)
                self.log(f"    ✓ click incluirCartaoDePontoQuantidade (native, tent {_tent+1})")
            except Exception as e:
                self.log(f"    ⚠ native click Incluir falhou (tent {_tent+1}): {e}")
            # Verificar persistência da coluna na listagem do painel
            if _label_presente():
                self.log(f"    ✓ coluna '{sel_label}' CONFIRMADA na listagem de quantidade")
                incluido_ok = True
                break
            # Re-selecionar a coluna (o Incluir/AJAX pode ter resetado o select) e retry
            if _tent < 2:
                self.log(f"    ⟳ coluna ainda não confirmada — re-selecionando + retry")
                try:
                    self._selecionar_primeira_opcao_cartao(sel, preferir_label=preferir)
                    self._page.evaluate(
                        """() => { const s=document.querySelector("select[id$=':tipoImportadadoDoCartaoDePontoQuantidade']"); if(s) s.dispatchEvent(new Event('change',{bubbles:true})); }"""
                    )
                    self._aguardar_ajax(1500)
                except Exception:
                    pass
        if not incluido_ok and sel_label is None:
            # sel_label desconhecido (caminho tipo_cartao_ponto direto) — não dá
            # p/ verificar; assumir que o native click bastou.
            self.log("    ℹ coluna incluída (sem label p/ verificar)")
        elif not incluido_ok:
            self.log(f"    🛑 #80-A coluna '{sel_label}' NÃO confirmada após 3 tentativas — quantidade pode sair 0")

    def _vincular_cartao_ponto_divisor(self, tipo_cartao_ponto=None, nome_verba: str | None = None) -> None:
        """#80-DK — após marcar tipoDeDivisor=IMPORTADA_DO_CARTAO, seleciona a
        COLUNA do cartão no dropdown do DIVISOR, clica "Incluir" e VERIFICA
        que a coluna entrou na listagem (ground truth do bean).

        DOM (verba-calculo.xhtml 979-1030): `panelDivisorImportadoCartaoDePonto`
        contém `tipoImportadadoDoCartaoDePontoDivisor` (select, s:convertEntity
        → casar pela LABEL), `incluirCartaoDePontoDivisor` (a4j:commandLink,
        immediate) e `listagemCartaoDePontoDivisor` (rich:dataTable).

        Uso: verba da parcela VARIÁVEL (Súmula 340) — comissões ÷ "Hs
        Trabalhadas" = valor-hora variável (receita do calculista, 0001156-86).
        Antes deste helper o bot só selecionava a option: o divisor ficava sem
        coluna e a liquidação dava divisor zero / "Campo obrigatório: Cartão
        de Ponto" — razão do #80-AF. Falha NUNCA silenciosa (🛑 no log).
        """
        SEL = "select[id$=':tipoImportadadoDoCartaoDePontoDivisor']"
        try:
            self._page.wait_for_selector(SEL, state="visible", timeout=6000)
        except Exception:
            self.log("    🛑 #80-DK dropdown do cartão (Divisor) não apareceu — divisor IMPORTADA_DO_CARTAO SEM coluna (liquidação pode dar divisor zero)")
            return
        preferir = None
        if tipo_cartao_ponto:
            preferir = tipo_cartao_ponto.value if hasattr(tipo_cartao_ponto, "value") else str(tipo_cartao_ponto)
        if not preferir:
            preferir = "Hs Trabalhadas"
        sel = self._page.locator(SEL).first

        def _label_presente() -> bool:
            try:
                return bool(self._page.evaluate(
                    """(lbl) => {
                        const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')
                            .toUpperCase().replace(/\\s+/g,' ').trim();
                        const alvo = norm(lbl);
                        const tab = document.querySelector("table[id$=':listagemCartaoDePontoDivisor']");
                        if (!tab) return false;
                        for (const td of tab.querySelectorAll('td')) {
                            if (norm(td.textContent) === alvo) return true;
                        }
                        return false;
                    }""",
                    preferir,
                ))
            except Exception:
                return False

        if _label_presente():
            self.log(f"    ✓ #80-DK coluna '{preferir}' já vinculada ao Divisor (sem re-incluir)")
            return
        sel_label = None
        for _tent in range(3):
            try:
                sel_label = self._selecionar_primeira_opcao_cartao(sel, preferir_label=preferir)
                self._page.evaluate(
                    """(q) => { const s=document.querySelector(q); if (s) s.dispatchEvent(new Event('change',{bubbles:true})); }""",
                    SEL,
                )
                self._aguardar_ajax(1500)
            except Exception as e:
                self.log(f"    ⚠ #80-DK selecionar coluna do Divisor: {e}")
            if not sel_label:
                self.log(f"    🛑 #80-DK coluna '{preferir}' não existe no dropdown do Divisor — cartão apurado? divisor ficará SEM coluna")
                return
            try:
                loc = self._page.locator(
                    "a[id$=':incluirCartaoDePontoDivisor'], input[id$=':incluirCartaoDePontoDivisor']"
                ).first
                if loc.count() == 0:
                    self.log("    🛑 #80-DK botão incluirCartaoDePontoDivisor não encontrado — divisor SEM coluna")
                    return
                loc.click(force=True)  # NATIVE — dispara A4J de verdade (#80-A)
                self._aguardar_ajax(4000)
                self._page.wait_for_timeout(600)
                self.log(f"    ✓ click incluirCartaoDePontoDivisor (native, tent {_tent+1})")
            except Exception as e:
                self.log(f"    ⚠ #80-DK native click Incluir (Divisor) falhou (tent {_tent+1}): {e}")
            if _label_presente():
                self.log(f"    ✓ #80-DK coluna '{sel_label}' CONFIRMADA na listagem do Divisor")
                return
            self.log("    ⟳ #80-DK coluna do Divisor ainda não confirmada — re-selecionando + retry")
        self.log(f"    🛑 #80-DK coluna '{preferir}' NÃO confirmada no Divisor após 3 tentativas — divisor pode sair zero")

    @staticmethod
    def _norm_ascii(t: str | None) -> str:
        """minúsculas, sem acentos, espaços colapsados — p/ casar labels do PJE-Calc (#80-EG)."""
        import unicodedata as _ud
        import re as _re
        t = _ud.normalize("NFD", t or "")
        t = "".join(c for c in t if _ud.category(c) != "Mn")
        return _re.sub(r"\s+", " ", t).strip().lower()

    def _selecionar_primeira_opcao_cartao(self, sel_locator, preferir_label: str | None = None) -> str | None:
        """Seleciona option do dropdown de coluna do cartão de ponto.

        Pós-apuração do Cartão de Ponto, o dropdown tem opções como:
          - "Dias Trabalhados"
          - "Hs EXT"           ← ideal para HORAS EXTRAS
          - "Hs Intrajornada"  ← ideal para INTERVALO INTRAJORNADA
          - "Hs Trabalhadas"

        Se `preferir_label` for fornecido, tenta match case-insensitive
        contains. Caso contrário, usa a primeira option não-placeholder.
        """
        try:
            options = self._page.evaluate(
                """(sel) => {
                    return [...sel.options].map(o => ({value: o.value, text: (o.textContent||'').trim()}));
                }""",
                sel_locator.element_handle(),
            )
            valor_alvo = None
            label_alvo = None
            # Tentativa 1: match preferir_label (case-insensitive contains)
            if preferir_label:
                pl = self._norm_ascii(preferir_label)
                for o in options:
                    if self._norm_ascii(o['text']).find(pl) >= 0 and o['value'] and not o['value'].startswith('org.jboss'):
                        valor_alvo = o['value']
                        label_alvo = o['text']
                        break
            # Tentativa 2: primeira não-placeholder
            if not valor_alvo:
                for o in options:
                    v = (o['value'] or '').strip()
                    t = (o['text'] or '').strip()
                    if v and not v.startswith('org.jboss') and v != '0' and not t.lower().startswith('selecione'):
                        valor_alvo = v
                        label_alvo = t
                        break
            if valor_alvo:
                sel_locator.select_option(value=valor_alvo)
                self.log(f"    ✓ cartão de ponto (Quantidade) selecionado = '{label_alvo}' (value={valor_alvo})")
                return label_alvo
            else:
                self.log(f"    ⚠ Nenhuma coluna de cartão disponível no dropdown — cartão pode não ter sido apurado")
        except Exception as e:
            self.log(f"    ⚠ Falha auto-select cartão: {e}")
        return None

    def _preencher_form_parametros_verba(self, v, *, com_identificacao: bool) -> None:
        """Preenche o form Parâmetros da Verba como ESPELHO FIEL do JSON.

        Princípio único (CLAUDE.md): a prévia v2 é espelho do PJE-Calc.
        Para cada campo, o bot lê o estado atual do DOM, compara com o JSON
        e SÓ dispara mudança se divergir. Isso evita:
        - AJAX desnecessário que resetava o bean Seam (mudarCaracteristica)
        - Lógica especial por estratégia (EXPRESSO_DIRETO/ADAPTADO/MANUAL)

        Comportamento:
        - **Expresso** (com_identificacao=False): a verba foi pré-configurada
          pelo Expresso. Most campos batem com JSON → skip. Diferentes →
          aplica (ex.: HE com IMPORTADA_DO_CARTAO em vez de APURADA).
        - **Manual** (com_identificacao=True): form vazio. Todos os campos
          divergem do JSON → preenche todos. Inclui Assunto CNJ que precisa
          ser selecionado via lupa (especial).

        Nome (descricao):
        - EXPRESSO_DIRETO: nome_pjecalc == expresso_alvo → skip (igual).
        - EXPRESSO_ADAPTADO: nome_pjecalc é o nome da sentença
          (ex.: "INDENIZAÇÃO SUBSTITUTIVA DE REFEIÇÃO") → diferente do
          atual ("RESTITUIÇÃO / INDENIZAÇÃO DE DESPESA") → renomeia.
        - MANUAL: input vazio → escreve nome_pjecalc.
        """
        p = v.parametros
        # Contexto para helpers (escolher coluna correta do cartão na HE etc.)
        self._verba_atual_nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)

        # ═══ SALVAGUARDA CRÍTICA (21/05/2026):
        # Garantir que o form de Alteração atual corresponde à verba esperada.
        # Sem isso, um match errado do linkParametrizar (ex: matchou TR de HE
        # 50% por ter reflexo com texto de FÉRIAS+1/3) faria o bot editar a
        # VERBA ERRADA, renomeando e corrompendo o DB.
        # Invariante: input[id$=':descricao'].value DEVE bater com expresso_alvo
        # ou nome_pjecalc (case-insensitive). Se divergir, ABORTAR.
        if not com_identificacao:  # Pós-Expresso: já existe verba no form
            try:
                descricao_atual = self._page.evaluate(
                    """() => {
                        const el = document.querySelector("input[id$=':descricao']");
                        return el ? (el.value || '') : '';
                    }"""
                ) or ""
                expected = (getattr(v, "expresso_alvo", None) or v.nome_pjecalc or "").strip().upper()
                actual = descricao_atual.strip().upper()
                if expected and actual and expected != actual:
                    # Não bate exatamente — pode ser EXPRESSO_ADAPTADO (nome_pjecalc != expresso_alvo)
                    # nesse caso o atual deveria ser expresso_alvo (canônico) e nome_pjecalc é o renomeio desejado
                    nome_pjecalc_upper = (v.nome_pjecalc or "").strip().upper()
                    expresso_alvo_upper = (getattr(v, "expresso_alvo", None) or "").strip().upper()
                    if actual not in (expresso_alvo_upper, nome_pjecalc_upper):
                        self.log(
                            f"  🛑 ABORTANDO edição — form de Alteração mostra verba ERRADA: "
                            f"atual='{descricao_atual}' esperado='{getattr(v,'expresso_alvo',None) or v.nome_pjecalc}'"
                        )
                        self.log(f"     (Causa provável: match errado no linkParametrizar). Pulando esta verba para evitar corromper o DB.")
                        # #80-BY: antes era `return` silencioso — o caller ainda
                        # clicava Salvar (form da verba ERRADA, sem alterações) e
                        # logava "✓ Parâmetros salvos" FALSO. Propagar aborta o
                        # save e reengaja o retry ×3 do fase_verbas (re-match
                        # exact-cell numa listagem fresca).
                        raise ParametrosVerbaAbortadosError(
                            f"form mostra verba errada: atual='{descricao_atual}' "
                            f"esperado='{getattr(v, 'expresso_alvo', None) or v.nome_pjecalc}'"
                        )
            except ParametrosVerbaAbortadosError:
                raise  # #80-BY: abort da salvaguarda deve propagar, não ser engolido
            except Exception as _e_safe:
                self.log(f"    ⚠ Salvaguarda descricao não pôde verificar: {_e_safe}")

        # Silenciar jConfirm modal preventivamente (necessário se valor mudar)
        self._silenciar_dialog_confirma_valor()

        # ═══ ORDEM CRÍTICA (descoberto 19/05/2026):
        # AJAX rerenders disparados por radio clicks RESETAM inputs text
        # escritos antes (re-injetam value do backing bean original).
        # SOLUÇÃO: TODOS os radios PRIMEIRO, inputs text DEPOIS, save por último.
        # Manual no PJE-Calc Docker comprovou: JS direto (el.value + dispatch)
        # PERSISTE quando feito ANTES do save SEM rerenders intermediários.

        # ─── 1. Assunto CNJ (só MANUAL — Expresso vem pré-populado) ───
        if com_identificacao:
            codigo_cnj = p.assunto_cnj.codigo if p.assunto_cnj and p.assunto_cnj.codigo else 2581
            try:
                self._selecionar_assunto_cnj(codigo_cnj)
            except Exception as e:
                self.log(f"    ⚠ Assunto CNJ {codigo_cnj}: {e}")

        # ─── 2. RADIOS ESTRUTURAIS (disparam AJAX rerender) ───
        # Parcela
        if getattr(p, "parcela", None):
            parc = p.parcela.value if hasattr(p.parcela, "value") else str(p.parcela)
            self._marcar_radio_se_diferente("tipoVariacaoDaParcela", parc)

        # Valor (CALCULADO/INFORMADO) — KEY rerender
        valor_mudou = self._marcar_radio_se_diferente("valor", p.valor.value)
        if valor_mudou:
            self._aguardar_ajax(3000)
            # ⚠ #80-CP — ESPERAR O PAINEL NOVO EXISTIR. NÃO REMOVER.
            # Trocar este radio re-renderiza o bloco de fórmula inteiro
            # (CALCULADO ⇄ INFORMADO). Só `_aguardar_ajax` NÃO basta: o campo
            # seguinte ainda pegava o DOM antigo — no 0000977-55 o log mostrava
            # `radio geraReflexo: Element is not attached to the DOM`
            # IMEDIATAMENTE após `radio valor = INFORMADO`. O bot seguia
            # preenchendo (e "confirmando") num form substituído e clicava um
            # `salvar` morto: nada era submetido, os campos guardavam o que foi
            # digitado, o servidor não devolvia sucesso NEM erro, e o bean ficava
            # com o período antigo. Só o SALDO DE SALÁRIO troca `valor` nesse
            # cálculo — AVISO/FÉRIAS/MULTA 477, que não trocam, salvavam bem.
            # Efeito: 19 processos com a verba rescisória no período do Expresso
            # (contrato inteiro), denunciados pelo #80-CI.
            # Mesmo padrão já exigido no radio do histórico salarial CALCULADO.
            _ancora = (
                "valorInformadoDoDevido"
                if str(p.valor.value).upper() == "INFORMADO"
                else "tipoDaBaseTabelada"
            )
            try:
                self._page.wait_for_selector(
                    f"[id$=':{_ancora}']", state="visible", timeout=8000
                )
                self._page.wait_for_timeout(800)
                self.log(f"    ✓ #80-CP painel de '{p.valor.value}' renderizado ({_ancora})")
            except Exception:
                self.log(
                    f"    ⚠ #80-CP painel de '{p.valor.value}' não renderizou em 8s "
                    f"(âncora {_ancora}) — o save pode não submeter"
                )

        # Caracteristica — dispara mudarCaracteristica
        try:
            caract = p.caracteristica.value if hasattr(p.caracteristica, "value") else str(p.caracteristica)
            if self._marcar_radio_se_diferente("caracteristicaVerba", caract):
                self._aguardar_ajax(2500)
        except Exception as e:
            self.log(f"    ⚠ caracteristicaVerba: {e}")

        # Ocorrência — dispara mudarOcorrenciaPagamento
        try:
            ocorr = p.ocorrencia_pagamento.value if hasattr(p.ocorrencia_pagamento, "value") else str(p.ocorrencia_pagamento)
            if self._marcar_radio_se_diferente("ocorrenciaPagto", ocorr):
                self._aguardar_ajax(2500)
        except Exception as e:
            self.log(f"    ⚠ ocorrenciaPagto: {e}")

        # Tipo (PRINCIPAL/REFLEXA) — só rendered se valor=CALCULADO
        tipo_str = getattr(p.tipo, "value", str(p.tipo)) if getattr(p, "tipo", None) else "PRINCIPAL"
        if p.valor == TipoValor.CALCULADO:
            try:
                self._marcar_radio_se_diferente("tipoDeVerba", tipo_str)
            except Exception:
                pass

        # Gerar Reflexa / Gerar Principal / Compor Principal (não-REFLEXO)
        if tipo_str != "REFLEXO":
            try:
                gr = p.gerar_reflexa.value if hasattr(p.gerar_reflexa, "value") else str(p.gerar_reflexa)
                self._marcar_radio_se_diferente("geraReflexo", gr)
            except Exception:
                pass
            try:
                gp = p.gerar_principal.value if hasattr(p.gerar_principal, "value") else str(p.gerar_principal)
                self._marcar_radio_se_diferente("gerarPrincipal", gp)
            except Exception:
                pass
            try:
                self._marcar_radio_se_diferente("comporPrincipal", "SIM" if p.compor_principal else "NAO")
            except Exception:
                pass

        # ─── 3. SUB-BLOCO CALCULADO (Base + Divisor + Multiplicador + Quantidade) ───
        # Esses só rendem se valor=CALCULADO; pode ter mais AJAX rerenders aqui
        if p.valor == TipoValor.CALCULADO:
            f = p.formula_calculado
            if f:
                # Base de Cálculo
                # SKIP equivalente (21/05/2026): MAIOR_REMUNERACAO ≡ HISTORICO_SALARIAL+ÚLTIMA REMUNERAÇÃO
                # quando valorMaiorRemuneracao == valorUltimaRemuneracao (ambos vêm
                # de Parâmetros do Cálculo). Manual PJE-Calc confirma: 'Ultima
                # Remuneracao gera automaticamente historico salarial'. Mudar
                # tipoDaBaseTabelada limpa a tabela listagemHistoricosDaVerba e
                # gera erro JSF 'Falta selecionar Histórico Salarial' se não
                # clicar +. Preservar default Expresso é mais simples e seguro.
                tipo_mudou = False
                try:
                    atual_tipo = self._page.evaluate(
                        """() => {
                            const sel = document.querySelector("select[id$=':tipoDaBaseTabelada']");
                            return sel ? sel.value : null;
                        }"""
                    )
                    desejado_tipo = f.base_calculo.tipo.value
                    historico_nome = (f.base_calculo.historico_nome or "").strip().upper()
                    # #80-BP (0000771-41): comparação SEM ACENTO — a prévia traz
                    # "ULTIMA REMUNERACAO" (ASCII) e a equivalência nunca batia,
                    # forçando a troca de base (e a inclusão verificada) sem necessidade.
                    import unicodedata as _ud_be
                    _hist_ascii = "".join(
                        c for c in _ud_be.normalize("NFKD", historico_nome)
                        if not _ud_be.combining(c)
                    )
                    skip_equivalente = (
                        atual_tipo == "MAIOR_REMUNERACAO"
                        and desejado_tipo == "HISTORICO_SALARIAL"
                        and _hist_ascii == "ULTIMA REMUNERACAO"
                    )
                    # #80-DM: base COMPOSTA (históricos adicionais somados à
                    # base) só existe no painel HISTORICO_SALARIAL — preservar
                    # MAIOR_REMUNERACAO deixaria os históricos extras de fora.
                    if skip_equivalente and getattr(f.base_calculo, "bases_compostas", None):
                        skip_equivalente = False
                        self.log(
                            "    ⊙ #80-DM base composta — equivalência "
                            "MAIOR_REMUNERACAO≡HISTORICO NÃO aplicada (precisa do painel de históricos)"
                        )
                    if skip_equivalente:
                        self.log("    ⊙ tipoDaBaseTabelada=MAIOR_REMUNERACAO preservado (≡ HISTORICO+ÚLTIMA; evita re-render destrutivo)")
                    else:
                        tipo_mudou = self._selecionar_se_diferente("tipoDaBaseTabelada", desejado_tipo)
                        if tipo_mudou:
                            self._aguardar_ajax(3500)
                            self._page.wait_for_timeout(500)
                except Exception as e:
                    self.log(f"    ⚠ tipoDaBaseTabelada: {e}")
                    skip_equivalente = False
                # CRÍTICO (21/05/2026): se tipoDaBaseTabelada mudou para HISTORICO_SALARIAL,
                # o AJAX re-renderiza baseHistoricos com valor visual default mas JSF
                # model server-side fica VAZIO. _selecionar_se_diferente verifica só
                # o visual → pula → JSF reclama "Campo obrigatório: Histórico Salarial".
                # FIX: forçar _selecionar() + dispatch change event JS + validação.
                if f.base_calculo.tipo == TipoBaseCalculo.HISTORICO_SALARIAL and not skip_equivalente:
                    # #80-BP (0000771-41, 18/07/2026): o painel do histórico
                    # (select baseHistoricos + botão incluirBaseHistorico) SÓ
                    # RENDERIZA após o re-render A4J do tipoDaBaseTabelada. Sob
                    # servidor ocupado (pós-Expresso/Drools) ele não chegava e
                    # os skips eram SILENCIOSOS — a base ficava vazia e a
                    # liquidação bloqueava ("ocorrência com valor zero" /
                    # "Falta selecionar Histórico Salarial"). Garantir o painel
                    # com espera + gate + re-select antes de prosseguir.
                    _painel_ok = False
                    for _pt in range(1, 3):
                        try:
                            self._page.wait_for_selector(
                                "select[id$=':baseHistoricos']",
                                state="attached", timeout=12000,
                            )
                            _painel_ok = True
                            break
                        except Exception:
                            self.log(
                                f"    ⚠ #80-BP painel Histórico não renderizou "
                                f"(tent {_pt}/2) — gate servidor + re-select tipoDaBaseTabelada"
                            )
                            self._aguardar_servidor_ocioso(contexto="#80-BP painel histórico")
                            try:
                                self._selecionar("tipoDaBaseTabelada", "HISTORICO_SALARIAL", obrigatorio=False)
                                self._aguardar_ajax(5000)
                                self._page.wait_for_timeout(800)
                            except Exception:
                                pass
                    if not _painel_ok:
                        # #80-BV: se o PRÓPRIO tipoDaBaseTabelada também sumiu,
                        # a PÁGINA morreu (LockTimeout no A4J da base — página
                        # de erro no lugar do form). No fluxo Manual, abortar
                        # JÁ: preencher um cadáver gasta ~30s de timeouts
                        # ('campo não encontrado' em cascata) e termina em
                        # 'Botão não encontrado: salvar' — o raise aciona o
                        # retry ×3 do loop, que REABRE o form.
                        try:
                            _sel_vivo = self._page.locator(
                                "select[id$=':tipoDaBaseTabelada']"
                            ).count() > 0
                        except Exception:
                            _sel_vivo = False
                        if not _sel_vivo and com_identificacao:
                            raise RuntimeError(
                                "#80-BV form Manual morreu durante o A4J da base "
                                "(LockTimeout) — retry reabre o form"
                            )
                        self.log(
                            "    🛑 #80-BP painel de Histórico Salarial NÃO renderizou — "
                            "base da verba ficará vazia (liquidação pode bloquear)"
                        )
                    if f.base_calculo.historico_nome:
                        if tipo_mudou:
                            self._selecionar("baseHistoricos", f.base_calculo.historico_nome, obrigatorio=False)
                        else:
                            self._selecionar_se_diferente("baseHistoricos", f.base_calculo.historico_nome)
                        # Forçar value + dispatch change (alguns JSF a4j:support não
                        # capturam Playwright select_option em re-render recente)
                        try:
                            persistiu = self._page.evaluate(
                                """(nome) => {
                                    const sel = document.querySelector("select[id$=':baseHistoricos']");
                                    if (!sel) return {ok: false, why: 'select não existe'};
                                    const opts = [...sel.options];
                                    // #80-BS: match SEM ACENTO — prévia ASCII
                                    // ("ULTIMA REMUNERACAO") × option acentuada
                                    // do PJE-Calc ("ÚLTIMA REMUNERAÇÃO").
                                    const norm = s => (s||'').normalize('NFD')
                                        .replace(/[\\u0300-\\u036f]/g,'')
                                        .replace(/\\s+/g,' ').trim().toUpperCase();
                                    const wanted = opts.find(o =>
                                        norm(o.textContent) === norm(nome)
                                    );
                                    if (!wanted) return {ok: false, why: 'option não encontrada', opts: opts.map(o=>o.textContent.trim())};
                                    sel.value = wanted.value;
                                    sel.dispatchEvent(new Event('change', {bubbles: true}));
                                    return {ok: true, value: sel.value, label: wanted.textContent.trim()};
                                }""",
                                f.base_calculo.historico_nome,
                            )
                            if persistiu and persistiu.get('ok'):
                                self.log(f"    ✓ baseHistoricos JSF-persisted: value={persistiu.get('value')} label='{persistiu.get('label')}'")
                                self._aguardar_ajax(2500)
                            else:
                                # #80-BP: falha era SILENCIOSA — sem este log a
                                # base vazia só aparecia na liquidação bloqueada.
                                self.log(
                                    f"    ⚠ #80-BP baseHistoricos NÃO setado: "
                                    f"{(persistiu or {}).get('why')} "
                                    f"opts={(persistiu or {}).get('opts')}"
                                )
                        except Exception as e:
                            self.log(f"    ⚠ baseHistoricos forçar dispatch: {e}")
                    if f.base_calculo.proporcionaliza:
                        self._selecionar_se_diferente("proporcionalizaHistorico", f.base_calculo.proporcionaliza.value)
                    # ═══ CRÍTICO (21/05/2026 — descoberto via Chrome MCP):
                    # XHTML mostra que após selecionar baseHistoricos + proporcionalizaHistorico,
                    # é OBRIGATÓRIO clicar o botão "+" (incluirBaseHistorico) para
                    # ADICIONAR à tabela historicosSalariaisDaVerbaParaValorDevido.
                    # Sem esse click, a tabela fica VAZIA → JSF retorna ERRO:
                    # "Falta selecionar pelo menos um Histórico Salarial para apurar
                    # o Valor Devido da Verba" → liquidação BLOQUEADA.
                    # ⚠ #80-M (0000712-53, 27/06/2026): adicionar o histórico à
                    # tabela `listagemHistoricosDaVerba` via incluirBaseHistorico.
                    # BUG: o JS `btn.click()` num <a4j:commandLink> reporta sucesso
                    # mas o bean NÃO recebe a ação (padrão DOM≠bean já documentado
                    # — reflexo checkbox RODRIGO, combinações Fase 13). A base
                    # ficava VAZIA → liquidação "Falta selecionar pelo menos um
                    # Histórico Salarial..." (e a verba CALCULADO liquidava 0).
                    # Fix: click NATIVO Playwright + VERIFICAR a tabela por NOME do
                    # histórico (ground truth do bean) + retry ×3.
                    _hist_nome = (f.base_calculo.historico_nome or "").strip()
                    def _tabela_tem_hist(nome=_hist_nome):
                        try:
                            return self._page.evaluate(
                                """(nome) => {
                                    // #80-BS: comparação SEM ACENTO (prévia ASCII × tabela acentuada)
                                    const norm = s => (s||'').normalize('NFD')
                                        .replace(/[\\u0300-\\u036f]/g,'')
                                        .replace(/\\s+/g,' ').trim().toUpperCase();
                                    const t = document.querySelector("[id$=':listagemHistoricosDaVerba']");
                                    if (!t) return false;
                                    const alvo = norm(nome);
                                    return [...t.querySelectorAll('tr')].some(r => {
                                        if (!r.querySelector('td')) return false;  // pula header
                                        return norm(r.textContent).includes(alvo);
                                    });
                                }""",
                                nome,
                            )
                        except Exception:
                            return False
                    try:
                        if _tabela_tem_hist():
                            self.log(f"    ⊙ histórico '{_hist_nome}' já na base da verba (skip incluir)")
                        else:
                            _inc_ok = False
                            for _t_inc in range(1, 4):
                                # re-selecionar o dropdown antes do + (o A4J pode
                                # ter resetado o select na re-renderização)
                                if _t_inc > 1 and _hist_nome:
                                    try:
                                        self._selecionar_se_diferente("baseHistoricos", _hist_nome)
                                        self._aguardar_ajax(2000)
                                    except Exception:
                                        pass
                                # NATIVE Playwright click (NÃO JS btn.click): dispara
                                # o A4J real que o bean processa.
                                try:
                                    self._page.locator(
                                        "a[id$=':incluirBaseHistorico'], input[id$=':incluirBaseHistorico']"
                                    ).first.click(timeout=5000)
                                except Exception as _ce:
                                    self.log(f"    ⚠ #80-M click incluirBaseHistorico nativo (tent {_t_inc}/3): {_ce}")
                                self._aguardar_ajax(5000)
                                self._page.wait_for_timeout(900)
                                if _tabela_tem_hist():
                                    _inc_ok = True
                                    self.log(f"    ✓ #80-M histórico '{_hist_nome}' CONFIRMADO na base da verba (tabela)")
                                    break
                                self.log(f"    ⚠ #80-M histórico não apareceu na tabela (tent {_t_inc}/3) — retry")
                            if not _inc_ok:
                                self.log(f"    🛑 #80-M histórico '{_hist_nome}' NÃO confirmado na base — liquidação pode falhar")
                    except Exception as e:
                        self.log(f"    ⚠ incluirBaseHistorico: {e}")
                elif f.base_calculo.tipo == TipoBaseCalculo.VALE_TRANSPORTE:
                    if f.base_calculo.vale_transporte_nome:
                        if tipo_mudou:
                            self._selecionar("valeTransporteDevido", f.base_calculo.vale_transporte_nome, obrigatorio=False)
                        else:
                            self._selecionar_se_diferente("valeTransporteDevido", f.base_calculo.vale_transporte_nome)
                elif f.base_calculo.tipo == TipoBaseCalculo.SALARIO_DA_CATEGORIA:
                    if f.base_calculo.salario_categoria_nome:
                        if tipo_mudou:
                            self._selecionar("salarioCategoria", f.base_calculo.salario_categoria_nome, obrigatorio=False)
                        else:
                            self._selecionar_se_diferente("salarioCategoria", f.base_calculo.salario_categoria_nome)
                # #80-DM (0001156-86, 15/09/2026): bases COMPOSTAS — históricos
                # ADICIONAIS somados à base (`base_calculo.bases_compostas`). O
                # bot ignorava o campo e o PJC saía com 1 histórico onde a
                # prévia (e o PJC definitivo) tinham 2. Falha nunca silenciosa.
                try:
                    self._incluir_bases_compostas_historico(
                        f,
                        painel_historico=(
                            f.base_calculo.tipo == TipoBaseCalculo.HISTORICO_SALARIAL
                            and not skip_equivalente
                        ),
                    )
                except Exception as _e_bc:
                    self.log(f"    ⚠ #80-DM bases compostas: {_e_bc}")
                # Divisor (radio)
                if self._marcar_radio_se_diferente("tipoDeDivisor", f.divisor.tipo.value):
                    self._aguardar_ajax(2000)
                if f.divisor.tipo.value == "IMPORTADA_DO_CARTAO":
                    # #80-DK: o Divisor importado do cartão é um MINI-CRUD igual
                    # ao da Quantidade (select + "Incluir" + listagem). Só
                    # selecionar a option NÃO vincula nada ao bean → divisor
                    # vazio/zero. Vincular com verificação, nunca em silêncio.
                    self._vincular_cartao_ponto_divisor(
                        getattr(f.divisor, "tipo_cartao_ponto", None),
                        nome_verba=getattr(self, "_verba_atual_nome", None) or getattr(v, "nome_pjecalc", None),
                    )
                # Quantidade (helper especializado — pula APURADA/AVOS, vincula cartão IMPORTADA_DO_CARTAO)
                self._configurar_quantidade_radio(f.quantidade.tipo.value, f.quantidade, v=v)
            # Dobrar Valor Devido — #80-EO: o id REAL é `dobraValorDevido`
            # (verba-calculo.xhtml); `dobrarValorDevido` não casava com nada.
            try:
                if getattr(p.exclusoes, "padrao_pjecalc_aplicado", False) or \
                        getattr(p.exclusoes, "dobrar_valor_devido", False):
                    self._marcar_checkbox_se_diferente(
                        "dobraValorDevido",
                        bool(getattr(p.exclusoes, "dobrar_valor_devido", False)))
            except Exception:
                pass

        # ─── 4. RADIO Valor Pago — pode disparar AJAX ───
        # Aplicar tanto em valor=CALCULADO quanto INFORMADO (verbas de DEDUÇÃO).
        if getattr(p, "valor_pago", None):
            vp = p.valor_pago
            try:
                vp_tipo = vp.tipo.value if hasattr(vp.tipo, "value") else str(vp.tipo)
                if self._marcar_radio_se_diferente("tipoDoValorPago", vp_tipo):
                    self._aguardar_ajax(1500)
                if vp_tipo == "CALCULADO":
                    if vp.base_tipo:
                        bt = vp.base_tipo.value if hasattr(vp.base_tipo, "value") else str(vp.base_tipo)
                        # ⚠ CRÍTICO (23/05/2026): aguardar panelBaseTabelada
                        # renderizar APÓS tipoDoValorPago=CALCULADO. Sem wait
                        # explícito, baseTabelada não existe no DOM e o select
                        # falha silenciosamente.
                        try:
                            self._page.wait_for_selector(
                                "select[id$=':baseTabelada']",
                                state="visible", timeout=6000,
                            )
                        except Exception:
                            self.log("    ⚠ panelBaseTabelada não renderizou em 6s")
                        if self._selecionar_se_diferente("baseTabelada", bt):
                            self._aguardar_ajax(2500)
                        else:
                            # Mesmo que select 'não mudou' (já era HISTORICO_SALARIAL),
                            # disparar AJAX explicitamente para garantir que
                            # painelMinicrudsDasBasesDoValorPago seja rendererizado.
                            self._page.evaluate(
                                """() => {
                                    const sel = document.querySelector("select[id$=':baseTabelada']");
                                    if (sel) {
                                        sel.dispatchEvent(new Event('change', {bubbles:true}));
                                    }
                                }"""
                            )
                            self._aguardar_ajax(2500)
                        if bt == "HISTORICO_SALARIAL":
                            # Aguardar painelMinicrudsDasBasesDoValorPago renderizar
                            try:
                                self._page.wait_for_selector(
                                    "select[id$=':baseHistoricosValorPago']",
                                    state="visible", timeout=6000,
                                )
                            except Exception:
                                self.log("    ⚠ baseHistoricosValorPago não renderizou em 6s")
                            if vp.base_historico_nome:
                                if self._selecionar_se_diferente("baseHistoricosValorPago", vp.base_historico_nome):
                                    self.log(f"    ✓ baseHistoricosValorPago = {vp.base_historico_nome}")
                                    self._aguardar_ajax(1500)
                            if vp.proporcionaliza_historico:
                                self._selecionar_se_diferente("proporcionalizaHistoricoDoValorPago", vp.proporcionaliza_historico.value)
                            # CRÍTICO: clicar "+" incluirBaseHistoricoValorPago
                            # para adicionar à tabela. Sem isso, JSF rejeita save
                            # com "Campo obrigatório: Base do Valor Pago".
                            try:
                                # Aguardar botão ser visível
                                self._page.wait_for_selector(
                                    "[id$=':incluirBaseHistoricoValorPago']",
                                    state="visible", timeout=5000,
                                )
                            except Exception:
                                self.log("    ⚠ incluirBaseHistoricoValorPago não renderizou em 5s")
                            try:
                                clicou_inc_pago = self._page.evaluate(
                                    """() => {
                                        const btn = document.querySelector("a[id$=':incluirBaseHistoricoValorPago'], input[id$=':incluirBaseHistoricoValorPago']");
                                        if (!btn) return {ok:false, reason:'not_found'};
                                        if (btn.onclick) { btn.onclick(new Event('click')); }
                                        else { btn.click(); }
                                        return {ok:true};
                                    }"""
                                )
                                if clicou_inc_pago.get("ok"):
                                    self._aguardar_ajax(2000)
                                    self.log("    ✓ click '+' incluirBaseHistoricoValorPago (Base do Valor Pago)")
                                else:
                                    self.log(f"    ⚠ incluirBaseHistoricoValorPago: {clicou_inc_pago}")
                            except Exception as e:
                                self.log(f"    ⚠ incluirBaseHistoricoValorPago: {e}")
                        elif bt == "VALE_TRANSPORTE" and vp.base_vale_transporte_nome:
                            self._selecionar_se_diferente("valeTransportePago", vp.base_vale_transporte_nome)
                        elif bt == "SALARIO_DA_CATEGORIA" and vp.base_salario_categoria_nome:
                            self._selecionar_se_diferente("salarioCategoriaValorPago", vp.base_salario_categoria_nome)
            except Exception as e:
                self.log(f"    ⚠ Valor Pago radios: {e}")

        # ═══ A PARTIR DAQUI: NÃO HAVER MAIS RADIO CLICKS QUE RERENDEREM
        # painel onde estão os inputs text críticos (descricao, valor, período).
        # Vamos preencher TODOS os inputs text agora, com state estável.

        # Aguardar AJAX final dos radios antes de escrever inputs
        self._aguardar_ajax(2000)

        # ─── 5. INPUTS TEXT (após state estabilizado) ───
        # Nome (descricao) — REGRA CRÍTICA (21/05/2026):
        # - EXPRESSO_DIRETO: nome canônico já está no DOM (vem do Expresso).
        #   NÃO MEXER. Mudar descricao aqui é um risco — se o match anterior
        #   estiver errado, renomearíamos a verba ERRADA.
        # - EXPRESSO_ADAPTADO: usuário quer um nome customizado (ex.: pulled
        #   "RESTITUIÇÃO" mas renomeia para "INDENIZAÇÃO REFEIÇÃO"). Aplicar.
        # - MANUAL: form vazio — preencher.
        deve_setar_descricao = (
            com_identificacao  # MANUAL: form vazio sempre
            or v.estrategia_preenchimento == EstrategiaPreenchimento.EXPRESSO_ADAPTADO
        )
        if deve_setar_descricao and v.nome_pjecalc:
            mudou = self._setar_text_se_diferente("descricao", v.nome_pjecalc)
            if mudou:
                self.log(f"    ✓ descricao = '{v.nome_pjecalc}'")
        elif v.nome_pjecalc:
            self.log(f"    ⊙ descricao preservado (EXPRESSO_DIRETO — nome canônico não tocado)")

        # Período (datas)
        for sufixo in ("periodoInicialInputDate", "periodoInicial", "dataInicioInputDate"):
            if self._page.locator(f"[id$='{sufixo}']").count() > 0:
                self._setar_text_se_diferente(sufixo, p.periodo_inicio)
                break
        for sufixo in ("periodoFinalInputDate", "periodoFinal", "dataFimInputDate"):
            if self._page.locator(f"[id$='{sufixo}']").count() > 0:
                self._setar_text_se_diferente(sufixo, p.periodo_fim)
                break

        # Bloco INFORMADO — valorInformadoDoDevido + proporcionalizar
        if p.valor == TipoValor.INFORMADO:
            if p.valor_devido and p.valor_devido.valor_informado_brl is not None:
                self._preencher_valor_informado_devido(p.valor_devido.valor_informado_brl)
            # #80-EO: aplicar o que a prévia diz nos DOIS sentidos — o Expresso
            # do SALDO nasce com Proporcionalizar MARCADO e o bot só marcava:
            # 0001484-16 saiu R$ 49,63 (496,30 × 3/30) em vez de R$ 496,30.
            if p.valor_devido is not None:
                self._marcar_checkbox_se_diferente(
                    "aplicarProporcionalidadeAoValorDevido",
                    bool(getattr(p.valor_devido, "proporcionalizar", False)))

        # Bloco CALCULADO — sub-inputs text (outroValorDoDivisor, multiplicador)
        # ⚠ FIDELIDADE PRÉVIA↔AUTOMAÇÃO (CLAUDE.md): bot APENAS APLICA o que
        # está no JSON validado pela prévia. Correções (ex.: divisor=12 para
        # 13º/Férias por força CLT) ocorrem em modules/json_normalizer.py
        # ANTES da prévia — para que usuário VEJA o valor correto ao revisar.
        if p.valor == TipoValor.CALCULADO:
            f = p.formula_calculado
            if f:
                if f.divisor.tipo.value == "OUTRO_VALOR" and f.divisor.valor is not None:
                    self._setar_text_se_diferente("outroValorDoDivisor", _fmt_br(f.divisor.valor))
                if f.multiplicador is not None:
                    self._setar_text_se_diferente("outroValorDoMultiplicador", _fmt_br_prec(f.multiplicador))

        # Valor Pago — sub-inputs text
        # ⚠ CRÍTICO (21/05/2026): preencher valor_pago tanto em valor=CALCULADO
        # quanto em valor=INFORMADO. As verbas de DEDUÇÃO (VALOR PAGO -
        # TRIBUTÁVEL/NÃO TRIBUTÁVEL, DEVOLUÇÃO DE DESCONTOS INDEVIDOS) usam
        # valor=INFORMADO com o valor da dedução em valor_pago.valor_brl
        # (e valor_devido.valor_informado_brl = 0). Sem isso, o bot omitiria
        # o valor da dedução no PJE-Calc.
        if getattr(p, "valor_pago", None):
            vp = p.valor_pago
            try:
                vp_tipo = vp.tipo.value if hasattr(vp.tipo, "value") else str(vp.tipo)
                if vp_tipo == "CALCULADO":
                    if vp.quantidade_brl is not None:
                        self._setar_text_se_diferente("valorPagoQuantidade", _fmt_br(vp.quantidade_brl))
                else:
                    if vp.valor_brl is not None:
                        self._setar_text_se_diferente("valorInformadoPago", _fmt_br(vp.valor_brl))
                if vp.proporcionalizar:
                    self._marcar_checkbox_se_diferente("aplicarProporcionalidadeValorPago", True)
            except Exception as e:
                self.log(f"    ⚠ Valor Pago inputs: {e}")

        # ─── 5b. EXCLUSÕES (#80-EO) — nos DOIS sentidos, só com o padrão do
        # PJE-Calc já aplicado na prévia (normalizer). 0001484-16: prévia com
        # as três desmarcadas, PJC com as três marcadas (default do Expresso) —
        # comissões dos meses de gozo cortadas sem o revisor ver.
        try:
            _exc = getattr(p, "exclusoes", None)
            if _exc is not None and getattr(_exc, "padrao_pjecalc_aplicado", False) \
                    and str(getattr(p.tipo, "value", p.tipo) or "").upper() != "REFLEXO":
                for _cid, _campo in (("excluirFaltaJustificada", "faltas_justificadas"),
                                     ("excluirFaltaNaoJustificada", "faltas_nao_justificadas"),
                                     ("excluirFeriasGozadas", "ferias_gozadas")):
                    if self._marcar_checkbox_se_diferente(_cid, bool(getattr(_exc, _campo, False))):
                        self.log(f"    ✓ #80-EO {_cid} = {bool(getattr(_exc, _campo, False))}")
        except Exception as e:
            self.log(f"    ⚠ Exclusões: {e}")

        # ─── 6. INCIDÊNCIAS (checkboxes, sem AJAX) ───
        try:
            self._marcar_checkbox_se_diferente("irpf", p.incidencias.irpf)
            self._marcar_checkbox_se_diferente("inss", p.incidencias.cs_inss)
            self._marcar_checkbox_se_diferente("fgts", p.incidencias.fgts)
            self._marcar_checkbox_se_diferente("previdenciaPrivada", p.incidencias.previdencia_privada)
            self._marcar_checkbox_se_diferente("pensaoAlimenticia", p.incidencias.pensao_alimenticia)
        except Exception as e:
            self.log(f"    ⚠ Incidências: {e}")

        # ─── 7. FLAGS OPCIONAIS ───
        # #80-CD (recorrente, 28/07/2026) — SÚMULA 439 do TST — NÃO REVERTER.
        # O campo "Juros - Aplicar Súmula nº 439 do TST" NÃO é checkbox: é o
        # RADIO `ocorrenciaAjuizamento` (verba-calculo.xhtml:286, enum
        # JurosDoAjuizamentoEnum): OCORRENCIAS_VENCIDAS_E_VINCENDAS='M'→Sim /
        # OCORRENCIAS_VENCIDAS='V'→Não; s:convertEnum → value do input = NOME
        # da constante (mesmo precedente do 80-K). O #80-AC antigo chutava 5 ids de
        # CHECKBOX inexistentes e falhava em SILÊNCIO → o default "Sim" ficava
        # sempre, contrariando prévia/sentença (dano moral: juros do
        # ajuizamento, não do arbitramento).
        try:
            _s439 = bool(getattr(p, "juros_aplicar_sumula_439", False))
            _tem_radio_439 = bool(self._page.evaluate(
                "() => !!document.querySelector(\"input[type='radio'][id*='ocorrenciaAjuizamento']\")"
            ))
            if _tem_radio_439:
                _alvo_439 = ("OCORRENCIAS_VENCIDAS_E_VINCENDAS" if _s439
                             else "OCORRENCIAS_VENCIDAS")
                if self._marcar_radio_verificado("ocorrenciaAjuizamento", _alvo_439):
                    self.log(f"    ✓ #80-CD Súmula 439 TST = {'Sim' if _s439 else 'Não'} ({_alvo_439})")
                else:
                    # fallback: marcar pela LABEL renderizada (Sim/Não)
                    _lbl_439 = "Sim" if _s439 else "Não"
                    _ok_lbl = self._page.evaluate(
                        """(lbl) => {
                            for (const r of document.querySelectorAll("input[type='radio'][id*='ocorrenciaAjuizamento']")) {
                                const l = document.querySelector('label[for="' + r.id + '"]');
                                const txt = (l ? l.textContent : (r.closest('td') || {}).textContent || '').trim();
                                if (txt.toUpperCase().startsWith(lbl.toUpperCase())) { r.click(); return r.checked; }
                            }
                            return false;
                        }""",
                        _lbl_439,
                    )
                    if _ok_lbl:
                        self.log(f"    ✓ #80-CD Súmula 439 TST = {_lbl_439} (via label)")
                    else:
                        self.log(f"    🛑 #80-CD Súmula 439 NÃO aplicada (radio não confirmou) — "
                                 f"conferir manualmente: prévia pede {_lbl_439}")
        except Exception as _e:
            self.log(f"    ⚠ #80-CD Súmula 439: {_e}")

        if hasattr(p, "natureza_indenizatoria") and p.natureza_indenizatoria is not None:
            self._marcar_checkbox_se_diferente("naturezaIndenizatoria", p.natureza_indenizatoria)
        if hasattr(p, "deduzir_inss_recolhido") and p.deduzir_inss_recolhido is not None:
            self._marcar_checkbox_se_diferente("deduzirInssRecolhido", p.deduzir_inss_recolhido)
        if hasattr(p, "considerar_competencia_paga") and p.considerar_competencia_paga is not None:
            self._marcar_checkbox_se_diferente("considerarCompetenciaPaga", p.considerar_competencia_paga)

        # ─── 8. COMENTÁRIOS (textarea, sem AJAX) ───
        # O campo corta em 255 caracteres (limitarTextArea no onchange). A prévia
        # já chega dentro do limite (normalizer); aqui o bot só garante e CONFERE
        # o que ficou no campo — comentário cortado nunca passa em silêncio.
        if getattr(p, "comentarios", None):
            from modules.json_normalizer import limitar_comentario
            _com = limitar_comentario(str(p.comentarios))
            if _com != str(p.comentarios).strip():
                self.log(f"    ⚠ comentário de '{v.nome_pjecalc}' fora do limite de 255 caracteres "
                         f"({len(str(p.comentarios))}) — gravado encurtado: {_com!r}")
            self._setar_text_se_diferente("comentarios", _com)
            try:
                _lido = self._page.locator("[id$='comentarios']").first.input_value(timeout=1500)
                if _lido.strip() != _com:
                    self.log(f"    ⚠ comentário de '{v.nome_pjecalc}' não ficou como na prévia "
                             f"({len(_lido)} de {len(_com)} caracteres no campo)")
            except Exception:
                pass

        # Aguardar AJAX residual antes de o caller chamar Salvar
        self._aguardar_ajax(2000)

    # ─── #80-DM — Bases compostas: históricos ADICIONAIS na base da verba ────

    _JS_TABELA_HIST_VERBA_TEM = """(nome) => {
        // comparação SEM ACENTO (prévia ASCII × tabela acentuada) — #80-BS
        const norm = s => (s||'').normalize('NFD')
            .replace(/[\\u0300-\\u036f]/g,'')
            .replace(/\\s+/g,' ').trim().toUpperCase();
        const t = document.querySelector("[id$=':listagemHistoricosDaVerba']");
        if (!t) return false;
        const alvo = norm(nome);
        // igualdade EXATA por célula (não includes): 'COMISSOES' não pode
        // casar com uma linha 'COMISSOES RETIDAS'
        return [...t.querySelectorAll('tr')].some(r =>
            [...r.querySelectorAll('td')].some(td => norm(td.textContent) === alvo)
        );
    }"""

    _JS_SELECIONAR_BASE_HISTORICO = """(nome) => {
        const sel = document.querySelector("select[id$=':baseHistoricos']");
        if (!sel) return {ok: false, why: 'select não existe'};
        const norm = s => (s||'').normalize('NFD')
            .replace(/[\\u0300-\\u036f]/g,'')
            .replace(/\\s+/g,' ').trim().toUpperCase();
        const opts = [...sel.options];
        const wanted = opts.find(o => norm(o.textContent) === norm(nome));
        if (!wanted) return {ok: false, why: 'option não encontrada',
                             opts: opts.map(o => o.textContent.trim())};
        sel.value = wanted.value;
        sel.dispatchEvent(new Event('change', {bubbles: true}));
        return {ok: true, value: sel.value, label: wanted.textContent.trim()};
    }"""

    def _tabela_historicos_verba_tem(self, nome: str) -> bool:
        """Ground truth do bean: o histórico `nome` está na tabela
        `listagemHistoricosDaVerba` (Base de Cálculo da verba)?"""
        try:
            return bool(self._page.evaluate(self._JS_TABELA_HIST_VERBA_TEM, nome))
        except Exception:
            return False

    def _incluir_bases_compostas_historico(self, f, *, painel_historico: bool) -> None:
        """#80-DM (0001156-86, 15/09/2026): históricos ADICIONAIS da base composta.

        A prévia declara `formula_calculado.base_calculo.bases_compostas`
        (`[{verba, integralizar}]`) e o bot IGNORAVA o campo: o PJC saía com
        1 `HistoricoSalarialDaVerba` (SALARIO BASE) onde o PJC definitivo do
        calculista tinha SALARIO BASE + COMISSOES (13º e FÉRIAS + 1/3) —
        violação da fidelidade prévia↔automação.

        DOM (`verba-calculo.xhtml`, região HISTORICO_SALARIAL): o PJE-Calc soma
        N históricos à base REPETINDO `baseHistoricos` → `proporcionalizaHistorico`
        → `incluirBaseHistorico`; cada inclusão vira uma linha da tabela
        `listagemHistoricosDaVerba` (colunas Histórico Salarial / Proporcionalizar)
        — a mesma ground truth do bean usada p/ o histórico principal.

        Regras:
        - item cujo `verba` casa (sem acento/caixa) com o NOME de um histórico
          salarial da prévia → incluído com click NATIVO + verificação na
          tabela + retry ×3 (padrão do histórico principal);
        - `integralizar` NÃO existe p/ histórico no PJE-Calc (só p/ OUTRA VERBA,
          via `integralizarBase`); o histórico adicional recebe o MESMO
          Proporcionalizar da base (`base_calculo.proporcionaliza`) — é o que o
          PJC definitivo do 0001156-86 mostra (`aplicarProporcionalidade=false`
          nos dois históricos do 13º e das férias);
        - item que NÃO é histórico (soma de OUTRA VERBA à base:
          `baseVerbaDeCalculo` + `integralizarBase` + `incluirItemProp`) → 🛑 log
          explícito de NÃO suportado. NUNCA silencioso.
        """
        base = getattr(f, "base_calculo", None)
        itens = list(getattr(base, "bases_compostas", None) or [])
        if not itens:
            return

        import unicodedata as _ud_bc

        def _norm(s) -> str:
            s = "".join(
                c for c in _ud_bc.normalize("NFKD", str(s or ""))
                if not _ud_bc.combining(c)
            )
            return " ".join(s.split()).upper()

        hist_nomes: dict[str, str] = {}
        for h in (getattr(self.previa, "historico_salarial", None) or []):
            n = getattr(h, "nome", None)
            if n:
                hist_nomes[_norm(n)] = str(n).strip()
        principal = _norm(getattr(base, "historico_nome", "") or "")
        prop = getattr(base, "proporcionaliza", None)
        prop_val = prop.value if hasattr(prop, "value") else (str(prop) if prop else None)

        if not painel_historico:
            for it in itens:
                self.log(
                    f"    🛑 #80-DM base composta '{getattr(it, 'verba', '')}' NÃO aplicada — "
                    f"a base da verba não está em HISTORICO_SALARIAL no PJE-Calc "
                    f"(painel de históricos ausente); incluir manualmente"
                )
            return

        for it in itens:
            nome_raw = str(getattr(it, "verba", "") or "").strip()
            integ = getattr(it, "integralizar", None)
            integ = integ.value if hasattr(integ, "value") else integ
            chave = _norm(nome_raw)
            if not chave:
                self.log("    ⚠ #80-DM base composta sem nome de verba — ignorada")
                continue
            if chave not in hist_nomes:
                self.log(
                    f"    🛑 #80-DM base composta '{nome_raw}' NÃO é histórico salarial da "
                    f"prévia (históricos: {sorted(hist_nomes.values())}) — soma de OUTRA "
                    f"VERBA à base (baseVerbaDeCalculo/incluirItemProp) NÃO suportada pelo "
                    f"bot; incluir manualmente no PJE-Calc"
                )
                continue
            nome = hist_nomes[chave]
            if chave == principal:
                self.log(f"    ⊙ #80-DM base composta '{nome}' é o próprio histórico principal — skip")
                continue
            self.log(
                f"    ℹ #80-DM '{nome}': integralizar={integ} não existe p/ histórico no "
                f"PJE-Calc — Proporcionalizar segue o da base ({prop_val or 'atual do form'})"
            )
            if self._tabela_historicos_verba_tem(nome):
                self.log(f"    ⊙ #80-DM histórico adicional '{nome}' já na base da verba (skip incluir)")
                continue
            _ok = False
            for _t in range(1, 4):
                try:
                    r = self._page.evaluate(self._JS_SELECIONAR_BASE_HISTORICO, nome)
                    if not (r and r.get("ok")):
                        self.log(
                            f"    ⚠ #80-DM baseHistoricos='{nome}' NÃO selecionado (tent {_t}/3): "
                            f"{(r or {}).get('why')} opts={(r or {}).get('opts')}"
                        )
                        self._aguardar_ajax(2000)
                        self._page.wait_for_timeout(600)
                        continue
                    self._aguardar_ajax(2500)
                    if prop_val:
                        self._selecionar_se_diferente("proporcionalizaHistorico", prop_val)
                        self._aguardar_ajax(2000)
                    # click NATIVO (não JS btn.click — o bean não recebia o
                    # <a4j:commandLink>; padrão DOM≠bean já documentado).
                    self._page.locator(
                        "a[id$=':incluirBaseHistorico'], input[id$=':incluirBaseHistorico']"
                    ).first.click(timeout=5000)
                except Exception as _ce:
                    self.log(f"    ⚠ #80-DM incluir histórico '{nome}' (tent {_t}/3): {_ce}")
                self._aguardar_ajax(5000)
                self._page.wait_for_timeout(900)
                if self._tabela_historicos_verba_tem(nome):
                    _ok = True
                    self.log(f"    ✓ #80-DM histórico adicional '{nome}' CONFIRMADO na base da verba (tabela)")
                    break
                self.log(f"    ⚠ #80-DM histórico '{nome}' não apareceu na tabela (tent {_t}/3) — retry")
            if not _ok:
                self.log(
                    f"    🛑 #80-DM histórico adicional '{nome}' NÃO confirmado na base — "
                    f"PJC sairá com base INCOMPLETA (prévia ≠ automação)"
                )

    def _verba_periodo_curto(self, v) -> bool:
        """True se o período da verba é subconjunto ESTRITO do período do cálculo.

        Nesses casos o lançamento Expresso gerou ocorrências para o contrato
        INTEIRO e o ajuste de período deixa ocorrências antigas fora do range —
        Regerar com MANTER não as remove. É preciso SOBRESCREVER.

        Bug histórico (THAÍS 0000183-68, 10/06/2026): SALÁRIO RETIDO —
        DEZEMBRO/2024 (CALCULADO+MENSAL, período 01-31/12/2024 em contrato
        2023-2025) ficou com ocorrências mensais do contrato inteiro fora do
        período → "descompasso no período", liquidação travada, ajuste manual.
        Mesmo padrão do MP-1 (INDENIZAÇÃO INFORMADO+DESLIGAMENTO), mas para
        verbas CALCULADO que não são re-roteadas para Manual.
        """
        from datetime import datetime as _dt
        try:
            p = v.parametros
            vi = _dt.strptime(p.periodo_inicio, "%d/%m/%Y")
            vf = _dt.strptime(p.periodo_fim, "%d/%m/%Y")
            pc = self.previa.parametros_calculo
            ci = _dt.strptime(pc.data_inicio_calculo, "%d/%m/%Y")
            cf = _dt.strptime(
                pc.data_termino_calculo or pc.data_demissao, "%d/%m/%Y"
            )
            return vi > ci or vf < cf
        except Exception:
            return False

    def _aguardar_form_verba_paciente(self, contexto: str = "", max_ciclos: int = 9) -> bool:
        """#80-BY-2 (MARCELA 0000852-87, 23/07/2026): espera PACIENTE do form
        de Alteração da verba, SEM navegar.

        Para verbas pesadas (DIFERENÇA SALARIAL c/ 5 reflexos + históricos com
        evolução), o POST do linkParametrizar segura o lock @Synchronized do
        apresentadorVerbaDeCalculo 20–60s na VM pequena. Esperar só 10s e
        NAVEGAR (recovery LEVE/F+R) contende com o lock, mata a conversa
        (LockTimeoutException no render de getTitulo — java.log 23/07 confirma)
        e o ciclo F+R nunca converge (3 tentativas × 3 recoveries falharam).
        Mesma lição do poll #80-G, agora no nível do FORM.

        wait_for_selector NÃO emite requisições — esperar não contende.
        Bail antecipado se a página virar "Erro Interno" ou principal.jsf
        (conversa morta — esperar não recupera; recovery F+R é o caminho).
        Retorna True se o form renderizou (descricao/valorDevido visível).
        """
        for _t in range(1, max_ciclos + 1):
            try:
                self._page.wait_for_selector(
                    "input[id$=':descricao'], input[id$=':valorDevido']",
                    state="visible",
                    timeout=10000,
                )
                return True
            except Exception:
                try:
                    _st = self._page.evaluate(
                        """() => ({url: location.href,
                                   erro: /Erro Interno no Servidor/i.test(
                                       (document.body.innerText || '').slice(0, 600))})"""
                    )
                except Exception:
                    _st = {}
                if _st.get("erro") or "principal.jsf" in (_st.get("url") or ""):
                    self.log(
                        f"    ↪ #80-BY-2 erro/conversa morta na espera do form "
                        f"({contexto}) — indo à recovery"
                    )
                    return False
                if _t == 1 or _t % 3 == 0:
                    self.log(
                        f"    ⏳ #80-BY-2 form não renderizou ({contexto}) — "
                        f"A4J pesado em curso, aguardando {_t}/{max_ciclos} sem navegar"
                    )
        return False

    def _save_persistiu_por_releitura(self, v) -> bool:
        """#80-CO — o save de parâmetros valeu, mesmo sem mensagem de sucesso?

        Chamar SOMENTE depois do Cancelar: o form de Alteração é STICKY — com
        ele aberto, `_navegar_menu('li_calculo_verbas')` NÃO leva à listagem.
        Medido no 0000977-55 (04/09/2026): a releitura feita ANTES do Cancelar
        via `nLinks: 0, celulas: []` ainda em verba-calculo.jsf, e por isso não
        media nada.

        Por que vale a pena: o `#80-CN` mostrou que o servidor NÃO rejeita esse
        save — os campos ficam com os valores novos e não há erro de campo
        algum. Falta só a mensagem de sucesso, notoriamente instável neste form
        (outras verbas do mesmo cálculo também não a produzem). Se o período
        estiver gravado no bean, abortar seria descartar trabalho bom — foi o
        que manteve 19 processos com a verba rescisória no período do Expresso
        (contrato inteiro), que é o que o #80-CI denuncia.
        """
        # #80-CZ — VETO: o #80-CO só vale para o save SILENCIOSO (sem sucesso E
        # sem erro). Se o servidor RECUSOU explicitamente, confirmar por
        # releitura é falso-positivo: o período pode bater por já estar gravado
        # de uma execução anterior, enquanto o campo que faltava (a base
        # histórico) ficou por preencher.
        #
        # Medido no 0000228-38 (09/09/2026): o #80-N capturou "Campo
        # obrigatório: Histórico Salarial" e mesmo assim o #80-CO declarou
        # "CONFIRMADO por releitura" — o retry ×3 do #80-BY não engatou e a
        # liquidação travou em "Falta selecionar pelo menos um Histórico
        # Salarial para apurar o Valor Devido da Verba SALDO DE SALÁRIO".
        _msgs = list(getattr(self, "_msgs_save_falho", None) or [])
        if _msgs:
            import unicodedata as _ud
            def _n(t: str) -> str:
                return "".join(c for c in _ud.normalize("NFD", str(t))
                               if _ud.category(c) != "Mn").lower()
            _sinais = ("campo obrigat", "obrigatorio", "invalid", "incompativ",
                       "nao pode", "erro:", "erro.")
            _rej = [m for m in _msgs if any(x in _n(m) for x in _sinais)]
            if _rej:
                self.log(
                    f"    ✗ #80-CZ save de '{v.nome_pjecalc}' RECUSADO pelo "
                    f"servidor — releitura não confirma: {_rej[0][:120]}"
                )
                return False

        alvo = getattr(v.parametros, "periodo_inicio", None)
        if not alvo:
            return False
        try:
            lido = self._reler_periodo_da_verba(v)
        except Exception as e:
            self.log(f"    ⚠ #80-CO releitura pós-Cancelar: {str(e)[:120]}")
            return False
        if lido and lido.get("inicio") == alvo:
            self.log(
                f"    ✓ #80-CO save de '{v.nome_pjecalc}' CONFIRMADO por releitura "
                f"pós-Cancelar (período {lido['inicio']}→{lido.get('fim')}) — "
                f"só a mensagem de sucesso não apareceu"
            )
            return True
        if lido:
            self.log(
                f"    ✗ #80-CO '{v.nome_pjecalc}' NÃO persistiu: bean tem "
                f"{lido.get('inicio')}→{lido.get('fim')}, esperado {alvo}"
            )
        else:
            self.log(
                f"    ⚠ #80-CO releitura de '{v.nome_pjecalc}' INCONCLUSIVA — "
                f"abortando pelo caminho normal"
            )
        return False

    def _reler_periodo_da_verba(self, v) -> dict | None:
        """#80-CO — reabre o form de Parâmetros da verba e lê o período gravado.

        Ground truth do bean quando a mensagem de sucesso do save não aparece
        (ela é instável neste form). READ-ONLY: não altera nada; quem chama
        decide se houve save."""
        candidatos = [v.nome_pjecalc]
        if getattr(v, "expresso_alvo", None) and v.expresso_alvo != v.nome_pjecalc:
            candidatos.append(v.expresso_alvo)
        try:
            self._aguardar_servidor_ocioso(f"#80-CO reler '{v.nome_pjecalc}'")
        except Exception:
            pass
        self._navegar_menu("li_calculo_verbas")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1200)
        alvo = self._page.evaluate(
            """(cs) => {
                const ls = [...document.querySelectorAll('a.linkParametrizar')]
                    .filter(a => !a.id.includes(':listaReflexo:'));
                for (const a of ls) {
                    const tr = a.closest('tr'); if (!tr) continue;
                    for (const td of tr.querySelectorAll('td')) {
                        const t = (td.textContent || '').replace(/Exibir|Ocultar/gi, '').trim();
                        if (cs.some(c => c && t === c)) return a.id;
                    }
                }
                return null;
            }""",
            candidatos,
        )
        if not alvo:
            # #80-CO: após um save falho o bot ainda está NO FORM e a navegação
            # para a listagem pode não sair dele. Diagnosticar, não devolver
            # None mudo.
            try:
                _diag = self._page.evaluate(
                    """() => ({
                        url: location.pathname,
                        nLinks: document.querySelectorAll('a.linkParametrizar').length,
                        celulas: [...document.querySelectorAll('a.linkParametrizar')]
                            .slice(0, 8)
                            .map(a => {
                                const tr = a.closest('tr');
                                if (!tr) return '';
                                return [...tr.querySelectorAll('td')]
                                    .map(td => (td.textContent||'').replace(/Exibir|Ocultar/gi,'').trim())
                                    .filter(t => t).slice(0, 2).join('|');
                            })
                    })"""
                )
                self.log(f"      ℹ #80-CO releitura não achou '{v.nome_pjecalc}': {_diag}")
            except Exception:
                pass
            return None
        try:
            self._page.locator(f"a#{alvo.replace(':', chr(92) + ':')}").first.click(force=True)
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1200)
            self._page.wait_for_selector("[id$=':descricao']", timeout=10000)
        except Exception:
            return None
        return self._page.evaluate(
            """() => {
                const g = suf => {
                    const el = document.querySelector('[id$=":' + suf + '"]');
                    return el ? (el.value || '').trim() : null;
                };
                return {inicio: g('periodoInicialInputDate'),
                        fim: g('periodoFinalInputDate'),
                        descricao: g('descricao')};
            }"""
        )

    def _configurar_parametros_pos_expresso(self, v, marcar_reflexos: bool = False) -> None:
        """Ajustar parâmetros da verba pós-Expresso.

        marcar_reflexos=True (2ª passada): marca os checkboxes de reflexo
        após o anchor da listagem e ANTES do save (flush). Ver invariante
        v4–v9 no fase_verbas.

        DOM confirmado (PJE-Calc 2.15.1, institucional+Cidadão):
        - <a class="linkParametrizar" title="Parâmetros da Verba"> (verba principal)
        - <a class="linkOcorrencias" title="Ocorrências da Verba"> (ocorrências)
        - IDs JSF dinâmicos (j_id558 etc.) NÃO são confiáveis — usamos CLASSE CSS.
        - Reflexos têm linkParametrizar com title="Parametrizar" (SEM "da Verba")
          — disambiguar via id*=':listaReflexo:'.
        """
        # #80-CZ: zerar as mensagens JSF do save anterior — sem isso, um erro de
        # OUTRA verba vetaria a confirmação por releitura desta.
        self._msgs_save_falho = []
        # Setar nome da verba no contexto para que _vincular_cartao_ponto_quantidade
        # possa escolher a coluna correta do cartão (Hs EXT para HE, etc.)
        self._verba_atual_nome = v.nome_pjecalc or getattr(v, "expresso_alvo", None)
        # Match candidates: nome_pjecalc (custom) e expresso_alvo (canônico).
        # Para expresso_adaptado, o listing tem o nome canônico, não o adaptado.
        candidatos = [v.nome_pjecalc]
        if hasattr(v, "expresso_alvo") and v.expresso_alvo and v.expresso_alvo != v.nome_pjecalc:
            candidatos.append(v.expresso_alvo)
        self.log(f"  → Ajustar parâmetros: {v.nome_pjecalc} (busca: {candidatos})")
        # CRÍTICO (descoberto 19/05/2026 via Java logs):
        # NPE em ApresentadorVerbaDeCalculo.prepararMinicrudsDasBasesCadastradas:841
        # ao clicar linkParametrizar. Causa: bean Seam não inicializado
        # (verbaDeCalculoVO null) na conv após Recentes reabertura.
        # Fix: forçar iniciar() do apresentador via sidebar click ANTES de
        # cada linkParametrizar. O sidebar click invoca o factory @Begin
        # mapeado em pages.xml, garantindo bean fresco.
        # ⚠ #80-H: ANTES da navegação, esperar o servidor terminar a op pesada
        # da verba anterior (save+Regerar Drools). Navegar ocupado dispara
        # LockTimeout que MATA a conversa (Recentes vazio = irreabrível). Esta
        # é a causa raiz COMUM dos 2 modos de "listagem fantasma".
        self._aguardar_servidor_ocioso(contexto=f"pré-listagem {v.nome_pjecalc}")
        try:
            self._navegar_menu_via_click("li_calculo_verbas")
            # ⚠ FIX #71: o sidebar click é navegação Seam REAL — aguardar o
            # documento carregar ANTES do wait_for_function/evaluate, senão o
            # evaluate corre contra a navegação em curso e morre com
            # "Execution context was destroyed" (processo 0000610-31, o 13º
            # ficou sem base por causa dessa corrida).
            try:
                self._page.wait_for_load_state("domcontentloaded", timeout=8000)
            except Exception:
                pass
            # Aguardar página estabilizar + listagem aparecer
            try:
                self._page.wait_for_function(
                    """() => document.querySelectorAll('a.linkParametrizar').length > 0""",
                    timeout=15000,
                )
            except Exception:
                pass
            self._page.wait_for_timeout(2000)
        except Exception as e:
            self.log(f"    ⚠ re-init bean (sidebar verbas): {e}")
        # ⚠ #80-D (0000715-08): após saves/Regerar, a conv corrente frequentemente
        # devolve a listagem de verbas VAZIA (Seam EPC stale) — o que fazia o loop
        # de REFLEXOS abaixo (ex.: FGTS sobre HE 50%) rodar numa listagem vazia e
        # FALHAR, e só depois (no click de Parâmetros) a recovery Fechar+Reabrir
        # rodava. Fix: detectar listagem vazia AQUI e fazer Fechar+Reabrir
        # PROATIVO, ANTES dos reflexos — assim reflexos E parâmetros rodam numa
        # listagem populada. (A recovery reativa do click de Parâmetros é
        # mantida como rede de segurança.)
        try:
            _n_links = self._page.evaluate(
                "() => document.querySelectorAll('a.linkParametrizar').length"
            )
        except Exception:
            _n_links = 0
        if not _n_links:
            # DIAG #80-F (GEOVANA): capturar POR QUE a listagem vem vazia —
            # cálculo carregado? página certa? tabela presente / "nenhum
            # registro"? — para distinguir (a) calc não carregado na conv,
            # (b) bean query vazia, (c) erro de render.
            try:
                _diag = self._page.evaluate(
                    """() => {
                        const url = location.href;
                        const txt = (document.body.innerText || '');
                        // breadcrumb/título com o nº do processo = calc carregado?
                        const temProc = /\\d{7}-\\d{2}\\.\\d{4}\\.5\\.\\d{2}\\.\\d{4}/.test(txt);
                        // tabela de verbas (rich:dataTable) presente?
                        const tabelas = [...document.querySelectorAll('table')]
                            .filter(t => (t.id||'').includes('listagem') || (t.className||'').toLowerCase().includes('datatable'));
                        const nTab = tabelas.length;
                        const nRows = tabelas.reduce((a,t)=>a + t.querySelectorAll('tr').length, 0);
                        // mensagens típicas
                        const semReg = /nenhum registro|não há|vazia/i.test(txt);
                        const erro = /erro|exception|indispon/i.test(txt.slice(0,400));
                        // botão Expresso presente (estamos na página de verbas)?
                        const expresso = !!document.querySelector("[id$='lancamentoExpresso']");
                        // amostra de selects (saber se é principal.jsf/Recentes)
                        const incluir = !!document.querySelector("[id$=':incluir']");
                        return {url: url.slice(-60), temProc, nTab, nRows, semReg, erro, expresso, incluir,
                                bodyLen: txt.length, body0: txt.slice(0,120).replace(/\\s+/g,' ')};
                    }"""
                )
                self.log(f"    🔬 [DIAG-#80-F listagem vazia] {_diag}")
            except Exception as _edf:
                self.log(f"    🔬 [DIAG-#80-F] falha: {_edf}")
                _diag = {}
            # ⚠ #80-G (GEOVANA 0000627-04, RAIZ DEFINITIVA da "listagem fantasma"):
            # o java.log revelou que a página vazia é, na verdade, a página
            # "Erro Interno no Servidor" devolvida por
            #   org.jboss.seam.core.LockTimeoutException: could not acquire lock
            #   on @Synchronized component: apresentadorVerbaDeCalculo
            # verba-calculo.jsf renderiza via #{apresentadorVerbaDeCalculo.*},
            # que é @Synchronized (timeout da ANOTAÇÃO = 1000ms, NÃO ajustável
            # via components.xml/concurrent-request-timeout — verificado: lock
            # falha mesmo com 120000). Numa VM pequena, um save/Regerar pesado
            # ainda está fazendo flush (FlushMode=AUTO) quando o bot navega para
            # a listagem → a render espera 1s, falha e o servidor devolve a
            # página de erro. O Fechar+Reabrir pesado abaixo DISPARA MAIS
            # requisições concorrentes → realimenta o LockTimeout (loop visto
            # nos runs run_E/H: 0 "Parâmetros salvos" em 596 linhas).
            # Fix correto e barato: ao detectar a página de erro (LockTimeout),
            # apenas ESPERAR o detentor liberar o lock e RECARREGAR a MESMA URL.
            # Sem novas conversas, sem contenção adicional.
            _recuperado_leve = False
            _eh_pagina_erro = bool(
                isinstance(_diag, dict) and _diag.get("erro")
                and not _diag.get("temProc") and (_diag.get("bodyLen") or 0) < 400
                and not _diag.get("expresso") and not _diag.get("incluir")
            )
            if _eh_pagina_erro:
                import re as _re80g
                _m = _re80g.search(r"conversationId=(\d+)", self._page.url or "")
                _conv = _m.group(1) if _m else (self._calculo_conversation_id or "")
                _url_verba = (
                    f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                    f"?conversationId={_conv}"
                )
                # Poll PACIENTE de intervalo fixo: a operação pesada (gerar
                # ocorrências mensais c/ Drools p/ HE 50% + reflexos) segura o
                # lock 20–40s na VM pequena — comprovado: 3 reloads em ~21s
                # falhavam. Espera-se o lock LIBERAR na MESMA conversa (a op
                # termina e committa — não está travada: o F+R do run_H via a
                # listagem populada depois). Poll a cada 4s até ~84s pega a
                # liberação em <=4s e QUEBRA o loop F+R-e-recontende (sem
                # abandonar a conversa, a próxima op não acha nada concorrente).
                _MAX_TENT_LOCK = 21  # ~21 × 4s ≈ 84s
                for _tent_lock in range(1, _MAX_TENT_LOCK + 1):
                    if _tent_lock == 1 or _tent_lock % 4 == 0:
                        self.log(
                            f"    ⏳ #80-G LockTimeout (apresentadorVerbaDeCalculo) — "
                            f"aguardando lock liberar + reload {_tent_lock}/{_MAX_TENT_LOCK} (sem F+R)"
                        )
                    self._page.wait_for_timeout(4000)
                    try:
                        self._page.goto(_url_verba, wait_until="domcontentloaded",
                                        timeout=20000)
                    except Exception:
                        continue
                    try:
                        self._page.wait_for_function(
                            "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                            timeout=12000,
                        )
                    except Exception:
                        pass
                    _n_leve = self._page.evaluate(
                        "() => document.querySelectorAll('a.linkParametrizar').length"
                    )
                    if _n_leve:
                        _recuperado_leve = True
                        self.log(
                            f"    ✓ #80-G listagem recuperada via reload leve "
                            f"({_n_leve} verba(s)) — lock liberado, sem F+R"
                        )
                        break
            if _recuperado_leve:
                pass  # listagem populada sem F+R; segue para reflexos/parâmetros
            else:
                self.log(
                    f"    ⚠ #80-D listagem vazia pós-navegação ({v.nome_pjecalc}) — "
                    f"Fechar+Reabrir proativo antes de reflexos/parâmetros"
                )
                try:
                    if self._fechar_e_reabrir_calculo(
                        f"listagem vazia pré-parâmetros ({v.nome_pjecalc})"
                    ):
                        self._navegar_menu_via_click("li_calculo_verbas")
                        try:
                            self._page.wait_for_load_state("domcontentloaded", timeout=8000)
                        except Exception:
                            pass
                        if ("verba-calculo.jsf" not in (self._page.url or "")
                                and self._calculo_conversation_id):
                            self._page.goto(
                                f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                                f"?conversationId={self._calculo_conversation_id}",
                                wait_until="domcontentloaded", timeout=20000,
                            )
                        try:
                            self._page.wait_for_function(
                                "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                                timeout=15000,
                            )
                        except Exception:
                            pass
                        self._page.wait_for_timeout(1500)
                        _n2 = self._page.evaluate(
                            "() => document.querySelectorAll('a.linkParametrizar').length"
                        )
                        self.log(f"    ℹ #80-D pós-recovery proativo: {_n2} verba(s) na listagem")
                except Exception as _ed:
                    self.log(f"    ⚠ #80-D recovery proativo: {_ed}")
        # ⚠ REFLEXOS quando marcar_reflexos=True (2ª chamada do fase_verbas):
        # marcados AQUI, após o anchor wait_for linkParametrizar (listagem
        # garantidamente válida — runs v7/v8 provaram que fora deste método
        # a listagem vem vazia pós-reabertura) e ANTES do save logo abaixo
        # (flush da conversa Seam — runs v4/v5 provaram que sem save
        # posterior o checkbox se perde no Fechar+Reabrir).
        # (v9 estável: marcar SEMPRE — a 2ª passada da v10 perdeu o AVISO e
        # não alterou os valores das ocorrências; a ordem de ativação não é
        # o fator. Mantido o parâmetro para compat.)
        # #80-J: reflexos CHECKBOX agora (não navegam); reflexos MANUAL são
        # DEFERIDOS p/ DEPOIS da config do principal (criá-los navega p/ fora da
        # listagem e o principal perderia a quantidade — ver _configurar_reflexo).
        _manuais_deferidos = []
        for _r in getattr(v, "reflexos", None) or []:
            try:
                self._configurar_reflexo(v, _r, coletar_manual_em=_manuais_deferidos)
            except Exception as _e:
                self.log(f"    ⚠ Falha reflexo '{getattr(_r, 'nome', '?')}': {_e}")
        # #80-AQ (RODRIGO 0000905-05): desmarcar reflexos AUTO-GERADOS pelo
        # PJE-Calc que NÃO estão na prévia (over-emissão — ex.: "MULTA 477 SOBRE
        # HE" ativado automaticamente quando há verba principal MULTA 477 + HE).
        # Regra do usuário: reflexo só se a sentença determinar. Feito ANTES do
        # save de parâmetros para persistir junto.
        try:
            _n_extra = self._desmarcar_reflexos_extras(v)
            if _n_extra:
                self.log(f"    🧹 #80-AQ {_n_extra} reflexo(s) extra(s) auto-gerado(s) "
                         "desmarcado(s) (não estavam na prévia)")
        except Exception as _e:
            self.log(f"    ⚠ #80-AQ desmarcar extras: {str(_e)[:120]}")
        # ⚠ #80-H (GEOVANA): os reflexos acima fazem SAVES pesados (reflexo
        # Manual c/ fórmula, Regerar). Se o click de Parâmetros (que abre o
        # FORM da verba, lendo apresentadorVerbaDeCalculo) disparar enquanto
        # esses saves ainda finalizam, o form NÃO carrega ("wait_for descricao
        # visível falhou") → _configurar_quantidade_radio nunca roda → HORAS
        # EXTRAS 50%/ADICIONAL NOTURNO saem com quantidade=0 (run_K). Esperar
        # o servidor ficar ocioso ANTES de abrir o form (mesma causa raiz comum
        # da listagem fantasma, agora no nível do FORM).
        self._aguardar_servidor_ocioso(contexto=f"pré-form {v.nome_pjecalc}")
        # ⚠ #80-I (GEOVANA 0000627-04, run_K/L): reflexos MANUAL (RSR/FGTS
        # criados como verba própria) NAVEGAM para o form do reflexo, SAINDO da
        # listagem. Sem re-ancorar, o match exact-cell do PRINCIPAL abaixo não
        # acha `a.linkParametrizar` (estamos num form, não na listagem) → o form
        # principal NUNCA abre → a quantidade da verba (HE 50%=157,5 /
        # ADICIONAL NOTURNO=80) nunca é setada (qtd=0 na liquidação). Verbas sem
        # reflexo Manual (ex.: INTERVALO) já estão na listagem e funcionam — por
        # isso só HE 50%/ADICIONAL falhavam. Fix: re-ancorar na listagem se não
        # estivermos vendo linkParametrizar. (O gate de servidor ocioso acima
        # garante que a re-navegação não contende com o save do reflexo.)
        try:
            _na_listagem = self._page.evaluate(
                "() => document.querySelectorAll('a.linkParametrizar').length > 0"
            )
        except Exception:
            _na_listagem = False
        if not _na_listagem:
            self.log(
                f"    ↪ #80-I re-ancorar listagem após reflexos Manual "
                f"(p/ abrir o form principal de {v.nome_pjecalc})"
            )
            # PACIENTE: a re-navegação pode bater no LockTimeout (o save do
            # reflexo Manual ainda segura o lock — o gate networkidle não
            # detecta o lock retido após a resposta). Retry da nav até o lock
            # liberar (poll), em vez de desistir em 15s e pular a verba.
            _reanc_ok = False
            for _t_reanc in range(1, 13):  # ~12 × ~6s ≈ 72s
                try:
                    self._navegar_menu_via_click("li_calculo_verbas")
                    self._page.wait_for_function(
                        "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                        timeout=5000,
                    )
                    _reanc_ok = True
                    break
                except Exception:
                    if _t_reanc == 1 or _t_reanc % 3 == 0:
                        self.log(
                            f"    ⏳ #80-I re-ancorar: listagem ainda não renderizou "
                            f"(lock?) — retry {_t_reanc}/12"
                        )
                    self._page.wait_for_timeout(4000)
            if _reanc_ok:
                self._page.wait_for_timeout(1200)
                self.log(f"    ✓ #80-I listagem re-ancorada p/ {v.nome_pjecalc}")
            else:
                self.log(
                    f"    ⚠ #80-I re-ancorar falhou após 12 tentativas "
                    f"({v.nome_pjecalc}) — click de Parâmetros pode pular a verba"
                )
        # ESTRATÉGIA DEFINITIVA (confirmada via inspeção DOM 17/05/2026):
        # Os links têm onclick = "A4J.AJAX.Submit('formulario', event, {...
        # parameters: {'<id>':'<id>'}}); return false;". Clicks programáticos
        # (a.click(), dispatchEvent, onclick.call, hover+click via Playwright)
        # NÃO disparavam a submission — o browser seguia href="#irTopoPagina"
        # antes do onclick conseguir cancelar.
        #
        # SOLUÇÃO: chamar A4J.AJAX.Submit() diretamente como função JS global
        # (exposta pelo RichFaces 3.3.3). Independe de evento trusted ou
        # navegação default. Confirmado: chama jsfcljs interno corretamente
        # e o servidor renderiza o form de Alteração.
        # NOVO 19/05/2026: usar click nativo Playwright via locator.
        # Antes: JS `new Function('event', onclickStr).call(a, ev)` engolia
        # o `return false` final do onclick, fazendo o browser navegar para
        # href='#irTopoPagina' e interromper o ciclo AJAX. Vídeo do usuário
        # mostrou que o flow precisa de click REAL para o form de Alteração
        # carregar. Localizamos o ID com JS, depois Playwright clica.
        # CRÍTICO (descoberto 21/05/2026 via análise log SSE):
        # O match anterior (tr.textContent.includes) era catastrófico porque
        # TR de HE 50% contém reflexos como "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%".
        # Bot buscando "FÉRIAS + 1/3" matchava TR de HE 50%, clicava no
        # linkParametrizar dela, renomeava descricao para "FÉRIAS + 1/3" →
        # transformava HE 50% em FÉRIAS+1/3 no DB.
        # FIX: usar a CÉLULA específica da verba principal (verba-calculo.xhtml
        # linha 75-77: <rich:column><h:outputText value="#{item.nome}"/></rich:column>)
        # e fazer match EXATO no texto da célula, não no TR inteiro.
        # Estrutura DOM: rich:dataTable id="listagem" → rich:columnGroup → linha
        # principal tem 4 colunas: [checkbox] [actions/linkParametrizar] [nome] [Exibir]
        link_id_res = self._page.evaluate(
            """(candidatos) => {
                const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                // Iterar SOMENTE pelas linhas principais da listagem (não de reflexos)
                // linkParametrizar de verba principal tem id sem ":listaReflexo:"
                const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                    .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                for (const alvo of candidatos) {
                    const alvoN = norm(alvo);
                    for (const link of linksMain) {
                        // Encontrar a célula de nome (3ª coluna na mesma row do link)
                        const tr = link.closest('tr');
                        if (!tr) continue;
                        // Pegar todas as <td> do TR pai (que contém colunas da linha)
                        const tds = tr.querySelectorAll('td');
                        // Procurar td com texto EXATAMENTE igual ao alvo (não substring)
                        let matched = false;
                        for (const td of tds) {
                            // outputText fica direto no td ou em span/div interno
                            // Verificar texto direto (excluindo filhos com classe linkDestinacoes)
                            const tdText = norm(td.textContent.replace(/Exibir|Ocultar/gi, ''));
                            if (tdText === alvoN) { matched = true; break; }
                        }
                        if (matched) {
                            return {id: link.id, via: 'exact-cell:'+alvo};
                        }
                    }
                }
                return null;
            }""",
            candidatos,
        )
        clicou = None
        if link_id_res:
            lid = link_id_res["id"]
            # CRÍTICO (descoberto 20/05/2026 via Chrome MCP):
            # `element.click()` puro do DOM JS funciona perfeitamente — o browser
            # dispara o `onclick` handler `A4J.AJAX.Submit(...); return false;` e
            # interpreta o `return false` como preventDefault, cancelando a
            # navegação `href="#irTopoPagina"` ANTES dela acontecer. AJAX é
            # processado limpo e o form de Alteração renderiza.
            #
            # Playwright `locator.click(force=True)` em ambiente headless tem
            # comportamento sutilmente diferente — em testes o form não carregava.
            # Já o `new Function('event', onclickStr).call(a, ev)` executa o JS
            # do onclick mas SEM contexto de evento real → A4J.AJAX.Submit pode
            # falhar internamente ao ler event.target.
            #
            # Estratégia primária: JS `element.click()` (confirmado funcional via
            # Chrome MCP). Fallback: onclick-exec via new Function.
            clicou = self._page.evaluate(
                """(lid) => {
                    const a = document.getElementById(lid);
                    if (!a) return null;
                    try { a.click(); return 'js-click'; }
                    catch (e) {
                        const onclickStr = a.getAttribute('onclick') || '';
                        if (!onclickStr) return null;
                        try {
                            const ev = new MouseEvent('click', {bubbles:true,cancelable:true,view:window});
                            new Function('event', onclickStr).call(a, ev);
                            return 'onclick-exec';
                        } catch (_) { return null; }
                    }
                }""",
                lid,
            )
            if clicou:
                clicou = link_id_res["via"] + ":" + clicou
            else:
                # Último fallback: Playwright force click
                try:
                    self._page.locator(f'[id="{lid}"]').click(force=True, timeout=6000)
                    clicou = link_id_res["via"] + ":playwright-force"
                except Exception as e:
                    self.log(f"    ⚠ Playwright click force também falhou: {e}")
        if not clicou:
            # Diagnóstico: dump tabela atual para identificar mismatch
            diag = self._page.evaluate(
                """() => {
                    const trs = [...document.querySelectorAll('tr')];
                    return trs.filter(tr => tr.querySelector('a.linkParametrizar'))
                        .slice(0, 15)
                        .map(tr => (tr.textContent||'').replace(/\\s+/g,' ').trim().slice(0, 100));
                }"""
            )
            self.log(f"  ⚠ Verba não encontrada na listagem: {v.nome_pjecalc}")
            self.log(f"     TRs com Parâmetros visíveis: {diag}")
            # ⚠ AUTO-RECOVERY (23/05/2026): se listagem está VAZIA (não é
            # mismatch de nome, são 0 TRs), tentar Fechar+Reabrir +
            # 1 retry. Frequentemente o cálculo TEM as verbas no DB mas
            # a conv corrente está corrompida (Seam EPC saturated).
            if not diag:  # 0 TRs com linkParametrizar — listagem vazia
                # ⚠ #80-G (GEOVANA): a "listagem vazia" aqui costuma ser a
                # página "Erro Interno no Servidor" do LockTimeoutException no
                # @Synchronized apresentadorVerbaDeCalculo (timeout 1000ms da
                # anotação — ver _configurar_parametros_pos_expresso). O
                # Fechar+Reabrir abaixo dispara mais requisições concorrentes e
                # realimenta o lock. ANTES dele: esperar o lock liberar +
                # recarregar a MESMA URL (sem nova conversa) e re-tentar o match.
                import re as _re80g2
                _m = _re80g2.search(r"conversationId=(\d+)", self._page.url or "")
                _conv = _m.group(1) if _m else (self._calculo_conversation_id or "")
                # Poll PACIENTE (ver #80-G em _configurar_parametros_pos_expresso):
                # a op pesada segura o lock 20–40s; poll a cada 4s até ~84s pega
                # a liberação na MESMA conversa e quebra o loop F+R-e-recontende.
                _MAX_TENT_LK = 21  # ~21 × 4s ≈ 84s
                for _tent_lk in range(1, _MAX_TENT_LK + 1):
                    if not _conv:
                        break
                    if _tent_lk == 1 or _tent_lk % 4 == 0:
                        self.log(
                            f"    ⏳ #80-G listagem vazia ({v.nome_pjecalc}) — aguardar "
                            f"lock + reload leve {_tent_lk}/{_MAX_TENT_LK} (sem F+R)"
                        )
                    self._page.wait_for_timeout(4000)
                    try:
                        self._page.goto(
                            f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                            f"?conversationId={_conv}",
                            wait_until="domcontentloaded", timeout=20000,
                        )
                    except Exception:
                        continue
                    # ⚠ #80-G v3 (run_J GEOVANA): há DOIS modos de "listagem
                    # vazia". (1) LockTimeout → fica em verba-calculo.jsf com a
                    # página de erro: vale esperar (poll). (2) Conversa Seam
                    # MORTA → o goto REDIRECIONA para principal.jsf: a conv não
                    # volta por reload, só via Recentes (nova conv). Detectar o
                    # redirect e BAILAR já p/ o F+R, sem gastar 84s recarregando
                    # uma conversa morta (run_J: 6 verbas × 84s desperdiçados).
                    if "principal.jsf" in (self._page.url or ""):
                        self.log(
                            f"    ↪ #80-G conversa morta (redirect→principal.jsf) "
                            f"em '{v.nome_pjecalc}' — reload não recupera; indo ao F+R"
                        )
                        break
                    try:
                        self._page.wait_for_function(
                            "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                            timeout=12000,
                        )
                    except Exception:
                        pass
                    _clk_leve = self._page.evaluate(
                        """(candidatos) => {
                            const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                            const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                                .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                            for (const alvo of candidatos) {
                                const alvoN = norm(alvo);
                                for (const link of linksMain) {
                                    const tr = link.closest('tr');
                                    if (!tr) continue;
                                    for (const td of [...tr.querySelectorAll('td')]) {
                                        const tdText = norm(td.textContent.replace(/Exibir|Ocultar/gi, ''));
                                        if (tdText === alvoN) {
                                            if (link.onclick) { link.onclick(new Event('click')); }
                                            else { link.click(); }
                                            return alvo;
                                        }
                                    }
                                }
                            }
                            return null;
                        }""",
                        candidatos,
                    )
                    if _clk_leve:
                        self.log(
                            f"    ✓ #80-G Click Parâmetros via reload leve "
                            f"(matched='{_clk_leve}') — lock liberado, sem F+R"
                        )
                        self._aguardar_ajax(8000)
                        clicou = "retry-leve-80G"
                        break
                if clicou:
                    pass  # recuperado sem F+R; segue para o wait_for descricao
                else:
                  self.log(f"  → Listagem vazia detectada — Fechar+Reabrir + retry")
                  try:
                    if self._fechar_e_reabrir_calculo(f"recovery listagem vazia ({v.nome_pjecalc})"):
                        # Re-navegar verbas + retry click Parâmetros
                        self._navegar_menu_via_click("li_calculo_verbas")
                        self._aguardar_ajax(8000)
                        self._page.wait_for_timeout(1500)
                        # Tentar URL goto se não estamos em verba-calculo.jsf
                        if "verba-calculo.jsf" not in self._page.url and self._calculo_conversation_id:
                            self._page.goto(
                                f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                                f"?conversationId={self._calculo_conversation_id}",
                                wait_until="domcontentloaded", timeout=20000,
                            )
                            self._aguardar_ajax(8000)
                        # Re-tentar click Parâmetros — usa MESMA lógica do
                        # click inicial (linksMain sem :listaReflexo: + EXACT
                        # match). includes() pegava reflexos por substring.
                        clicou_retry = self._page.evaluate(
                            """(candidatos) => {
                                const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                                const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                                    .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                                for (const alvo of candidatos) {
                                    const alvoN = norm(alvo);
                                    for (const link of linksMain) {
                                        const tr = link.closest('tr');
                                        if (!tr) continue;
                                        const tds = [...tr.querySelectorAll('td')];
                                        for (const td of tds) {
                                            const tdText = norm(td.textContent.replace(/Exibir|Ocultar/gi, ''));
                                            if (tdText === alvoN) {
                                                if (link.onclick) { link.onclick(new Event('click')); }
                                                else { link.click(); }
                                                return alvo;
                                            }
                                        }
                                    }
                                }
                                return null;
                            }""",
                            candidatos,
                        )
                        if clicou_retry:
                            self.log(f"    ✓ Click Parâmetros via retry pós Fechar+Reabrir (matched='{clicou_retry}')")
                            self._aguardar_ajax(8000)
                            clicou = "retry-pos-FR"
                        else:
                            self.log(f"    ⚠ Retry pós Fechar+Reabrir também não achou {candidatos}")
                            # #80-BY: propagar p/ o retry ×3 do fase_verbas
                            raise ParametrosVerbaAbortadosError(
                                f"retry pós F+R não achou {candidatos}"
                            )
                    else:
                        raise ParametrosVerbaAbortadosError(
                            "F+R falhou na recovery de listagem vazia"
                        )
                  except ParametrosVerbaAbortadosError:
                    raise
                  except Exception as e:
                    self.log(f"    ⚠ Recovery listagem vazia falhou: {e}")
                    raise ParametrosVerbaAbortadosError(
                        f"recovery listagem vazia falhou: {e}"
                    )
            else:
                # #80-BY: listagem POPULADA mas a verba não deu match — antes era
                # `return` silencioso e a verba ficava sem parâmetros/base.
                raise ParametrosVerbaAbortadosError(
                    f"verba não encontrada na listagem populada: {candidatos}"
                )
        self.log(f"    ✓ Click Parâmetros via estratégia: {clicou}")
        self._aguardar_ajax(8000)
        # CRÍTICO: aguardar o form de Alteração carregar. Sem isso, o caller
        # tenta preencher na listagem ainda (sem campos de form) e o save flex
        # falha porque a listagem não tem botão Salvar. Sinal definitivo:
        # input formulario:descricao OU formulario:valorDevido visível.
        try:
            # #80-BY-2: espera paciente (~90s) — verba pesada segura o lock
            # @Synchronized e o form demora; navegar cedo matava a conversa.
            if not self._aguardar_form_verba_paciente(contexto=v.nome_pjecalc):
                raise TimeoutError("form não visível após espera paciente #80-BY-2")
            self.log("    ✓ form de Alteração da verba carregado (descricao visível)")
        except Exception:
            # Diagnóstico: dumpar o que está na página atual
            try:
                _diag = self._page.evaluate(
                    """() => {
                        const inputs = [...document.querySelectorAll('input,select')]
                            .map(e => e.id || e.name).filter(Boolean).slice(0, 20);
                        const btns = [...document.querySelectorAll('input[type=submit],button')]
                            .map(b => b.value || b.textContent || b.id).filter(Boolean).slice(0, 10);
                        return {url_tail: location.href.split('/').slice(-2).join('/'),
                                inputs: inputs, botoes: btns,
                                tem_descricao: !!document.querySelector('input[id$=":descricao"]'),
                                tem_salvar: !!document.querySelector('input[id$=":salvar"]')};
                    }"""
                )
                self.log(f"    ⚠ wait_for descricao visível falhou em 10s — diag={_diag}")
                # ⚠ FALLBACK (23/05/2026): às vezes o input descricao está no
                # DOM mas Playwright reporta "not visible" (CSS animation,
                # parent panel transition, etc.). Se tem_descricao=True E
                # tem_salvar=True, ASSUMIR form carregado e prosseguir.
                if _diag.get("tem_descricao") and _diag.get("tem_salvar"):
                    self.log("    ℹ Fallback: tem_descricao+tem_salvar=True — prosseguindo (Playwright visibility false-negative)")
                else:
                    # ⚠ RECOVERY (23/05/2026): às vezes o click Parâmetros
                    # redireciona para principal.jsf (Seam fechou conv
                    # spontaneamente). URL não é verba-calculo.jsf E não
                    # tem form. Recuperar via Fechar+Reabrir + re-click.
                    url_tail = _diag.get("url_tail", "")
                    # #80-Z (REGINALDO 0001876-87, 30/06/2026): o form de Alteração
                    # NÃO carregou. ANTES recuperava SÓ em wrong-page (principal.jsf);
                    # quando a URL seguia em verba-calculo.jsf (form não renderizou,
                    # listagem persistiu por lock A4J transitório) caía no `return`
                    # SILENCIOSO abaixo → a verba era PULADA sem ajustar parâmetros.
                    # Para CALCULADO (ex.: 13º) isso deixa a base histórico sem
                    # selecionar → liquidação bloqueada ("Falta selecionar Histórico
                    # Salarial"). Agora SEMPRE tenta recovery (LEVE goto + re-click,
                    # depois F+R). NÃO REVERTER para o gate wrong-page-only.
                    if True:
                        if "principal.jsf" in url_tail or "verba-calculo.jsf" not in url_tail:
                            self.log(f"    → Detectado redirect para wrong page ({url_tail})")
                        else:
                            self.log(f"    → Form não carregou em verba-calculo.jsf ({url_tail[-40:]}) — recovery #80-Z")
                        # ⚠ ESTRATÉGIA OTIMIZADA (24/05/2026): ANTES de F+R
                        # (que pode pegar cálculo errado do Recentes), tentar
                        # SIMPLES URL goto para verba-calculo.jsf?conv={pre}
                        # onde pre = a conv ANTES do redirect. Geralmente a
                        # conv pré-redirect tem o cálculo correto.
                        if self._calculo_conversation_id:
                            try:
                                self.log(f"    → Tentando recovery LEVE: URL goto verba-calculo.jsf?conv={self._calculo_conversation_id}")
                                self._page.goto(
                                    f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                                    f"?conversationId={self._calculo_conversation_id}",
                                    wait_until="domcontentloaded", timeout=15000,
                                )
                                self._aguardar_ajax(8000)
                                self._page.wait_for_timeout(1500)
                                # Tentar click Parâmetros DIRETO (sem F+R)
                                clicou_leve = self._page.evaluate(
                                    """(candidatos) => {
                                        const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                                        const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                                            .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                                        for (const alvo of candidatos) {
                                            const alvoN = norm(alvo);
                                            for (const link of linksMain) {
                                                const tr = link.closest('tr');
                                                if (!tr) continue;
                                                const tds = [...tr.querySelectorAll('td')];
                                                for (const td of tds) {
                                                    const tdText = norm(td.textContent.replace(/Exibir|Ocultar/gi, ''));
                                                    if (tdText === alvoN) {
                                                        if (link.onclick) { link.onclick(new Event('click')); }
                                                        else { link.click(); }
                                                        return alvo;
                                                    }
                                                }
                                            }
                                        }
                                        return null;
                                    }""",
                                    candidatos,
                                )
                                if clicou_leve:
                                    self.log(f"    ✓ Recovery LEVE bem-sucedido (matched='{clicou_leve}') — pulando F+R")
                                    self._aguardar_ajax(8000)
                                    # #80-BY-2: espera paciente também aqui
                                    if self._aguardar_form_verba_paciente(
                                        contexto=f"recovery LEVE {v.nome_pjecalc}"
                                    ):
                                        self.log("    ✓ form carregado após recovery LEVE")
                                        clicou = "recovery-leve-goto"
                                        # Continuar com o flow normal (skipping outer return)
                                    else:
                                        self.log("    ⚠ form não visível após recovery LEVE — escalando para F+R")
                                        clicou_leve = None
                            except Exception as _e:
                                self.log(f"    ⚠ Recovery LEVE falhou: {_e}")
                                clicou_leve = None
                        else:
                            clicou_leve = None
                        if clicou_leve:
                            # Recovery LEVE deu certo, pular F+R e seguir flow
                            pass
                        else:
                            # Recovery PESADO (F+R + Recentes) — última opção
                            self.log(f"    → Escalando para F+R + retry (Recentes pode pegar cálculo errado)")
                        try:
                            # Skip F+R se LEVE já resolveu
                            if clicou_leve:
                                raise StopIteration("LEVE resolveu")
                            if self._fechar_e_reabrir_calculo(f"recovery wrong-page ({v.nome_pjecalc})"):
                                self._navegar_menu_via_click("li_calculo_verbas")
                                self._aguardar_ajax(8000)
                                self._page.wait_for_timeout(1500)
                                if "verba-calculo.jsf" not in self._page.url and self._calculo_conversation_id:
                                    self._page.goto(
                                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                                        f"?conversationId={self._calculo_conversation_id}",
                                        wait_until="domcontentloaded", timeout=20000,
                                    )
                                    self._aguardar_ajax(8000)
                                # #80-AA (REGINALDO 0001876-87, 30/06/2026): aguardar a
                                # listagem POPULAR (linkParametrizar presente) antes do
                                # re-click. Pós-F+R a listagem costuma vir vazia (lock
                                # A4J ainda processando) e o re-click "não acha" a verba
                                # (era o que pulava o 13º SALÁRIO mesmo com recovery).
                                self._aguardar_servidor_ocioso(contexto=f"#80-AA pré re-click ({v.nome_pjecalc})")
                                for _w in range(10):
                                    try:
                                        _tem_links = self._page.evaluate(
                                            "() => document.querySelectorAll('a.linkParametrizar').length"
                                        )
                                    except Exception:
                                        _tem_links = 0
                                    if _tem_links:
                                        break
                                    self.log(f"    ⏳ #80-AA listagem sem linkParametrizar — reload leve {_w+1}/10")
                                    try:
                                        self._page.reload(wait_until="domcontentloaded", timeout=15000)
                                    except Exception:
                                        pass
                                    self._aguardar_ajax(5000)
                                    self._page.wait_for_timeout(1500)
                                # Re-tentar click Parâmetros — MESMA lógica do
                                # click inicial (linksMain sem :listaReflexo: + EXACT)
                                clicou_retry = self._page.evaluate(
                                    """(candidatos) => {
                                        const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                                        const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                                            .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                                        for (const alvo of candidatos) {
                                            const alvoN = norm(alvo);
                                            for (const link of linksMain) {
                                                const tr = link.closest('tr');
                                                if (!tr) continue;
                                                const tds = [...tr.querySelectorAll('td')];
                                                for (const td of tds) {
                                                    const tdText = norm(td.textContent.replace(/Exibir|Ocultar/gi, ''));
                                                    if (tdText === alvoN) {
                                                        if (link.onclick) { link.onclick(new Event('click')); }
                                                        else { link.click(); }
                                                        return alvo;
                                                    }
                                                }
                                            }
                                        }
                                        return null;
                                    }""",
                                    candidatos,
                                )
                                if clicou_retry:
                                    self.log(f"    ✓ Click Parâmetros via retry pós wrong-page recovery (matched='{clicou_retry}')")
                                    self._aguardar_ajax(8000)
                                    # Re-wait for descricao — #80-BY-2 paciente
                                    if self._aguardar_form_verba_paciente(
                                        contexto=f"pós-F+R {v.nome_pjecalc}"
                                    ):
                                        self.log("    ✓ form carregado após recovery")
                                    else:
                                        # #80-BY (MARCELA 0000852-87): este era O return
                                        # silencioso que pulou 5 verbas nas 3 tentativas
                                        # (sem base histórico → liquidação bloqueada).
                                        self.log("    ⚠ form ainda não visível após recovery — abortando")
                                        raise ParametrosVerbaAbortadosError(
                                            f"form não visível após recovery wrong-page ({v.nome_pjecalc})"
                                        )
                                else:
                                    self.log(f"    ⚠ Retry pós wrong-page também não achou {candidatos}")
                                    raise ParametrosVerbaAbortadosError(
                                        f"retry wrong-page não achou {candidatos}"
                                    )
                            else:
                                raise ParametrosVerbaAbortadosError(
                                    "F+R falhou na recovery wrong-page"
                                )
                        except StopIteration:
                            # LEVE resolveu — pular F+R, seguir flow normal
                            pass
                        except ParametrosVerbaAbortadosError:
                            raise
                        except Exception as e:
                            self.log(f"    ⚠ Wrong-page recovery falhou: {e}")
                            raise ParametrosVerbaAbortadosError(
                                f"wrong-page recovery falhou: {e}"
                            )
            except ParametrosVerbaAbortadosError:
                raise  # #80-BY: não engolir — retry ×3 do fase_verbas reengaja
            except Exception:
                self.log("    ⚠ Form de Alteração não carregou — sem diagnóstico DOM")
                raise ParametrosVerbaAbortadosError(
                    f"form de Alteração não carregou ({v.nome_pjecalc}) — sem diagnóstico DOM"
                )
        self._preencher_form_parametros_verba(v, com_identificacao=False)

        # NOTA (12/05/2026): "Regerar Ocorrências" só existe em modo LISTAGEM
        # (rendered="#{apresentador.emModoListagem}"). Não está disponível neste
        # form de parâmetros. Movido para _regerar_ocorrencias_verbas() chamado
        # após fim do loop de parametrização (fim da Fase 4).

        # Cascata flex: form de parâmetros pode ter botão "Salvar", "Confirmar"
        # ou "Gravar" dependendo da versão/contexto JSF.
        clicou_save = self._clicar_salvar_flex(timeout_ms=8000)
        if not clicou_save:
            # Segunda tentativa: aguardar AJAX em voo (rerender pode estar
            # repondo o botão) e tentar de novo. Observado em EXPRESSO_DIRETO
            # quando preenchimento de valorInformadoDoDevido dispara blur AJAX
            # que remove temporariamente o botão Salvar do DOM.
            self.log(f"  → retry save após AJAX-wait extra")
            self._aguardar_ajax(5000)
            clicou_save = self._clicar_salvar_flex(timeout_ms=8000)
        if not clicou_save:
            self.log(f"  ⚠ Parâmetros '{v.nome_pjecalc}': sem botão save — pulando ajuste")
            # #80-BY: sem save o ajuste inteiro se perde (form abandonado) —
            # propagar p/ o retry ×3 re-executar a config numa conversa fresca.
            raise ParametrosVerbaAbortadosError(
                f"sem botão save no form de parâmetros ({v.nome_pjecalc})"
            )
        self._aguardar_ajax(8000)
        # #80-N: timeout maior — save de verba CALCULADO com base histórico de
        # muitas ocorrências (ex.: 31 meses) recomputa devagar na VM pequena;
        # 15s era curto e o bot caía no Cancel (descartando a base).
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=30000, bloqueante=False)
        if not sucesso:
            # #80-CA (0000127-78, 27/07/2026): save SEM mensagem de erro visível
            # = provavelmente LENTO, não falho (o Drools recomputa por >30s na
            # VM). Abortar aqui era FALSO NEGATIVO: o save persistia depois
            # (liquidação passou com 0 erros) mas o pós-save (Regerar + BK dos
            # reflexos) nunca rodava → reflexos da verba ficavam inativos no
            # PJC (PLUS SALARIAL: 3 reflexos faltantes). Poll paciente extra
            # (até ~120s) por sucesso OU erro ANTES de decidir.
            try:
                _tem_erro_ca = bool(self._page.evaluate(
                    """() => !!document.querySelector('.rich-messages-marker, .rf-msgs-err, span.errorMessage')"""
                ))
            except Exception:
                _tem_erro_ca = False
            if not _tem_erro_ca:
                self.log("  ⏳ #80-CA sem mensagem de erro — save pode estar LENTO; aguardando até 120s")
                for _t_ca in range(1, 13):
                    self._page.wait_for_timeout(10000)
                    sucesso = self._aguardar_operacao_sucesso(timeout_ms=1500, bloqueante=False)
                    if sucesso:
                        self.log(f"  ✓ #80-CA sucesso confirmado após ~{30 + _t_ca * 10}s (save lento)")
                        break
                    try:
                        if self._page.evaluate(
                            """() => !!document.querySelector('.rich-messages-marker, .rf-msgs-err, span.errorMessage')"""
                        ):
                            break  # erro real apareceu — segue p/ o diagnóstico
                    except Exception:
                        pass
        if sucesso:
            self.log(f"  ✓ Parâmetros '{v.nome_pjecalc}' salvos")
            # ⚠ CRÍTICO (24/05/2026): após save bem-sucedido, Seam pode
            # redirecionar para principal.jsf (conv ended). Detectar
            # e re-anchorar em verba-calculo.jsf para próxima iteração.
            re_anchored = False
            try:
                url_pos_save = self._page.url
                self._capturar_conversation_id()
                if "principal.jsf" in url_pos_save or "verba-calculo.jsf" not in url_pos_save:
                    if self._calculo_conversation_id:
                        self.log(f"    ℹ Pós-save redirecionou para {url_pos_save[-40:]} — re-anchorando em verba-calculo.jsf")
                        self._page.goto(
                            f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                            f"?conversationId={self._calculo_conversation_id}",
                            wait_until="domcontentloaded", timeout=20000,
                        )
                        self._aguardar_ajax(8000)
                        self._page.wait_for_timeout(1000)
                        re_anchored = True
            except Exception as _e:
                self.log(f"    ⚠ Re-anchor pós-save: {_e}")
            # REGRA OPERACIONAL (25/05/2026, usuário): toda alteração de
            # parâmetro de qualquer verba exige Regerar Ocorrências para que
            # o PJE-Calc recompute downstream (ocorrências antigas ficam
            # stale se não regerar).
            #
            # ⚠ MODO (fix THAÍS 10/06/2026 — SALÁRIO RETIDO): para verba com
            # PERÍODO CURTO (subconjunto estrito do cálculo), Manter NÃO
            # remove as ocorrências do contrato inteiro que ficaram FORA do
            # novo período → "descompasso" trava a liquidação. Usar
            # SOBRESCREVER — desde que nenhuma ocorrência tenha sido editada
            # ainda (flag _ocorrencias_editadas; Regerar é GLOBAL e apagaria
            # valorDevido recém-editado de verbas INFORMADO anteriores).
            try:
                # Garantir que está na listagem (Regerar só existe em modo
                # listagem). Se não re-anchorou, navegar via sidebar.
                if not re_anchored and "verba-calculo.jsf" not in self._page.url:
                    self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(6000)
                    self._page.wait_for_timeout(800)
                _sobrescrever = (
                    self._verba_periodo_curto(v)
                    and not getattr(self, "_ocorrencias_editadas", False)
                )
                if self._regerar_com_modal_confirmacao(
                    sobrescrever=_sobrescrever, log_prefix="    "
                ):
                    _modo = "Sobrescrever (período curto)" if _sobrescrever else "Manter"
                    self.log(f"    ✓ Regerar pós-parâmetros '{v.nome_pjecalc}' [{_modo}]")
                    if _sobrescrever:
                        # ⚠ Salvaguarda contra regressão 312839e (Sobrescrever
                        # pós-params → "listagem vazia mid-loop", revertido em
                        # ac0c712): após Sobrescrever, re-ancorar a listagem de
                        # verbas para a PRÓXIMA verba do loop encontrar os
                        # linkParametrizar (regen invalida o view-state da
                        # listagem corrente).
                        self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(1000)
            except Exception as _e:
                self.log(f"    ⚠ Regerar pós-parâmetros: {_e}")
            # #80-BK: verificação GROUND-TRUTH dos checkboxes de reflexo após
            # o flush (0000092-41: CONFIRMADO falso-positivo, ativo=false).
            # ⚠ #80-BY-3 (MARCELA): o gate antigo (só na 2ª passada) era órfão
            # — único call site passa False → #80-BK NUNCA rodava → 32/32
            # reflexos ativo=false no PJC. Rodar SEMPRE que há reflexos.
            if getattr(v, "reflexos", None) or []:
                try:
                    self._verificar_reflexos_pos_save(v)
                except Exception as _e:
                    self.log(f"    ⚠ #80-BK: {str(_e)[:120]}")
            # #80-J: criar os reflexos Manual DEFERIDOS — o principal já foi
            # configurado/salvo (quantidade setada) e a listagem está
            # re-ancorada. Cada Manual navega p/ o form do reflexo (Incluir),
            # mas isso não afeta mais o principal (já está pronto). Gate de
            # servidor ocioso + garantir listagem antes.
            # #80-EN (0001484-16): reflexo deferido como Manual por "sem
            # checkbox" que o #80-BK ACABOU de ativar no painel (o rótulo muda
            # p/ o nome renomeado após o save) NÃO é recriado como Manual —
            # senão sai DUPLICADO no PJC (dupla contagem de valor).
            _ja_cb = getattr(self, "_reflexos_checkbox_ativos", set())
            if _manuais_deferidos and _ja_cb:
                _antes = len(_manuais_deferidos)
                _manuais_deferidos = [
                    _rm for _rm in _manuais_deferidos
                    if (v.nome_pjecalc, (getattr(_rm, "nome", "") or
                        getattr(_rm, "expresso_reflex_alvo", "") or "").strip()) not in _ja_cb
                    or getattr(_rm, "estrategia_reflexa", None) == EstrategiaReflexa.MANUAL]
                if len(_manuais_deferidos) < _antes:
                    self.log(f"    ↷ #80-EN {_antes - len(_manuais_deferidos)} reflexo(s) de "
                             f"{v.nome_pjecalc} já ATIVOS via checkbox (#80-BK) — "
                             f"NÃO recriados como Manual (evita duplicar)")
            if _manuais_deferidos:
                self.log(
                    f"    ↪ #80-J criando {len(_manuais_deferidos)} reflexo(s) "
                    f"Manual deferido(s) de {v.nome_pjecalc}"
                )
                # #80-AG-6: o Regerar da principal deixa Drools rodando por
                # minutos (lock server-side). 90s fixos (precedente #80-V) +
                # gate antes do 1º reflexo Manual — sem isso TODAS as tentativas
                # caíam na mesma janela e falhavam com LockTimeout.
                self.log("    ⏳ aguardando 90s (Drools pós-Regerar da principal) antes dos reflexos Manual (#80-AG-6)")
                self._page.wait_for_timeout(90000)
                self._aguardar_servidor_ocioso(contexto=f"pré-reflexos-Manual {v.nome_pjecalc}")
                try:
                    if "verba-calculo.jsf" not in (self._page.url or ""):
                        self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(800)
                except Exception:
                    pass
                # #80-AG: reflexo deferido por "sem checkbox" NÃO precisa do
                # painel Exibir da principal — ir DIRETO ao form Manual.
                # (Antes: _configurar_reflexo re-tentava checkboxes ×3 e exigia
                # a principal visível na listagem; na JANIELLY a listagem estava
                # em LockTimeout e o reflexo Férias+1/3 foi pulado sem nem
                # tentar o Manual.)
                _persistidos = 0
                for _rm in _manuais_deferidos:
                    try:
                        if self._criar_reflexo_manual(v, _rm):
                            _persistidos += 1
                    except Exception as _e:
                        self.log(
                            f"    ⚠ #80-J reflexo Manual deferido "
                            f"'{getattr(_rm, 'nome', '?')}': {_e}"
                        )
                if _persistidos < len(_manuais_deferidos):
                    self.log(
                        f"    🛑 #80-AG reflexos Manual de {v.nome_pjecalc}: "
                        f"{_persistidos}/{len(_manuais_deferidos)} persistidos — "
                        f"os faltantes precisarão de lançamento manual no PJE-Calc"
                    )
        else:
            self._diagnostico_pagina(contexto=f"pós-save Parâmetros {v.nome_pjecalc}")
            # #80-N: capturar a MENSAGEM DE ERRO JSF real do save (rf-msgs /
            # rich:message) — sem isso o diagnóstico só mostrava url/title e a
            # causa do save falho ficava oculta (0000712-53: INTERVALO/MULTA
            # CALCULADO base custom não persistiam).
            try:
                _msgs = self._page.evaluate(
                    """() => {
                        const out = [];
                        const sels = ['.rf-msgs-sum','.rf-msgs-det','.rf-msg-sum','.rf-msg-det',
                                      '.rich-messages','.rich-message','[id$=\\\\:mensagens] *',
                                      'span.errorMessage','.messageError','li.rf-msgs-itm'];
                        for (const s of sels) {
                            for (const el of document.querySelectorAll(s)) {
                                const t = (el.textContent||'').replace(/\\s+/g,' ').trim();
                                if (t && t.length > 3 && !out.includes(t)) out.push(t);
                            }
                        }
                        return out.slice(0, 12);
                    }"""
                )
                # #80-CZ: guardar p/ o #80-CO — mensagem EXPLÍCITA de rejeição
                # veta a confirmação por releitura (senão o retry ×3 não engata).
                self._msgs_save_falho = list(_msgs or [])
                if _msgs:
                    self.log(f"    🔎 #80-N mensagens JSF no save falho de '{v.nome_pjecalc}': {_msgs}")
                else:
                    self.log(f"    🔎 #80-N nenhuma mensagem JSF visível (save pode ter sido lento, não falho)")
                # #80-CN: quando NÃO há mensagem visível, o erro costuma estar
                # num rich:message de CAMPO que não entrou no re-render a4j
                # (mesma classe do #80-O). Capturar (a) todo elemento cujo id
                # termina em 'Erro' com texto, mesmo oculto; (b) o valor que o
                # servidor devolveu nos campos de período — se voltou ao valor
                # antigo, o save foi REJEITADO e não apenas lento.
                try:
                    _det = self._page.evaluate(
                        """() => {
                            const erros = [];
                            for (const el of document.querySelectorAll('[id$=\\\\:Erro], [id*=Erro]')) {
                                const t = (el.textContent||'').replace(/\\s+/g,' ').trim();
                                if (t && t.length > 2) erros.push(el.id + ' => ' + t.slice(0, 120));
                            }
                            const campos = {};
                            for (const suf of ['periodoInicialInputDate','periodoFinalInputDate',
                                               'descricao','valorInformadoDoDevido']) {
                                const el = document.querySelector('[id$=":' + suf + '"]');
                                if (el) campos[suf] = (el.value || '').slice(0, 40);
                            }
                            const form = document.querySelector('form');
                            const txt = form ? (form.innerText||'') : '';
                            const alerta = (txt.match(/[^.\\n]*(obrigat[óo]ri|inv[áa]lid|deve ser|n[ãa]o pode|incompat)[^.\\n]*/gi)||[])
                                .map(x => x.replace(/\\s+/g,' ').trim()).slice(0, 6);
                            return {erros: erros.slice(0, 10), campos: campos, alerta: alerta};
                        }"""
                    )
                    self.log(f"    🔎 #80-CN campos pós-save: {_det.get('campos')}")
                    # #80-CQ: o modal jConfirm de checarValor bloqueia o save
                    # SEM deixar rastro (confirma() devolve false → o onclick
                    # devolve false → nada é submetido). É o único mecanismo
                    # conhecido que produz exatamente este quadro: sem sucesso,
                    # sem erro, campos intactos e bean inalterado. Só dispara
                    # quando `valor` muda CALCULADO⇄INFORMADO — e no
                    # 0000977-55 a única verba que muda é o SALDO DE SALÁRIO.
                    try:
                        _modal = self._page.evaluate(
                            """() => {
                                const alvos = ['#popup_container', '.jconfirm',
                                               '#popup_ok', '.popup_message',
                                               '[id*=popup]'];
                                const achados = [];
                                for (const sel of alvos) {
                                    for (const el of document.querySelectorAll(sel)) {
                                        if (el.offsetParent === null) continue;
                                        achados.push(sel + ' :: ' +
                                            (el.textContent||'').replace(/\\s+/g,' ').trim().slice(0,80));
                                    }
                                }
                                return {
                                    modais: achados.slice(0, 4),
                                    checarValor: (window.checarValor || '').toString().slice(0, 90)
                                };
                            }"""
                        )
                        if _modal.get("modais"):
                            self.log(
                                f"    🛑 #80-CQ MODAL BLOQUEANDO O SAVE: {_modal['modais']}"
                            )
                        self.log(f"    🔎 #80-CQ checarValor no momento do save: {_modal.get('checarValor')!r}")
                    except Exception as _emq:
                        self.log(f"    🔎 #80-CQ sonda do modal falhou: {str(_emq)[:100]}")
                    if _det.get("erros"):
                        self.log(f"    🔎 #80-CN erros de CAMPO (inclusive ocultos): {_det['erros']}")
                    if _det.get("alerta"):
                        self.log(f"    🔎 #80-CN texto de validação no form: {_det['alerta']}")
                except Exception as _ed2:
                    self.log(f"    🔎 #80-CN captura detalhada falhou: {str(_ed2)[:120]}")
            except Exception as _em:
                self.log(f"    🔎 #80-N captura de mensagens falhou: {_em}")

            _save_confirmado_co = False

            if not _save_confirmado_co:
                # FIX B (17/05/2026): RECUPERAÇÃO pós-erro de save
                # Quando o save falha (ex.: erro JSF "A data final não pode ser
                # maior que data demissão"), a página permanece no form de
                # Alteração com erros visíveis. As próximas verbas tentam buscar
                # na "listagem" mas estão no form errado → todas falham com
                # "TRs com Parâmetros visíveis: []".
                # Solução: clicar Cancelar para voltar à listagem antes da próxima.
                try:
                    cancelou = self._page.evaluate(
                        """() => {
                            const btn = document.querySelector('input[id$=":cancelar"], input[value="Cancelar"]');
                            if (!btn) return null;
                            const onclickStr = btn.getAttribute('onclick') || '';
                            if (onclickStr) {
                                try {
                                    const fn = new Function('event', onclickStr);
                                    fn.call(btn, new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
                                    return 'onclick-exec';
                                } catch(_) {}
                            }
                            btn.click();
                            return 'click';
                        }"""
                    )
                    if cancelou:
                        self.log(f"  → Cancelando form (via {cancelou}) para voltar à listagem")
                        self._aguardar_ajax(5000)
                        self._page.wait_for_timeout(1500)
                        # Confirmar que voltou para listagem (tem botão Incluir/Manual)
                        tem_listagem = self._page.evaluate(
                            """() => !!document.querySelector('input[id$=":incluir"], a.linkParametrizar')"""
                        )
                        if tem_listagem:
                            self.log(f"  ✓ Voltou à listagem (próxima verba pode tentar)")
                        else:
                            self.log(f"  ⚠ Cancelar não retornou à listagem — re-navegando li_calculo_verbas")
                            try:
                                self._navegar_menu("li_calculo_verbas")
                                self._aguardar_ajax(8000)
                            except Exception:
                                pass
                except Exception as e:
                    self.log(f"  ⚠ Falha cancelar form: {e}")
                # #80-BY-7 (MARCELA run 5): save de parâmetros REJEITADO ("Erro:
                # 65" pós-bombardeio de A4J) seguia SILENCIOSO → verba sem base →
                # "Falta selecionar Histórico Salarial" (4 verbas). Mesma classe
                # do #80-BY: abortar ALTO p/ o retry ×3 re-executar em conversa
                # fresca (o Cancelar acima já re-ancorou a listagem).
                # #80-CO: o form de Alteração é STICKY — só o Cancelar acima
                # deixa a listagem acessível, então a leitura do bean é AQUI.
                if self._save_persistiu_por_releitura(v):
                    _save_confirmado_co = True
                if not _save_confirmado_co:
                    raise ParametrosVerbaAbortadosError(
                    f"save de parâmetros de '{v.nome_pjecalc}' sem sucesso (ver #80-N acima)"
                )

    def _OLD_configurar_parametros_pos_expresso(self, v) -> None:
        """[REMOVIDO — substituído por versão flexível acima]."""
        self.log(f"  → Ajustar parâmetros (OLD): {v.nome_pjecalc}")
        # Buscar linha por nome
        clicou = self._page.evaluate(
            f"""(alvo) => {{
                const links = [...document.querySelectorAll('a[id*=":listagem:"][id$=":j_id558"]')];
                for (const a of links) {{
                    const tr = a.closest('tr');
                    if (tr && tr.textContent.toUpperCase().includes(alvo.toUpperCase())) {{
                        a.click();
                        return true;
                    }}
                }}
                return false;
            }}""",
            v.nome_pjecalc,
        )
        if not clicou:
            self.log(f"  ⚠ Verba não encontrada na listagem: {v.nome_pjecalc}")
            return
        self._aguardar_ajax(8000)

        self._preencher_form_parametros_verba(v, com_identificacao=False)

        self._clicar("salvar")
        self._aguardar_ajax(8000)
        self.log(f"  ✓ Parâmetros '{v.nome_pjecalc}' salvos")

    def _selecionar_assunto_cnj(self, codigo: int = 2581) -> bool:
        """Seleciona Assunto CNJ via modal-árvore.

        IDs reais confirmados (PJE-Calc 2.15.1, inspeção via Chrome MCP):
        - Lupa: `formulario:linkModalAssunto` (com onclick que chama
          Richfaces.showModalPanel('modalCNJ')).
        - Tree node TEXT (clicável p/ selecionar): TD com id
          `formularioModalCNJ:arv:864:{codigo}::_defaultNodeFace:text`
          — adquire classe `rich-tree-node-selected` após click.
        - Botão Selecionar: `btnSelecionarCNJ` (ID simples, sem prefix).
        - Modal mask: `modalCNJDiv` (visibilidade via display style).
        - Form do modal: `formularioModalCNJ` (separado do form principal).
        """
        # 1. Click lupa
        try:
            lupa = self._page.locator(
                "a[id='formulario:linkModalAssunto'], a[id$=':linkModalAssunto']"
            )
            if lupa.count() == 0:
                self.log(f"    ⚠ Botão lupa Assunto CNJ não encontrado")
                return False
            lupa.first.click(force=True)
        except Exception as e:
            self.log(f"    ⚠ Click lupa: {e}")
            return False
        self._aguardar_ajax(5000)
        self._page.wait_for_timeout(1500)

        # 2. Click no TD :text do nó (não na TABLE inteira) — só assim
        # RichFaces aplica `rich-tree-node-selected` e habilita Selecionar.
        # IDs do nó incluem "arv:864:{codigo}" no caminho. Há várias
        # variações dependendo do ramo da árvore (alguns são folhas
        # diretas, outros têm sub-nós).
        _js_click_no_cnj = """(codigo) => {
                // Tenta vários padrões de ID
                const patterns = [
                    `formularioModalCNJ:arv:864:${codigo}::_defaultNodeFace:text`,
                ];
                for (const p of patterns) {
                    const td = document.getElementById(p);
                    if (td) {
                        td.click();
                        td.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
                        td.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
                        return p;
                    }
                }
                // Fallback: buscar por texto "{codigo} -" no TD :text
                const tds = [...document.querySelectorAll('td.rich-tree-node-text')];
                for (const td of tds) {
                    const t = (td.textContent||'').trim();
                    if (t.startsWith(codigo + ' -') || t.startsWith(codigo + ' ')) {
                        td.click();
                        td.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
                        td.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
                        return 'fallback-by-text';
                    }
                }
                return null;
            }"""
        node_clicado = self._page.evaluate(_js_click_no_cnj, str(codigo))
        if not node_clicado:
            self.log(f"    ⚠ Nó CNJ {codigo} não encontrado na árvore")
            # #80-BY-11 (MARCELA run 7): fechar o modal SEM selecionar deixava
            # o Assunto CNJ (obrigatório) vazio → o SAVE da verba Manual era
            # rejeitado SILENCIOSAMENTE ("mensagem de sucesso não detectada" +
            # verba fora da listagem) — a 2ª HE (intrajornada NATUREZA
            # SALARIAL, assunto 2108 inexistente na árvore local) foi perdida
            # em 3 runs seguidas. Fallback: default 2581 (Remuneração, Verbas
            # Indenizatórias e Benefícios — preferência padrão do CLAUDE.md).
            if str(codigo) != "2581":
                node_clicado = self._page.evaluate(_js_click_no_cnj, "2581")
                if node_clicado:
                    self.log("    ↪ #80-BY-11 fallback Assunto CNJ 2581 (default) selecionado")
            if not node_clicado:
                self._fechar_modal_cnj()
                return False
        self.log(f"    → Nó CNJ selecionado via: {node_clicado}")
        self._page.wait_for_timeout(800)

        # 3. Click "Selecionar" via locator + ID exato
        try:
            btn = self._page.locator("input#btnSelecionarCNJ")
            if btn.count() == 0:
                # Fallback: buscar por value
                btn = self._page.locator("input[value='Selecionar'][type='button'], input[value='Selecionar'][type='submit']")
            btn.first.click(force=True)
            self._aguardar_ajax(5000)
        except Exception as e:
            self.log(f"    ⚠ Click btnSelecionarCNJ: {e}")
            # #80-BY-16 (MARCELA run 9): o click nativo falha com "Element is
            # not visible" (estado do modal) e a seleção NUNCA acontecia →
            # "Campo obrigatório: Assuntos CNJ" no save do reflexo Manual, em
            # loop. O onclick do botão é JS puro (seta codigoAssuntosCnj +
            # assuntosCnj e fecha o modal) — o JS click roda mesmo invisível.
            _js_ok = self._page.evaluate(
                """() => {
                    const b = document.getElementById('btnSelecionarCNJ')
                        || document.querySelector("input[value='Selecionar'][type='button']");
                    if (!b) return false;
                    try { b.click(); return true; } catch (e) { return false; }
                }"""
            )
            if not _js_ok:
                self._fechar_modal_cnj()
                return False
            self.log("    ↪ #80-BY-16 Selecionar CNJ via JS click (botão invisível)")
            self._aguardar_ajax(5000)

        # 4. Verificar que assunto foi setado — #80-BY-11: aceitar também o
        # 2581 do fallback (o codigo pedido pode não existir na árvore local)
        try:
            valor_atual = self._page.locator(
                "input[id='formulario:assuntosCnj']"
            ).input_value(timeout=3000)
            if str(codigo) in (valor_atual or "") or "2581" in (valor_atual or ""):
                self.log(f"    ✓ Assunto CNJ confirmado: {valor_atual}")
                # Garantir que modal feche
                self._fechar_modal_cnj(silent=True)
                return True
        except Exception:
            pass

        self.log(f"    ⚠ Assunto CNJ não confirmou — fechando modal")
        self._fechar_modal_cnj()
        return False

    def _fechar_modal_cnj(self, silent: bool = False) -> None:
        """Tenta fechar modal CNJ (Cancelar/X) caso ainda visível."""
        try:
            self._page.evaluate(
                """() => {
                    if (typeof Richfaces !== 'undefined' && Richfaces.hideModalPanel) {
                        Richfaces.hideModalPanel('modalCNJ');
                        return true;
                    }
                    return false;
                }"""
            )
            self._aguardar_ajax(2000)
            if not silent:
                self.log(f"    ⓘ Modal CNJ fechado via Richfaces.hideModalPanel")
        except Exception:
            pass

    def _marcar_radio_verificado(self, dom_id: str, valor: str, tentativas: int = 3) -> bool:
        """#80-AG-10 — marca radio e VERIFICA no DOM pós-AJAX (o re-render
        restaura do bean; checked persistente = bean recebeu). O fallback JS
        dispatchEvent do _marcar_radio marca só o DOM (classe inv3) — em campos
        críticos do reflexo (caracteristicaVerba, ocorrenciaPagto=MENSAL) isso
        deixava o bean com o default e o save falhava silenciosamente."""
        sel = f"input[type='radio'][id*='{dom_id}'][value='{valor}']"
        for _t in range(1, tentativas + 1):
            try:
                self._page.locator(sel).first.check(force=(_t > 1), timeout=5000)
            except Exception as _e:
                self.log(f"    ⚠ check {dom_id}={valor} (tent {_t}/{tentativas}): {str(_e)[:70]}")
            self._aguardar_ajax(3500)
            self._page.wait_for_timeout(500)
            try:
                ok = self._page.evaluate(
                    "(s) => { const r = document.querySelector(s); return r ? r.checked : null; }",
                    sel,
                )
            except Exception:
                ok = None
            if ok:
                self.log(f"    ✓ radio {dom_id}={valor} CONFIRMADO pós-AJAX")
                return True
            self.log(f"    ⚠ radio {dom_id}={valor} não confirmou pós-AJAX (tent {_t}/{tentativas})")
        return False

    def _criar_reflexo_manual(self, verba_principal, reflexo) -> bool:
        """Cria reflexo via Manual (verba Tipo=REFLEXO) COM VERIFICAÇÃO (#80-AG).

        ⚠ #80-AG (JANIELLY 0000706-46, estabilidade gestante, 02/07/2026):
        a versão anterior clicava Salvar e logava "criado" SEM verificar nada.
        Os 3 reflexos da estabilidade se perderam: 13º (form quebrou mid-fill
        pós-A4J do integralizarBase), Férias (listagem em LockTimeout) e FGTS
        ("criado" no log mas AUSENTE do PJC — save não commitou/verificado).
        Agora: retry ×3, cada tentativa re-abre o form do zero, e o sucesso é
        CONFIRMADO pela PERSISTÊNCIA da verba na listagem (ground truth), não
        pelo click. NÃO REVERTER para o save cego."""
        nome = (reflexo.nome or "").upper()
        if "SOBRE" not in nome:
            nome = f"{nome.upper()} SOBRE {verba_principal.nome_pjecalc.upper()}"
        # #80-O: o campo descricao tem maxlength=50 — o nome persistido é o truncado
        nome_persistido = nome[:50].strip()
        # #80-AO — DEDUP: se um reflexo equivalente JÁ está na listagem (ex.:
        # marcado por Expresso, tolerando "E FERIADO"), NÃO recriar via Manual.
        # Evita o Férias DUPLICADO (defer-pro-Manual + checkbox Expresso já
        # marcado geravam 2 cópias → dupla contagem).
        if self._reflexo_ja_na_listagem(reflexo, verba_principal):
            self.log(f"  ⏭ #80-AO reflexo '{nome_persistido[:40]}' JÁ presente na "
                     "listagem — pulando criação Manual (evita duplicado)")
            return True
        for _tent in range(1, 4):
            try:
                ok = self._criar_reflexo_manual_tentativa(verba_principal, reflexo, nome)
            except Exception as _e:
                self.log(f"    ⚠ tentativa {_tent}/3 do reflexo Manual '{nome[:40]}': {str(_e)[:120]}")
                ok = False
            # VERIFICAR persistência na listagem (independente do que o form disse).
            # #80-EC run 2: descrições truncadas a 50 ficam IDÊNTICAS entre
            # reflexos homônimos de principais distintas — conferir primeiro
            # pelo nome COMPLETO "<descricao> SOBRE <principal>" da listagem.
            _nome_completo = f"{nome_persistido} SOBRE {(verba_principal.nome_pjecalc or '').upper()}"
            if self._verificar_verba_na_listagem(_nome_completo) or \
               self._verificar_verba_na_listagem(nome_persistido):
                self.log(f"  ✓ Reflexo Manual '{nome_persistido}' criado e CONFIRMADO na listagem")
                return True
            if ok:
                self.log(f"    ⚠ save do reflexo reportou ok mas verba NÃO está na listagem (tentativa {_tent}/3)")
            if _tent < 3:
                # #80-AG-6 (diag interativo 02/07/2026): com servidor OCIOSO o
                # fluxo inteiro funciona (item entrou na lista). As falhas dos
                # runs são a JANELA DROOLS pós-save/Regerar da principal — lock
                # server-side INVISÍVEL ao networkidle. Espaçar tentativas 60s
                # (precedente #80-V) em vez de 3 tiros na mesma tempestade.
                self.log(f"    ⏳ aguardando 60s (janela Drools) antes da tentativa {_tent+1}/3 (#80-AG-6)")
                self._page.wait_for_timeout(60000)
                self._aguardar_servidor_ocioso(contexto=f"retry reflexo Manual {nome_persistido[:30]}")
        self.log(f"    🛑 Reflexo Manual '{nome_persistido}' NÃO persistiu após 3 tentativas")
        return False

    def _vincular_verba_principal_no_reflexo(self, verba_principal) -> bool:
        """#80-AG: no form Manual Tipo=REFLEXO, seleciona a verba PRINCIPAL no
        select `baseVerbaDeCalculo` e clica `incluirItemProp` (Adicionar Base),
        verificando que o item entrou na lista do bean. Retry ×3."""
        candidatos = [verba_principal.nome_pjecalc]
        _ea = getattr(verba_principal, "expresso_alvo", None)
        if _ea and _ea not in candidatos:
            candidatos.append(_ea)
        # nomes persistidos podem estar truncados a 50 (#80-O)
        candidatos += [c[:50].strip() for c in list(candidatos)]
        def _principal_ja_vinculada() -> bool:
            # #80-EC: a tabela do mini-crud (linhas com excluirItem) já tem a
            # principal? Comparar a CÉLULA inteira (igualdade normalizada), não
            # includes() — a linha do reflexo "13º SOBRE <principal>" contém o
            # nome da principal e dava falso-positivo.
            try:
                return bool(self._page.evaluate(
                    """(cands) => {
                        const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                        const cs = cands.map(norm).filter(Boolean);
                        for (const a of document.querySelectorAll("[id*='excluirItem']")) {
                            const tr = a.closest('tr');
                            if (!tr) continue;
                            const tds = [...tr.querySelectorAll('td')].map(td => norm(td.textContent));
                            if (tds.some(t => cs.includes(t))) return true;
                        }
                        return false;
                    }""",
                    candidatos,
                ))
            except Exception:
                return False

        for tent in range(1, 4):
            try:
                self._page.wait_for_selector(
                    "select[id$=':baseVerbaDeCalculo']", state="attached", timeout=8000,
                )
            except Exception:
                self.log(f"    ⚠ select baseVerbaDeCalculo não renderizou (tent {tent}/3)")
                self._aguardar_ajax(3000)
                continue
            # #80-EC: a tentativa anterior pode ter vinculado sem que a
            # verificação visse — re-adicionar vinculava OUTRA opção (o
            # PJE-Calc remove da lista a verba já incluída).
            if tent > 1 and _principal_ja_vinculada():
                self.log("    ✓ verba principal JÁ vinculada ao reflexo (tabela do bean) — sem novo add")
                return True
            # Localizar a opção cujo label casa com a principal (só lookup em JS)
            opt_info = self._page.evaluate(
                """(cands) => {
                    const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                    const sel = document.querySelector("select[id$=':baseVerbaDeCalculo']");
                    if (!sel) return null;
                    const cs = cands.map(norm).filter(Boolean);
                    // #80-BY-19: MELHOR-AJUSTE — o includes() cru casava a
                    // opção CURTA errada ("HORAS EXTRAS 50%") p/ principal
                    // "HORAS EXTRAS 50% - INTERVALO INTERJORNADA..." (o Manual
                    // ficava vinculado à HE errada). Ranking: exato(0) >
                    // prefixo com MENOR diferença de tamanho; includes() só em
                    // último caso.
                    let best = null, bestScore = 1e9;
                    for (const opt of sel.options) {
                        const t = norm(opt.textContent);
                        if (!t) continue;
                        for (const c of cs) {
                            // #80-EC (0000725-37): a opção "13º SALÁRIO SOBRE
                            // DIFERENCA SALARIAL - CCT 2021/2023" CONTÉM o nome
                            // da principal — o includes() vinculava o REFLEXO
                            // como base ("E 13º SALÁRIO" no nome; periculosidade
                            // dobrou em dezembro). Candidato sem " SOBRE " nunca
                            // casa opção com " SOBRE " (um reflexo).
                            if (t.includes(' SOBRE ') && !c.includes(' SOBRE ')) continue;
                            let score = null;
                            if (t === c) score = 0;
                            else if (t.startsWith(c) || c.startsWith(t))
                                score = 10 + Math.abs(t.length - c.length);
                            else if (t.includes(c) || c.includes(t))
                                score = 1000 + Math.abs(t.length - c.length);
                            if (score !== null && score < bestScore) {
                                bestScore = score;
                                best = {value: opt.value, label: opt.textContent.trim()};
                            }
                        }
                    }
                    return best;
                }""",
                candidatos,
            )
            if not opt_info:
                self.log(f"    ⚠ principal não encontrada nas opções de baseVerbaDeCalculo (tent {tent}/3)")
                self._aguardar_ajax(3000)
                continue
            # Selecionar via Playwright NATIVO (input+change reais) — o
            # dispatchEvent JS não dispara o a4j:support ajaxSingle de forma
            # confiável (mesma classe do inv3): o bean não recebia a seleção e
            # o Adicionar Base adicionava NADA (JANIELLY run3, 0/3).
            try:
                self._page.select_option(
                    "select[id$=':baseVerbaDeCalculo']", value=opt_info["value"],
                )
            except Exception as _e:
                self.log(f"    ⚠ select_option nativo falhou: {str(_e)[:80]}")
                self._aguardar_ajax(2000)
                continue
            sel_ok = opt_info["label"]
            # ⚠ #80-AG-4 (java.log run4b): o ajaxSingle do change SEGURA o lock
            # do @Synchronized apresentadorVerbaDeCalculo; na VM lenta ele passa
            # de 3,5s e o click no Adicionar Base COLIDE → LockTimeoutException
            # → "Erro Interno no Servidor" e conversa morta. Esperar o A4J do
            # change TERMINAR de verdade (networkidle estável) antes do add.
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)
            self._aguardar_servidor_ocioso(contexto="pós-select baseVerbaDeCalculo (#80-AG-4)")
            # "Adicionar Base" via jsfcljs FULL-FORM SUBMIT (#80-AG-5): o click
            # A4J nativo produzia LockTimeoutException DETERMINÍSTICO no
            # @Synchronized (java.log runs 4b/5) — o processamento A4J do add
            # colide com um render full-page concorrente. O POST completo via
            # jsfcljs (Strategy C do inv5, mesma técnica do linkOcorrencias) é
            # UMA requisição síncrona: a action immediate=true roda e o MESMO
            # thread renderiza a resposta — sem colisão de lock. ⚠ o render
            # full-page redesenha o form a partir do bean (inputs JS-filled se
            # perdem) — por isso o vínculo roda ANTES de descricao/CNJ/fórmula.
            # #80-AG-6: NATIVE click comprovado pelo diag interativo (item
            # entrou na lista com servidor ocioso). jsfcljs fica como fallback.
            add_ok = None
            # #80-BY-14: gate antes do submit síncrono — clicar com o Drools da
            # verba anterior ainda quente disparava LockTimeout ("Erro Interno")
            # e matava o form/conversa do reflexo.
            self._aguardar_servidor_ocioso(contexto="#80-BY-14 pré-Adicionar Base")
            # #80-BY-18 (run 10): o gate networkidle NÃO enxerga o lock do
            # Drools retido após o Regerar (todas as verbas — minutos na VM);
            # o vínculo colidia com "Erro Interno" nas 3 tentativas (RSR sobre
            # QUINQUENIO). Janela de resfriamento determinística de 180s
            # contados do ÚLTIMO Regerar antes do submit síncrono.
            import time as _t18
            _falta18 = 180 - (_t18.time() - getattr(self, "_ts_ultimo_regerar", 0))
            if 0 < _falta18 <= 180:
                self.log(f"    ⏳ #80-BY-18 janela pós-Regerar: aguardando "
                         f"{int(_falta18)}s antes do vínculo (lock Drools)")
                self._page.wait_for_timeout(int(_falta18 * 1000))
                self._aguardar_servidor_ocioso(contexto="#80-BY-18 pós-janela")
            try:
                self._page.locator("[id$=':incluirItemProp']").first.click(force=True, timeout=8000)
                add_ok = "native"
            except Exception as _e:
                self.log(f"    ⚠ native click add: {str(_e)[:80]} — fallback jsfcljs")
                add_ok = self._page.evaluate(
                    """() => {
                        const a = document.querySelector("[id$=':incluirItemProp']");
                        const f = document.getElementById('formulario') || document.forms['formulario'];
                        if (a && f && typeof jsfcljs === 'function') {
                            try { jsfcljs(f, {[a.id]: a.id}, ''); return 'jsfcljs'; } catch(e) {}
                        }
                        if (a) { a.click(); return 'js-click'; }
                        return null;
                    }"""
                )
            self.log(f"    → Adicionar Base via {add_ok}")
            try:
                self._page.wait_for_load_state("domcontentloaded", timeout=20000)
            except Exception:
                pass
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)
            # VERIFICAR: a lista re-renderizada (bean) deve conter a principal.
            # #80-EC: igualdade da CÉLULA (não includes do <tr>) — a linha do
            # reflexo "13º SOBRE <principal>" contém o nome e confirmava um
            # vínculo errado. Fallback (JANIELLY, tabela sem nome legível):
            # a opção escolhida SUMIU do select (o PJE-Calc remove a verba
            # incluída) e existe ≥1 linha com excluirItem.
            confirmado = self._page.evaluate(
                """([cands, escolhida]) => {
                    const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                    const cs = cands.map(norm).filter(Boolean);
                    const links = [...document.querySelectorAll("[id*='excluirItem']")];
                    for (const a of links) {
                        const tr = a.closest('tr');
                        if (!tr) continue;
                        const tds = [...tr.querySelectorAll('td')].map(td => norm(td.textContent));
                        if (tds.some(t => cs.includes(t))) return true;
                    }
                    const sel = document.querySelector("select[id$=':baseVerbaDeCalculo']");
                    const aindaNoSelect = sel && [...sel.options].some(o => norm(o.textContent) === norm(escolhida));
                    return links.length > 0 && !aindaNoSelect;
                }""",
                [candidatos, sel_ok],
            )
            if confirmado:
                self.log(f"    ✓ verba principal '{sel_ok}' VINCULADA ao reflexo (lista do bean)")
                return True
            # DIAG: estado da página no ponto da falha (erro interno? mensagens?)
            try:
                _diag_v = self._page.evaluate(
                    """() => ({
                        url: location.href.slice(-60),
                        erroInterno: document.body.textContent.includes('Erro Interno no Servidor'),
                        temSelect: !!document.querySelector("select[id$=':baseVerbaDeCalculo']"),
                        msgs: [...document.querySelectorAll('.rich-message')]
                            .map(e => (e.textContent||'').trim()).filter(Boolean).slice(0,3),
                    })"""
                )
                self.log(f"    ⚠ Adicionar Base não confirmou (tent {tent}/3) — diag={_diag_v}")
                if _diag_v.get("erroInterno") or not _diag_v.get("temSelect"):
                    # página trocou (LockTimeout/navegação) — inútil re-tentar
                    # no mesmo form; abortar p/ o wrapper re-abrir do zero.
                    # #80-BY-14 (MARCELA run 8): SEM esperar o lock liberar, a
                    # retentativa do wrapper COLIDIA de novo (erroInterno em
                    # cascata ×3 → RSR sobre QUINQUENIO/DIFERENÇA/FERIADO
                    # perdidos — únicos sem checkbox candidato). Esperar aqui.
                    self.log("    ⏳ #80-BY-14 aguardando lock liberar antes da retentativa do wrapper (45s+gate)")
                    self._page.wait_for_timeout(45000)
                    self._aguardar_servidor_ocioso(contexto="#80-BY-14 pós-erroInterno vínculo")
                    return False
            except Exception:
                self.log(f"    ⚠ Adicionar Base não confirmou na lista (tent {tent}/3)")
        return False

    def _verificar_verba_na_listagem(self, nome_persistido: str) -> bool:
        """Ground truth #80-AG: navega à listagem de verbas e confirma que uma
        verba com esse nome (truncado a 50, #80-O) está listada."""
        try:
            self._aguardar_servidor_ocioso(contexto="verificação pós-save reflexo")
            if self._calculo_conversation_id:
                self._page.goto(
                    f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                    f"?conversationId={self._calculo_conversation_id}",
                    wait_until="domcontentloaded", timeout=15000,
                )
            else:
                self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)
            return bool(self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
                    const a = norm(alvo);
                    if (!a) return false;
                    return [...document.querySelectorAll('td')]
                        .some(td => norm(td.textContent).includes(a));
                }""",
                nome_persistido,
            ))
        except Exception as _e:
            self.log(f"    ⚠ verificação na listagem falhou: {str(_e)[:100]}")
            return False

    def _limpar_verbas_do_calculo(self) -> int:
        """#80-AP — remove TODAS as verbas do cálculo reaberto (início limpo).

        No-op em cálculo fresco (0 verbas). Só age em cálculo ACUMULADO (re-run
        do mesmo processo). Usa o `a4j:commandLink.linkExcluir` (actionListener
        `apresentador.excluir`). O onclick chama `confirma()` que exige o modal
        jConfirm — MAS a lógica do próprio PJE-Calc é: `confirma` retorna false na
        1ª vez (mostra modal) e, ao confirmar, faz `lista.push(id)` e re-clica; na
        2ª vez o id está em `lista` → retorna true → a exclusão prossegue. Aqui
        fazemos o `lista.push(id)` ANTES do clique → a exclusão passa direto SEM
        modal (mesmo mecanismo, sem UI). Gate #80-H entre exclusões (Drools/lock).
        Deletar a verba PRINCIPAL remove seus reflexos junto."""
        removidas = 0
        for _i in range(60):  # cap defensivo (evita loop infinito)
            try:
                self._aguardar_servidor_ocioso(contexto="#80-AP limpar verbas pré-lançamento")
                if self._calculo_conversation_id:
                    self._page.goto(
                        f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                        f"?conversationId={self._calculo_conversation_id}",
                        wait_until="domcontentloaded", timeout=15000,
                    )
                else:
                    self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(800)
            except Exception as _e:
                self.log(f"    ⚠ #80-AP nav listagem p/ limpar: {str(_e)[:100]}")
                break
            # 1º linkExcluir de uma verba PRINCIPAL (linha com verbaSelecionada);
            # push id em `lista` + click → confirma() retorna true (sem modal).
            clicou = self._page.evaluate(
                """() => {
                    const trs = [...document.querySelectorAll('tr')];
                    for (const tr of trs) {
                        if (!tr.querySelector('input[id*=":verbaSelecionada"]')) continue;
                        const ex = tr.querySelector('a.linkExcluir');
                        if (!ex) continue;
                        let id = ex.id;
                        if (!id) { id = 'exdyn_' + (window.__exseq = (window.__exseq||0)+1); ex.id = id; }
                        try { if (typeof lista !== 'undefined' && lista.push) lista.push(id); } catch(e){}
                        ex.click();
                        return id;
                    }
                    return null;
                }"""
            )
            if not clicou:
                break  # listagem sem verbas — limpo
            removidas += 1
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(1200)
        return removidas

    def _reflexo_ja_na_listagem(self, reflexo, verba_principal) -> bool:
        """#80-AO — True se um reflexo EQUIVALENTE já consta na listagem (match
        por SUBCONJUNTO DE TOKENS, tolerante a palavras extras tipo 'E FERIADO').

        Usado como DEDUP antes de criar reflexo via Manual: se o Expresso já
        marcou o reflexo, recriá-lo via Manual gera DUPLICADO (dupla contagem de
        valor). Só considera células que contêm ' SOBRE ' (linha de reflexo, não
        do principal)."""
        alvo = getattr(reflexo, "expresso_reflex_alvo", None) or getattr(reflexo, "nome", None) or ""
        # #80-EC run 2 (0000725-37): o alvo "ADICIONAL DE PERICULOSIDADE 30%
        # SOBRE DIFERENCA SALARIAL" (sem a CCT) tinha os tokens CONTIDOS na
        # linha do reflexo Manual da OUTRA diferença (CCT 2021/2023) → "já
        # presente" e a periculosidade da CCT 2023/2024 nunca foi criada. A
        # parte após " SOBRE " é SEMPRE o nome completo da principal.
        _tipo_alvo = alvo.upper().split(" SOBRE ")[0].strip() if alvo else ""
        alvo = f"{_tipo_alvo} SOBRE {verba_principal.nome_pjecalc}"
        r_toks = self._tokens_fidelidade(alvo)
        if not r_toks:
            return False
        try:
            self._aguardar_servidor_ocioso(contexto="dedup pré-Manual reflexo")
            if self._calculo_conversation_id:
                self._page.goto(
                    f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                    f"?conversationId={self._calculo_conversation_id}",
                    wait_until="domcontentloaded", timeout=15000,
                )
            else:
                self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(1000)
            # #80-AT: a LINHA do candidato existe no painel Exibir mesmo com o
            # checkbox DESMARCADO — casar só o texto dava falso "já presente" e
            # o reflexo se perdia silenciosamente (Manual pulado + checkbox off).
            # Coletar por TR: texto + estado do checkbox candidato (se houver).
            linhas = self._page.evaluate(
                """() => [...document.querySelectorAll('tr')].map(tr => {
                    const cb = tr.querySelector('input[type="checkbox"][id*="listaReflexo"][id$=":ativo"]');
                    return {txt: (tr.textContent||'').trim().slice(0, 300),
                            temCb: !!cb, marcado: cb ? cb.checked : null};
                }).filter(r => r.txt.length > 3)"""
            )
        except Exception as _e:
            self.log(f"    ⚠ #80-AO dedup leitura da listagem: {str(_e)[:100]}")
            return False
        for row in (linhas or []):
            cn = self._norm_desc_fidelidade(row.get("txt", ""))
            if " SOBRE " not in cn or not (r_toks <= self._tokens_fidelidade(row.get("txt", ""))):
                continue
            # candidato com checkbox: só conta se MARCADO; linha sem checkbox
            # é verba/reflexo REAL da listagem (Manual já criado) → conta.
            if not row.get("temCb") or row.get("marcado"):
                return True
        return False

    def _criar_reflexo_manual_tentativa(self, verba_principal, reflexo, nome: str) -> bool:
        """Uma tentativa de criação do reflexo Manual (form do zero → salvar).

        Fluxo:
        1. Gate #80-H + navegar para listing de verbas.
        2. Click "Manual" (input[id$=':incluir'][value='Manual']).
        3. Preencher Nome (descricao), Assunto CNJ via lupa→modal, Tipo=REFLEXO.
        4. Característica (override OU default por tipo: FERIAS/13º) + período.
        5. Fórmula CALCULADO (divisor/mult/qtd por tipo) — aguardando o A4J do
           integralizarBase re-renderizar antes de tocar a quantidade (#80-AG).
        6. Salvar com verificação de mensagem (+ dump #80-N em falha).
        """
        self.log(f"  → Criar reflexo MANUAL: {nome}")
        # #80-H: não navegar/preencher com o servidor ocupado (raiz do form
        # quebrado mid-fill do 13º na JANIELLY)
        self._aguardar_servidor_ocioso(contexto=f"pré-form reflexo Manual")

        # 1. Reset state agressivo: Cancelar (se visível) + page.reload() na URL
        # da listagem com conversationId. Reload força fresh state JSF/Seam,
        # eliminando estado pós-save que esconde botão "Manual".
        try:
            cancelar = self._page.locator("input[id='formulario:cancelar']")
            if cancelar.count() > 0 and cancelar.first.is_visible():
                cancelar.first.click(force=True)
                self._aguardar_ajax(3000)
                self._page.wait_for_timeout(800)
        except Exception:
            pass
        # Goto + reload para garantir fresh
        if self._calculo_conversation_id:
            url_listing = (
                f"{self.pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                f"?conversationId={self._calculo_conversation_id}"
            )
            try:
                self._page.goto(url_listing, wait_until="domcontentloaded", timeout=15000)
                self._aguardar_ajax(10000)
                self._page.wait_for_timeout(1500)
            except Exception:
                pass
        else:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(10000)
            self._page.wait_for_timeout(1500)

        # 2. Click "Manual" (incluir) — wait_for_selector + retry
        # #80-BY-13 (MARCELA run 7): pós-BK (re-save+Regerar) o Drools segura o
        # lock e o botão Manual/o form não renderizam por 1-3 min — os retries
        # de 10s desistiam ("Form Manual não abriu — pulando reflexo") e os RSR
        # Manuais eram perdidos. Gate de servidor ocioso + 5 tentativas com
        # espera crescente (classe #80-U/#80-V).
        btn_manual = None
        for tentativa in range(5):
            try:
                if tentativa:
                    self._aguardar_servidor_ocioso(
                        contexto=f"#80-BY-13 botão Manual (tent {tentativa+1})"
                    )
                self._page.wait_for_selector(
                    "input[id$=':incluir'][value='Manual']",
                    state="visible", timeout=10000 + tentativa * 10000,
                )
                btn_manual = self._page.locator(
                    "input[id$=':incluir'][value='Manual']"
                ).first
                break
            except Exception:
                self.log(f"    ⚠ Botão Manual não apareceu (tentativa {tentativa+1}/5)")
                self._navegar_menu("li_calculo_dados_do_calculo")
                self._page.wait_for_timeout(1000)
                self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(15000)
                self._page.wait_for_timeout(2000)
        if not btn_manual:
            self.log(f"    ⚠ Pulando reflexo {reflexo.id} — botão Manual indisponível")
            return False
        try:
            btn_manual.click(force=True)
        except Exception as e:
            self.log(f"    ⚠ Click 'Manual' falhou: {e}")
            return False
        self._aguardar_ajax(8000)
        # Aguardar form renderizar — #80-BY-13: paciente (Drools pós-BK)
        _form_ok_13 = False
        for _t13 in range(1, 4):
            try:
                self._page.wait_for_selector(
                    "input[id='formulario:descricao']", state="visible", timeout=15000
                )
                _form_ok_13 = True
                break
            except Exception:
                self.log(f"    ⏳ #80-BY-13 form Manual não renderizou — aguardando ({_t13}/3)")
                self._aguardar_servidor_ocioso(contexto="#80-BY-13 form Manual")
                try:
                    btn_manual.click(force=True)
                except Exception:
                    pass
                self._aguardar_ajax(8000)
        if not _form_ok_13:
            self.log(f"    ⚠ Form Manual não abriu — pulando reflexo {reflexo.id}")
            return False

        # 3. Tipo = REFLEXO — PRIMEIRO (#80-AG-5) e COM VERIFICAÇÃO DE ESTADO
        # DO BEAN (#80-AG-7). Diag interativo 02/07/2026 provou: o select
        # `baseVerbaDeCalculo` JÁ EXISTE no modo PRINCIPAL; o que distingue o
        # modo REFLEXO REAL é o A4J re-render que REMOVE `tipoDaBaseTabelada`
        # (e `integralizarBase`). Nos runs, o radio era marcado no DOM mas o
        # A4J NÃO disparava (classe inv3) → bean seguia PRINCIPAL → o change
        # do select explodia no servidor ("Erro Interno" determinístico).
        # Ground truth: REFLEXO confirmado ⇔ tipoDaBaseTabelada SUMIU do DOM.
        _reflexo_ok = False
        for _rt in range(1, 4):
            try:
                loc_r = self._page.locator(
                    "input[type='radio'][id*='tipoDeVerba'][value='REFLEXO']"
                ).first
                loc_r.check(force=(_rt > 1))  # 1ª: eventos naturais; depois força
            except Exception as _e:
                self.log(f"    ⚠ check REFLEXO (tent {_rt}/3): {str(_e)[:80]}")
            self._aguardar_ajax(4000)
            try:
                self._page.wait_for_selector(
                    "select[id$=':tipoDaBaseTabelada']", state="detached", timeout=6000,
                )
                _reflexo_ok = True
                self.log("    ✓ modo REFLEXO confirmado no bean (tipoDaBaseTabelada removido)")
                break
            except Exception:
                self.log(f"    ⚠ re-render REFLEXO não confirmado (tent {_rt}/3) — re-marcando")
        if not _reflexo_ok:
            self.log("    🛑 bean não entrou em modo REFLEXO — abortando tentativa")
            return False

        # 3b. VINCULAR A VERBA PRINCIPAL (#80-AG — DOM mapeado 02/07/2026):
        # o form REFLEXO tem o mini-crud "Verba *": select
        # `formulario:baseVerbaDeCalculo` (opções = listaTodasAsVerbas,
        # convertEntity) + a4j:commandLink `incluirItemProp` ("Adicionar Base",
        # immediate=true) que adiciona a verba à lista do bean. SEM ≥1 item o
        # save falha com "Campo obrigatório: Verba" (era a causa raiz dos 3
        # reflexos da JANIELLY perdidos). ⚠ o radio tipoDeVerba acima LIMPA a
        # lista (actionListener itensDaBaseVerba.clear()) — vincular SEMPRE
        # depois dele. O select tem a4j ajaxSingle onchange (valor vai ao bean
        # antes do add); o add é immediate (não valida o form incompleto).
        if not self._vincular_verba_principal_no_reflexo(verba_principal):
            self.log("    🛑 não foi possível vincular a verba principal — abortando tentativa")
            return False

        # 4. Preencher Nome (APÓS o vínculo — ver #80-AG-5 acima)
        self._preencher("descricao", nome[:100])

        # 5. Selecionar Assunto CNJ (default 2581)
        self._selecionar_assunto_cnj(2581)

        # 6. Aplicar parametros_override
        ov = reflexo.parametros_override
        # #80-BY-4/#80-BY-8 (MARCELA 0000852-87): o servidor REJEITA o save do
        # reflexo com "Data Inicial deve ser igual ou maior que Data Inicial
        # da Verba Principal" quando o período do reflexo começa antes do da
        # PRINCIPAL. Caso real: overrides VAZIOS (períodos None) deixavam o
        # form com o default do PJE-Calc (admissão→término), anterior à
        # principal (QUINQUENIO inicia 06/03/2022) → 🛑 "NÃO persistiu ×3".
        # Regra: período do reflexo = override quando houver (CLAMPADO ao da
        # principal); DEFAULT = período da própria principal.
        from datetime import datetime as _dtc
        _p = getattr(verba_principal, "parametros", None)
        _ppi = getattr(_p, "periodo_inicio", None) if _p else None
        _ppf = getattr(_p, "periodo_fim", None) if _p else None
        _pi = (getattr(ov, "periodo_inicio", None) if ov else None) or _ppi
        _pf = (getattr(ov, "periodo_fim", None) if ov else None) or _ppf
        try:
            if _pi and _ppi and (_dtc.strptime(_pi, "%d/%m/%Y")
                                 < _dtc.strptime(_ppi, "%d/%m/%Y")):
                self.log(f"    ↪ #80-BY-4 período inicial do reflexo "
                         f"{_pi} < principal {_ppi} — clamp p/ {_ppi}")
                _pi = _ppi
            if _pf and _ppf and (_dtc.strptime(_pf, "%d/%m/%Y")
                                 > _dtc.strptime(_ppf, "%d/%m/%Y")):
                self.log(f"    ↪ #80-BY-4 período final do reflexo "
                         f"{_pf} > principal {_ppf} — clamp p/ {_ppf}")
                _pf = _ppf
        except Exception:
            pass
        if _pi:
            self.log(f"    ↪ #80-BY-8 período do reflexo: {_pi} → {_pf or '?'} (base: principal)")
            self._preencher("periodoInicialInputDate", _pi, obrigatorio=False)
        if _pf:
            self._preencher("periodoFinalInputDate", _pf, obrigatorio=False)
        if ov:
            try:
                if ov.caracteristica:
                    car = ov.caracteristica.value if hasattr(ov.caracteristica, "value") else str(ov.caracteristica)
                    if not self._marcar_radio_verificado("caracteristicaVerba", car):
                        self.log(f"    🛑 característica {car} não chegou ao bean — abortando tentativa")
                        return False
                if ov.ocorrencia_pagamento:
                    occ = ov.ocorrencia_pagamento.value if hasattr(ov.ocorrencia_pagamento, "value") else str(ov.ocorrencia_pagamento)
                    # ⚠ ordem: SEMPRE após a característica (mudarCaracteristica
                    # re-renderiza painelOcorrenciaDePagamento e resetaria isto)
                    if not self._marcar_radio_verificado("ocorrenciaPagto", occ):
                        self.log(f"    🛑 ocorrência {occ} não chegou ao bean — abortando tentativa")
                        return False
                if ov.incidencias:
                    self._marcar_checkbox("irpf", ov.incidencias.irpf)
                    self._marcar_checkbox("inss", ov.incidencias.cs_inss)
                    self._marcar_checkbox("fgts", ov.incidencias.fgts)
            except Exception as e:
                self.log(f"    ⚠ Aplicando override: {e}")

        # 7. Valor=CALCULADO + fórmula específica baseada no tipo do reflexo
        # (regras do vídeo: divisor/multiplicador específicos para Férias/13º/FGTS)
        nome_upper = nome.upper()
        is_ferias = "FÉRIAS" in nome_upper or "FERIAS" in nome_upper
        is_13 = "13º" in nome_upper or "13o" in nome_upper.replace("º", "O") or "DÉCIMO" in nome_upper
        is_fgts_40 = "FGTS" in nome_upper and ("40" in nome_upper or "MULTA" in nome_upper)
        is_fgts = "FGTS" in nome_upper
        # #80-AG-11: qtd=1 (não 12) — com ocorrência MENSAL, cada mês recebe
        # base×mult/12 (um avo); o acumulado dos meses da estabilidade é o
        # valor integral. qtd=12 daria 12× o devido (base inteira POR MÊS).
        # #80-EC (0000725-37): reflexos que NÃO são 13º/Férias/FGTS
        # (periculosidade, HE pagas, adicional noturno SOBRE diferença) caíam
        # no `else` genérico (div 1 / mult 1 / qtd 1) — a periculosidade virou
        # 100% da base (R$ 29.868 em vez de R$ 563). Agora: (1) o override da
        # prévia (`outro_valor_divisor`/`outro_valor_multiplicador`) manda;
        # (2) sem override, o multiplicador vem do % do nome (30% → 0,3; HE
        # 50% → 1,5) e o divisor é 220 para verbas de hora.
        import re as _re_f
        _tipo_r = nome_upper.split(" SOBRE ")[0]
        _m_pct = _re_f.search(r"(\d{1,3})\s*%", _tipo_r)
        _pct = (float(_m_pct.group(1)) / 100.0) if _m_pct else None
        _eh_hora = any(k in _tipo_r for k in ("HORAS EXTRAS", "HORA EXTRA", "ADICIONAL NOTURNO",
                                              "INTERVALO", "SOBREAVISO", "IN ITINERE"))
        _eh_adicional = ("PERICULOSIDADE" in _tipo_r or "INSALUBRIDADE" in _tipo_r
                         or _pct is not None or _eh_hora)
        if is_ferias:
            divisor, multiplicador, quantidade, integralizar = "12", "1,33", "1", True
        elif is_13:
            divisor, multiplicador, quantidade, integralizar = "12", "1", "1", True
        elif is_fgts_40:
            divisor, multiplicador, quantidade, integralizar = "100", "11,2", "1", False
        elif is_fgts:
            divisor, multiplicador, quantidade, integralizar = "100", "8", "1", False
        elif _eh_adicional:
            if _eh_hora and _pct is not None and "NOTURNO" not in _tipo_r:
                _mult = 1.0 + _pct
            elif _pct is not None:
                _mult = _pct
            elif "PERICULOSIDADE" in _tipo_r:
                _mult = 0.3
            else:
                _mult = 1.5 if _eh_hora else 1.0
            divisor = "220" if _eh_hora else "1"
            multiplicador = f"{_mult:.4f}".rstrip("0").rstrip(".").replace(".", ",")
            quantidade, integralizar = "1", False
        else:
            divisor, multiplicador, quantidade, integralizar = "1", "1", "1", True
        # Override explícito da prévia (fidelidade prévia↔automação) prevalece
        try:
            _ov_div = getattr(ov, "outro_valor_divisor", None) if ov else None
            _ov_mult = getattr(ov, "outro_valor_multiplicador", None) if ov else None
            if _ov_div is not None and float(_ov_div) > 0:
                divisor = f"{float(_ov_div):.4f}".rstrip("0").rstrip(".").replace(".", ",")
            if _ov_mult is not None and float(_ov_mult) > 0:
                multiplicador = f"{float(_ov_mult):.4f}".rstrip("0").rstrip(".").replace(".", ",")
            _ov_qtd = getattr(ov, "quantidade_informada", None) if ov else None
            if _ov_qtd is not None and float(_ov_qtd) > 0:
                quantidade = f"{float(_ov_qtd):.4f}".rstrip("0").rstrip(".").replace(".", ",")
        except (TypeError, ValueError):
            pass
        if _eh_hora and not (is_ferias or is_13 or is_fgts) and quantidade == "1":
            self.log(
                f"    🛑 #80-EC reflexo de HORAS '{_tipo_r[:40]}' lançado com quantidade=1 "
                "— a quantidade MENSAL de horas pagas (holerites) NÃO é derivável; "
                "ajustar nas ocorrências do reflexo no PJE-Calc"
            )

        # #80-AG: característica DEFAULT por tipo quando o override não define
        # (CLAUDE.md, tabela "Reflexos pós-contratuais": Férias+1/3→FERIAS,
        # 13º→DECIMO_TERCEIRO_SALARIO). Sem isso o reflexo salva como COMUM e
        # o PJE-Calc não o trata como parcela anual.
        if not (ov and getattr(ov, "caracteristica", None)):
            _car_default = "FERIAS" if is_ferias else ("DECIMO_TERCEIRO_SALARIO" if is_13 else None)
            if _car_default:
                try:
                    self._marcar_radio("caracteristicaVerba", _car_default)
                    self._aguardar_ajax(2000)
                    self.log(f"    ✓ característica default = {_car_default}")
                except Exception as _e:
                    self.log(f"    ⚠ característica default {_car_default}: {str(_e)[:80]}")

        try:
            self._marcar_radio("valor", "CALCULADO")
            self._aguardar_ajax(2000)
            # Base = MAIOR_REMUNERACAO (preferida pelo vídeo) com fallback HISTORICO
            try:
                self._selecionar("tipoDaBaseTabelada", "MAIOR_REMUNERACAO")
            except Exception:
                self._selecionar("tipoDaBaseTabelada", "HISTORICO_SALARIAL")
                self._aguardar_ajax(2000)
                try:
                    self._selecionar("baseHistoricos", "ÚLTIMA REMUNERAÇÃO")
                except Exception:
                    pass
            self._aguardar_ajax(1500)
            # Marcar Integralizar (CRÍTICO para reflexos de estabilidade)
            if integralizar:
                # Schema do select integralizar: SIM/NAO
                try:
                    self._selecionar("integralizarBase", "SIM")
                except Exception:
                    # Fallback: pode ser checkbox em algumas versões
                    self._marcar_checkbox("integralizar", True)
                # #80-AG: o select integralizarBase dispara A4J que RE-RENDERIZA
                # o form — na JANIELLY o radio tipoDaQuantidade e o botão salvar
                # "sumiram" mid-fill (13º não persistiu). Aguardar o re-render
                # assentar e o radio da quantidade voltar antes de prosseguir.
                self._aguardar_ajax(4000)
                try:
                    self._page.wait_for_selector(
                        "input[type='radio'][id*='tipoDaQuantidade']",
                        state="attached", timeout=8000,
                    )
                except Exception:
                    self.log("    ⚠ tipoDaQuantidade não re-renderizou em 8s pós-integralizar")
            self._marcar_radio("tipoDeDivisor", "OUTRO_VALOR")
            self._aguardar_ajax(1500)
            self._preencher("outroValorDoDivisor", divisor, obrigatorio=False)
            self._preencher("outroValorDoMultiplicador", multiplicador, obrigatorio=False)
            # #80-AG-8 (run8 JANIELLY): a característica (13º/FÉRIAS) re-renderiza
            # o painelTipoDeQuantidade; após marcar INFORMADA o input
            # valorInformadoDaQuantidade só aparece no re-render A4J. Sem esperar,
            # o campo era pulado → save falhava com "Campo obrigatório:
            # Quantidade Informada" (FGTS passava porque o input já existia).
            # Marcar → VERIFICAR input attached → retry ×3 (check nativo).
            _qtd_input_ok = False
            for _qt in range(1, 4):
                if _qt == 1:
                    self._marcar_radio("tipoDaQuantidade", "INFORMADA")
                else:
                    try:
                        self._page.locator(
                            "input[type='radio'][id*='tipoDaQuantidade'][value='INFORMADA']"
                        ).first.check(force=True)
                    except Exception as _e:
                        self.log(f"    ⚠ re-check INFORMADA: {str(_e)[:60]}")
                self._aguardar_ajax(4000)
                try:
                    self._page.wait_for_selector(
                        "input[id$=':valorInformadoDaQuantidade']",
                        state="attached", timeout=6000,
                    )
                    _qtd_input_ok = True
                    break
                except Exception:
                    self.log(f"    ⚠ input Quantidade Informada não renderizou (tent {_qt}/3)")
            if not _qtd_input_ok:
                self.log("    🛑 Quantidade Informada não renderizou — save falharia; abortando tentativa")
                return False
            self._preencher("valorInformadoDaQuantidade", quantidade, obrigatorio=False)
            self.log(f"    ✓ Fórmula: divisor={divisor} mult={multiplicador} qtd={quantidade} integraliza={integralizar}")
        except Exception as e:
            self.log(f"    ⚠ Configurando fórmula CALCULADO: {e}")

        # 8. Salvar COM verificação (#80-AG) — sem "criado" cego
        if not self._clicar_salvar_flex(timeout_ms=8000):
            self.log(f"    ⚠ botão salvar não encontrado no form do reflexo")
            return False
        self._aguardar_ajax(15000)
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
        if not sucesso:
            # #80-N: capturar mensagens JSF reais do save falho (DOM REFLEXO é
            # não-mapeado — a mensagem revela campo obrigatório desconhecido)
            try:
                _msgs = self._page.evaluate(
                    """() => [...document.querySelectorAll('.rich-message, .rich-messages, [id$=":mensagens"]')]
                        .map(e => (e.textContent||'').trim()).filter(Boolean).slice(0,6)"""
                )
                if _msgs:
                    self.log(f"    🔍 #80-N mensagens JSF no save do reflexo: {_msgs}")
            except Exception:
                pass
        return bool(sucesso)

    def _desmarcar_reflexos_extras(self, verba_principal) -> int:
        """#80-AQ — desmarca reflexos ATIVOS no painel "Exibir" da verba que NÃO
        estão na prévia (over-emissão auto-gerada pelo PJE-Calc, ex.: "MULTA 477
        SOBRE HE"). Match por SUBCONJUNTO DE TOKENS (mesmo do guarda #80-AN):
        um checkbox ativo é EXTRA se seus tokens não contêm os de nenhum reflexo
        da prévia. Desmarca via .uncheck() nativo + verifica. Retorna quantos."""
        # ⚠ #80-BY-6 (MARCELA 0000852-87, 23/07/2026) — NÃO REVERTER: o scan de
        # "extras" era GLOBAL (todos os checkboxes marcados da listagem) mas o
        # conjunto esperado era só da VERBA CORRENTE → ao processar a verba N+1,
        # os reflexos LEGÍTIMOS da verba N (recém-ativados) eram flagrados como
        # extras e DESMARCADOS (24 kills na run 5; H2 voltou a 37×SFLATIVO=N —
        # com o helper BY-5 a desmarcação passou a ser eficaz e o bug ficou
        # letal). Proteção dupla: (a) esperados = reflexos de TODAS as verbas
        # da prévia; (b) scan restrito à LINHA da verba corrente via prefixo.
        esperados = []
        try:
            _todas_verbas = list(getattr(self.previa, "verbas_principais", None) or [])
        except Exception:
            _todas_verbas = [verba_principal]
        if verba_principal not in _todas_verbas:
            _todas_verbas.append(verba_principal)
        for _vv in _todas_verbas:
            for r in (getattr(_vv, "reflexos", None) or []):
                alvo = getattr(r, "expresso_reflex_alvo", None) or getattr(r, "nome", None) or ""
                t = self._tokens_fidelidade(alvo)
                if t and sorted(t) not in esperados:
                    esperados.append(sorted(t))
        # #80-AS: MULTA 467 é ativada LEGITIMAMENTE pela flag fgts.multa_artigo_467
        # (não vem como reflexo na prévia). Com a flag ligada, os candidatos
        # "MULTA DO ARTIGO 467 SOBRE X" são ESPERADOS — jamais desmarcar.
        try:
            _fgts = getattr(self.previa, "fgts", None)
            if _fgts is not None and getattr(_fgts, "multa_artigo_467", False):
                esperados.append(sorted(self._tokens_fidelidade(
                    f"MULTA DO ARTIGO 467 DA CLT SOBRE {verba_principal.nome_pjecalc}")))
        except Exception:
            pass
        candidatos_principal = [verba_principal.nome_pjecalc]
        _ea = getattr(verba_principal, "expresso_alvo", None)
        if _ea and _ea != verba_principal.nome_pjecalc:
            candidatos_principal.append(_ea)
        desmarcados = 0
        _falhas: dict[str, int] = {}
        for _pass in range(1, 12):  # cap defensivo (mais fôlego p/ retries)
            try:
                extra_id = self._page.evaluate(
                    """([candidatos, esperadosArr]) => {
                        const strip = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'');
                        const norm = s => strip((s||'')).toUpperCase().replace(/\\s+/g,' ').trim();
                        const STOP = new Set(['SOBRE','DE','DA','DO','E','A','O','AO','NA','NO','COM','MAIS']);
                        // #80-BY-17: tokenizer IGUAL ao _tokens_fidelidade do
                        // Python (esperados) — split alfanumérico puro ('1/3'
                        // vira 1,3; '50%' vira 50), dígitos soltos mantidos,
                        // ordinal 13º→13. Sem isso, esperado {FERIAS,1,3} nunca
                        // era subconjunto da linha {FERIAS,'1/3'} e o FÉRIAS
                        // legítimo era desmarcado como "extra".
                        const toks = s => new Set(
                            norm(s).split(/[^A-Z0-9]+/)
                                .map(t => t.replace(/^(\\d+)[OA]$/, '$1'))
                                .filter(t => t && (t.length > 1 || /^\\d$/.test(t)) && !STOP.has(t)));
                        // #80-BY-6: achar a LINHA da verba corrente (célula exata,
                        // tolerante a truncamento-50) e derivar o prefixo do id
                        // `formulario:listagem:N:` — o scan fica RESTRITO a ela.
                        const casa = (td, a) => td === a || (a.length > 45 && td.length >= 45 && a.startsWith(td));
                        let prefixo = null;
                        const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                            .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                        outer:
                        for (const alvo of candidatos) {
                            const a = norm(alvo);
                            for (const link of linksMain) {
                                const tr = link.closest('tr');
                                if (!tr) continue;
                                for (const td of [...tr.querySelectorAll('td')]) {
                                    if (casa(norm(td.textContent.replace(/Exibir|Ocultar/gi,'')), a)) {
                                        const m = link.id.match(/^(.*?:listagem:\\d+:)/);
                                        if (m) { prefixo = m[1]; break outer; }
                                    }
                                }
                            }
                        }
                        if (!prefixo) return null;  // sem linha da verba → não desmarcar NADA
                        // garantir painel Exibir aberto (da linha corrente)
                        const elRow = document.querySelector('a[id^="' + prefixo + '"]');
                        const trRow = elRow ? elRow.closest('tr') : null;
                        const ex = trRow ? trRow.querySelector('span.linkDestinacoes') : null;
                        if (ex) { ex.click(); }
                        const esperados = esperadosArr.map(a => new Set(a));
                        const cbs = [...document.querySelectorAll('input[type="checkbox"][id*="listaReflexo"][id$=":ativo"]')]
                            .filter(cb => cb.id.startsWith(prefixo));
                        for (const cb of cbs) {
                            if (!cb.checked) continue;
                            const tr = cb.closest('tr'); if (!tr) continue;
                            const rt = toks(tr.textContent);
                            let match = false;
                            for (const es of esperados) {
                                let all = es.size > 0;
                                for (const t of es) { if (!rt.has(t)) { all = false; break; } }
                                if (all) { match = true; break; }
                            }
                            if (!match) return cb.id;  // ATIVO e não-esperado → EXTRA
                        }
                        return null;
                    }""",
                    [candidatos_principal, esperados],
                )
            except Exception as _e:
                self.log(f"    ⚠ #80-AQ scan extras: {str(_e)[:100]}")
                break
            if not extra_id:
                break  # sem mais extras ativos
            esc = extra_id.replace(":", "\\:")
            # ⚠ o painel pode ter re-colapsado entre o scan (JS reabriu) e o
            # uncheck → "Element is not visible". Esperar o checkbox ficar
            # VISÍVEL; se não ficar, re-loop (o próximo scan reabre o painel).
            try:
                self._page.wait_for_selector(f"input#{esc}", state="visible", timeout=6000)
            except Exception:
                _falhas[extra_id] = _falhas.get(extra_id, 0) + 1
                if _falhas[extra_id] >= 4:
                    # #80-BW (0000740-55, 21/07/2026): desistir aqui deixava os
                    # reflexos EXTRAS ativos em TODAS as runs (7× 'desistindo',
                    # 0 desmarcações; guard #80-AK acusava 10 extras no PJC). A
                    # MARCAÇÃO já usa fallback JS p/ checkbox oculto — espelhar
                    # na DESMARCAÇÃO, com releitura pós-AJAX (DOM re-render).
                    try:
                        self._page.evaluate(
                            "(cid) => { const cb = document.getElementById(cid); if (cb && cb.checked) cb.click(); }",
                            extra_id,
                        )
                        self._aguardar_ajax(4000)
                        self._page.wait_for_timeout(600)
                        _ainda = self._page.evaluate(
                            "(cid) => { const cb = document.getElementById(cid); return cb ? cb.checked : null; }",
                            extra_id,
                        )
                        if _ainda is False:
                            self.log(f"    ✓ #80-BW extra {extra_id[-28:]} desmarcado via JS (checkbox oculto)")
                            continue
                    except Exception:
                        pass
                    self.log(f"    ⚠ #80-AQ checkbox extra {extra_id[-28:]} não fica visível — desistindo")
                    break
                self._page.wait_for_timeout(600)
                continue
            loc = self._page.locator(f"input#{esc}")
            try:
                # #80-BY-5: desmarcação com CONFIRMAÇÃO do POST A4J (o uncheck
                # /JS cru tinha o mesmo falso-positivo da marcação)
                ainda = not self._setar_checkbox_reflexo_confirmado(
                    extra_id, False, contexto=f"extra {extra_id[-24:]}"
                )
            except Exception as _e:
                self.log(f"    ⚠ #80-AQ uncheck confirmado falhou ({str(_e)[:60]})")
                ainda = True
            if ainda:
                # NÃO concluir "Drools" no 1º; pode ser race de re-render.
                # Retentar (re-loop reabre painel). Só desistir após 3 uncheck
                # genuínos que reverteram — aí sim é regra de negócio (Drools).
                _falhas[extra_id] = _falhas.get(extra_id, 0) + 1
                if _falhas[extra_id] >= 3:
                    self.log(f"    ⚠ #80-AQ reflexo extra {extra_id[-28:]} RE-ATIVA após "
                             "3 unchecks — regra Drools do PJE-Calc (limite arquitetural); "
                             "usuário desmarca no import se quiser")
                    break
                self.log(f"    ↻ #80-AQ extra ainda marcado (tent {_falhas[extra_id]}/3) — retentando")
                self._page.wait_for_timeout(600)
                continue
            desmarcados += 1
        return desmarcados

    def _configurar_reflexo(self, verba_principal, reflexo, coletar_manual_em=None) -> None:
        """Marcar checkbox do reflexo no painel da verba principal (Expresso pareado)
        OU criar como Manual se estrategia=MANUAL.

        ⚠ #80-J (GEOVANA 0000627-04, reorder principal-antes-dos-reflexos):
        `coletar_manual_em` (list) — quando fornecida, reflexos que seriam
        criados como verba MANUAL (estrategia=MANUAL ou fallback "sem checkbox")
        NÃO são criados agora: são ANEXADOS à lista para criação DEPOIS da
        config do principal. Motivo: `_criar_reflexo_manual` clica "Incluir" e
        NAVEGA para o form do reflexo, SAINDO da listagem — se rodar ANTES do
        click de Parâmetros do principal, o principal não é mais encontrado na
        listagem e sua quantidade (HE 50%=157,5 / ADICIONAL=80) nunca é setada.
        Os reflexos CHECKBOX (RSR/Férias/13º no painel) NÃO navegam e seguem
        sendo marcados agora (invariante: antes do save do principal p/ flush)."""
        if reflexo.estrategia_reflexa == EstrategiaReflexa.MANUAL:
            if coletar_manual_em is not None:
                coletar_manual_em.append(reflexo)
                self.log(f"    ⏸ #80-J reflexo Manual '{reflexo.nome}' deferido (após o principal)")
                return
            self._criar_reflexo_manual(verba_principal, reflexo)
            return

        # Expandir painel da verba principal + marcar checkbox
        self.log(f"  → Reflexo: {reflexo.nome}")
        # DOM confirmado: span.linkDestinacoes "Exibir" abre painel com checkboxes
        # de reflexos. Tentamos achar a TR via nome_pjecalc OU expresso_alvo.
        candidatos_principal = [verba_principal.nome_pjecalc]
        if hasattr(verba_principal, "expresso_alvo") and verba_principal.expresso_alvo \
           and verba_principal.expresso_alvo != verba_principal.nome_pjecalc:
            candidatos_principal.append(verba_principal.expresso_alvo)
        # ⚠ Retry com re-navegação (run v7 12/06/2026): pós-reabertura Seam a
        # primeira renderização da listagem pode vir VAZIA ("listagem vazia
        # mid-loop") — desistir na 1ª tentativa perdia o reflexo da 1ª verba
        # de cada batch. Re-navegar via sidebar e tentar de novo (×3).
        click_exibir_ok = "principal-nao-encontrada"
        for nav_tent in range(1, 4):
            click_exibir_ok = self._page.evaluate(
                """([candidatos, alvoReflexo]) => {
                    const norm = s => (s||'').toUpperCase();
                    const tight = s => norm(s).replace(/\\s+/g,' ').trim();
                    const trs = [...document.querySelectorAll('tr')];
                    // #80-DK (Súmula 340): "HORAS EXTRAS 50%" e "HORAS EXTRAS 50% -
                    // REMUNERAÇÃO VARIÁVEL" coexistem — includes() casaria a
                    // linha errada. Passada 0: célula com texto EXATAMENTE igual
                    // ao candidato (inv2); só depois o includes() legado.
                    for (const c of candidatos) {
                        const cT = tight(c);
                        for (const tr of trs) {
                            const exibir = tr.querySelector(':scope > td span.linkDestinacoes, :scope > td > span.linkDestinacoes');
                            if (!exibir) continue;
                            const tds = [...tr.querySelectorAll(':scope > td')];
                            if (!tds.some(td => tight(td.textContent) === cT)) continue;
                            exibir.click();
                            try { exibir.dispatchEvent(new MouseEvent('click', {bubbles:true})); } catch(e) {}
                            window.__pjcPrincipalPrefix = ([...tr.querySelectorAll('[id*=":listagem:"]')].map(e => (e.id.match(/^(.*:listagem:\\d+:)/)||[])[1]).find(Boolean)) || null; return 'exibir-clicked:'+c;
                        }
                    }
                    for (const c of candidatos) {
                        const cN = norm(c);
                        for (const tr of trs) {
                            if (!norm(tr.textContent).includes(cN)) continue;
                            const exibir = tr.querySelector('span.linkDestinacoes');
                            if (exibir) {
                                exibir.click();
                                try { exibir.dispatchEvent(new MouseEvent('click', {bubbles:true})); } catch(e) {}
                                window.__pjcPrincipalPrefix = ([...tr.querySelectorAll('[id*=":listagem:"]')].map(e => (e.id.match(/^(.*:listagem:\\d+:)/)||[])[1]).find(Boolean)) || null; return 'exibir-clicked:'+c;
                            }
                        }
                    }
                    return 'principal-nao-encontrada';
                }""",
                [candidatos_principal, reflexo.expresso_reflex_alvo or ""],
            )
            if click_exibir_ok != "principal-nao-encontrada":
                break
            self.log(
                f"    ⚠ '{verba_principal.nome_pjecalc}' não visível na listagem "
                f"(tentativa {nav_tent}/3) — re-navegando"
            )
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1500)
            except Exception as _e:
                self.log(f"    ⚠ re-navegação listagem: {_e}")
        if click_exibir_ok == "principal-nao-encontrada":
            self.log(f"    🛑 Verba principal '{verba_principal.nome_pjecalc}' não encontrada na listagem após 3 tentativas — pulando reflexo")
            return
        self._aguardar_ajax(3000)
        self._page.wait_for_timeout(800)

        # Marcar o checkbox do reflexo COM VERIFICAÇÃO de persistência.
        #
        # ⚠ INVARIANTE PERMANENTE — NÃO REVERTER (run RODRIGO 11/06/2026):
        # o JS cb.click() disparava o a4j:support do checkbox, o log dizia
        # "✓ Reflexo marcado", mas em 2 de 4 reflexos o bean NÃO recebeu
        # (PJC: ativo=false) — mesma classe do bug das combinações da Fase 13
        # (DOM ≠ bean). Fix: localizar o ID do checkbox, marcar via Playwright
        # .check() (eventos nativos + actionability), aguardar o AJAX e
        # VERIFICAR re-lendo o checkbox; retry ×3 com re-abertura do painel.
        alvo = reflexo.expresso_reflex_alvo or ""
        # ⚠ INVARIANTE (caso Ariane #64, 13/06/2026): o PJE-Calc rotula o
        # reflexo candidato no painel com o nome ORIGINAL do Expresso da verba
        # (ex.: "FÉRIAS + 1/3 SOBRE DIFERENÇA SALARIAL"), NÃO com o nome
        # renomeado da verba (nome_pjecalc = "DIFERENÇA SALARIAL — SALÁRIO
        # EXTRAFOLHA"). Se o alvo do JSON usa o nome renomeado, o includes()
        # falha → checkbox "não visível" → cai no fallback Manual (base errada).
        # Fix: casar por MÚLTIPLOS candidatos — alvo completo E
        # "{tipo do reflexo} SOBRE {expresso_alvo}" E "...SOBRE {nome_pjecalc}".
        alvo_cands = [alvo]
        if " SOBRE " in alvo.upper():
            # #80-EN (0001484-16): o NOME da principal pode conter " SOBRE "
            # ("DIFERENÇA DE ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES")
            # — cortar no ÚLTIMO " SOBRE " gerava candidato sem sentido e o
            # reflexo caía no Manual (duplicado depois pelo #80-BK). Prefixo =
            # alvo sem o sufixo " SOBRE <nome da principal>"; rindex/index
            # ficam como fallback.
            _AU = alvo.upper()
            _prefs = []
            for _nm in (verba_principal.nome_pjecalc,
                        getattr(verba_principal, "expresso_alvo", None)):
                _suf = f" SOBRE {(_nm or '').upper()}"
                if _nm and _AU.endswith(_suf):
                    _prefs.append(alvo[: len(alvo) - len(_suf)])
            _prefs += [alvo[: _AU.index(" SOBRE ")], alvo[: _AU.rindex(" SOBRE ")]]
            for _pref in dict.fromkeys(_prefs):
                for _y in (
                    getattr(verba_principal, "expresso_alvo", None),
                    verba_principal.nome_pjecalc,
                ):
                    if _y:
                        _c = f"{_pref} SOBRE {_y}"
                        if _c not in alvo_cands:
                            alvo_cands.append(_c)
        # #80-AJ (RODRIGO 0000905-05): a IA às vezes qualifica o alvo com
        # "(COMISSIONISTA)" etc. — "REPOUSO SEMANAL REMUNERADO (COMISSIONISTA)
        # SOBRE HORAS EXTRAS 50%" — mas o rótulo do checkbox no painel NÃO tem
        # o parêntese, e o includes() falha (alvo mais longo que o rótulo) →
        # cai no manual indevido. Adicionar variantes SEM os parênteses (o
        # normalizer já saneia, mas isto cobre JSONs não-normalizados).
        import re as _re_alvo
        for _cand in list(alvo_cands):
            _san = _re_alvo.sub(r"\s+", " ", _re_alvo.sub(r"\s*\([^)]*\)\s*", " ", _cand)).strip()
            if _san and _san not in alvo_cands:
                alvo_cands.append(_san)
        ok_reflexo = False
        cb_visto = False  # o checkbox candidato chegou a existir no painel?
        _labels_diag_logado = False
        _MAX_REFL_TENT = 5  # #80-AO: painel-vazio transiente precisa de mais fôlego
        for tentativa in range(1, _MAX_REFL_TENT + 1):
            # #80-AL (RODRIGO 0000905-05): o `includes()` exato falha quando o
            # rótulo do painel tem palavras EXTRAS que a IA não emitiu — ex.:
            # RSR real = "REPOUSO SEMANAL REMUNERADO E FERIADOS SOBRE HORAS
            # EXTRAS 50%", mas a IA emitiu "REPOUSO SEMANAL REMUNERADO SOBRE...".
            # Estratégia em 2 níveis: (1) substring exata; (2) SUBCONJUNTO DE
            # TOKENS (todos os tokens significativos do candidato presentes na
            # linha; escolhe o de MENOR excedente = melhor-fit). Retorna também
            # `labels` (rótulos disponíveis no painel) p/ diagnóstico quando
            # nada casa — assim nunca mais se adivinha rótulo às cegas.
            _match = self._page.evaluate(
                """(alvoCands) => {
                    const strip = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'');
                    const norm = s => strip((s||'')).toUpperCase().replace(/\\s+/g,' ').trim();
                    const cands = (alvoCands||[]).map(norm).filter(Boolean);
                    let cbs = [...document.querySelectorAll('input[type="checkbox"][id*="listaReflexo"][id$=":ativo"]')];
                    // #80-EC (0000725-37): o scan era GLOBAL — o painel da 2ª
                    // DIFERENÇA SALARIAL "confirmou" a periculosidade casando o
                    // reflexo MANUAL da 1ª verba (linha de outra principal) e o
                    // reflexo da 2ª nunca foi criado. Restringir à linha dona
                    // (prefixo formulario:listagem:N: capturado no click Exibir).
                    const pfx = window.__pjcPrincipalPrefix || null;
                    if (pfx) {
                        const mine = cbs.filter(cb => cb.id.startsWith(pfx));
                        if (mine.length) cbs = mine;
                    }
                    const rows = cbs.map(cb => ({cb, txt: norm(cb.closest('tr') ? cb.closest('tr').textContent : '')})).filter(r => r.txt);
                    const labels = rows.map(r => r.txt);
                    if (!cands.length) return {cbId: null, labels};
                    // (0) #80-DK: célula EXATAMENTE igual ao candidato — "AVISO
                    // PRÉVIO SOBRE HORAS EXTRAS 50%" é substring de "... SOBRE
                    // HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL"; o includes()
                    // marcaria o reflexo da verba-irmã.
                    for (const r of rows) {
                        const tr = r.cb.closest('tr');
                        const tds = tr ? [...tr.querySelectorAll('td')] : [];
                        if (tds.some(td => cands.includes(norm(td.textContent)))) return {cbId: r.cb.id, labels};
                    }
                    // (1) substring exata
                    for (const r of rows) {
                        if (cands.some(c => r.txt.includes(c))) return {cbId: r.cb.id, labels};
                    }
                    // (2) subconjunto de tokens (melhor-fit)
                    // #80-AT: ordinal-insensível — '13º' tokeniza como '13' (º não é
                    // [A-Z0-9]) mas a IA emite '13o'/'13O' (letra) que virava token
                    // '13O' ≠ '13' → miss só no 13º. Normalizar dígitos+O/A → dígitos.
                    const stop = new Set(['SOBRE','DE','DA','DO','E','A','O','AO','NA','NO','COM']);
                    const toks = s => new Set(
                        s.split(/[^A-Z0-9%\\/]+/)
                         .map(t => t.replace(/^(\\d+)[OA]$/, '$1'))
                         .filter(t => t && t.length > 1 && !stop.has(t)));
                    let best = null, bestExtra = 1e9;
                    for (const c of cands) {
                        const ct = toks(c);
                        if (!ct.size) continue;
                        for (const r of rows) {
                            const rt = toks(r.txt);
                            let all = true;
                            for (const t of ct) { if (!rt.has(t)) { all = false; break; } }
                            if (all) {
                                const extra = rt.size - ct.size;
                                if (extra < bestExtra) { bestExtra = extra; best = r.cb.id; }
                            }
                        }
                    }
                    return {cbId: best, labels};
                }""",
                alvo_cands,
            )
            cb_id = (_match or {}).get("cbId")
            _lbls = (_match or {}).get("labels") or []
            if not cb_id:
                # #80-AL: dump ÚNICO dos rótulos disponíveis no painel — se o
                # reflexo não casou, mostrar o que O PJE-CALC realmente oferece
                # (ground truth p/ ajustar o alvo/normalizer sem adivinhação).
                if not _labels_diag_logado:
                    self.log(
                        f"    🔎 #80-AL checkboxes de reflexo disponíveis no painel "
                        f"({len(_lbls)}): {_lbls[:12]}"
                    )
                    _labels_diag_logado = True
                # #80-AO (RODRIGO 0000905-05): PAINEL VAZIO (0 checkboxes) ≠
                # "meu checkbox não está entre N". Zero candidatos = a listagem/
                # painel NÃO renderizou (glitch de re-render Seam pós-marcação do
                # reflexo anterior). Re-clicar Exibir na página atual não resolve —
                # é preciso RE-ANCORAR na listagem (sidebar) + aguardar o servidor
                # ociosar antes de reabrir o painel. Sem isso, o Férias caía no
                # Manual (→ dup) por um glitch transiente que se recupera sozinho.
                if len(_lbls) == 0:
                    self.log(f"    ⚠ #80-AO painel de reflexos VAZIO (0 checkboxes) "
                             f"(tentativa {tentativa}/{_MAX_REFL_TENT}) — re-ancorando na listagem")
                    try:
                        self._aguardar_servidor_ocioso(contexto=f"painel-vazio reflexo {reflexo.nome[:30]}")
                        if not self._navegar_menu_via_click("li_calculo_verbas"):
                            self._navegar_menu("li_calculo_verbas")
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(1500)
                        # re-abrir o painel Exibir da principal
                        self._page.evaluate(
                            """(candidatos) => {
                                const norm = s => (s||'').toUpperCase();
                                for (const c of candidatos) {
                                    for (const tr of [...document.querySelectorAll('tr')]) {
                                        if (!norm(tr.textContent).includes(norm(c))) continue;
                                        const exibir = tr.querySelector('span.linkDestinacoes');
                                        if (exibir) { exibir.click(); return true; }
                                    }
                                }
                                return false;
                            }""",
                            candidatos_principal,
                        )
                        self._aguardar_ajax(4000)
                        self._page.wait_for_timeout(1200)
                    except Exception as _e:
                        self.log(f"    ⚠ #80-AO re-âncora painel-vazio: {str(_e)[:100]}")
                    continue
                # Painel presente mas o checkbox não — re-clicar Exibir
                self.log(f"    ⚠ checkbox de '{alvo}' não visível (tentativa {tentativa}/{_MAX_REFL_TENT}) — reabrindo painel")
                self._page.evaluate(
                    """(candidatos) => {
                        const norm = s => (s||'').toUpperCase();
                        for (const c of candidatos) {
                            for (const tr of [...document.querySelectorAll('tr')]) {
                                if (!norm(tr.textContent).includes(norm(c))) continue;
                                const exibir = tr.querySelector('span.linkDestinacoes');
                                if (exibir) { exibir.click(); return true; }
                            }
                        }
                        return false;
                    }""",
                    candidatos_principal,
                )
                self._aguardar_ajax(3000)
                self._page.wait_for_timeout(800)
                continue
            cb_visto = True
            # #80-BY-5 (MARCELA 0000852-87): marcação com CONFIRMAÇÃO do POST
            # A4J real + releitura pós re-render (bean). O caminho anterior
            # (check→fallback JS→reler DOM) gerou 4 runs de "CONFIRMADO" com
            # o H2 em SFLATIVO=N nos 37 reflexos (falso-positivo total).
            # #80-BY-7: pré-save usa 1 tentativa — Aviso/13º são REJEITADOS
            # pelo servidor antes do save da principal (config default
            # incompatível); insistir bombardeava o Seam e corrompia o próprio
            # save ("Erro: 65"). O #80-BK pós-save ativa os rejeitados; o
            # defer Manual (dedup #80-AT) fica como última rede.
            if self._setar_checkbox_reflexo_confirmado(
                cb_id, True, contexto=reflexo.nome, max_tent=1
            ):
                ok_reflexo = True
                self.log(f"    ✓ Reflexo CONFIRMADO no painel: {reflexo.nome}")
                break
            if getattr(self, "_by5_rejeitado_pelo_servidor", False):
                self.log(
                    f"    ↪ #80-BY-7 rejeição server-side pré-save de "
                    f"'{reflexo.nome}' — deixando p/ o #80-BK pós-save ativar"
                )
                break
            self.log(f"    ⚠ Reflexo '{reflexo.nome}' não confirmado (tentativa {tentativa}/{_MAX_REFL_TENT})")
        if not ok_reflexo:
            if not cb_visto:
                # FALLBACK (caso Ariane #64, 13/06/2026): o checkbox candidato
                # NUNCA existiu no painel "Exibir" — o PJE-Calc não pré-cadastra
                # esse reflexo para esta verba (ex.: reflexo sobre verba
                # CALCULADO/DIFERENÇA com base customizada). Em vez de perder o
                # reflexo silenciosamente, criá-lo como verba Manual Tipo=REFLEXO.
                # ⚠ só dispara quando o checkbox jamais apareceu — NÃO quando ele
                # aparece mas falha em persistir (esse caso é tratado pelo retry
                # acima; o fluxo Expresso-pareado do RODRIGO não é afetado).
                if coletar_manual_em is not None:
                    # #80-J: deferir o fallback Manual p/ depois do principal
                    # (criá-lo agora navegaria p/ fora da listagem).
                    coletar_manual_em.append(reflexo)
                    self.log(
                        f"    ⏸ #80-J reflexo '{reflexo.nome}' sem checkbox — "
                        f"deferido como Manual (após o principal)"
                    )
                    return
                self.log(
                    f"    ↪ Reflexo '{reflexo.nome}' sem checkbox no painel — "
                    f"fallback: criando como reflexo Manual"
                )
                try:
                    self._criar_reflexo_manual(verba_principal, reflexo)
                    return
                except Exception as _e:
                    self.log(f"    ⚠ fallback Manual do reflexo falhou: {_e}")
            else:
                # #80-AV (0000544-51 run v3): checkbox VISÍVEL mas o bean NÃO
                # recebeu após todas as tentativas (contenção A4J/Drools — RSR
                # sobre HE 100%). Antes: perda declarada (🛑 e nada mais).
                # Agora que o dedup exige checkbox MARCADO (#80-AT), o defer
                # pro Manual é SEGURO: se o checkbox pegar depois, o dedup vê
                # MARCADO e pula; se não pegou, o Manual recupera o reflexo.
                if coletar_manual_em is not None:
                    coletar_manual_em.append(reflexo)
                    self.log(
                        f"    ⏸ #80-AV reflexo '{reflexo.nome}' visível mas NÃO "
                        f"persistiu — deferido como Manual (dedup #80-AT protege)"
                    )
                    return
            self.log(f"    🛑 Reflexo '{reflexo.nome}' NÃO persistiu após 3 tentativas (alvo='{alvo}')")

        # Overrides de reflexo checkbox (comportamento/incidências) são
        # aplicados na sub-fase #80-ED, após o loop de verbas (o botão
        # Parâmetros do reflexo só existe depois do save da principal).
        if self._reflexo_override_aplicavel(reflexo):
            self.log(f"    ℹ #80-ED override de '{reflexo.nome}' será aplicado após o loop")

    def _setar_checkbox_reflexo_confirmado(
        self, cb_id: str, desejado: bool = True, contexto: str = "", max_tent: int = 3
    ) -> bool:
        """#80-BY-5 (MARCELA 0000852-87, 23/07/2026) — NÃO REVERTER.

        Seta o checkbox de reflexo (`...:listaReflexo:M:ativo`) com CONFIRMAÇÃO
        do A4J REAL. Ground truth do H2 (calc 102): 37/37 reflexos SFLATIVO=N
        apesar de 4 runs de "CONFIRMADO no painel" — o click (nativo ou JS) em
        checkbox de painel colapsando NÃO dispara o A4J (`a4j:support onclick`
        → actionListener ativarReflexo), o DOM fica checked e toda releitura
        era falso-positivo (inclusive o #80-BK via toggle, que lia DOM stale).

        Protocolo: (1) painel da linha DONA aberto (prefixo do id) + checkbox
        VISÍVEL + 400ms p/ animação; (2) click NATIVO dentro de
        expect_response(POST verba-calculo.jsf) — sem o POST, o server não
        recebeu, ponto; (3) re-leitura pós re-render (reRender=listaReflexo →
        conteúdo vem do BEAN). Retry ×3. True = bean atualizado de verdade.
        """
        esc = cb_id.replace(":", "\\:")
        loc = self._page.locator(f"input#{esc}")
        # #80-BY-7: sinaliza rejeição de NEGÓCIO (a4j ok, server re-renderiza
        # no estado antigo) — o caller pré-save usa p/ NÃO insistir (bombardear
        # o Seam com A4J rejeitados corrompia o save da verba, "Erro: 65").
        self._by5_rejeitado_pelo_servidor = False
        for _t in range(1, max_tent + 1):
            # (1) visibilidade — abrir o Exibir da linha dona se preciso
            try:
                if not loc.is_visible():
                    self._page.evaluate(
                        """(cid) => {
                            const m = cid.match(/^(.*?:listagem:\\d+:)listaReflexo:/);
                            if (!m) return false;
                            const el = document.querySelector('a[id^="' + m[1] + '"]');
                            const tr = el ? el.closest('tr') : null;
                            const ex = tr ? tr.querySelector('span.linkDestinacoes') : null;
                            if (ex) { ex.click(); return true; }
                            return false;
                        }""",
                        cb_id,
                    )
                    self._aguardar_ajax(4000)
                    self._page.wait_for_selector(f"input#{esc}", state="visible", timeout=8000)
                self._page.wait_for_timeout(400)  # animação slideDown assentar
            except Exception:
                pass
            # (2) estado atual — se já está como desejado num DOM recém-
            # renderizado, nada a fazer (o re-render vem do bean)
            try:
                atual = self._page.evaluate(
                    "(cid) => { const cb = document.getElementById(cid); return cb ? cb.checked : null; }",
                    cb_id,
                )
            except Exception:
                atual = None
            if atual is not None and bool(atual) == desejado:
                # Estado já é o desejado. Confiável desde que NENHUM caminho
                # legado faça JS click cru nesses checkboxes (todos passam por
                # este helper pós-#80-BY-5); clicar p/ "confirmar" TOGGLARIA
                # para fora do desejado.
                return True
            # (3) click nativo com confirmação do POST A4J
            _a4j_ok = False
            try:
                with self._page.expect_response(
                    lambda r: r.request.method == "POST" and "verba-calculo.jsf" in r.url,
                    timeout=8000,
                ) as _ri:
                    loc.click(force=True)
                _a4j_ok = _ri.value is not None
            except Exception as _e:
                self.log(f"    ⚠ #80-BY-5 click sem POST A4J ({str(_e)[:60]}) — retry {_t}/3 ({contexto})")
                _a4j_ok = False
            self._aguardar_ajax(5000)
            self._page.wait_for_timeout(700)
            try:
                pos = self._page.evaluate(
                    "(cid) => { const cb = document.getElementById(cid); return cb ? cb.checked : null; }",
                    cb_id,
                )
            except Exception:
                pos = None
            if _a4j_ok and pos is not None and bool(pos) == desejado:
                return True
            # #80-BY-6: a4j=True + checked=False = o SERVIDOR rejeitou a
            # ativação (ativarReflexo re-renderizou desmarcado). Capturar a
            # mensagem JSF do painelMensagens — é a causa de negócio (ex.:
            # característica/ocorrência incompatível pré-save da principal).
            if _a4j_ok and bool(pos) != desejado:
                self._by5_rejeitado_pelo_servidor = True
                try:
                    _msgs = self._page.evaluate(
                        """() => [...document.querySelectorAll('[id*="painelMensagens"] li, .rich-messages li, .mensagemErro')]
                            .map(e => (e.textContent||'').trim()).filter(Boolean).slice(0,3)"""
                    )
                    if _msgs:
                        self.log(f"    🔍 #80-BY-6 msg JSF na rejeição: {_msgs}")
                except Exception:
                    pass
            if _t < max_tent:
                self.log(
                    f"    ⚠ #80-BY-5 checkbox não confirmado (a4j={_a4j_ok} "
                    f"checked={pos} desejado={desejado}) — retry {_t}/3 ({contexto})"
                )
        return False

    def _reflexos_ativos_h2(self):
        """#80-BY-15 (MARCELA run 8) — GROUND TRUTH ABSOLUTO: consulta o H2
        (TCP server, MESMO container do bot) e retorna os nomes completos dos
        reflexos ATIVOS (SFLATIVO='S') do cálculo corrente. None = H2
        indisponível (caller usa o fallback do painel DOM).

        Motivo: o checked do painel MENTE mesmo pós-reload em certos estados —
        na run 8, reflexos 'VERIFICADOS' pelo painel (FÉRIAS/RSR marcados
        pré-save) estavam SFLATIVO=N no DB, enquanto os re-marcados pela
        remediação (13º/AVISO) persistiram. Só o DB não mente."""
        import subprocess
        import glob as _glob
        import tempfile
        import os as _os
        num = getattr(self, "_calculo_numero", None)
        if not num or not str(num).isdigit():
            return None
        jars = _glob.glob("/opt/pjecalc/bin/lib/h2-*.jar")
        if not jars:
            return None
        sql = ("SELECT SNMCOMPLETOVERBA FROM TBVERBACALCULO "
               f"WHERE IIDCALCULO={int(num)} AND STPDISCRIMINADOR='R' "
               "AND SFLATIVO='S';")
        spath = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".sql", delete=False,
                                             encoding="utf-8") as f:
                f.write(sql)
                spath = f.name
            out = subprocess.run(
                ["java", "-cp", jars[0], "org.h2.tools.RunScript",
                 "-url", "jdbc:h2:tcp://localhost:9092/./pjecalc",
                 "-user", "pjecalc", "-password", "/pjecalc/",
                 "-script", spath, "-showResults"],
                capture_output=True, text=True, timeout=30,
            )
            nomes = set()
            for ln in (out.stdout or "").splitlines():
                ln = ln.strip()
                if ln.startswith("--> "):
                    nomes.add(ln[4:].strip())
            return nomes
        except Exception as _e:
            self.log(f"    ⚠ #80-BY-15 H2 indisponível: {str(_e)[:80]}")
            return None
        finally:
            if spath:
                try:
                    _os.unlink(spath)
                except Exception:
                    pass

    def _verificar_reflexos_pos_save(self, v) -> None:
        """#80-BK (0000092-41, 17/07/2026) — NÃO REVERTER: ground truth dos
        checkboxes de reflexo APÓS o flush (save de parâmetros).

        O '✓ Reflexo CONFIRMADO no painel' da marcação pode ser FALSO-POSITIVO:
        o fallback JS `cb.click()` deixa o DOM checked mesmo quando o request
        A4J se perde (contenção Drools) e o bean NUNCA recebe — o save então
        persiste sem o reflexo. No 0000092-41, 4 reflexos da prévia saíram
        `ativo=false` no PJC apesar de 4× CONFIRMADO (Aviso e Férias+1/3 sobre
        HE 80%, Férias+1/3 sobre Noturno, 13º sobre Acúmulo) e o usuário teve
        de ativá-los à mão.

        Após 'Parâmetros salvos' (único ponto que flusha checkbox — regra 4b),
        reabrir o painel Exibir re-renderiza DO BEAN: conferir cada reflexo
        checkbox ativo da prévia; faltantes → re-marcar + re-abrir o form +
        re-salvar + Regerar Manter (até 2 remediações)."""
        import re as _re
        import unicodedata as _ud

        alvos = []
        for r in getattr(v, "reflexos", None) or []:
            if getattr(r, "ativo", True) is False:
                continue
            if (getattr(r, "estrategia", None) or "") == "manual":
                continue
            nome = (getattr(r, "nome", "") or getattr(r, "expresso_reflex_alvo", "") or "").strip()
            if nome:
                alvos.append(nome)
        if not alvos:
            return
        candidatos = [v.nome_pjecalc]
        if getattr(v, "expresso_alvo", None) and v.expresso_alvo != v.nome_pjecalc:
            candidatos.append(v.expresso_alvo)

        # #80-BY-17: 'MAIS' stopword + expansão RSR — sem isso "Ferias mais
        # 1/3"/"RSR sobre X" nunca casavam linha nenhuma e o BK PULAVA esses
        # reflexos em silêncio (linha None → continue): só Aviso/13º eram
        # verificados, e FÉRIAS/RSR morriam sem remediação (run 9).
        _stop = {"SOBRE", "DE", "DA", "DO", "DAS", "DOS", "E", "O", "A", "MAIS"}

        def _toks(s: str) -> set:
            s = _ud.normalize("NFKD", s or "")
            s = "".join(c for c in s if not _ud.combining(c)).upper()
            ts = _re.findall(r"[A-Z0-9]+", s)
            out = {_re.sub(r"^(\d+)[OA]$", r"\1", t) for t in ts if t not in _stop}
            if "RSR" in out:
                out.discard("RSR")
                out.update({"REPOUSO", "SEMANAL", "REMUNERADO"})
            return out

        _js_exibir = """(candidatos) => {
            const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
            // #80-BY-4: nomes >50 chars aparecem TRUNCADOS na listagem (#80-O)
            // — igualdade exata falhava ("painel não encontrado"). Aceitar
            // também célula = prefixo do alvo (>=45 chars, anti-colisão).
            const casa = (td, a) => td === a || (a.length > 45 && td.length >= 45 && a.startsWith(td));
            for (const alvo of candidatos) {
                const a = norm(alvo);
                for (const tr of [...document.querySelectorAll('tr')]) {
                    const tds = [...tr.querySelectorAll('td')];
                    if (!tds.some(td => casa(norm(td.textContent.replace(/Exibir|Ocultar/gi,'')), a))) continue;
                    const exibir = tr.querySelector('span.linkDestinacoes');
                    if (exibir) { exibir.click(); return alvo; }
                }
            }
            return null;
        }"""
        _js_form = """(candidatos) => {
            const norm = s => (s||'').normalize('NFC').replace(/\\s+/g,' ').trim().toUpperCase();
            // #80-BY-4: tolerar truncamento-50 da listagem (ver _js_exibir)
            const casa = (td, a) => td === a || (a.length > 45 && td.length >= 45 && a.startsWith(td));
            const linksMain = [...document.querySelectorAll('a.linkParametrizar')]
                .filter(a => a.id && !a.id.includes(':listaReflexo:'));
            for (const alvo of candidatos) {
                const a = norm(alvo);
                for (const link of linksMain) {
                    const tr = link.closest('tr');
                    if (!tr) continue;
                    for (const td of [...tr.querySelectorAll('td')]) {
                        if (casa(norm(td.textContent.replace(/Exibir|Ocultar/gi,'')), a)) {
                            if (link.onclick) { link.onclick(new Event('click')); }
                            else { link.click(); }
                            return alvo;
                        }
                    }
                }
            }
            return null;
        }"""

        for rodada in range(1, 4):
            try:
                self._aguardar_servidor_ocioso(contexto=f"#80-BK verif reflexos {v.nome_pjecalc}")
                if "verba-calculo.jsf" not in (self._page.url or ""):
                    self._navegar_menu_via_click("li_calculo_verbas")
                    self._aguardar_ajax(6000)
                    self._page.wait_for_timeout(800)
                else:
                    # #80-BY-5: RELOAD leve — render 100% do bean/DB. O toggle
                    # do Exibir é jQuery client-side (mostra rows JÁ no DOM):
                    # sem reload, a leitura via DOM stale dizia "VERIFICADOS"
                    # com o H2 em SFLATIVO=N (falso-positivo do próprio BK).
                    try:
                        self._page.reload(wait_until="domcontentloaded", timeout=20000)
                        self._aguardar_ajax(5000)
                        self._page.wait_for_timeout(800)
                    except Exception:
                        pass
                abriu = self._page.evaluate(_js_exibir, candidatos)
                if not abriu:
                    # #80-BY-6: retry paciente — pós-Regerar a listagem pode
                    # estar vazia/transitória; antes pulava a verificação (foi
                    # o caso da INTERJORNADA na run 5).
                    for _t_bk in range(1, 4):
                        self.log(f"    ⏳ #80-BK painel de '{v.nome_pjecalc}' não encontrado — retry {_t_bk}/3")
                        self._aguardar_servidor_ocioso(contexto=f"#80-BK retry painel {v.nome_pjecalc}")
                        try:
                            self._page.reload(wait_until="domcontentloaded", timeout=20000)
                            self._aguardar_ajax(5000)
                            self._page.wait_for_timeout(1000)
                        except Exception:
                            pass
                        abriu = self._page.evaluate(_js_exibir, candidatos)
                        if abriu:
                            break
                if not abriu:
                    self.log(f"    ⚠ #80-BK painel Exibir de '{v.nome_pjecalc}' não encontrado — verificação pulada")
                    return
                self._aguardar_ajax(5000)
                self._page.wait_for_timeout(800)
                linhas = self._page.evaluate(
                    """() => [...document.querySelectorAll("input[type=checkbox][id*=':listaReflexo:'][id$=':ativo']")]
                        .map(cb => ({id: cb.id, checked: cb.checked,
                                     txt: ((cb.closest('tr') || {}).textContent || '').replace(/\\s+/g,' ').trim()}))"""
                ) or []
                # #80-BY-15: quando o H2 responde, o ATIVO vem do BANCO (o
                # checked do painel mentia mesmo pós-reload — run 8).
                _h2_ativos = self._reflexos_ativos_h2()
                _h2_toks = ([_toks(n) for n in _h2_ativos]
                            if _h2_ativos is not None else None)
                if _h2_toks is not None and rodada == 1:
                    self.log(f"    🔬 #80-BY-15 ground truth H2: "
                             f"{len(_h2_ativos)} reflexo(s) ativo(s) no DB")
                # #80-BY-19 (run 10): o subset cru CRUZAVA verbas homônimas —
                # alvo "Aviso sobre HE 50%" ⊆ nome ativo "AVISO ... SOBRE HE
                # 50% - INTERVALO INTRAJORNADA (NATUREZ" (da 2ª HE) → o BK
                # dizia VERIFICADOS sem ter ativado NADA da HE principal
                # (3 reflexos mortos) e da INTERJORNADA (4). Melhor-ajuste
                # GLOBAL: um nome ativo só conta p/ o alvo se este for o fit
                # de MENOR excedente entre TODOS os reflexos da prévia.
                _alvos_globais = []
                if _h2_toks is not None:
                    try:
                        for _vv in (self.previa.verbas_principais or []):
                            for _rr in (getattr(_vv, "reflexos", None) or []):
                                _nm19 = (getattr(_rr, "nome", None)
                                         or getattr(_rr, "expresso_reflex_alvo", "") or "")
                                _tk19 = _toks(_nm19)
                                if _tk19:
                                    _alvos_globais.append(_tk19)
                    except Exception:
                        pass

                def _ativo_no_h2(t_alvo):
                    for ht in _h2_toks:
                        if not (t_alvo <= ht):
                            continue
                        extra_meu = len(ht - t_alvo)
                        melhor_outro = min(
                            (len(ht - g) for g in _alvos_globais
                             if g != t_alvo and g <= ht),
                            default=None,
                        )
                        if melhor_outro is None or extra_meu <= melhor_outro:
                            return True
                    return False

                faltantes = []
                _presentes = []
                for nome in alvos:
                    t_alvo = _toks(nome)
                    linha = next((l for l in linhas if t_alvo <= _toks(l.get("txt", ""))), None)
                    if linha is None:
                        continue  # sem checkbox (reflexo via Manual) — fora do escopo
                    _presentes.append(nome)
                    if _h2_toks is not None:
                        ativo_gt = _ativo_no_h2(t_alvo)
                    else:
                        ativo_gt = bool(linha.get("checked"))
                    if not ativo_gt:
                        faltantes.append((nome, linha["id"]))
                if not faltantes:
                    self.log(f"    ✓ #80-BK reflexos de '{v.nome_pjecalc}' VERIFICADOS no bean pós-save")
                    # #80-EN: o Manual deferido não pode recriar estes.
                    if not hasattr(self, "_reflexos_checkbox_ativos"):
                        self._reflexos_checkbox_ativos = set()
                    self._reflexos_checkbox_ativos.update(
                        (v.nome_pjecalc, n) for n in _presentes)
                    return
                if rodada == 3:
                    self.log(
                        f"    🛑 #80-BK reflexo(s) de '{v.nome_pjecalc}' seguem DESMARCADOS "
                        f"após 2 remediações: {[n for n, _ in faltantes]} — ativar MANUALMENTE no PJE-Calc"
                    )
                    return
                self.log(
                    f"    ✗ #80-BK {len(faltantes)} reflexo(s) de '{v.nome_pjecalc}' DESMARCADO(S) no bean "
                    f"apesar do CONFIRMADO: {[n for n, _ in faltantes]} — re-marcando (rodada {rodada})"
                )
                for _nome, cb_id in faltantes:
                    # #80-BY-15: se o DOM (bean da conversa) JÁ mostra checked
                    # mas o H2 diz inativo, o true está NÃO-FLUSHADO — clicar
                    # TOGGLARIA p/ false; a remediação certa é só o re-save
                    # (flush). Re-marcar apenas quando o bean também está N.
                    try:
                        _chk_atual = self._page.evaluate(
                            "(cid) => { const cb = document.getElementById(cid); return cb ? cb.checked : null; }",
                            cb_id,
                        )
                    except Exception:
                        _chk_atual = None
                    if _chk_atual:
                        self.log(f"    ↪ #80-BY-15 '{_nome}' true no bean, N no DB — só re-save (flush)")
                        continue
                    # #80-BY-5: re-marcar via helper confirmado (POST A4J real
                    # + releitura pós re-render). O JS/check cru girava em
                    # falso (FERIADO EM DOBRO: 3 rodadas sem efeito no bean).
                    if not self._setar_checkbox_reflexo_confirmado(
                        cb_id, True, contexto=f"#80-BK {_nome[:40]}"
                    ):
                        self.log(f"    ⚠ #80-BK re-marcação de '{_nome}' sem A4J confirmado")
                    self._page.wait_for_timeout(300)
                # Flush: reabrir o form de Parâmetros e salvar (regra 4b —
                # checkbox só persiste com save de parâmetros da verba).
                self._aguardar_servidor_ocioso(contexto=f"#80-BK re-save {v.nome_pjecalc}")
                clicou = self._page.evaluate(_js_form, candidatos)
                if not clicou:
                    self.log(f"    ⚠ #80-BK form de '{v.nome_pjecalc}' não abriu p/ re-save — reflexos podem não persistir")
                    return
                self._aguardar_ajax(8000)
                # #80-BY-15: espera PACIENTE do form (o 10s seco abortava com
                # "sem botão save" e a verificação morria — run 8, HE 50%)
                if not self._aguardar_form_verba_paciente(
                    contexto=f"#80-BK re-save {v.nome_pjecalc}"
                ):
                    self.log("    ⚠ #80-BK form do re-save não renderizou — nova rodada")
                    continue
                if not self._clicar_salvar_flex(timeout_ms=8000):
                    self.log("    ⚠ #80-BK sem botão save no re-save — nova rodada")
                    continue
                self._aguardar_ajax(8000)
                ok = self._aguardar_operacao_sucesso(timeout_ms=30000, bloqueante=False)
                self.log(f"    {'✓' if ok else '⚠'} #80-BK re-save de '{v.nome_pjecalc}' {'confirmado' if ok else 'sem confirmação'}")
                self._capturar_conversation_id()
                if "verba-calculo.jsf" not in (self._page.url or ""):
                    self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(6000)
                    self._page.wait_for_timeout(800)
                if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                    self.log(f"    ✓ #80-BK Regerar pós re-save '{v.nome_pjecalc}'")
            except Exception as e:
                self.log(f"    ⚠ #80-BK verificação de reflexos: {str(e)[:150]}")
                return

    def _reflexo_override_aplicavel(self, reflexo) -> bool:
        """#80-ED: há override que só se aplica abrindo os Parâmetros do reflexo?"""
        ov = getattr(reflexo, "parametros_override", None)
        if not ov:
            return False
        estrat = getattr(reflexo, "estrategia_reflexa", None)
        estrat = getattr(estrat, "value", estrat)
        if str(estrat or "checkbox_painel").lower() != "checkbox_painel":
            return False  # o fluxo Manual já aplica o override no form
        return any(
            getattr(ov, campo, None) is not None
            for campo in ("comportamento_reflexo", "periodo_media_reflexo",
                          "tratamento_fracao_mes", "incidencias")
        ) or bool(getattr(ov, "bases_adicionais", None)) or getattr(ov, "multiplicador_limitado", None) is not None

    def _aplicar_override_reflexo_checkbox(self, verba_principal, reflexo) -> bool:
        """#80-ED (0000725-37, 03/10/2026): aplica `parametros_override` de um
        reflexo CHECKBOX abrindo os seus Parâmetros (botão da linha
        `listaReflexo`, disponível após o save da principal).

        O Expresso cria o reflexo com Comportamento = VALOR MENSAL: a
        ocorrência do 13º/férias lê o valor da principal NO MÊS da ocorrência
        (dezembro / mês do gozo). Para principal de valor VARIÁVEL ou de
        período PARCIAL no ano (HE, adicional noturno, diferença salarial
        limitada a alguns meses) o certo é MÉDIA PELO VALOR — o calculista do
        0000725-37 trocou os 4 reflexos à mão (13º 2022: R$ 32,52 com média;
        R$ 0 com valor mensal, pois dezembro/2022 não tinha diferença).

        Campos (doc 07 + XStream do PJC): radios `comportamentoDoReflexo`
        (VALOR_MENSAL | MEDIA_PELO_VALOR | MEDIA_PELO_VALOR_CORRIGIDO |
        MEDIA_PELA_QUANTIDADE), `periodoMediaReflexo` (PERIODO_AQUISITIVO |
        ANO_CIVIL), `tratamentoDaFracaoDeMesDoReflexo` (INTEGRALIZAR |
        MANTER) e checkboxes irpf/inss/fgts. Radios via
        `_marcar_radio_verificado` (releitura pós-AJAX — #80-AG-10); save
        verificado; recusa → Cancelar (#80-DY); Regerar Manter ao final.
        Nunca silencioso: falha vira 🛑 no log.
        """
        ov = reflexo.parametros_override
        alvo = (reflexo.expresso_reflex_alvo or reflexo.nome or "").upper().strip()
        # candidatos: alvo da prévia, "<tipo> SOBRE <nome_pjecalc>" e o nome do reflexo
        # Run 3: o alvo genérico "13 SALARIO SOBRE DIFERENCA SALARIAL" é prefixo
        # dos reflexos das DUAS diferenças — casava sempre a 1ª linha e o
        # override da CCT 2023/2024 era gravado de novo na CCT 2021/2023. O
        # candidato MAIS ESPECÍFICO ("<tipo> SOBRE <nome_pjecalc>") vem primeiro
        # e o matcher itera candidatos por fora.
        alvos = []
        if " SOBRE " in alvo:
            _tipo = alvo[: alvo.index(" SOBRE ")]
            if verba_principal.nome_pjecalc:
                alvos.append(f"{_tipo} SOBRE {verba_principal.nome_pjecalc.upper()}")
        if reflexo.nome and reflexo.nome.upper() not in alvos:
            alvos.append(reflexo.nome.upper())
        if " SOBRE " in alvo:
            _ea = getattr(verba_principal, "expresso_alvo", None)
            if _ea and f"{_tipo} SOBRE {_ea.upper()}" not in alvos:
                alvos.append(f"{_tipo} SOBRE {_ea.upper()}")
        if alvo not in alvos:
            alvos.append(alvo)
        self.log(f"  → #80-ED Parâmetros do reflexo '{alvo[:50]}': aplicando override")
        self._aguardar_servidor_ocioso(contexto="#80-ED pré-form reflexo")
        # Re-ancorar na LISTAGEM de verbas (a Fase 5 deixa o bot na grade de
        # ocorrências; conversa morta → F+R). Run 2: "menu li_calculo_verbas
        # não encontrado no sidebar" e 4 overrides perdidos.
        for _anc in range(1, 3):
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._page.wait_for_function(
                    "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                    timeout=20000,
                )
                break
            except Exception:
                self.log(f"    ⚠ #80-ED listagem de verbas não ancorou (tent {_anc}/2) — Fechar+Reabrir")
                try:
                    self._fechar_e_reabrir_calculo()
                except Exception as _e:
                    self.log(f"    ⚠ #80-ED F+R: {str(_e)[:80]}")
        link_id = None
        for tent in range(1, 4):
            # expandir o "Exibir" da linha DONA do reflexo (mesma técnica do
            # #80-DX em _ajustar_periodo_reflexo: a linha é a do próprio link)
            self._page.evaluate(
                """([alvos, principal]) => {
                    // #80-ED run 2: o alvo da prévia vem sem acento/ordinal
                    // ("13 SALARIO SOBRE…") e o rótulo do PJE-Calc tem
                    // "13º SALÁRIO…" — includes() cru nunca casava. Normalizar
                    // NFD sem diacríticos, º/ª removidos, espaços colapsados.
                    const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')
                        .replace(/[ºª°]/g,'').toUpperCase().replace(/\\s+/g,' ').trim()
                        .replace(/REPOUSO SEMANAL REMUNERADO E FERIADO/g, 'REPOUSO SEMANAL REMUNERADO');
                    // Só os reflexos da linha DONA (célula EXATA = nome da
                    // principal). Com duas verbas do mesmo alvo ("HORAS EXTRAS
                    // 50%" e "… - OJ 394"), o candidato "<tipo> SOBRE <alvo>"
                    // casava o reflexo da OUTRA verba e o repouso entrou na
                    // base dos reflexos anteriores a 20/03/2023.
                    const dono = (() => {
                        const p = norm(principal);
                        for (const a of document.querySelectorAll('a.linkParametrizar')) {
                            if (!a.id || a.id.includes(':listaReflexo:')) continue;
                            const tr = a.closest('tr');
                            if (!tr) continue;
                            for (const td of tr.querySelectorAll('td'))
                                if (norm(td.textContent.replace(/Exibir|Ocultar/gi,'')) === p) {
                                    const m = a.id.match(/^(.*:listagem:\\d+:)/);
                                    return m ? m[1] : null;
                                }
                        }
                        return null;
                    })();
                    const cands = alvos.map(norm).filter(Boolean);
                    const links = [...document.querySelectorAll('a[id*=":listaReflexo:"]')]
                        .filter(a => (a.className||'').includes('linkParametrizar')
                                  || (a.title||'').toUpperCase().includes('PARAMETRIZAR'))
                        .filter(a => !dono || a.id.startsWith(dono));
                    let lk = null;
                    for (const c of cands) {
                        lk = links.find(a => { const tr = a.closest('tr');
                            return tr && norm(tr.textContent).includes(c); });
                        if (lk) break;
                    }
                    if (!lk || lk.offsetParent !== null) return 'ja-visivel-ou-ausente';
                    const m = lk.id.match(/^(.*:listagem:\\d+:)listaReflexo:/);
                    if (!m) return 'sem-prefixo';
                    const cel = [...document.querySelectorAll('[id^="' + m[1] + '"]')]
                        .find(e => !e.id.includes(':listaReflexo:'));
                    const tr = cel ? cel.closest('tr') : null;
                    const ex = tr ? tr.querySelector('span.linkDestinacoes') : null;
                    if (ex) { ex.click(); return 'exibir:' + m[1]; }
                    return 'sem-exibir';
                }""",
                [alvos, verba_principal.nome_pjecalc or ""],
            )
            self._aguardar_ajax(3000)
            self._page.wait_for_timeout(800)
            link_id = self._page.evaluate(
                """([alvos, principal]) => {
                    const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')
                        .replace(/[ºª°]/g,'').toUpperCase().replace(/\\s+/g,' ').trim()
                        .replace(/REPOUSO SEMANAL REMUNERADO E FERIADO/g, 'REPOUSO SEMANAL REMUNERADO');
                    // Só os reflexos da linha DONA (célula EXATA = nome da
                    // principal). Com duas verbas do mesmo alvo ("HORAS EXTRAS
                    // 50%" e "… - OJ 394"), o candidato "<tipo> SOBRE <alvo>"
                    // casava o reflexo da OUTRA verba e o repouso entrou na
                    // base dos reflexos anteriores a 20/03/2023.
                    const dono = (() => {
                        const p = norm(principal);
                        for (const a of document.querySelectorAll('a.linkParametrizar')) {
                            if (!a.id || a.id.includes(':listaReflexo:')) continue;
                            const tr = a.closest('tr');
                            if (!tr) continue;
                            for (const td of tr.querySelectorAll('td'))
                                if (norm(td.textContent.replace(/Exibir|Ocultar/gi,'')) === p) {
                                    const m = a.id.match(/^(.*:listagem:\\d+:)/);
                                    return m ? m[1] : null;
                                }
                        }
                        return null;
                    })();
                    const cands = alvos.map(norm).filter(Boolean);
                    const links = [...document.querySelectorAll('a[id*=":listaReflexo:"]')]
                        .filter(a => (a.title||'').toUpperCase().includes('PARAMETRIZAR')
                                  || (a.className||'').includes('linkParametrizar'))
                        .filter(a => !dono || a.id.startsWith(dono));
                    for (const c of cands) {
                        for (const a of links) {
                            const tr = a.closest('tr');
                            if (tr && norm(tr.textContent).includes(c)) return a.id;
                        }
                    }
                    return null;
                }""",
                [alvos, verba_principal.nome_pjecalc or ""],
            )
            if link_id:
                break
            self.log(f"    ⚠ #80-ED Parâmetros do reflexo '{alvo[:40]}' não visível (tent {tent}/3) — re-navegando")
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._page.wait_for_function(
                    "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                    timeout=15000,
                )
                self._page.wait_for_timeout(1500)
            except Exception:
                pass
        if not link_id:
            self.log(f"    🛑 #80-ED botão Parâmetros do reflexo '{alvo[:40]}' não encontrado — override NÃO aplicado")
            return False
        esc = link_id.replace(":", "\\:")
        form_ok = False
        for _ft in range(1, 4):
            try:
                self._page.locator(f"a#{esc}").click(force=True, timeout=5000)
            except Exception as e:
                self.log(f"    ⚠ click Parâmetros reflexo (tent {_ft}/3): {str(e).splitlines()[0][:80]} — JS click")
                try:
                    self._page.evaluate(
                        "(id) => { const a = document.getElementById(id); if (a) a.click(); return !!a; }",
                        link_id,
                    )
                except Exception:
                    pass
            self._aguardar_ajax(8000)
            try:
                self._page.wait_for_selector(
                    "input[type='radio'][id*='comportamentoDoReflexo'], [id$='periodoInicialInputDate']",
                    timeout=12000,
                )
                form_ok = True
                break
            except Exception:
                self.log(f"    ⚠ #80-ED form do reflexo não carregou (tent {_ft}/3)")
                self._page.wait_for_timeout(2000)
        if not form_ok:
            self.log("    🛑 #80-ED form do reflexo não carregou após 3 tentativas — override NÃO aplicado")
            return False
        self._page.wait_for_timeout(800)
        aplicados, falhas = [], []
        comp = getattr(ov, "comportamento_reflexo", None)
        comp = getattr(comp, "value", comp)
        if comp:
            (aplicados if self._marcar_radio_verificado("comportamentoDoReflexo", str(comp)) else falhas).append(f"comportamento={comp}")
        pm = getattr(ov, "periodo_media_reflexo", None)
        pm = getattr(pm, "value", pm)
        if pm:
            # #80-ET: "Período da Média" é <h:selectOneMenu> SEM id (verba-calculo.xhtml),
            # não radio — localizado pelo rótulo; ausência nunca é silenciosa.
            (aplicados if self._selecionar_menu_por_rotulo("Período da Média", str(pm)) else falhas).append(f"periodoMedia={pm}")
        tf = getattr(ov, "tratamento_fracao_mes", None)
        tf = getattr(tf, "value", tf)
        if tf:
            tf = "MANTER" if str(tf) == "NAO_INTEGRALIZAR" else str(tf)
            # #80-ET: "Tratamento da Fração de Mês" também é selectOneMenu sem id.
            (aplicados if self._selecionar_menu_por_rotulo("Tratamento da Fração de Mês", tf) else falhas).append(f"fracaoMes={tf}")
        inc = getattr(ov, "incidencias", None)
        if inc:
            try:
                self._marcar_checkbox("irpf", bool(inc.irpf))
                self._marcar_checkbox("inss", bool(inc.cs_inss))
                self._marcar_checkbox("fgts", bool(inc.fgts))
                aplicados.append(f"incid=irpf:{inc.irpf}/inss:{inc.cs_inss}/fgts:{inc.fgts}")
            except Exception as _e:
                falhas.append(f"incidencias:{str(_e)[:60]}")
        ml = getattr(ov, "multiplicador_limitado", None)
        if ml is not None:  # limitação à inicial: Multiplicador do reflexo já reduzido
            self._setar_text_se_diferente("outroValorDoMultiplicador", _fmt_br_prec(ml))
            lido = self._page.evaluate("() => (document.querySelector(\"[id$=':outroValorDoMultiplicador']\") || {}).value || ''")
            (aplicados if lido == _fmt_br_prec(ml) else falhas).append(f"multiplicador={_fmt_br_prec(ml)}")
        for base in list(getattr(ov, "bases_adicionais", None) or []):
            (aplicados if self._incluir_base_adicional_no_reflexo(base) else falhas).append(f"base+={base[:40]}")
        if not aplicados and not falhas:
            self.log("    ℹ #80-ED nada a aplicar no form do reflexo")
        self._clicar("salvar")
        self._aguardar_ajax(10000)
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
        if sucesso:
            self.log(f"    ✓ #80-ED override do reflexo '{alvo[:40]}' salvo: {', '.join(aplicados) or '-'}"
                     + (f" (falhas: {', '.join(falhas)})" if falhas else ""))
        else:
            erro = self._verificar_erro_jsf()
            self.log(f"    🛑 #80-ED save do reflexo '{alvo[:40]}' sem confirmação{(' — ' + erro[:120]) if erro else ''}")
            try:
                self._clicar("cancelar", timeout_ms=5000)
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1000)
            except Exception:
                pass
        try:
            if "verba-calculo.jsf" not in self._page.url:
                self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                self.log("    ✓ Regerar pós-override do reflexo")
        except Exception as _e:
            self.log(f"    ⚠ Regerar pós-override reflexo: {_e}")
        return bool(sucesso) and not falhas

    def _incluir_base_adicional_no_reflexo(self, nome_base: str) -> bool:
        """OJ 394: no form de Parâmetros do reflexo, soma OUTRO reflexo ativo
        da mesma principal à base ("Base de Cálculo" > Adicionar Base).

        DOM confirmado em 06/12/2026 (verba-calculo.xhtml): select
        `baseVerbaDeCalculo` lista os reflexos ATIVOS e salvos da principal
        (ex.: "REPOUSO SEMANAL REMUNERADO E FERIADO  SOBRE COMISSÃO" — com dois
        espaços; a comparação colapsa espaços e ignora acentos), link
        `incluirItemProp`, tabela `listagem2` (ground truth do bean). Seleção
        nativa (A4J ajaxSingle), inclusão verificada na tabela, idempotente.
        """
        pg, alvo = self._page, self._norm_ascii(" ".join(str(nome_base).split()))
        LINHAS = """() => { const t = document.querySelector("table[id$=':listagem2']");
            return t ? [...t.querySelectorAll('tbody tr td')].map(d => d.textContent.replace(/\\s+/g,' ').trim()).filter(Boolean) : []; }"""

        # A prévia traz "REPOUSO SEMANAL REMUNERADO SOBRE <verba>"; o rótulo do
        # PJE-Calc é "... REMUNERADO E FERIADO SOBRE <verba>". As opções são só
        # os reflexos da MESMA principal: casa o exato ou o único do mesmo tipo.
        tipo = " ".join(alvo.split()[:2])

        def _casa(textos: list[str]) -> str | None:
            norm = [(t, self._norm_ascii(t)) for t in textos if t]
            exato = [t for t, n in norm if n == alvo]
            if exato:
                return exato[0]
            mesmo_tipo = [t for t, n in norm if n.startswith(tipo + " ")]
            return mesmo_tipo[0] if len(mesmo_tipo) == 1 else None

        def _na_base() -> bool:
            return _casa(pg.evaluate(LINHAS)) is not None

        for tent in range(1, 4):
            try:
                if _na_base():
                    self.log(f"    ✓ base do reflexo já inclui '{nome_base[:50]}'")
                    return True
                pg.wait_for_selector("select[id$=':baseVerbaDeCalculo']", state="attached", timeout=8000)
                opcoes = pg.evaluate("""() => [...document.querySelector("select[id$=':baseVerbaDeCalculo']").options]
                    .map(o => ({v: o.value, t: o.textContent.replace(/\\s+/g,' ').trim()}))""")
                rotulo = _casa([o["t"] for o in opcoes])
                op = next((o for o in opcoes if o["t"] == rotulo), None) if rotulo else None
                if not op:
                    self.log(f"    ⚠ '{nome_base[:50]}' não está entre as bases oferecidas ao reflexo "
                             f"(tent {tent}/3) — opções: {[o['t'][:40] for o in opcoes if o['t']]}")
                    pg.wait_for_timeout(2500)
                    continue
                pg.select_option("select[id$=':baseVerbaDeCalculo']", value=op["v"])
                self._aguardar_ajax(8000)
                self._aguardar_servidor_ocioso("base adicional do reflexo")
                pg.locator("[id$=':incluirItemProp']").first.click()
                self._aguardar_ajax(10000)
                pg.wait_for_timeout(1500)
                if _na_base():
                    self.log(f"    ✓ base do reflexo += '{nome_base[:50]}' (confirmado na tabela)")
                    return True
            except Exception as e:
                self.log(f"    ⚠ base adicional do reflexo (tent {tent}/3): {str(e).splitlines()[0][:90]}")
        self.log(f"    🛑 OJ 394: '{nome_base[:50]}' NÃO entrou na base do reflexo — conferir manualmente")
        return False

    def _ajustar_periodo_reflexo(self, verba_principal, reflexo) -> bool:
        """Abre os Parâmetros do REFLEXO e ajusta o período = período da principal.

        ⚠ INVARIANTE PERMANENTE — NÃO REVERTER (run v9 RODRIGO 12/06/2026):
        o período DEFAULT do reflexo criado pelo Expresso cobre apenas o mês
        do desligamento — para 13º multi-ano a MULTA 467 incidia só sobre o
        avo do ano da rescisão (506,00 = 50%×1.012 [8/12 2025] em vez de
        1.201,75; faltava o 11/12 de 2024). Ajustar o período do reflexo ao
        da principal faz o Regerar gerar ocorrências sobre TODOS os avos.

        Pré-requisito: checkbox do reflexo já salvo/flushado (o botão
        "Parâmetros" do reflexo só fica disponível após o save — CLAUDE.md
        "Reflexos — fluxo correto"). Chamar após o save de params da verba.
        """
        alvo = (reflexo.expresso_reflex_alvo or "").upper().strip()
        p = verba_principal.parametros
        link_id = None
        for tent in range(1, 4):
            # #80-DX (0000348-36, 29/09/2026): expandir o "Exibir" da linha
            # CERTA. O match antigo `tr.textContent.includes(verba)` casava a
            # <tr> EXTERNA de layout (Invariante 2) e expandia a 1ª verba da
            # listagem; o link do reflexo da verba desejada ficava OCULTO e o
            # click nativo falhava 3× ("Element is not visible") → período e
            # característica do reflexo NÃO ajustados (13º multi-ano sobre o
            # ADICIONAL apuraria só os avos do ano da rescisão). Agora: a
            # linha é a do PRÓPRIO link do reflexo (formulario:listagem:N:),
            # e só se expande quando o link ainda está oculto (o toggle
            # fecharia um painel já aberto).
            self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                    const links = [...document.querySelectorAll('a[id*=":listaReflexo:"]')]
                        .filter(a => (a.className||'').includes('linkParametrizar')
                                  || (a.title||'').toUpperCase().includes('PARAMETRIZAR'));
                    const lk = links.find(a => { const tr = a.closest('tr');
                        return tr && norm(tr.textContent).includes(norm(alvo)); });
                    if (!lk || lk.offsetParent !== null) return 'ja-visivel-ou-ausente';
                    const m = lk.id.match(/^(.*:listagem:\\d+:)listaReflexo:/);
                    if (!m) return 'sem-prefixo';
                    const cel = [...document.querySelectorAll('[id^="' + m[1] + '"]')]
                        .find(e => !e.id.includes(':listaReflexo:'));
                    const tr = cel ? cel.closest('tr') : null;
                    const ex = tr ? tr.querySelector('span.linkDestinacoes') : null;
                    if (ex) { ex.click(); return 'exibir:' + m[1]; }
                    return 'sem-exibir';
                }""",
                alvo,
            )
            self._aguardar_ajax(3000)
            self._page.wait_for_timeout(800)
            link_id = self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                    const links = [...document.querySelectorAll('a[id*=":listaReflexo:"]')]
                        .filter(a => (a.title||'').toUpperCase().includes('PARAMETRIZAR')
                                  || (a.className||'').includes('linkParametrizar'));
                    for (const a of links) {
                        const tr = a.closest('tr');
                        if (tr && norm(tr.textContent).includes(norm(alvo))) return a.id;
                    }
                    return null;
                }""",
                alvo,
            )
            if link_id:
                break
            self.log(f"    ⚠ Parâmetros do reflexo '{alvo[:40]}' não visível (tent {tent}/3) — re-navegando")
            try:
                if not self._navegar_menu_via_click("li_calculo_verbas"):
                    self._navegar_menu("li_calculo_verbas")
                self._page.wait_for_function(
                    "() => document.querySelectorAll('a.linkParametrizar').length > 0",
                    timeout=15000,
                )
                self._page.wait_for_timeout(1500)
            except Exception:
                pass
        if not link_id:
            self.log(f"    🛑 botão Parâmetros do reflexo '{alvo[:40]}' não encontrado — período não ajustado")
            return False
        esc = link_id.replace(":", "\\:")
        form_ok = False
        for _ft in range(1, 4):
            try:
                self._page.locator(f"a#{esc}").click(force=True, timeout=5000)
            except Exception as e:
                # #80-DX: link oculto (painel recolhido) → JS element.click()
                # dispara o onclick A4J mesmo sem visibilidade (mesmo padrão
                # do "exact-cell:js-click" do Parâmetros da principal).
                self.log(f"    ⚠ click nativo Parâmetros reflexo (tent {_ft}/3): {str(e).splitlines()[0][:90]} — JS click")
                try:
                    self._page.evaluate(
                        "(id) => { const a = document.getElementById(id); if (a) a.click(); return !!a; }",
                        link_id,
                    )
                except Exception as e2:
                    self.log(f"    ⚠ JS click Parâmetros reflexo: {str(e2)[:90]}")
            self._aguardar_ajax(8000)
            try:
                self._page.wait_for_selector(
                    "[id$='periodoInicialInputDate'], [id$=':periodoInicial']",
                    timeout=12000,
                )
                form_ok = True
                break
            except Exception:
                self.log(f"    ⚠ form do reflexo não carregou (tent {_ft}/3) — re-tentando")
                self._page.wait_for_timeout(2000)
        if not form_ok:
            self.log("    🛑 form do reflexo não carregou após 3 tentativas (período não ajustado)")
            return False
        self._page.wait_for_timeout(1000)
        # ⚠ INVARIANTE (run v17/v18, 12/06/2026): além do período, o reflexo
        # precisa ESPELHAR a ocorrência de pagamento da PRINCIPAL. O default
        # do reflexo Expresso (desligamento) gera UMA ocorrência cuja base
        # soma apenas as ocorrências da principal do mês da rescisão — para
        # 13º multi-ano (ocorrência DEZEMBRO) o avo de dez/2024 ficava fora
        # (506,00 em vez de 1.201,75). Com ocorrenciaPagto=DEZEMBRO o
        # PJE-Calc gera uma ocorrência do reflexo por ano, cada uma com a
        # base do avo daquele ano — sem edição manual de valores na grade.
        # (Edição via grade é INVIÁVEL: dump v17 provou que os inputs
        # valorDevido de verba CALCULADO ficam vazios — coluna mostra só o
        # texto "Calculado"; não há números para somar.)
        # ⚠ INVARIANTE (diag v19, 12/06/2026 — NÃO trocar por _marcar_radio):
        # característica + ocorrência do reflexo devem ser espelhadas da
        # principal NUM ÚNICO SUBMIT. O click humano em cada radio dispara
        # a4j:support que valida o form INTERMEDIÁRIO e o servidor REJEITA
        # ("As verbas 13º SALÁRIO, utilizadas como base de cálculo, são
        # incompatíveis com a característica/ocorrência de pagamento
        # selecionados") re-renderizando com o valor antigo — a combinação
        # válida (DECIMO_TERCEIRO+DEZEMBRO) é inalcançável por cliques
        # sequenciais. Fix comprovado: marcar AMBOS via JS checked SEM
        # disparar onchange (nenhum A4J intermediário) e deixar o Salvar
        # full-form validar a combinação final — persiste no bean
        # (verificado por reabertura do form). Períodos primeiro (fill
        # dispara A4J dos calendars); radios via JS por último (inertes).
        for sufixo, valor in (
            ("periodoInicialInputDate", p.periodo_inicio),
            ("periodoFinalInputDate", p.periodo_fim),
        ):
            if self._page.locator(f"[id$='{sufixo}']").count() > 0:
                self._setar_text_se_diferente(sufixo, valor)
            else:
                self._setar_text_se_diferente(sufixo.replace("InputDate", ""), valor)
        try:
            carac = (
                p.caracteristica.value
                if hasattr(p.caracteristica, "value")
                else str(p.caracteristica)
            )
            ocorr = (
                p.ocorrencia_pagamento.value
                if hasattr(p.ocorrencia_pagamento, "value")
                else str(p.ocorrencia_pagamento)
            )
            if carac and ocorr:
                aplicado = self._page.evaluate(
                    """(args) => {
                        let n = 0;
                        for (const [name, val] of args) {
                            for (const r of document.querySelectorAll(`input[name='formulario:${name}']`)) {
                                const want = (r.value === val);
                                if (r.checked !== want) { r.checked = want; if (want) n++; }
                            }
                        }
                        return n;
                    }""",
                    [["caracteristicaVerba", carac], ["ocorrenciaPagto", ocorr]],
                )
                if aplicado:
                    self.log(
                        f"    → característica/ocorrência do reflexo espelhadas da principal "
                        f"(JS, submit único): {carac}/{ocorr}"
                    )
        except Exception as _e:
            self.log(f"    ⚠ espelhar característica/ocorrência do reflexo: {_e}")
        self.log(f"    → salvando período do reflexo = {p.periodo_inicio}–{p.periodo_fim}")
        self._clicar("salvar")
        self._aguardar_ajax(10000)
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
        if not sucesso:
            erro = self._verificar_erro_jsf()
            self.log(f"    ⚠ save do reflexo sem confirmação{(' — ' + erro[:120]) if erro else ''}")
            # #80-DY: save recusado deixa o apresentador (@Synchronized,
            # conversa) em modo ALTERAÇÃO — toda verba-calculo.jsf passa a
            # renderizar o form, sem listagem (Regerar "não encontrado",
            # guarda da Fase 14 lê 0 verbas). Cancelar devolve à listagem.
            try:
                self._clicar("cancelar", timeout_ms=5000)
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1000)
                self.log("    ↩ #80-DY form do reflexo cancelado (volta à listagem)")
            except Exception as _ec:
                self.log(f"    ⚠ #80-DY cancelar form do reflexo: {str(_ec)[:90]}")
        try:
            if "verba-calculo.jsf" not in self._page.url:
                self._navegar_menu("li_calculo_verbas")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                self.log("    ✓ Regerar pós-período do reflexo")
        except Exception as _e:
            self.log(f"    ⚠ Regerar pós-período reflexo: {_e}")

        # NOTA (v18): a correção via grade (_corrigir_valor_reflexo_na_grade)
        # foi SUBSTITUÍDA pelo espelhamento da ocorrência de pagamento acima.
        # Dump v17 (fase=soma_zero) provou que em verba CALCULADO os inputs
        # valorDevido da grade ficam vazios (coluna renderiza o texto
        # "Calculado") — a soma pela grade é estruturalmente inviável. A
        # função permanece no código como referência/fallback para verbas
        # INFORMADO (inputs preenchidos), mas não é chamada aqui.
        return bool(sucesso)

    def _corrigir_valor_reflexo_na_grade(self, verba_principal, alvo_reflexo: str) -> None:
        """Na grade de Ocorrências da PRINCIPAL: valorDevidoReflexo da multa
        467 := 50% × soma dos valorDevido ativos da principal. Salva + flag
        _ocorrencias_editadas + Regerar Manter (preserva a edição)."""
        nome = verba_principal.nome_pjecalc
        if "verba-calculo.jsf" not in self._page.url:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(800)
        link_id = self._page.evaluate(
            """(alvo) => {
                const norm = s => (s||'').toUpperCase().replace(/\\s+/g,' ').trim();
                const links = [...document.querySelectorAll('a.linkOcorrencias')]
                    .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                for (const a of links) {
                    const tr = a.closest('tr');
                    if (!tr) continue;
                    for (const td of tr.querySelectorAll('td')) {
                        if (norm(td.textContent.replace(/Exibir|Ocultar/gi,'')) === norm(alvo)) return a.id;
                    }
                }
                return null;
            }""",
            nome,
        )
        if not link_id:
            self.log(f"    ⚠ linkOcorrencias de '{nome}' não encontrado — base do reflexo não corrigida")
            return
        esc = link_id.replace(":", "\\:")
        self._page.locator(f"a#{esc}").click(force=True)
        self._aguardar_ajax(8000)
        # ⚠ run v13: o click navega para parametrizar-ocorrencia.jsf — um
        # evaluate disparado durante a navegação morre com "Execution context
        # was destroyed". Esperar a grade renderizar + retry no evaluate.
        try:
            self._page.wait_for_selector("input[id*=':valorDevido']", timeout=15000)
        except Exception:
            pass
        self._page.wait_for_timeout(1500)
        res = None
        for _t in range(3):
            try:
                res = self._page.evaluate(
                    """() => {
                const parseBR = s => parseFloat((s||'0').replace(/\\./g,'').replace(',','.')) || 0;
                let soma = 0;
                for (const inp of document.querySelectorAll("input[id^='formulario:listagem:'][id$=':valorDevido']")) {
                    const m = inp.id.match(/^formulario:listagem:(\\d+):valorDevido$/);
                    if (!m) continue;
                    const cb = document.getElementById(`formulario:listagem:${m[1]}:ativo`);
                    if (cb && !cb.checked) continue;
                    soma += parseBR(inp.value);
                }
                // Fallback (run v14): no 13º CALCULADO a coluna Devido da
                // principal é TEXTO (sem input) — somar pela célula da coluna
                // 'Devido' da rich:dataTable principal.
                if (!soma) {
                    const tbl = document.querySelector("table[id$=':listagem']");
                    if (tbl) {
                        const headRow = tbl.querySelector('tr');
                        const headers = headRow ? [...headRow.querySelectorAll('th,td')].map(c => (c.textContent||'').trim().toUpperCase()) : [];
                        let idx = headers.findIndex(h => h.startsWith('DEVIDO'));
                        if (idx >= 0) {
                            for (const tr of tbl.querySelectorAll('tr')) {
                                const tds = [...tr.querySelectorAll('td')];
                                if (tds.length <= idx) continue;
                                const cb = tr.querySelector("input[type='checkbox'][id$=':ativo']");
                                if (!cb) continue;           // só linhas de ocorrência
                                if (!cb.checked) continue;   // só ativas
                                soma += parseBR(tds[idx].textContent);
                            }
                        }
                    }
                }
                const alvos = [];
                for (const inp of document.querySelectorAll("input[id*=':listagem:'][id$=':valorDevidoReflexo']")) {
                    let el = inp.closest('table');
                    let blob = '';
                    while (el && blob.length < 4000) { blob = (el.textContent||''); if (/467/.test(blob)) break; el = el.parentElement; }
                    if (/467/.test(blob)) alvos.push({id: inp.id, atual: inp.value});
                }
                return {soma, alvos};
            }"""
                )
                break
            except Exception as _e:
                if "Execution context" in str(_e) and _t < 2:
                    self._page.wait_for_timeout(2000)
                    continue
                raise
        if res is None:
            self.log("    ⚠ grade não estabilizou — base do reflexo não corrigida")
            return
        soma = res.get("soma") or 0.0
        alvos = res.get("alvos") or []
        if not soma or not alvos:
            self.log(f"    ⚠ grade: soma_principal={soma} inputs_reflexo467={len(alvos)} — nada a corrigir")
            # Instrumentação (v16): dump da grade quando a soma falha — o DOM
            # da grade do 13º CALCULADO difere do mapeado (SALDO) e ainda não
            # foi inspecionado. O dump alimenta o fix na próxima sessão.
            try:
                self._dump_dom_indenizacao(f"{nome}-grade-reflexo467", fase="soma_zero")
            except Exception:
                pass
            return
        alvo_valor = round(soma * 0.5, 2)
        alvo_br = _fmt_br(alvo_valor)
        mudou = False
        for a in alvos:
            atual = (a.get("atual") or "").strip()
            if atual == alvo_br:
                continue
            self._page.evaluate(
                """([iid, val]) => {
                    const el = document.getElementById(iid);
                    if (!el) return;
                    el.value = val;
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur', {bubbles: true}));
                }""",
                [a["id"], alvo_br],
            )
            mudou = True
            self.log(f"    ✓ valorDevidoReflexo (467) {atual or '—'} → {alvo_br} (50% × {_fmt_br(soma)})")
        if not mudou:
            self.log(f"    ⊙ base do reflexo já correta ({alvo_br})")
            return
        self._aguardar_ajax(2000)
        self._clicar_salvar_flex()
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
        if sucesso:
            self.log("    ✓ grade salva (base do reflexo corrigida)")
            self._ocorrencias_editadas = True
        else:
            self.log("    ⚠ save da grade sem confirmação")
        try:
            self._navegar_menu("li_calculo_verbas")
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(800)
            if self._regerar_com_modal_confirmacao(sobrescrever=False, log_prefix="    "):
                self.log("    ✓ Regerar pós-edição do reflexo [Manter]")
        except Exception as _e:
            self.log(f"    ⚠ Regerar pós-edição reflexo: {_e}")

    def _garantir_incluir_disponivel(self) -> None:
        """Garante que a listagem de verbas com o botão 'incluir' (Lançamento
        Manual) está visível ANTES de clicá-lo.

        ⚠ FIX #73 (ONASSES 0000495-10, 18/06/2026): após o save de uma verba
        Manual, a conversa Seam fica num estado em que a listagem de verbas
        re-renderiza SEM o botão 'incluir', e re-navegar pelo sidebar NÃO o
        restaura (observado em run real: 3/3 retries 'Botão não encontrado:
        incluir' para 13º e FÉRIAS → verbas perdidas → PJC incompleto). O que
        restaura é o Fechar+Reabrir (mesmo mecanismo do Expresso): força @End
        da conv, commita a verba anterior ao DB e reabre uma conv fresh em edit
        mode na listagem completa.

        ⚠ FIX #80-U (MARIA THAYSNARA 0000632-89, 28/06/2026): 3 de 4 verbas
        Manual não criadas porque `incluir` nunca aparecia pós-F+R. Causa raiz:
        LockTimeout no @Synchronized apresentadorVerbaDeCalculo (mesma raiz que
        #80-H/#80-G) — navegar para verba-calculo.jsf enquanto server processava
        Drools/Regerar causava "Erro Interno no Servidor" sem `incluir`. O F+R
        tentava pre-nav para verba-calculo.jsf → novo LockTimeout → Fechar não
        encontrado → Reabrir direto. Após Reabrir, o servidor ainda estava ocupado
        → novo LockTimeout ao tentar sidebar → loop infinito de F+Rs sem resolver.

        FIX: (1) gate #80-H (_aguardar_servidor_ocioso) ANTES de cada sidebar
        click; (2) recovery #80-G (reload leve) se LockTimeout ainda ocorrer.
        Ambos aplicados tanto no loop pré-F+R quanto pós-F+R. NÃO REVERTER.
        """
        def _tem_incluir() -> bool:
            try:
                return bool(self._page.evaluate(
                    """() => { const e = document.querySelector("[id$=':incluir']");
                               return !!(e && e.offsetParent !== null); }"""
                ))
            except Exception:
                return False

        def _tem_locktimeout() -> bool:
            try:
                return bool(self._page.evaluate(
                    """() => {
                        const t = (document.body || {}).textContent || '';
                        return t.includes('Erro Interno no Servidor');
                    }"""
                ))
            except Exception:
                return False

        def _aguardar_incluir_positivo(timeout_ms: int = 45000) -> bool:
            """Aguarda positivamente o botão 'incluir' via wait_for_function.

            ⚠ FIX #80-U v2 (MARIA THAYSNARA 28/06/2026, RUN 5): a v1 usava
            _aguardar_ajax(6000)+wait_for_timeout(800)+_tem_incluir() — timeout
            fixo de 6.8s insuficiente quando @Synchronized lock ainda está ocupado
            (Drools pesado 10–30s server-side, sem AJAX em voo → _aguardar_ajax
            retorna imediatamente, networkidle ≠ lock liberado). Aguarda até 45s.
            """
            try:
                self._page.wait_for_function(
                    """() => { const e = document.querySelector("[id$=':incluir']");
                               return !!(e && e.offsetParent !== null); }""",
                    timeout=timeout_ms
                )
                return True
            except Exception:
                return False

        def _tentar_sidebar(n: int = 2) -> bool:
            """n× sidebar click com gate #80-H + espera positiva 45s + recovery #80-G."""
            for _t in range(n):
                # Gate #80-H: não navegar enquanto server ainda processa op pesada
                self._aguardar_servidor_ocioso(contexto="pré-incluir Manual (#80-U)")
                self._navegar_menu_via_click("li_calculo_verbas")
                # Aguarda positivamente até 45s (substituiu timeout fixo de 6.8s)
                if _aguardar_incluir_positivo(45000):
                    return True
                # Se expirou 45s: verificar se é LockTimeout (página de erro) vs lento
                if _tem_locktimeout():
                    self.log("    ⚠ 'incluir' ausente 45s: LockTimeout #80-G — aguardando lock liberar")
                    for _r in range(1, 8):
                        self._page.wait_for_timeout(4000)
                        try:
                            self._page.reload(wait_until="domcontentloaded", timeout=12000)
                            self._aguardar_ajax(5000)
                        except Exception:
                            pass
                        if _aguardar_incluir_positivo(30000):
                            self.log(f"    ✓ 'incluir' recuperado via reload leve {_r} (#80-G)")
                            return True
                        if not _tem_locktimeout():
                            break  # saiu da página de erro — re-tentar sidebar no próximo ciclo
                else:
                    # Sem LockTimeout mas sem 'incluir' após 45s: diagnóstico
                    try:
                        _diag_i = self._page.evaluate(
                            """() => ({
                                url: location.href.slice(-60),
                                bodyLen: document.body ? document.body.textContent.length : 0,
                                nInputs: document.querySelectorAll('input').length,
                                temListagem: !!document.querySelector('[id*=listagem]'),
                            })"""
                        )
                        self.log(f"    ℹ 'incluir' não apareceu em 45s — DIAG: {_diag_i}")
                    except Exception:
                        pass
            return False

        if _tem_incluir():
            return
        # 1) SIDEBAR CLICK para li_calculo_verbas (NÃO url-goto).
        # ⚠ CAUSA RAIZ (ONASSES, log forense 18/06/2026): após o save de uma
        # verba Manual, a listagem só re-renderiza o botão 'incluir' quando o
        # bean Seam da listagem é RE-INICIADO via factory @Begin — e isso só
        # acontece pelo CLIQUE no menu lateral. `_navegar_menu` faz url-goto
        # PRIMEIRO, que NÃO chama o factory → o Seam redireciona para calculo.jsf
        # SEM 'incluir' (log: "URL pós-click sidebar não é verba-calculo.jsf
        # (calculo.jsf...)"). Por isso a tentativa anterior com `_navegar_menu`
        # + F+R falhava 3/3. `_navegar_menu_via_click` clica o sidebar e
        # re-captura o conversationId (que muda após cada save Manual).
        if _tentar_sidebar(2):
            return
        # 2) Fechar+Reabrir (conv fresh em edit mode) + sidebar click
        self.log("    ℹ 'incluir' (Manual) ausente — Fechar+Reabrir + click sidebar para restaurar")
        try:
            self._fechar_e_reabrir_calculo("pré-Manual incluir")
        except Exception as _e:
            self.log(f"    ⚠ F+R pré-Manual falhou: {_e}")
        if _tentar_sidebar(2):
            return
        if not _tem_incluir():
            self.log("    ⚠ 'incluir' ainda ausente após click sidebar + F+R (#80-U)")

    def _lancar_verba_manual(self, v) -> None:
        """Criar verba via botão Manual ('Lançamento Manual de Parcela')."""
        self.log(f"  → Manual: {v.nome_pjecalc}")
        # ⚠ FIX #73: garantir listagem com 'incluir' antes de clicar (após save
        # de verba Manual anterior a conv Seam fica stale e o botão some).
        self._garantir_incluir_disponivel()
        self._clicar("incluir")
        self._aguardar_ajax(8000)

        # ⚠ CRÍTICO (ALINE 02/06/2026): _aguardar_ajax retorna assim que o
        # AJAX em vôo termina (~200ms), MAS o form Manual pode demorar muito
        # mais para o JSF renderizar todos os campos (radios, lupa Assunto
        # CNJ, valorInformadoDoDevido) — especialmente quando Seam EPC está
        # sob carga (ex.: 5 históricos salariais salvos antes).
        #
        # Sintoma do bug: bot tentava radios/lupa/valor INSTANTANEAMENTE
        # após _aguardar_ajax, todos falhavam silenciosamente com "não
        # encontrado", só `comentarios` aparecia tarde. Verba salvava
        # com TODOS os campos zerados → não aparecia no PJC final.
        #
        # Fix: aguardar EXPLICITAMENTE até que o input `descricao` (campo
        # de Nome da verba — sempre presente no form Manual) fique visível.
        # Padrão idêntico ao fase_historico_salarial (que funciona estável).
        form_pronto = False
        for sel in (
            "input[id='formulario:descricao']",
            "input[id$=':descricao'][type='text']",
            "input[name='formulario:descricao']",
        ):
            try:
                self._page.wait_for_selector(sel, state="visible", timeout=15000)
                form_pronto = True
                self.log(f"  ✓ form Manual aberto via selector: {sel}")
                break
            except Exception:
                continue
        if not form_pronto:
            # Diagnóstico: listar inputs visíveis para ajudar futuros bugs
            _ids = self._page.evaluate(
                """() => [...document.querySelectorAll('input,select,textarea')]
                    .filter(e => e.id && e.offsetParent)
                    .map(e => e.id).slice(0, 30)"""
            )
            self.log(f"  ⚠ form Manual NÃO abriu em 15s — IDs visíveis: {_ids}")
            self.log(f"  ⚠ Pulando '{v.nome_pjecalc}' para evitar salvar verba vazia")
            return

        self._preencher_form_parametros_verba(v, com_identificacao=True)

        self._clicar("salvar")
        self._aguardar_ajax(10000)
        # ⚠ FIX #73: re-capturar o conversationId — o save Manual abre nova conv
        # Seam; sem isso a navegação seguinte usa um conv stale e o Seam
        # redireciona para calculo.jsf (sem 'incluir' p/ a próxima verba Manual).
        self._capturar_conversation_id()

        # Verificar mensagem de sucesso JSF
        body = self._page.locator("body").text_content() or ""
        if "operação realizada com sucesso" not in body.lower() and "sucesso" not in body.lower():
            self.log(f"  ⚠ Verba '{v.nome_pjecalc}' — mensagem de sucesso não detectada")
            # #80-BU: capturar as MENSAGENS JSF reais — o save pode ter sido
            # REJEITADO silenciosamente (0000198-03: ocorrência DESLIGAMENTO
            # fora do período) e sem isso a causa fica invisível no log.
            try:
                _msgs_mn = self._page.evaluate(
                    """() => [...new Set([...document.querySelectorAll('.rich-message, .rich-messages, .rf-msg, .rf-msgs')]
                        .map(e => (e.textContent||'').replace(/\\/\\/<!\\[CDATA\\[[\\s\\S]*$/, '').trim())
                        .filter(t => t && t.length < 250))]"""
                ) or []
                for _m in _msgs_mn[:5]:
                    self.log(f"    ⚠ #80-BU msg JSF: {_m[:180]}")
            except Exception:
                pass
            # Drools pode estar processando em background (ex.: FGTS com base complexa como PISO DA
            # CATEGORIA) segurando o @Synchronized apresentadorVerbaDeCalculo por >3 min.
            # Sem espera, a próxima chamada a _garantir_incluir_disponivel (45s×4=180s) ainda é
            # insuficiente e a verba seguinte é perdida. (#80-V)
            self.log(f"  ⏳ Aguardando 90s para Drools finalizar antes da próxima verba (#80-V)...")
            self._page.wait_for_timeout(90000)
        # #80-BU: GROUND TRUTH — confirmar a verba na LISTAGEM (re-render do
        # bean) antes de declarar criada. O '✓ criado' incondicional mascarou
        # a perda das 3 verbas do 0000198-03 (save rejeitado sem mensagem, run
        # 'concluída' e guard anti-fantasma abortando só no pré-Liquidar).
        _confirmada_mn = False
        try:
            self._aguardar_servidor_ocioso(contexto=f"#80-BU verif Manual {v.nome_pjecalc}")
            if "verba-calculo.jsf" not in (self._page.url or ""):
                self._navegar_menu_via_click("li_calculo_verbas")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(800)
            _confirmada_mn = bool(self._page.evaluate(
                """(alvo) => {
                    const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')
                        .replace(/\\s+/g,' ').trim().toUpperCase();
                    const links = [...document.querySelectorAll('a.linkParametrizar')]
                        .filter(a => a.id && !a.id.includes(':listaReflexo:'));
                    for (const link of links) {
                        const tr = link.closest('tr');
                        if (!tr) continue;
                        for (const td of [...tr.querySelectorAll('td')]) {
                            if (norm(td.textContent.replace(/Exibir|Ocultar/gi,'')) === norm(alvo)) return true;
                        }
                    }
                    return false;
                }""",
                (v.nome_pjecalc or "")[:50],  # descricao trunca a 50 (#80-O)
            ))
        except Exception as _e:
            self.log(f"    ⚠ #80-BU verificação na listagem: {str(_e)[:100]}")
        if not _confirmada_mn:
            raise RuntimeError(
                f"verba Manual '{v.nome_pjecalc}' NÃO apareceu na listagem pós-save (#80-BU)"
            )
        self.log(f"  ✓ Manual '{v.nome_pjecalc}' criado (CONFIRMADO na listagem)")

    def fase_cartao_de_ponto(self) -> None:
        """Cartão de Ponto — cria N cartões via formulário Novo do PJE-Calc.

        ⚠ MULTI-PERÍODO (27/05/2026): se a sentença reconhece >1 dinâmica
        de jornada em períodos distintos (Scarlette: jornada A até 21/09 +
        jornada B 22/09 em diante), `cartoes_de_ponto` é uma lista. Bot
        itera, criando UM cartão por período via 'Novo' no PJE-Calc.

        Compat: `cartao_de_ponto` singular ainda funciona (normalizer migra
        para lista de 1 item).

        Mapeamento DOM: cartaodeponto/apuracao-cartaodeponto.jsf (v2.15.1).
        """
        # Coleta a lista de cartões a criar (lista preferencial → singular fallback)
        cartoes_list = getattr(self.previa, "cartoes_de_ponto", None) or []
        cp_singular = getattr(self.previa, "cartao_de_ponto", None)
        if not cartoes_list and cp_singular:
            cartoes_list = [cp_singular]
        # Filtra vazios
        cartoes_validos = []
        for cp in cartoes_list:
            if cp is None:
                continue
            dados = cp.model_dump(exclude_none=True) if hasattr(cp, "model_dump") else {}
            if dados:
                cartoes_validos.append(cp)
        if not cartoes_validos:
            self.log("Fase 5 — Cartão de Ponto: sem dados (pulando)")
            return
        n_cartoes = len(cartoes_validos)
        if n_cartoes > 1:
            self.log(f"Fase 5 — Cartão de Ponto ({n_cartoes} cartões — multi-período)")
        else:
            self.log("Fase 5 — Cartão de Ponto")
        # Processar cada cartão em sequência. _processar_um_cartao_de_ponto
        # já navega para a listagem + clica Novo internamente, então não
        # precisamos pre-navegar aqui.
        # #80-DQ: a apuração é ÚNICA para todos os cartões (ver
        # _processar_um_cartao_de_ponto) — a verificação da tabela precisa dos
        # períodos de TODOS eles.
        self._cartoes_fase5 = list(cartoes_validos)
        for idx, cp in enumerate(cartoes_validos):
            if n_cartoes > 1:
                self.log(f"  ── Cartão {idx+1}/{n_cartoes} ──")
            self._processar_um_cartao_de_ponto(cp, idx=idx + 1, total=n_cartoes)
        if n_cartoes > 1:
            # #80-DQ (0001156-86, 15/09/2026): com N cartões, apurar UMA vez,
            # após o último salvo. O botão "Apurar Cartão de Ponto" da página
            # Montar só renderiza com a lista de ocorrências VAZIA
            # (`rendered="#{lista.rowCount eq 0}"`, cartaodeponto.xhtml:32);
            # apurar após o cartão 1 preenchia a lista (com zeros nos meses
            # do cartão 2) e o botão SUMIA para o cartão 2 — 3 tentativas de
            # Fechar+Reabrir falhavam igual ("botão Apurar ausente" com a
            # URL já em cartaodeponto.jsf). A apuração é global: gera as
            # colunas de todos os períodos de uma vez (PJC definitivo: 2
            # ApuracaoCartaoDePonto, 1 conjunto de colunas).
            _salvos = [c for c in cartoes_validos
                       if c not in (getattr(self, "_cartoes_nao_salvos", None) or [])]
            if not _salvos:
                self.log("  🛑 #80-DQ nenhum cartão salvo — apuração única NÃO executada")
            else:
                self.log(
                    f"  → #80-DQ apuração ÚNICA dos {len(_salvos)}/{n_cartoes} cartões salvos "
                    f"(o PJE-Calc apura todos os períodos de uma vez)"
                )
                ok_apuracao = False
                try:
                    ok_apuracao = self._apurar_cartao_de_ponto(
                        cartoes_validos[-1], idx=n_cartoes, total=n_cartoes, cartoes=_salvos,
                    )
                except Exception as e_apurar:
                    self.log(f"  ⚠ Falha apurar cartões: {e_apurar}")
                    self._registrar_pendencia_cartao(
                        n_cartoes, n_cartoes, cartoes_validos[-1],
                        f"exceção na apuração: {str(e_apurar)[:160]}",
                    )
                if ok_apuracao:
                    self.log("Fase 5 concluída")
                else:
                    self.log(
                        f"🛑 Fase 5 concluída COM PENDÊNCIA — apuração única dos {n_cartoes} "
                        f"cartões não confirmada — verbas IMPORTADA_DO_CARTAO subapuradas"
                    )
        # #80-BF/BE: repetir em bloco os fracassos definitivos (o SSE é longo —
        # a linha isolada do momento da falha se perde na revisão do usuário)
        if getattr(self, "_cartao_nao_salvo", False):
            self.log(
                "⚠️ #80-BF ATENÇÃO: houve Cartão de Ponto NÃO SALVO nesta execução — "
                "lançar a jornada MANUALMENTE no PJE-Calc antes de usar o cálculo"
            )
        _mf = getattr(self, "_overrides_meses_falhos", None)
        if _mf:
            self.log(
                f"⚠️ #80-BE ATENÇÃO: overrides de jornada NÃO CONFIRMADOS em "
                f"{len(_mf)} mês(es): {', '.join(_mf)} — revisar na Grade de Ocorrências"
            )
        # #80-DN: cartão salvo mas NÃO APURADO — as colunas Hs EXT / Hs
        # Trabalhadas / Hs Interjornada ficam ZERO no período e toda verba
        # IMPORTADA_DO_CARTAO liquida a MENOR (0001156-86: HE 50% R$ 6.637,50
        # contra R$ 24.432,97; INTERVALO INTERJORNADAS R$ 0 contra R$ 2.965,91).
        _pc = getattr(self, "_pendencias_cartao", None)
        if _pc:
            for _p in _pc:
                self.log(
                    f"⚠️ #80-DN ATENÇÃO: cartão {_p['cartao']} ({_p['periodo']}) NÃO "
                    f"APURADO — verbas IMPORTADA_DO_CARTAO subapuradas nesse período "
                    f"({_p['motivo']}). No PJE-Calc: Cartão de Ponto → Visualizar "
                    f"Cartão → Apurar Cartão de Ponto, depois Regerar Ocorrências das verbas"
                )

    def _processar_um_cartao_de_ponto(self, cp, idx: int = 1, total: int = 1) -> None:
        """Processa UM cartão de ponto — chamado pela fase_cartao_de_ponto em loop.

        #80-BF (0000565-27, 13/07/2026) — NÃO REVERTER: o save do cartão
        falhava ("Erro inesperado JSF", classe LockTimeout) e o bot SEGUIA para
        a apuração, que "sucedia" sobre um cartão INEXISTENTE — mascarando a
        perda total (o usuário teve que lançar a jornada manualmente). Agora:
        fill+save com retry ×2 (gate servidor-ocioso entre tentativas) +
        verificação GROUND-TRUTH na listagem; se o cartão definitivamente NÃO
        salvou, a apuração é PULADA e o log grita o ajuste manual necessário.
        """
        dados = cp.model_dump(exclude_none=True) if hasattr(cp, "model_dump") else {}
        if not dados:
            return

        salvo = False
        for _tent in range(1, 3):
            if _tent > 1:
                self.log(f"  → #80-BF re-tentativa {_tent}/2 do Cartão de Ponto (re-preenchimento completo)")
                self._aguardar_servidor_ocioso(contexto="#80-BF cartão retry")
            try:
                salvo = self._preencher_e_salvar_cartao(cp)
            except Exception as e:
                self.log(f"  ⚠ Fase 5 — preencher/salvar cartão: {e}")
                salvo = False
            if salvo:
                break
            # A msg de sucesso pode ter sido perdida com o save efetivado —
            # conferir GROUND TRUTH na listagem ANTES de re-preencher (evita
            # criar cartão duplicado).
            if self._cartao_presente_na_listagem(cp):
                self.log("  ✓ #80-BF cartão PRESENTE na listagem apesar da confirmação ausente — save efetivou")
                salvo = True
                break

        if not salvo:
            self._cartao_nao_salvo = True
            self._cartoes_nao_salvos = (getattr(self, "_cartoes_nao_salvos", None) or []) + [cp]
            self.log(
                "  🛑 #80-BF CARTÃO DE PONTO NÃO SALVO após 2 tentativas — APURAÇÃO PULADA; "
                "a jornada precisará ser lançada MANUALMENTE no PJE-Calc "
                "(verbas IMPORTADA_DO_CARTAO liquidarão com quantidade 0 até lá)"
            )
            return

        # Aplicar overrides via Grade de Ocorrências, se houver.
        # CRÍTICO: isolar em try/except para evitar invalidar a conv Seam
        # (sem isso, FGTS/CS/IRPF subsequentes ficam sem bean → liquidação falha).
        overrides = list(getattr(cp, "ocorrencias_override", []) or [])
        if overrides:
            try:
                self._aplicar_ocorrencias_override(overrides)
            except Exception as e_ov:
                self.log(f"  ⚠ Overrides falharam (não-crítico): {e_ov}")
            # SEMPRE retornar para o calculo.jsf via menu para restaurar contexto Seam
            try:
                self._navegar_menu("li_calculo_dados_do_calculo")
                self._aguardar_ajax(2000)
                self.log("  ✓ Contexto Seam restaurado pós-overrides")
            except Exception:
                pass

        # APURAÇÃO DO CARTÃO DE PONTO — passo crítico descoberto via teste
        # manual (18/05/2026). Sem isso, o cartão fica como mera definição
        # de critérios, sem ocorrências apuradas. O dropdown
        # `tipoImportadadoDoCartaoDePontoQuantidade` da verba HE 50% fica
        # VAZIO porque não há colunas (Hs EXT, Hs Intrajornada, etc.) para
        # vincular. Manual oficial CSJT (linha 502): "Apurar Cartão de
        # Ponto: Definir Dia do Fechamento Mensal, adicionar exceções,
        # clicar Apurar".
        # #80-DN: apuração VERIFICADA (retry ×3 + tabela) — a falha vira
        # pendência explícita; "Fase 5 concluída" limpo só com confirmação.
        # #80-DQ: com N cartões a apuração é ÚNICA, feita por
        # fase_cartao_de_ponto após o último cartão (o botão Apurar some
        # assim que existe uma apuração — ver comentário lá).
        if total > 1:
            self.log(
                f"  ℹ #80-DQ apuração adiada — o PJE-Calc apura TODOS os cartões de uma "
                f"vez; será feita após o cartão {total}/{total}"
            )
            return
        ok_apuracao = False
        try:
            ok_apuracao = self._apurar_cartao_de_ponto(cp, idx=idx, total=total)
        except Exception as e_apurar:
            self.log(f"  ⚠ Falha apurar cartão: {e_apurar}")
            self._registrar_pendencia_cartao(
                idx, total, cp, f"exceção na apuração: {str(e_apurar)[:160]}"
            )

        if ok_apuracao:
            self.log("Fase 5 concluída")
        else:
            self.log(
                f"🛑 Fase 5 concluída COM PENDÊNCIA — cartão {idx}/{total} não apurado — "
                f"verbas IMPORTADA_DO_CARTAO subapuradas"
            )

    def _cartao_presente_na_listagem(self, cp) -> bool:
        """#80-BF: ground truth do save do cartão — navega à LISTAGEM de Cartão
        de Ponto e procura a competência inicial deste cp nas células da tabela
        de cartões. Retorna False em qualquer dúvida (o retry re-salva; um
        duplicado não persiste porque o PJE-Calc rejeita períodos sobrepostos)."""
        try:
            self._navegar_menu("li_calculo_cartao_ponto")
            self._aguardar_ajax(4000)
            try:
                self._page.wait_for_selector(
                    "[id$=':importarCartao'], input[value='Novo']",
                    state="visible", timeout=10000,
                )
            except Exception:
                pass
            alvo = (getattr(cp, "data_inicial", "") or "").strip()
            if not alvo:
                return False
            # competência pode ser exibida como MM/AAAA na listagem
            cands = [alvo]
            if len(alvo) == 10:
                cands.append(alvo[3:])
            return bool(self._page.evaluate(
                """(alvos) => {
                    const tds = [...document.querySelectorAll('table td')];
                    return alvos.some(a => a && tds.some(td => (td.textContent||'').includes(a)));
                }""",
                cands,
            ))
        except Exception:
            return False

    def _preencher_e_salvar_cartao(self, cp) -> bool:
        """Preenche o formulário do Cartão de Ponto (Novo) e salva. Retorna
        True somente se o save foi CONFIRMADO ("Operação realizada com
        sucesso"). #80-BF: unidade retryável — overrides e apuração ficam no
        orquestrador `_processar_um_cartao_de_ponto`."""
        self._navegar_menu("li_calculo_cartao_ponto")
        self._aguardar_ajax(3000)

        # Clicar em Novo para abrir formulário de criação.
        # A listagem (cartaodeponto.jsf) tem 3 botões: Novo / Grade de Ocorrências / Visualizar Cartão.
        # Usar seletor restrito ao painel principal e fallback via JS por value="Novo".
        ja_no_form = self._page.locator("[id$='competenciaInicialInputDate']").count() > 0
        if not ja_no_form:
            clicou_novo = False
            for sel in [
                "input[type='button'][value='Novo']:not([id*='menu'])",
                "input[type='submit'][value='Novo']:not([id*='menu'])",
                "form input[value='Novo']",
            ]:
                try:
                    loc = self._page.locator(sel).first
                    if loc.count() > 0:
                        loc.click(force=True)
                        clicou_novo = True
                        self.log(f"  → click 'Novo' via {sel!r}")
                        break
                except Exception:
                    continue
            # Fallback JS: localizar input/button cujo texto/value seja exatamente "Novo"
            # e que esteja dentro do form principal (não no menu lateral)
            if not clicou_novo:
                try:
                    self._page.evaluate("""
                        () => {
                          const candidatos = Array.from(document.querySelectorAll(
                            "input[value='Novo'], button"
                          )).filter(el => {
                            const txt = (el.value || el.textContent || '').trim();
                            return txt === 'Novo' && !el.closest('[id*=menu]');
                          });
                          if (candidatos[0]) candidatos[0].click();
                        }
                    """)
                    clicou_novo = True
                    self.log("  → click 'Novo' via JS-fallback")
                except Exception as e:
                    self.log(f"  ⚠ Botão 'Novo' não encontrado nem via JS: {e}")

            # Aguardar navegação para o formulário Novo
            self._aguardar_ajax(4000)
            try:
                self._page.wait_for_selector(
                    "[id$='competenciaInicialInputDate']", state="visible", timeout=10000
                )
            except Exception:
                # Fallback final: navegar diretamente para apuracao-cartaodeponto.jsf
                conv_id = getattr(self, "_calculo_conversation_id", None)
                if conv_id:
                    base = self._page.url.split("/pjecalc/")[0]
                    direct = f"{base}/pjecalc/pages/cartaodeponto/apuracao-cartaodeponto.jsf?conversationId={conv_id}"
                    self.log(f"  → fallback URL direto: {direct}")
                    self._page.goto(direct, wait_until="domcontentloaded")
                    self._aguardar_ajax(3000)
                    try:
                        self._page.wait_for_selector(
                            "[id$='competenciaInicialInputDate']", state="visible", timeout=10000
                        )
                    except Exception as e:
                        self.log(f"  ⚠ Formulário Novo não carregou após fallback URL: {e} — pulando Cartão de Ponto")
                        return False
                else:
                    self.log("  ⚠ Formulário Novo não carregou e não há conversationId — pulando Cartão de Ponto")
                    return False

        # ── Período ──────────────────────────────────────────────────────────
        if cp.data_inicial:
            self._preencher("competenciaInicialInputDate", cp.data_inicial)
            self._aguardar_ajax(1000)
        if cp.data_final:
            self._preencher("competenciaFinalInputDate", cp.data_final)
            self._aguardar_ajax(1000)

        # ── Formas de Apuração ────────────────────────────────────────────────
        apu = cp.apuracao if cp.apuracao else None
        tipo_apu = getattr(apu, "tipo", "HORAS_EXTRAS_PELO_CRITERIO_MAIS_FAVORAVEL")
        self._marcar_radio("tipoApuracaoHorasExtras", tipo_apu)
        self._aguardar_ajax(500)
        if getattr(apu, "qtsumulatst", None):
            self._preencher("qtsumulatst", apu.qtsumulatst, obrigatorio=False)
        if getattr(apu, "qthoraseparado", None):
            self._preencher("qthoraseparado", apu.qthoraseparado, obrigatorio=False)

        # ── Considerar Feriados ───────────────────────────────────────────────
        self._marcar_checkbox("considerarFeriado", cp.considerar_feriados)
        self._marcar_checkbox("extraFeriadoSeparado", cp.extras_feriados_separado)
        self._marcar_checkbox("extraDescansoSeparado", cp.extras_domingos_separado)
        self._marcar_checkbox("extraSabadoDomingoSeparado", cp.extras_sabados_domingos_separado)

        # ── Tolerância ────────────────────────────────────────────────────────
        self._marcar_checkbox("tolerancia", cp.tolerancia_ativa)
        if cp.tolerancia_ativa:
            self._preencher("toleranciaPorTurno", cp.tolerancia_por_turno, obrigatorio=False)
            self._preencher("toleranciaPorDia", cp.tolerancia_por_dia, obrigatorio=False)

        # ── Jornada Padrão ────────────────────────────────────────────────────
        j = cp.jornada_padrao if cp.jornada_padrao else None
        # Em modo PROGRAMACAO/ESCALA, a fonte de verdade é a tabela detalhada de turnos.
        # Os campos "Jornada Diária Padrão" (Seg-Dom) e os totais Jornada Semanal/Mensal
        # têm DEFAULTS no PJE-Calc consistentes com qtJornadaSemanal=44 (Sáb=08:00).
        # Sobrescrevê-los com valores inconsistentes (ex.: Sáb=00:00 + Sem=44,00) faz
        # o backend disparar "Erro inesperado JSF" no save.
        # Estratégia: só preencher esses campos no modo LIVRE (fora dele, deixar defaults).
        modo_atual = getattr(cp, "preenchimento", "LIVRE")
        if j and modo_atual == "LIVRE":
            self._preencher("valorJornadaSegunda", getattr(j, "segunda_hhmm", "08:00"))
            self._preencher("valorJornadaTerca",   getattr(j, "terca_hhmm",   "08:00"))
            self._preencher("valorJornadaQuarta",  getattr(j, "quarta_hhmm",  "08:00"))
            self._preencher("valorJornadaQuinta",  getattr(j, "quinta_hhmm",  "08:00"))
            self._preencher("valorJornadaSexta",   getattr(j, "sexta_hhmm",   "08:00"))
            self._preencher("valorJornadaDiariaSabado", getattr(j, "sabado_hhmm", "00:00"))
            self._preencher("valorJornadaDiariaDom",    getattr(j, "domingo_hhmm", "00:00"))
            self._aguardar_ajax(1000)
            if getattr(j, "jornada_semanal", None):
                self._preencher("qtJornadaSemanal",    j.jornada_semanal, obrigatorio=False)
            if getattr(j, "jornada_mensal_media", None):
                self._preencher("qtJornadaMensal", j.jornada_mensal_media, obrigatorio=False)
        elif j:
            self.log(f"  ℹ Pulando jornada padrão (modo={modo_atual}) — defaults preservados")
        self._marcar_checkbox("jornadaDiariaFeriadoTrabalhado",    cp.jornada_feriado_trabalhado)
        self._marcar_checkbox("jornadaDiariaFeriadoNaoTrabalhado", cp.jornada_feriado_nao_trabalhado)

        # ── Períodos de Descanso ──────────────────────────────────────────────
        d = cp.descanso if cp.descanso else None
        if d:
            self._marcar_checkbox("apurarFeriadosTrabalhados",        getattr(d, "apurar_feriados_trabalhados", False))
            self._marcar_checkbox("apurarDomingosTrabalhados",         getattr(d, "apurar_domingos_trabalhados", False))
            self._marcar_checkbox("apurarSabadosDomingosTrabalhados",  getattr(d, "apurar_sabados_domingos", False))
            self._marcar_checkbox("apurarSupressaoIntervalo384",       getattr(d, "apurar_intervalo_384", False))
            self._marcar_checkbox("apurarSupressaoIntervalo72",        getattr(d, "apurar_intervalo_72", False))
            self._marcar_checkbox("apurarSupressaoIntervaloArt253",    getattr(d, "apurar_intervalo_insalubridade", False))
            if getattr(d, "apurar_intervalo_insalubridade", False):
                self._preencher("valorTrabalhoArt253",  getattr(d, "tempo_trabalho_art253", "01:40"), obrigatorio=False)
                self._preencher("valorDescansoArt253",  getattr(d, "tempo_descanso_art253", "00:20"), obrigatorio=False)
            # Interjornadas
            self._marcar_checkbox("descansoEntreJornadas", getattr(d, "descanso_entre_jornadas", False))
            if getattr(d, "descanso_entre_jornadas", False):
                self._selecionar("valorDescansoEntreJornadas", getattr(d, "valor_descanso_entre_jornadas", "11:00"))
                self._selecionar("valorDescansoEntreSemanas",  getattr(d, "valor_descanso_entre_semanas", "35:00"))
            # Intrajornada >4h–6h
            self._marcar_checkbox("intervaloIntraJornadaSupQuatroSeis", getattr(d, "intervalo_sup_4h_6h", False))
            if getattr(d, "intervalo_sup_4h_6h", False):
                self._preencher("valorIntervaloIntraJornadaSupQuatroSeis", getattr(d, "tolerancia_sup_4h_6h", "00:15"), obrigatorio=False)
            # Intrajornada >6h (nota: DOM tem typo "intervalor" → preservado)
            self._marcar_checkbox("intervalorIntraJornadaSupSeis", getattr(d, "intervalo_sup_6h", False))
            if getattr(d, "intervalo_sup_6h", False):
                self._preencher("valorIntervalorIntraJornadaSupSeis",        getattr(d, "valor_intervalo_sup_6h", "01:00"), obrigatorio=False)
                self._preencher("toleranciaIntervaloIntraJornadaSupSeis",    getattr(d, "tolerancia_sup_6h", "00:05"), obrigatorio=False)
            self._marcar_checkbox("considerarFracionamentoIntra",          getattr(d, "considerar_fracionamento", False))
            self._marcar_checkbox("apurarSupressaoIntervaloIntraIntegral", getattr(d, "apurar_supressao_integral", False))
            self._marcar_checkbox("apurarSupressaoIntervaloIntraReforma",  getattr(d, "apurar_supressao_reforma", False))
            self._marcar_checkbox("apurarExcessoIntervaloIntra",           getattr(d, "apurar_excesso_sumula118", False))
            if getattr(d, "apurar_excesso_sumula118", False):
                self._preencher("valorIntervaloIntrajornadaMaximo", getattr(d, "valor_intervalo_max_sumula118", "02:00"), obrigatorio=False)
            self._marcar_checkbox("apurarApenasExcessoAcimaJornada", getattr(d, "apurar_apenas_excesso_jornada", False))

        # ── Horário Noturno ───────────────────────────────────────────────────
        n = cp.noturno if cp.noturno else None
        if n:
            tipo_not = getattr(n, "tipo_atividade", "ATIVIDADE_URBANA")
            self._marcar_radio("horarioNoturnoApuracaroCartao", tipo_not)
            self._marcar_checkbox("apurarHorasNoturnas",             getattr(n, "apurar_horas_noturnas", False))
            self._marcar_checkbox("apurarHorasExtrasNoturnas",       getattr(n, "apurar_horas_extras_noturnas", False))
            self._marcar_checkbox("considerarReducaoFictaDaHoraNoturna", getattr(n, "reducao_ficta", True))
            self._marcar_checkbox("horarioProrrogadoSumula60",       getattr(n, "horario_prorrogado_sumula60", False))
            self._marcar_checkbox("forcarProrrogacao",               getattr(n, "forcar_prorrogacao", False))

        # ── Preenchimento de Jornadas ─────────────────────────────────────────
        # CRÍTICO: o radio dispara AJAX que renderiza a tabela (listagemProgramacao ou
        # listagemEscala). Disparar change explicitamente e aguardar a tabela aparecer
        # antes de tentar preencher os turnos — sem isso, os campos não existem ainda.
        preenchimento = getattr(cp, "preenchimento", "LIVRE")
        self._marcar_radio("preenchimentoJornadasCartao", preenchimento)
        # Disparar evento change para garantir trigger do RichFaces AJAX
        try:
            self._page.evaluate("""
                (val) => {
                  const r = document.querySelector(
                    `input[type='radio'][name*='preenchimentoJornadasCartao'][value='${val}']`
                  );
                  if (r) {
                    r.dispatchEvent(new Event('click', {bubbles:true}));
                    r.dispatchEvent(new Event('change', {bubbles:true}));
                  }
                }
            """, preenchimento)
        except Exception:
            pass
        self._aguardar_ajax(2500)

        # ── Programação Semanal — tabela 8 dias × 6 turnos ────────────────────
        # Mapeamento DOM: formulario:listagemProgramacao:{D}:{entradaM|saidaM}
        # D=0 Segunda, 1 Terça, ..., 6 Domingo, 7 Feriado; M=1..6
        if preenchimento == "PROGRAMACAO":
            ps = getattr(cp, "programacao_semanal", None)
            if ps:
                # Aguardar a tabela renderizar via AJAX (até 10s)
                try:
                    self._page.wait_for_selector(
                        "[id$='listagemProgramacao:0:entrada1']",
                        state="visible",
                        timeout=10000,
                    )
                except Exception:
                    self.log("  ⚠ Tabela Programação Semanal não renderizou — tentando recliclar radio")
                    self._page.evaluate("""
                        () => {
                          const r = document.querySelector(
                            "input[type='radio'][value='PROGRAMACAO']"
                          );
                          if (r && !r.checked) r.click();
                        }
                    """)
                    self._aguardar_ajax(3000)
                _CP_DIA_IDX = {"segunda":0, "terca":1, "quarta":2, "quinta":3,
                               "sexta":4, "sabado":5, "domingo":6, "feriado":7}
                # CRÍTICO: preencher + Tab para forçar blur natural após cada campo.
                # Sem isso o JSF backing bean não recebe os valores e o save falha
                # com "A jornada deve ter pelo menos um período de lançamento" ou NPE.
                campos_preenchidos: list[str] = []
                # Estratégia: simular digitação humana real:
                # 1. click() — foca + posiciona cursor
                # 2. type() — digita caractere por caractere (dispara keydown/keyup/input)
                # 3. press("Tab") — blur natural saindo do campo (dispara change + a4j:support)
                # Aguardar AJAX entre cada campo para o RichFaces atualizar backing bean.
                for dia_nome, idx in _CP_DIA_IDX.items():
                    jd = getattr(ps, dia_nome, None)
                    if not jd:
                        continue
                    for t_idx, turno in enumerate(getattr(jd, "turnos", [])[:6]):
                        m = t_idx + 1
                        for campo, valor in (("entrada", getattr(turno, "entrada", "")),
                                             ("saida",   getattr(turno, "saida",   ""))):
                            if not valor:
                                continue
                            sel = f"[id$='listagemProgramacao:{idx}:{campo}{m}']"
                            try:
                                loc = self._page.locator(sel).first
                                # Foca + seleciona tudo + limpa + digita
                                loc.click()
                                loc.press("Control+a")
                                loc.press("Delete")
                                loc.type(str(valor), delay=20)
                                # Blur via Tab — RichFaces precisa para disparar a4j:support
                                loc.press("Tab")
                                # Aguardar AJAX do blur (RichFaces atualiza backing bean)
                                self._page.wait_for_timeout(300)
                                campos_preenchidos.append(f"listagemProgramacao:{idx}:{campo}{m}")
                                self.log(f"  ✓ listagemProgramacao:{idx}:{campo}{m} = {valor}")
                            except Exception as e:
                                self.log(f"  ⚠ Falha ao preencher listagemProgramacao:{idx}:{campo}{m}: {e}")
                self._aguardar_ajax(2000)
                self.log(f"  ✓ {len(campos_preenchidos)} campos da Programação preenchidos (click+type+Tab)")

        # ── Escala — tipo + início + qtd_dias + tabela N × 6 turnos ────────────
        # Mapeamento DOM:
        #   formulario:escalas (select)
        #   formulario:valorHoraInicioEscala (text DD/MM/YYYY)
        #   formulario:qtdDiasTrabalhados (text número)
        #   formulario:listagemEscala:{D}:{entradaM|saidaM}
        elif preenchimento == "ESCALA":
            esc = getattr(cp, "escala", None)
            if esc:
                # Aguardar campos da Escala renderizarem após radio ESCALA
                try:
                    self._page.wait_for_selector(
                        "[id$='escalas']", state="visible", timeout=10000,
                    )
                except Exception:
                    self.log("  ⚠ Campos da Escala não renderizaram após radio ESCALA")
                tipo_escala = getattr(esc, "tipo", "OUTRA")
                if hasattr(tipo_escala, "value"):
                    tipo_escala = tipo_escala.value
                self._selecionar("escalas", tipo_escala)
                # ⚠ #80-B (0000712-53, 27/06/2026): o select 'escalas' tem
                # <a4j:support onchange=mudarTipoEscala> que RE-RENDERIZA e
                # HABILITA valorHoraInicioEscala (disabled enquanto o tipo é
                # O/C/S/T). 800ms era curto → o campo ficava disabled →
                # _preencher pulava → save da escala falhava "Campo obrigatório:
                # Início Escala" → escala NÃO salva → apuração gerava 0 dias →
                # verbas IMPORTADA_DO_CARTAO (ex.: INTERVALO) liquidavam qtd=0.
                # Esperar o A4J + o campo HABILITAR antes de preencher.
                self._aguardar_ajax(5000)
                self._page.wait_for_timeout(800)
                # "Início Escala" (valorHoraInicioEscala, size=6, timeMask) é a
                # HORA de início da escala — NÃO uma data. esc.inicio costuma vir
                # como DATA (= data_inicial do cartão) → valor errado p/ campo de
                # hora. Usar a ENTRADA do 1º turno da 1ª jornada (ex.: 19:00).
                _hora_ini = None
                _jorns = getattr(esc, "jornadas", []) or []
                if _jorns:
                    _turnos0 = getattr(_jorns[0], "turnos", []) or []
                    if _turnos0:
                        _hora_ini = getattr(_turnos0[0], "entrada", None)
                if not _hora_ini:
                    _ini = str(getattr(esc, "inicio", "") or "")
                    _hora_ini = _ini if ":" in _ini else None  # só usa se parecer HH:MM
                # #80-BZ (0000042-58): o caminho hora-início + auto-compute só
                # existe p/ escalas de PLANTÃO (DOZE_POR_*). Nas SEMANAIS
                # (CINCO_POR_UM/SEIS_POR_UM/OITO_DOIS/OUTRA) o campo
                # valorHoraInicioEscala NUNCA habilita — o bot gastava 4
                # retries de teclado num campo disabled e logava aviso falso;
                # os TURNOS são digitados direto na listagemEscala (abaixo).
                _escala_plantao = str(tipo_escala).startswith("DOZE")
                if not _escala_plantao:
                    self.log(f"  ℹ #80-BZ escala {tipo_escala} é SEMANAL — turnos digitados na tabela (sem auto-compute)")
                if _hora_ini and _escala_plantao:
                    # aguardar o campo habilitar (re-render do mudarTipoEscala)
                    try:
                        self._page.wait_for_function(
                            "() => { const e=document.querySelector(\"input[id$=':valorHoraInicioEscala']\"); return e && !e.disabled; }",
                            timeout=8000,
                        )
                    except Exception:
                        self.log("  ⚠ #80-B valorHoraInicioEscala não habilitou em 8s")
                    # ⚠ #80-B v2 (0000712-53): o campo tem <a4j:support
                    # event="onkeyup" action="atualizarListaEscala()"> que
                    # AUTO-COMPUTA os turnos da escala fixa (12x36 etc.) a partir
                    # da hora de início. _preencher seta via JS (input/change/blur)
                    # — que NÃO dispara onkeyup → atualizarListaEscala não roda →
                    # jornada sem período → save "A jornada deve ter pelo menos um
                    # período de lançamento". Fix: DIGITAR via teclado real
                    # (press_sequentially) p/ disparar o onkeyup e o auto-compute.
                    try:
                        _loc_ini = self._page.locator("input[id$=':valorHoraInicioEscala']").first
                        _loc_ini.click()
                        try:
                            _loc_ini.fill("")
                        except Exception:
                            pass
                        _loc_ini.press_sequentially(str(_hora_ini), delay=90)
                        self.log(f"  ✓ #80-B valorHoraInicioEscala (teclado real, dispara atualizarListaEscala) = {_hora_ini}")
                        self._aguardar_ajax(5000)
                        self._page.wait_for_timeout(1000)
                    except Exception as _ek:
                        self.log(f"  ⚠ #80-B type início escala: {_ek} — fallback _preencher")
                        self._preencher("valorHoraInicioEscala", _hora_ini, obrigatorio=False)
                    # ⚠ #80-B v3 (0000712-53, run7 flaky): o onkeyup
                    # atualizarListaEscala é ASSÍNCRONO — às vezes não conclui o
                    # auto-compute do turno antes do save → escala salva vazia →
                    # apuração 0 dias → INTERVALO qtd=0 (run6 ok, run7 falhou com
                    # o MESMO código). Tornar DETERMINÍSTICO: verificar que o
                    # turno auto-computou (listagemEscala:0:entrada1 com valor) e
                    # REDIGITAR o início até aparecer (retry ×4).
                    def _turno_computado():
                        try:
                            return self._page.evaluate(
                                "() => { const e=document.querySelector(\"input[id$=':listagemEscala:0:entrada1']\"); return !!(e && (e.value||'').replace(/[_\\s]/g,'').length >= 3); }"
                            )
                        except Exception:
                            return False
                    for _t_esc in range(1, 5):
                        if _turno_computado():
                            break
                        self.log(f"  ⟳ #80-B turno da escala não auto-computou (tent {_t_esc}/4) — redigitando início")
                        try:
                            _li = self._page.locator("input[id$=':valorHoraInicioEscala']").first
                            _li.click()
                            try:
                                _li.fill("")
                            except Exception:
                                pass
                            _li.press_sequentially(str(_hora_ini), delay=130)
                            _li.press("Tab")  # blur/keyup final p/ disparar o A4J
                        except Exception:
                            pass
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(1500)
                    if _turno_computado():
                        self.log("  ✓ #80-B turno da escala auto-computado (listagemEscala populada)")
                    else:
                        self.log("  ⚠ #80-B turno da escala NÃO auto-computou após 4 tentativas — apuração pode dar 0 dias")
                # qtdDiasTrabalhados só é editável p/ escala OUTRA (fixas são
                # automáticas) — _preencher pula sozinho se disabled.
                qtd = int(getattr(esc, "quantidade_dias", 1) or 1)
                self._preencher("qtdDiasTrabalhados", str(qtd), obrigatorio=False)
                self._aguardar_ajax(1500)
                try:
                    self._page.wait_for_selector(
                        "[id$='listagemEscala:0:entrada1']",
                        state="visible",
                        timeout=8000,
                    )
                except Exception:
                    self.log("  ⚠ Tabela Escala não renderizou após qtdDiasTrabalhados")
                for d_idx, jd in enumerate(getattr(esc, "jornadas", [])[:qtd]):
                    for t_idx, turno in enumerate(getattr(jd, "turnos", [])[:6]):
                        m = t_idx + 1
                        if getattr(turno, "entrada", ""):
                            self._preencher(f"listagemEscala:{d_idx}:entrada{m}", turno.entrada, obrigatorio=False)
                        if getattr(turno, "saida", ""):
                            self._preencher(f"listagemEscala:{d_idx}:saida{m}",   turno.saida,   obrigatorio=False)

        # ── Salvar ────────────────────────────────────────────────────────────
        try:
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
            if not sucesso:
                erro = self._verificar_erro_jsf()
                if erro:
                    self.log(f"  ⚠ Erro ao salvar Cartão de Ponto: {erro[:200]}")
                # Diagnóstico forense detalhado quando o save falha
                try:
                    diag = self._page.evaluate(r"""
                        () => {
                          const result = {url: location.href, msgs: [], invalids: [], modal_text: null, body_excerpts: []};
                          // 1. Capturar mensagens RichFaces específicas com texto
                          ['.rf-msg-err', '.rf-msgs-err', '.rich-message', '.rich-messages',
                           '.rich-messages-marker', '.rich-message-detail',
                           '.rf-msgs-sum', '.rf-msg-sum', '.rf-msgs', '.rf-msg',
                           '.messageError', '.errorMessage',
                           "[id*='Erro']", "[id$='Error']", "[id*='msgs']",
                           "span.rich-message-detail", "span.rich-message-summary"].forEach(sel => {
                            document.querySelectorAll(sel).forEach(el => {
                              const t = (el.textContent || '').trim();
                              if (t && t.length > 3 && t.length < 500 && !t.match(/^(Erro|\.|\s+)$/)) {
                                result.msgs.push(`${sel}: ${t}`);
                              }
                            });
                          });
                          // 2. tooltip / title de elementos com erro
                          document.querySelectorAll('[title], [data-tooltip]').forEach(el => {
                            const tt = el.title || el.getAttribute('data-tooltip') || '';
                            if (tt && /obrigat|inv[áa]lido|erro|requir/i.test(tt) && tt.length < 300) {
                              result.msgs.push(`tooltip: ${tt}`);
                            }
                          });
                          // 3. Inputs com classes de erro JSF
                          document.querySelectorAll('input.invalid, input[aria-invalid="true"], .rich-message-marker').forEach(el => {
                            result.invalids.push(el.id || el.name || el.outerHTML.substring(0, 100));
                          });
                          // 4. Modal / dialog
                          const modal = document.querySelector('.rf-pp-cnt, .rich-modalpanel-content, .ui-dialog, .rich-mpnl-pnl');
                          if (modal) result.modal_text = modal.textContent.trim().substring(0, 500);
                          // 5. Procurar no body por linhas com palavras-chave de erro
                          const body = document.body?.textContent || '';
                          const linhas = body.split('\n').map(l => l.trim()).filter(l => l.length > 10 && l.length < 250);
                          for (const l of linhas) {
                            if (/obrigat|inv[áa]lido|n[ãa]o pode|deve ser|erro/i.test(l) && !l.match(/Erro inesperado/i)) {
                              result.body_excerpts.push(l);
                              if (result.body_excerpts.length >= 5) break;
                            }
                          }
                          return result;
                        }
                    """)
                    if diag:
                        self.log(f"  [DIAG-cartao-save] url={diag.get('url', '')[:80]}")
                        for m in (diag.get('msgs') or [])[:10]:
                            self.log(f"  [DIAG-cartao-save] msg: {m[:300]}")
                        for ex in (diag.get('body_excerpts') or [])[:5]:
                            self.log(f"  [DIAG-cartao-save] body: {ex[:250]}")
                        if diag.get('invalids'):
                            self.log(f"  [DIAG-cartao-save] inválidos: {diag['invalids'][:5]}")
                        if diag.get('modal_text'):
                            self.log(f"  [DIAG-cartao-save] modal: {diag['modal_text']}")
                except Exception as e_diag:
                    self.log(f"  [DIAG-cartao-save] falha capturar: {e_diag}")
            # #80-BF: overrides e apuração vivem no orquestrador
            # `_processar_um_cartao_de_ponto` — SÓ executam com save confirmado.
            return bool(sucesso)
        except Exception as e:
            self.log(f"  ⚠ Fase 5 — Salvar: {e}")
            return False

    # ── #80-DN — Apuração do Cartão de Ponto VERIFICADA (0001156-86, 15/09/2026) ──
    #
    # Sessão b3d85551: no Cartão 2/2 (11/10/2025→17/04/2026) o log mostrou
    #   "⚠ Página 'Montar' não carregou — tentando URL goto cartaodeponto.jsf"
    #   "ℹ conversationId atualizado: 1060 → 1111"
    #   "⚠ URL goto cartaodeponto.jsf também falhou ... — pulando apuração"
    #   "Fase 5 concluída"
    # e NENHUM gate acusou. Efeito: Hs EXT / Hs Trabalhadas / Hs Interjornada
    # ficaram ZERO de 11/2025 a 04/2026; HE 50% liquidou R$ 6.637,50 contra
    # R$ 24.432,97 no PJC definitivo do calculista e INTERVALO INTERJORNADAS
    # liquidou R$ 0 contra R$ 2.965,91.
    #
    # Causas (duas, encadeadas):
    #  1. o bot navegou (sidebar → Visualizar Cartão) logo após o SAVE PESADO
    #     do cartão, com o servidor ainda ocupado — mesma raiz do #80-H
    #     ("listagem fantasma" = LockTimeout no @Synchronized, que MATA a
    #     conversa Seam). A página "Montar" nunca renderizou.
    #  2. o fallback por URL direta (`goto cartaodeponto.jsf?conversationId`)
    #     NÃO invoca o factory @Begin do bean (invariante Seam documentado no
    #     CLAUDE.md p/ `prepararMinicrudsDasBasesCadastradas` e p/ Férias
    #     #80-CU) — o Seam abriu conversa NOVA (1060→1111) sem o cálculo
    #     carregado e o botão Apurar não existe nessa página.
    #
    # Fix (NÃO REVERTER):
    #  (a) gate `_aguardar_servidor_ocioso` (#80-H) ANTES de navegar;
    #  (b) retry ×3 com `_fechar_e_reabrir_calculo` + sidebar por CLIQUE —
    #      o fallback por URL foi REMOVIDO (nunca funcionou: abre conversa sem
    #      bean);
    #  (c) após apurar, LER a tabela OCORRÊNCIAS DO CARTÃO DE PONTO
    #      (`tabOcorrencias`, cartaodeponto.xhtml) e exigir Hs Trabalhadas > 0
    #      em TODOS os meses do período do cartão — ground truth do bean;
    #  (d) falha NUNCA silenciosa: `_registrar_pendencia_cartao` → relatório
    #      final e guarda pós-PJC (`cartao_meses_zerados` em
    #      `_verificar_escopo_deferido_pjc`).
    #
    # Protegido por `test_inv154` / `test_inv156`.

    @staticmethod
    def _meses_entre(di: str | None, df: str | None) -> list[str]:
        """Competências MM/AAAA cobertas por [di, df] (DD/MM/AAAA). Lista vazia
        se alguma data for inválida."""
        import datetime as _d
        try:
            a = _d.datetime.strptime(str(di), "%d/%m/%Y")
            b = _d.datetime.strptime(str(df), "%d/%m/%Y")
        except Exception:
            return []
        out: list[str] = []
        y, m = a.year, a.month
        while (y, m) <= (b.year, b.month):
            out.append(f"{m:02d}/{y}")
            m += 1
            if m > 12:
                m, y = 1, y + 1
        return out

    @staticmethod
    def _num_celula_br(txt: str) -> float:
        """'218,5000' → 218.5; ' - ' / '' → 0.0."""
        t = (txt or "").strip().replace(".", "").replace(",", ".")
        try:
            return float(t)
        except Exception:
            return 0.0

    def _ler_ocorrencias_cartao_apuradas(self) -> dict[str, dict[str, float]]:
        """#80-DN: lê a tabela OCORRÊNCIAS DO CARTÃO DE PONTO renderizada
        (`rich:dataTable id="tabOcorrencias"`, colunas dinâmicas de
        `listaColunas`: Hs Trabalhadas / Hs EXT / Hs Intrajornada /
        Hs Interjornada / Dias Trabalhado) → {'MM/AAAA': {coluna: valor}}."""
        try:
            raw = self._page.evaluate(
                """() => {
                    const norm = s => (s||'').replace(/\\s+/g,' ').trim();
                    const tb = document.querySelector("table[id$=':tabOcorrencias']");
                    const trs = tb ? [...tb.querySelectorAll('tr')] : [...document.querySelectorAll('tr')];
                    let headers = [];
                    const rows = [];
                    for (const tr of trs) {
                        const ths = [...tr.querySelectorAll('th')];
                        if (!headers.length && ths.length >= 3) headers = ths.map(th => norm(th.textContent));
                        const tds = [...tr.querySelectorAll('td')];
                        if (tds.length >= 3 && /^\\d{2}\\/\\d{4}$/.test(norm(tds[0].textContent))) {
                            rows.push(tds.map(td => norm(td.textContent)));
                        }
                    }
                    return {headers, rows};
                }"""
            ) or {}
        except Exception:
            return {}
        headers = list(raw.get("headers") or [])
        out: dict[str, dict[str, float]] = {}
        for r in raw.get("rows") or []:
            cols: dict[str, float] = {}
            for i, cel in enumerate(r[1:], start=1):
                h = headers[i] if i < len(headers) and headers[i] else f"col{i}"
                cols[h] = self._num_celula_br(cel)
            out[r[0]] = cols
        return out

    def _meses_cartao_sem_apuracao(self, cp, tabela: dict) -> list[str]:
        """#80-DN: meses do período do cartão SEM 'Hs Trabalhadas' > 0 na
        tabela apurada (ou ausentes dela). Sem período conhecido, exige ao
        menos uma linha."""
        meses = self._meses_entre(getattr(cp, "data_inicial", None),
                                  getattr(cp, "data_final", None)) if cp is not None else []
        if not meses:
            return [] if tabela else ["(tabela de ocorrências vazia)"]
        faltam: list[str] = []
        for mes in meses:
            cols = tabela.get(mes) or {}
            if not cols:
                faltam.append(mes)
                continue
            hs = [v for h, v in cols.items()
                  if h.lower().startswith("hs") and "trabalhad" in h.lower()]
            val = max(hs) if hs else max(cols.values(), default=0.0)
            if val <= 0.0:
                faltam.append(mes)
        return faltam

    def _registrar_pendencia_cartao(self, idx: int, total: int, cp, motivo: str) -> None:
        """#80-DN: acumula cartões NÃO apurados p/ o relatório final e a guarda
        pós-PJC — nunca silencioso."""
        periodo = f"{getattr(cp, 'data_inicial', '?')}→{getattr(cp, 'data_final', '?')}"
        if not hasattr(self, "_pendencias_cartao"):
            self._pendencias_cartao = []
        self._pendencias_cartao.append(
            {"cartao": f"{idx}/{total}", "periodo": periodo, "motivo": motivo}
        )
        self.log(
            f"  🛑 #80-DN cartão {idx}/{total} ({periodo}) NÃO APURADO — verbas "
            f"IMPORTADA_DO_CARTAO subapuradas (Hs EXT / Hs Trabalhadas / Hs "
            f"Interjornada = 0 nesses meses): {motivo}"
        )

    def _apurar_cartao_de_ponto(self, cp=None, idx: int = 1, total: int = 1,
                                cartoes: list | None = None) -> bool:
        """Apura o Cartão de Ponto — gera as ocorrências (Hs EXT, Hs Trabalhadas,
        Hs Intrajornada, Dias Trabalhados) que serão vinculáveis às verbas HE.

        Fluxo confirmado manualmente (18/05/2026 sessão cecf7937):
        1. Navegar para Cartão de Ponto (apuracao-cartaodeponto.jsf) por CLIQUE
        2. Clicar botão "Visualizar Cartão" → vai para cartaodeponto.jsf (Montar)
        3. Manter "Dia do Fechamento Mensal" = 31 (default)
        4. Clicar botão "Apurar Cartão de Ponto"
        5. Aguardar "Operação realizada com sucesso" + tabela de ocorrências
        6. #80-DN: VERIFICAR a tabela — todos os meses do cartão com
           Hs Trabalhadas > 0

        Sem este passo, a verba HE 50% com tipoDaQuantidade=IMPORTADA_DO_CARTAO
        terá dropdown vazio e ficará com Quantidade=0,0000.

        Retorna True só com a apuração CONFIRMADA na tabela. Falha definitiva
        registra pendência (#80-DN) — nunca silenciosa.
        """
        self.log("  → Apurando Cartão de Ponto (gerar ocorrências)...")
        rotulo = f"cartão {idx}/{total}" if not cartoes or len(cartoes) <= 1 else f"{len(cartoes)} cartões"
        ultimo_motivo = "sem tentativa"
        for _tent in range(1, 4):
            if _tent > 1:
                self.log(
                    f"    → #80-DN retry {_tent}/3 da apuração do {rotulo} — "
                    f"Fechar+Reabrir + sidebar por CLIQUE (conversa nova)"
                )
                if not self._fechar_e_reabrir_calculo(contexto=f"#80-DN apuração {rotulo}"):
                    ultimo_motivo = "Fechar+Reabrir falhou (cálculo não reaberto via Recentes)"
                    self.log(f"    ⚠ #80-DN {ultimo_motivo}")
                    continue
            # (a) gate #80-H: o save do cartão (e a apuração anterior) são
            # operações pesadas — navegar com o servidor ocupado mata a conversa.
            self._aguardar_servidor_ocioso(contexto=f"#80-DN pré-apuração {rotulo}")
            try:
                motivo = self._tentar_apurar_cartao(cp, cartoes=cartoes)
            except Exception as _e:
                motivo = f"exceção: {type(_e).__name__}: {str(_e)[:160]}"
            if motivo is None:
                return True
            ultimo_motivo = motivo
            self.log(f"    ⚠ #80-DN tentativa {_tent}/3 do {rotulo} falhou: {motivo}")
        self._registrar_pendencia_cartao(idx, total, cp, ultimo_motivo)
        return False

    def _tentar_apurar_cartao(self, cp, cartoes: list | None = None) -> str | None:
        """Uma tentativa de apuração. Retorna None no sucesso CONFIRMADO ou o
        motivo (str) da falha. `cartoes`: todos os cartões cujo período a
        tabela tem de cobrir (#80-DQ — apuração única, multi-período)."""
        for _passada in (1, 2):
            motivo = self._abrir_pagina_montar_cartao()
            if motivo:
                return motivo
            if self._pagina_montar_tem_botao_apurar():
                break
            # #80-DQ: a página Montar renderiza o botão Apurar SOMENTE com a
            # lista de ocorrências vazia (`rendered="#{lista.rowCount eq 0}"`).
            # Se já existe uma apuração (tentativa anterior parcial, ou
            # apuração feita cedo demais), a página mostra a tabela
            # `tabOcorrencias` + botões Excluir/Voltar. Excluir (confirmando o
            # jConfirm do PJE-Calc) e reabrir a Montar — nunca "pular".
            if _passada == 1 and self._pagina_montar_tem_apuracao_anterior():
                self.log(
                    "    ℹ #80-DQ Montar já tem ocorrências apuradas (apuração anterior) — "
                    "botão Apurar oculto; Excluindo para reapurar todos os períodos"
                )
                if not self._excluir_apuracao_anterior_cartao():
                    return "apuração anterior existente e 'Excluir' não confirmado — botão Apurar segue oculto"
                continue
            try:
                _url_tail = self._page.url[-70:]
            except Exception:
                _url_tail = "?"
            return f"página 'Montar' (cartaodeponto.jsf) não carregou — botão Apurar ausente (url=...{_url_tail})"
        return self._clicar_apurar_e_verificar(cp, cartoes=cartoes)

    def _pagina_montar_tem_botao_apurar(self) -> bool:
        try:
            self._page.wait_for_selector(
                "[id$=':montarApartirDaApuracao'], [id='formulario:montarApartirDaApuracao']",
                state="visible",
                timeout=15000,
            )
            return True
        except Exception:
            return False

    def _pagina_montar_tem_apuracao_anterior(self) -> bool:
        """#80-DQ: a Montar está mostrando `tabOcorrencias` + botão `excluir`
        (= já existe apuração; o painel Apurar não renderiza)."""
        try:
            return bool(self._page.evaluate(
                """() => {
                    const tab = document.querySelector("table[id$=':tabOcorrencias']");
                    const exc = document.querySelector("[id$=':excluir']");
                    return !!(tab || exc);
                }"""
            ))
        except Exception:
            return False

    def _excluir_apuracao_anterior_cartao(self) -> bool:
        """#80-DQ: clica Excluir na Montar e confirma o jConfirm do PJE-Calc
        (`confirma()` em js/geral.js: overlay jQuery.alerts com `#popup_ok`;
        ao confirmar, o helper re-clica o botão e o A4J submete). Verifica que
        a tabela sumiu. Nunca silencioso."""
        for _t in range(1, 3):
            try:
                self._page.locator("[id$=':excluir']").first.click(force=True, timeout=5000)
            except Exception as e:
                self.log(f"    ⚠ #80-DQ click Excluir (tent {_t}/2): {e}")
                self._page.wait_for_timeout(800)
                continue
            self._page.wait_for_timeout(600)
            try:
                self._page.wait_for_selector("#popup_ok", state="visible", timeout=5000)
                self._page.locator("#popup_ok").first.click(timeout=3000)
                self.log("    ✓ #80-DQ Excluir confirmado (jConfirm OK)")
            except Exception:
                self.log("    ℹ #80-DQ jConfirm não apareceu após Excluir — seguindo (pode ter sido submetido direto)")
            self._aguardar_ajax(15000)
            self._page.wait_for_timeout(1000)
            if not self._pagina_montar_tem_apuracao_anterior():
                self.log("    ✓ #80-DQ apuração anterior EXCLUÍDA (tabela removida)")
                return True
            self.log(f"    ⚠ #80-DQ tabela de ocorrências ainda presente após Excluir (tent {_t}/2)")
        return False

    def _abrir_pagina_montar_cartao(self) -> str | None:
        """Sidebar 'Cartão de Ponto' (CLIQUE) → 'Visualizar Cartão' → página
        Montar (cartaodeponto.jsf). Retorna None ou o motivo da falha."""
        # CRÍTICO: navegar via CLICK NO LINK DO SIDEBAR (executando o onclick
        # A4J.AJAX.Submit nativo) — NÃO via URL nav direto.
        # URL-nav cria uma conv fresh onde o backing bean do cálculo não
        # carrega, e o painel de ações (Novo/Grade/Visualizar) não renderiza.
        # Click no sidebar mantém a conv corrente com calc.bean populado.
        clicou_menu = self._page.evaluate(
            """() => {
                // Achar o link "Cartão de Ponto" no sidebar
                const norm = s => (s||'').replace(/\\s+/g,' ').trim();
                const links = [...document.querySelectorAll('a[id*="j_id38"]')];
                const alvo = links.find(a => {
                    const t = norm(a.textContent || a.title || '');
                    return t === 'Cartão de Ponto' || t === 'Cartao de Ponto';
                });
                if (!alvo) return null;
                const onclickStr = alvo.getAttribute('onclick') || '';
                if (onclickStr) {
                    try { new Function('event', onclickStr).call(alvo, new MouseEvent('click',{bubbles:true})); return 'onclick:' + alvo.id.slice(0,60); } catch(_) {}
                }
                alvo.click(); return 'click:' + alvo.id.slice(0,60);
            }"""
        )
        if clicou_menu:
            self.log(f"    ✓ click sidebar Cartão de Ponto ({clicou_menu})")
            self._aguardar_ajax(5000)
        else:
            # #80-DN: fallback também por CLIQUE (li do sidebar) — nunca URL.
            self.log("    ⚠ Link 'Cartão de Ponto' do sidebar não encontrado — fallback _navegar_menu_via_click")
            if not self._navegar_menu_via_click("li_calculo_cartao_ponto"):
                return "sidebar 'Cartão de Ponto' não encontrado (página sem menu do cálculo)"
            self._aguardar_ajax(4000)
        # Aguardar especificamente os botões da listagem renderizarem
        try:
            self._page.wait_for_selector(
                "[id$=':importarCartao']",
                state="visible",
                timeout=15000,
            )
        except Exception:
            return "painel de ações Cartão de Ponto (Novo/Grade/Visualizar) não renderizou em 15s"
        # Procurar botão "Visualizar Cartão" — id EXATO `formulario:importarCartao`
        # (CONFUSO: o id é `importarCartao` mas o value/label é "Visualizar Cartão").
        # ATENÇÃO: NÃO usar `[id*="visualizar"]` porque casa com
        # `formulario:visualizarOcorrencias` (que é o botão "Grade de Ocorrências"
        # — outro botão da mesma página).
        clicou_vis = self._page.evaluate(
            """() => {
                const norm = s => (s||'').replace(/\\s+/g,' ').trim().toLowerCase();
                // Estratégia 1: id sufixo EXATO `:importarCartao`
                let btn = document.getElementById('formulario:importarCartao') ||
                          document.querySelector('[id$=":importarCartao"]');
                // Estratégia 2: value/text EXATO "Visualizar Cartão" (não Grade de Ocorrências)
                if (!btn) {
                    btn = [...document.querySelectorAll('input,button,a')].find(b => {
                        const v = norm(b.value || b.textContent || '');
                        return v === 'visualizar cartão' || v === 'visualizar cartao';
                    });
                }
                if (!btn) return null;
                const onclickStr = btn.getAttribute('onclick') || '';
                if (onclickStr) {
                    try { new Function('event', onclickStr).call(btn, new MouseEvent('click',{bubbles:true})); return 'onclick:' + btn.id.slice(0,50); } catch(_) {}
                }
                btn.click(); return 'click:' + btn.id.slice(0,50);
            }"""
        )
        if not clicou_vis:
            # Dump diagnóstico do que está na página
            try:
                diag = self._page.evaluate(
                    """() => {
                        const btns = [...document.querySelectorAll('input[type=button],input[type=submit],button,a')]
                            .filter(b => (b.value || b.textContent || '').trim())
                            .slice(0, 20)
                            .map(b => ({tag: b.tagName, id: (b.id||'').slice(0,60), val: (b.value||b.textContent||'').trim().slice(0,40)}));
                        return {url: location.href.slice(-80), n_btns: btns.length, btns: btns};
                    }"""
                )
                self.log(f"    ⚠ Botão 'Visualizar Cartão' não encontrado — diagnóstico:")
                self.log(f"       url: ...{diag.get('url')}")
                for b in diag.get('btns', [])[:10]:
                    self.log(f"       {b['tag']} id={b['id']!r} val={b['val']!r}")
            except Exception:
                self.log("    ⚠ Botão 'Visualizar Cartão' não encontrado — sem diagnóstico")
            return "botão 'Visualizar Cartão' não encontrado"
        self.log(f"    ✓ click Visualizar Cartão ({clicou_vis})")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(2000)
        # #80-DN: sem fallback por URL — `goto cartaodeponto.jsf?conversationId`
        # não invoca o @Begin do bean e abre conversa nova SEM o cálculo (log
        # da 0001156-86: "conversationId atualizado: 1060 → 1111" e botão
        # ausente). A recuperação é o retry com Fechar+Reabrir do chamador.
        # (O botão Apurar é verificado pelo chamador — #80-DQ.)
        return None

    def _clicar_apurar_e_verificar(self, cp, cartoes: list | None = None) -> str | None:
        """Clica "Apurar Cartão de Ponto" na Montar e CONFIRMA na tabela
        (#80-DN); com `cartoes`, exige Hs Trabalhadas > 0 nos meses de TODOS
        (#80-DQ)."""
        # Clicar Apurar Cartão de Ponto — click NATIVO + espera pelo RESULTADO.
        #
        # #80-EG (0000448-36, 08/10/2026): `montarApartirDaApuracao` é
        # a4j:commandButton (cartaodeponto.xhtml:138). O onclick-exec
        # (`new Function(onclick)`) NÃO dispara o A4J de forma confiável
        # (Invariante 3): o access log do Tomcat não registrou NENHUM POST
        # após o "✓ click Apurar" da 1ª tentativa e a Montar seguia sem
        # ocorrências → "não apurado" ×3, HE 100% (IMPORTADA_DO_CARTAO)
        # liquidaria R$ 0. E a apuração de 34 meses com overrides leva
        # MINUTOS: o networkidle de `_aguardar_ajax(120000)` voltava no
        # timeout com o POST em voo e a navegação seguinte (Fechar+Reabrir)
        # colidia com o lock (GET principal.jsf → 500 LockTimeout), matando a
        # conversa. Agora: click nativo (Playwright) + poll pelo RESULTADO
        # (tabela `tabOcorrencias` renderizada) até 10 min, re-click se a
        # página ficar ociosa com o botão ainda visível, e gate #80-H antes
        # de seguir. #80-R (cartão pesado) continua coberto pelo limite longo.
        BTN_APURAR = "[id$=':montarApartirDaApuracao'], [id='formulario:montarApartirDaApuracao']"

        def _estado_montar() -> dict:
            try:
                return self._page.evaluate(
                    """(q) => {
                        const b = document.querySelector(q);
                        const btn = !!(b && b.offsetParent !== null);
                        const tab = !!document.querySelector("table[id$=':tabOcorrencias']");
                        const txt = document.body ? (document.body.innerText || '') : '';
                        const erro = /Erro Interno no Servidor/i.test(txt);
                        const m = document.querySelector("[id$=':msgAguardeContainer'], [id$=':msgAguarde']");
                        const aguarde = !!(m && m.offsetParent !== null);
                        return {btn, tab, erro, aguarde, url: location.href.slice(-70)};
                    }""",
                    BTN_APURAR,
                ) or {}
            except Exception:
                return {"btn": False, "tab": False, "erro": False, "aguarde": False, "url": "?"}

        def _clicar_apurar():
            try:
                loc = self._page.locator(BTN_APURAR).first
                if loc.count() == 0:
                    return None
                try:
                    loc.scroll_into_view_if_needed(timeout=3000)
                except Exception:
                    pass
                loc.click(force=True, timeout=8000)  # NATIVE — dispara o A4J de verdade
                return "native"
            except Exception as e:
                self.log(f"    ⚠ click nativo Apurar falhou: {str(e)[:90]} — fallback onclick-exec")
            return self._page.evaluate(
                """() => {
                    // Estratégia 1: id `formulario:montarApartirDaApuracao`
                    let btn = document.getElementById('formulario:montarApartirDaApuracao') ||
                              document.querySelector('[id$=":montarApartirDaApuracao"]');
                    // Estratégia 2: value contém "Apurar Cart"
                    if (!btn) {
                        const norm = s => (s||'').replace(/\\s+/g,' ').trim().toLowerCase();
                        btn = [...document.querySelectorAll('input,button')].find(b =>
                            norm(b.value || b.textContent || '').indexOf('apurar cart') >= 0
                        );
                    }
                    if (!btn) return null;
                    const onclickStr = btn.getAttribute('onclick') || '';
                    if (onclickStr) {
                        try { new Function('event', onclickStr).call(btn, new MouseEvent('click',{bubbles:true})); return 'onclick:' + btn.id.slice(0,50); } catch(_) {}
                    }
                    btn.click(); return 'click:' + btn.id.slice(0,50);
                }"""
            )

        clicou_apurar = _clicar_apurar()
        if not clicou_apurar:
            return "botão 'Apurar Cartão de Ponto' não encontrado"
        self.log(f"    ✓ click Apurar Cartão de Ponto ({clicou_apurar})")
        import time as _teg
        _t0 = _teg.monotonic()
        _LIMITE_S = 600.0
        _recliques = 0
        _ociosos = 0
        _sem_pagina = 0
        while True:
            _ini = _teg.monotonic()
            self._aguardar_ajax(15000)  # bloqueia enquanto o POST está em voo (até 15 s por rodada)
            _idle = (_teg.monotonic() - _ini) < 1.2
            st = _estado_montar()
            if st.get("tab"):
                self.log(f"    ✓ #80-EG tabela de ocorrências do cartão renderizada após {int(_teg.monotonic() - _t0)}s")
                break
            if st.get("erro"):
                return "página 'Erro Interno no Servidor' após o Apurar (LockTimeout — servidor ocupado)"
            if _teg.monotonic() - _t0 > _LIMITE_S:
                return (f"apuração sem resultado em {int(_LIMITE_S)}s (botão Apurar visível={st.get('btn')}, "
                        f"url=...{st.get('url')})")
            if st.get("btn") and _idle and not st.get("aguarde"):
                # botão ainda visível, rede ociosa, sem 'Aguarde' = click inerte
                _ociosos += 1
                # a resposta do Apurar levou 42 s com a rede "ociosa" (09/10/2026):
                # re-clicar cedo dispara apuração em DUPLICIDADE. Só após ~80 s.
                if _ociosos >= 20 and _recliques < 2:
                    _recliques += 1
                    self.log(f"    ⟳ #80-EG Apurar sem resposta (página ociosa, botão ainda visível) — re-click {_recliques}/2")
                    _clicar_apurar()
                    _ociosos = 0
            elif not st.get("btn") and _idle and not st.get("aguarde"):
                # nem botão nem tabela: a resposta pode ter trocado de página —
                # reabrir a Montar (sem URL direta) e conferir lá
                _sem_pagina += 1
                if _sem_pagina >= 3:
                    self.log("    ℹ #80-EG Montar sem botão nem tabela após o Apurar — reabrindo a Montar para conferir")
                    _sem_pagina = 0
                    motivo = self._abrir_pagina_montar_cartao()
                    if motivo:
                        return f"após o Apurar: {motivo}"
            else:
                _ociosos = 0
                _sem_pagina = 0
            self._page.wait_for_timeout(3000)
        try:
            self._aguardar_servidor_ocioso("pós-apuração do cartão (#80-EG)")
        except Exception:
            pass
        sucesso = self._aguardar_operacao_sucesso(timeout_ms=5000, bloqueante=False)
        if not sucesso:
            self.log("  ℹ Apuração sem mensagem de sucesso explícita — conferindo a tabela")
        # (c) #80-DN — GROUND TRUTH: a tabela de ocorrências renderizada pelo bean.
        tabela = self._ler_ocorrencias_cartao_apuradas()
        _alvos = list(cartoes) if cartoes else ([cp] if cp is not None else [])
        meses_cp: list[str] = []
        for _c in _alvos:
            for _m in self._meses_entre(getattr(_c, "data_inicial", None),
                                        getattr(_c, "data_final", None)):
                if _m not in meses_cp:
                    meses_cp.append(_m)
        if tabela:
            self.log("    📊 Ocorrências apuradas:")
            _mostrar = [m for m in tabela if not meses_cp or m in meses_cp] or list(tabela)
            for mes in _mostrar[:14]:
                cols = tabela[mes]
                self.log("       " + " | ".join([mes] + [f"{h}={v:g}" for h, v in cols.items()]))
        faltam: list[str] = []
        for _c in (_alvos or [None]):
            for _m in self._meses_cartao_sem_apuracao(_c, tabela):
                if _m not in faltam:
                    faltam.append(_m)
        if faltam:
            return (
                f"apuração NÃO confirmada — sem Hs Trabalhadas > 0 em "
                f"{len(faltam)} mês(es) do(s) cartão(ões): {', '.join(faltam)}"
            )
        self.log(
            f"  ✓ Cartão de Ponto APURADO — ocorrências geradas e CONFIRMADAS na "
            f"tabela ({len(meses_cp) or len(tabela)} mês(es) com Hs Trabalhadas > 0)"
        )
        return None

    def _aplicar_ocorrencias_override(self, overrides: list) -> None:
        """Aplica overrides de jornada na Grade de Ocorrências.

        Fluxo confirmado por inspeção DOM ao vivo (18/05/2026):
        1. Garantir que estamos na listagem `apuracao-cartaodeponto.jsf`
           (mostra botões Novo / Grade de Ocorrências / Visualizar Cartão)
        2. Clicar `formulario:gradeOcorrencias` (botão "Grade de Ocorrências")
        3. Aguardar select `formulario:mesAno` (sufixo `mesAno`) aparecer
        4. Para cada (mes, ano) com overrides:
           a. selecionar mês no dropdown
           b. preencher inputs `entrada{M}` / `saida{M}` em cada linha (data)
           c. **CLICAR SALVAR ANTES de mudar de mês** — caso contrário, as
              alterações são perdidas (alerta exibido pelo PJE-Calc:
              "Antes de mudar o mês, após alterar as ocorrências, é
              necessário clicar no botão 'Salvar'")
        """
        if not overrides:
            return
        self.log(f"  → Aplicando {len(overrides)} ocorrências override na Grade")
        from collections import defaultdict
        por_mes: dict[str, list] = defaultdict(list)
        def _campo(o, k, default=None):
            if isinstance(o, dict):
                return o.get(k, default)
            return getattr(o, k, default)
        for oc in overrides:
            data = _campo(oc, "data")
            if not data or "/" not in data:
                continue
            dd, mm, yyyy = data.split("/")
            por_mes[f"{mm}/{yyyy}"].append(oc)

        # 1. Navegar DIRETO para a listagem de Cartão de Ponto (URL específica)
        try:
            conv = self._calculo_conversation_id
            if conv:
                url_list = (
                    f"{self.pjecalc_url}/pages/cartaodeponto/"
                    f"apuracao-cartaodeponto.jsf?conversationId={conv}"
                )
                self._page.goto(url_list, wait_until="domcontentloaded", timeout=15000)
                self._aguardar_ajax(5000)
                self._page.wait_for_timeout(1000)
            else:
                self._navegar_menu("li_calculo_cartao_ponto")
                self._aguardar_ajax(5000)
        except Exception as e:
            self.log(f"  ⚠ Falha navegar para apuracao-cartaodeponto: {e}")
            return

        # 2. Clicar botão "Grade de Ocorrências" (deve estar visível na listagem)
        try:
            clicou_grade = self._page.evaluate(
                """() => {
                    // Botão pode ser <input type=submit value="Grade de Ocorrências">
                    // ou similar — usar value/texto + onclick exec
                    const cands = [...document.querySelectorAll('input[type=submit], input[type=button], button, a')]
                        .filter(el => /grade\\s+de\\s+ocorr/i.test((el.value||el.textContent||'').trim()));
                    if (!cands.length) return null;
                    const btn = cands[0];
                    const onclickStr = btn.getAttribute('onclick') || '';
                    if (onclickStr) {
                        try {
                            const fn = new Function('event', onclickStr);
                            fn.call(btn, new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
                            return 'onclick-exec:' + (btn.id||btn.value||'').slice(0,40);
                        } catch(_) {}
                    }
                    btn.click();
                    return 'click:' + (btn.id||btn.value||'').slice(0,40);
                }"""
            )
            if not clicou_grade:
                self.log("  ⚠ Botão 'Grade de Ocorrências' não encontrado")
                return
            self.log(f"  ✓ click Grade de Ocorrências ({clicou_grade})")
            self._aguardar_ajax(6000)
            self._page.wait_for_timeout(1000)
        except Exception as e:
            self.log(f"  ⚠ Erro ao clicar Grade: {e}")
            return

        # 3. Aguardar select mesAno aparecer (sinal definitivo de que a Grade carregou)
        try:
            self._page.wait_for_selector("select[id$=':mesAno']", state="visible", timeout=10000)
            self.log("  ✓ Grade carregada (select mesAno visível)")
        except Exception:
            self.log("  ⚠ select mesAno não apareceu em 10s — abortando overrides")
            return

        # 4. Para cada mês, selecionar dropdown → editar → SALVAR antes de mudar
        #
        # #80-BE (0000226-68, 13/07/2026) — NÃO REVERTER: "Save do mês X sem
        # confirmação" era apenas logado e o bot seguia — 16/40 meses de
        # overrides (sábado mensal) foram PERDIDOS SILENCIOSAMENTE. Agora cada
        # mês tem retry ×3 com verificação GROUND-TRUTH: re-selecionar o mês
        # força re-render a partir do BEAN (edições não salvas são descartadas)
        # e o valor do 1º turno da 1ª override é conferido na grade re-lida.
        # Meses definitivamente não confirmados são reportados em bloco no fim.
        meses_falhos: list[str] = []
        for mes_ano, ocs in por_mes.items():
            self.log(f"  → Aplicando {len(ocs)} override(s) no mês {mes_ano}")
            # 1ª override do mês com turno preenchido — referência p/ verificação
            _ver_data, _ver_esperado = None, None
            for _oc in ocs:
                _ts = _campo(_oc, "turnos") or []
                _e = _campo(_ts[0], "entrada", "") if _ts else ""
                if _e:
                    _ver_data, _ver_esperado = _campo(_oc, "data"), _e.strip()
                    break

            persistiu = False
            for _tent in range(1, 4):
                if _tent > 1:
                    self.log(f"    → #80-BE retry {_tent}/3 do mês {mes_ano}")
                    self._aguardar_servidor_ocioso(contexto=f"#80-BE mês {mes_ano}")
                try:
                    self._selecionar("mesAno", mes_ano, obrigatorio=True)
                    self._aguardar_ajax(3000)  # AJAX re-renderiza a tabela
                    self._page.wait_for_timeout(800)
                except Exception as e:
                    self.log(f"    ⚠ Falha selecionar mês {mes_ano}: {e}")
                    continue

                alterou = False
                for oc in ocs:
                    data = _campo(oc, "data")
                    turnos = _campo(oc, "turnos") or []
                    try:
                        row = self._page.locator(f"tr:has(td:has-text('{data}'))").first
                        row.wait_for(state="visible", timeout=5000)
                        for t_idx, turno in enumerate(turnos[:6]):
                            m = t_idx + 1
                            ent = _campo(turno, "entrada", "")
                            sai = _campo(turno, "saida", "")
                            if ent:
                                inp = row.locator(f"input[id$=':entrada{m}']").first
                                inp.click()
                                inp.press("Control+a"); inp.press("Delete")
                                inp.type(ent, delay=20)
                                inp.press("Tab")
                                self._page.wait_for_timeout(200)
                            if sai:
                                inp = row.locator(f"input[id$=':saida{m}']").first
                                inp.click()
                                inp.press("Control+a"); inp.press("Delete")
                                inp.type(sai, delay=20)
                                inp.press("Tab")
                                self._page.wait_for_timeout(200)
                        alterou = True
                        self.log(f"    ✓ override {data}: {len(turnos)} turno(s)")
                    except Exception as e:
                        self.log(f"    ⚠ Falha override {data}: {e}")
                if not alterou:
                    # Nenhuma row preenchida (tabela não renderizou?) — retry
                    continue

                # 5. CRÍTICO: Salvar ANTES de mudar de mês (alerta explícito do PJE-Calc)
                # Em modo Grade (operacao=VISUALIZACAO), o botão correto é
                # `id="salvarEditavel"` (apuracao-cartaodeponto.xhtml:1219).
                # `id="salvar"` só renderiza em emModoFormulario != VISUALIZACAO (linha 1216).
                try:
                    self._clicar("salvarEditavel")
                    self._aguardar_ajax(5000)
                    sucesso = self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
                except Exception as e:
                    self.log(f"    ⚠ Falha salvar mês {mes_ano}: {e}")
                    sucesso = False
                if sucesso:
                    self.log(f"  ✓ Mês {mes_ano} salvo")
                    persistiu = True
                    break

                # #80-BE: sem confirmação — verificar GROUND TRUTH re-lendo a grade
                self.log(f"  ⚠ Save do mês {mes_ano} sem confirmação — verificando persistência na grade")
                if not _ver_esperado:
                    # Sem turno de referência p/ conferir — aceitar como aplicado
                    persistiu = True
                    break
                try:
                    self._aguardar_servidor_ocioso(contexto=f"#80-BE verif {mes_ano}")
                    self._selecionar("mesAno", mes_ano, obrigatorio=True)
                    self._aguardar_ajax(3000)
                    self._page.wait_for_timeout(800)
                    row = self._page.locator(f"tr:has(td:has-text('{_ver_data}'))").first
                    atual = (row.locator("input[id$=':entrada1']").first.input_value(timeout=4000) or "").strip()
                    if atual == _ver_esperado:
                        self.log(f"  ✓ Mês {mes_ano} PERSISTIDO (grade re-lida: {_ver_data} entrada1={atual})")
                        persistiu = True
                        break
                    self.log(f"    ✗ Mês {mes_ano} NÃO persistiu ({_ver_data} entrada1={atual!r} ≠ {_ver_esperado!r}) — re-aplicando")
                except Exception as e_ver:
                    self.log(f"    ⚠ Verificação do mês {mes_ano} falhou: {e_ver}")

            if not persistiu:
                meses_falhos.append(mes_ano)

        if meses_falhos:
            self._overrides_meses_falhos = meses_falhos
            self.log(
                f"  🛑 #80-BE OVERRIDES NÃO CONFIRMADOS em {len(meses_falhos)}/{len(por_mes)} "
                f"mês(es): {', '.join(meses_falhos)} — ajustar MANUALMENTE na Grade de Ocorrências"
            )
        else:
            self.log(f"  ✓ Overrides aplicados e CONFIRMADOS em {len(por_mes)} mês(es)")

    def fase_faltas(self) -> None:
        self.log("Fase 2a — Faltas")
        self._navegar_menu("li_calculo_faltas")
        for f in self.previa.faltas:
            self._preencher("dataInicioPeriodoFaltaInputDate", f.data_inicio)
            self._preencher("dataTerminoPeriodoFaltaInputDate", f.data_fim)
            self._marcar_checkbox("faltaJustificada", f.justificada)
            self._marcar_checkbox("reiniciaFerias", f.reinicia_ferias)
            if f.justificativa:
                self._preencher("justificativaDaFalta", f.justificativa, obrigatorio=False)
            self._clicar("cmdIncluirFalta")
            self._aguardar_ajax()
        self.log("Fase 6 concluída")

    # ── #80-EL — gozo de férias escrito e VERIFICADO; recusa do save lida ──
    def _ler_valor_input(self, dom_id: str):
        try:
            loc = self._page.locator(f"input[id$='{dom_id}']")
            if loc.count() == 0:
                return None
            return loc.first.input_value(timeout=1000)
        except Exception:
            return None

    def _escrever_gozo_verificado(self, id_ini: str, id_fim: str, ini: str, fim: str,
                                  rotulo: str = "", silencioso_se_ok: bool = False) -> bool:
        """Escreve início/fim do gozo e CONFERE no DOM (retry ×3).

        #80-EL (0001484-16, 04/12/2026): o re-render A4J da linha anterior
        restaurava o gozo DEFAULT do PJE-Calc na linha seguinte — o início
        02/10/2023 virou 02/05/2024 > fim 31/10/2023 e o save da aba inteira
        foi recusado em silêncio. 1ª tentativa = `_preencher` (JS+eventos);
        demais = teclado real (press_sequentially + Tab).
        """
        from datetime import datetime

        def _ok():
            return (self._ler_valor_input(id_ini) == ini
                    and (not fim or self._ler_valor_input(id_fim) == fim))

        if _ok():
            if not silencioso_se_ok:
                self.log(f"    ⊙ gozo {rotulo} já = {ini} → {fim}")
            return True
        for tent in range(1, 4):
            # ordem: se o novo início passa do fim atual, escrever o fim antes
            _fim_atual = self._ler_valor_input(id_fim) or ""
            try:
                _ini_dep_fim = (fim and _fim_atual and
                                datetime.strptime(ini, "%d/%m/%Y") > datetime.strptime(_fim_atual, "%d/%m/%Y"))
            except Exception:
                _ini_dep_fim = False
            ordem = [(id_fim, fim), (id_ini, ini)] if _ini_dep_fim else [(id_ini, ini), (id_fim, fim)]
            for _id, _v in ordem:
                if not _v or self._ler_valor_input(_id) == _v:
                    continue
                if tent == 1:
                    self._preencher(_id, _v, obrigatorio=False)
                else:
                    try:
                        loc = self._page.locator(f"input[id$='{_id}']").first
                        loc.click(timeout=3000)
                        loc.press("ControlOrMeta+a")
                        loc.press("Backspace")
                        loc.press_sequentially(_v, delay=40)
                        loc.press("Tab")
                    except Exception as e:
                        self.log(f"    ⚠ gozo {rotulo}: teclado falhou em {_id}: {e}")
                self._aguardar_ajax(3000)
                self._page.wait_for_timeout(300)
            if _ok():
                if tent > 1 or not silencioso_se_ok:
                    self.log(f"    ✓ #80-EL gozo {rotulo} = {ini} → {fim} "
                             f"(confirmado no DOM, tentativa {tent})")
                return True
        self.log(f"    🛑 #80-EL gozo {rotulo} NÃO fixou após 3 tentativas "
                 f"(desejado {ini} → {fim}; DOM {self._ler_valor_input(id_ini)!r} → "
                 f"{self._ler_valor_input(id_fim)!r}) — o save das Férias será recusado")
        return False

    def _mensagens_recusa_ferias(self) -> list:
        """Mensagens de RECUSA visíveis após o save da aba Férias (#80-EL)."""
        try:
            msgs = self._page.evaluate(
                """() => [...document.querySelectorAll(
                        '.rich-message, .rich-messages, .rf-msgs-err, span.errorMessage, [id$=":mensagens"] *')]
                    .filter(e => e.offsetParent !== null)
                    .map(e => (e.textContent || '').split('new ToolTip')[0].trim())
                    .filter(t => t)"""
            ) or []
        except Exception:
            return []
        import re as _re
        import unicodedata
        out = []
        for t in msgs:
            tn = unicodedata.normalize("NFD", t).encode("ascii", "ignore").decode().lower()
            if "sucesso" in tn:
                continue
            if _re.search(r"deve |obrigat|invalid|incompativ|nao pode|erro", tn):
                t = t[:200]
                if t not in out:
                    out.append(t)
        return out

    def _ferias_com_recuperacao(self) -> None:
        """#80-ES — NÃO REVERTER. Refaz a fase de Férias (até 3×) quando a
        página morre no meio da edição; `fase_ferias` reabre a aba por clique
        no sidebar a cada chamada e é idempotente. Esgotadas as tentativas,
        vira pendência (mesmo canal do #80-EL), nunca silêncio."""
        for _t in range(1, 4):
            try:
                self.fase_ferias()
                return
            except FeriasPaginaMortaError as e:
                self.log(f"  🛑 #80-ES página Férias morreu durante a edição "
                         f"(tentativa {_t}/3): {e}")
                if _t == 3:
                    break
                self._aguardar_servidor_ocioso("#80-ES Férias")
                try:
                    self._fechar_e_reabrir_calculo("#80-ES Férias morta")
                except Exception as _e:
                    self.log(f"      ⚠ F+R: {str(_e)[:100]}")
        self.log("  🛑 #80-ES aba Férias NÃO salva após 3 tentativas — situações/gozos "
                 "da prévia NÃO chegaram ao PJE-Calc (a aba fica com a sugestão default)")
        if not hasattr(self, "_pendencias_ferias_save"):
            self._pendencias_ferias_save = []
        self._pendencias_ferias_save.append("página Férias com erro interno durante a edição")
        self.log("Fase 2b concluída")

    def fase_ferias(self) -> None:
        """Férias — tabela auto-gerada pelo PJE-Calc a partir de admissão/desligamento.

        IMPORTANTE (corrigido 14/05/2026): conforme manual oficial
        (knowledge/pje_calc_official/manual_completo.md §7, linha 207):

            "O sistema gera automaticamente os dados de ferias a partir de:
             datas de admissao/desligamento, regime de trabalho e faltas"
            "O usuario DEVE verificar e modificar os status sugeridos, marcar
             abonos, e informar periodos de gozo efetivos"
            "CRITICO: Clicar 'Salvar' apos modificacoes" (UM único save)

        Bug anterior: este método clicava `[id$=':incluir']` para cada período,
        mas a página ferias.jsf não tem botão Incluir (períodos já vêm
        pré-populados). 4 períodos pulados com "Botão não encontrado: incluir".

        Estratégia correta: localizar linhas auto-geradas, editar
        (status/abono/dobra/gozos) por índice, UM save no final.
        """
        ferias = getattr(self.previa, "ferias", None)
        if not ferias or not ferias.periodos:
            self.log("Fase 2b — Férias: sem períodos (pulando)")
            return

        self.log(f"Fase 2b — Férias ({len(ferias.periodos)} período(s))")
        # ⚠ #80-CU — a página de Férias EXIGE navegação por CLIQUE no sidebar.
        # A tabela é `#{lista}`, populada pelo bean Seam; a URL direta NÃO
        # invoca o factory @Begin (invariante já documentado no CLAUDE.md para
        # `prepararMinicrudsDasBasesCadastradas`), então `#{lista}` vem VAZIA e
        # a fase inteira vira no-op: "0 linha(s) auto-geradas" → cada período
        # declarado é pulado com "pulando excedente" → os períodos aquisitivos
        # deferidos NUNCA chegam ao PJE-Calc, que então apura as férias de todo
        # o contrato. É a raiz do excesso de férias que o #80-CT só detectava.
        if not self._navegar_menu_via_click("li_calculo_ferias"):
            self.log("  ⚠ #80-CU sidebar sem 'li_calculo_ferias' — reabrindo o "
                     "cálculo p/ restaurar o menu antes de tentar de novo")
            try:
                self._fechar_e_reabrir_calculo()
            except Exception as _e:
                self.log(f"    ⚠ F+R: {str(_e)[:110]}")
            if not self._navegar_menu_via_click("li_calculo_ferias"):
                self.log("  🛑 #80-CU NÃO foi possível abrir Férias por clique no "
                         "sidebar — a tabela virá vazia e os períodos aquisitivos "
                         "deferidos NÃO serão informados ao PJE-Calc")
                self._navegar_menu("li_calculo_ferias")
        self._aguardar_ajax(10000)
        self._page.wait_for_timeout(1500)

        # #80-DI — CONFIRMAR que a página de Férias carregou de verdade.
        #
        # `_navegar_menu_via_click` devolve True pelo CLIQUE, não pelo destino.
        # Quando o bean Seam não inicia, a fase seguia adiante e reportava
        # "0 linha(s) auto-geradas" + "Sem linhas de férias para salvar (página
        # vazia)" — e os períodos aquisitivos deferidos NUNCA chegavam ao
        # PJE-Calc. Medido no 0000763-64 (09–10/09/2026), duas execuções
        # seguidas: aba intocada, com as situações que o PJE-Calc sugeriu.
        #
        # Âncoras da página (ferias.jsf): o botão Regerar, o campo Prazo das
        # Férias Proporcionais, ou qualquer `:situacao` de linha. Nenhuma delas
        # presente = não estamos na página (ou ela veio morta).
        for _tent in range(1, 4):
            _anc = self._page.evaluate(
                """() => ({
                    url: location.pathname + location.search,
                    regerar: !!document.querySelector("input[id$=':regerarFeriasColetivas'], input[id$=':regerarFerias']"),
                    prazo: !!document.querySelector("input[id$=':prazoFeriasProporcionais']"),
                    linhas: document.querySelectorAll("[id$=':situacao']").length,
                    erro: /Erro Interno|Error/i.test(document.body.innerText.slice(0, 400))
                })"""
            )
            if (_anc.get("regerar") or _anc.get("prazo") or _anc.get("linhas")) \
                    and "ferias" in (_anc.get("url") or ""):
                if _tent > 1:
                    self.log(f"    ✓ #80-DI página de Férias recuperada (tent {_tent})")
                break
            self.log(
                f"    ⚠ #80-DI página de Férias NÃO carregou (tent {_tent}/3): "
                f"url={str(_anc.get('url'))[-52:]} regerar={_anc.get('regerar')} "
                f"prazo={_anc.get('prazo')} linhas={_anc.get('linhas')} "
                f"erro={_anc.get('erro')}"
            )
            if _tent == 3:
                self.log(
                    "    🛑 #80-DI Férias inacessível — os períodos aquisitivos "
                    "deferidos NÃO serão informados; a aba fica com a sugestão "
                    "do PJE-Calc"
                )
                if not hasattr(self, "_pendencias_ferias"):
                    self._pendencias_ferias = []
                self._pendencias_ferias.append("página de Férias não carregou")
                break
            self._aguardar_servidor_ocioso("#80-DI reabrir Férias")
            try:
                self._fechar_e_reabrir_calculo("#80-DI Férias vazia")
            except Exception as _e:
                self.log(f"      ⚠ F+R: {str(_e)[:100]}")
            self._navegar_menu_via_click("li_calculo_ferias")
            self._aguardar_ajax(10000)
            self._page.wait_for_timeout(1500)

        # Campos globais (no topo da página)
        if ferias.ferias_coletivas_inicio_primeiro_ano:
            self._preencher(
                "feriasColetivasInicioPrimeiroAnoInputDate",
                ferias.ferias_coletivas_inicio_primeiro_ano,
                obrigatorio=False,
            )
        if ferias.prazo_ferias_proporcionais:
            self._preencher(
                "prazoFeriasProporcionais",
                str(ferias.prazo_ferias_proporcionais),
                obrigatorio=False,
            )

        # Tentar clicar "Regerar Férias" (manual oficial §7 linha 248) para
        # forçar o sistema a gerar as linhas auto-populadas a partir de
        # admissão/desligamento. Sem isso, a tabela pode vir vazia quando
        # esta fase roda antes da Fase 4 (Verbas).
        # #80-ES: o botão tem `confirma(MSG0034)` no onclick — o click só abre
        # o jConfirm (`#popup_ok`); sem confirmar, nada é regerado e o overlay
        # fica aberto sobre a página. Com a tabela JÁ populada o Regerar é
        # dispensado; com ela vazia, clica e CONFIRMA.
        _tabela_populada = self._page.locator("select[id$=':situacao']").count() > 0
        if _tabela_populada:
            self.log("  ℹ Tabela de férias já populada — 'Regerar Férias' dispensado")
        regerou = None if _tabela_populada else self._page.evaluate(
            """() => {
                const norm = s => (s||'').trim().toUpperCase();
                // Tentar por sufixo de id primeiro
                const ids = ['regerarFerias','regerar','recuperarFerias','gerarFerias'];
                for (const idSuf of ids) {
                    const inp = document.querySelector(`input[id$=':${idSuf}'], input[id$='${idSuf}']`);
                    if (inp && inp.offsetParent) { inp.click(); return 'id:'+idSuf; }
                }
                // Fallback por texto do botão
                const inputs = [...document.querySelectorAll('input[type=submit],input[type=button],button,a')];
                for (const v of inputs) {
                    const t = norm(v.value || v.textContent);
                    if (t.includes('REGERAR') && t.includes('F')) { v.click(); return 'text:'+t.slice(0,30); }
                }
                return null;
            }"""
        )
        if regerou:
            self.log(f"  ✓ Regerar Férias acionado: {regerou}")
            try:
                self._page.wait_for_selector("#popup_ok", state="visible", timeout=4000)
                self._page.locator("#popup_ok").first.click(timeout=3000)
                self.log("  ✓ Regerar Férias confirmado (jConfirm OK)")
            except Exception:
                self.log("  ℹ jConfirm do Regerar Férias não apareceu — seguindo")
            self._aguardar_ajax(8000)
            self._page.wait_for_timeout(2000)
        elif not _tabela_populada:
            self.log("  ℹ Botão 'Regerar Férias' não encontrado — prosseguindo com diagnóstico DOM")

        # Diagnóstico DOM: descobrir id real das linhas auto-geradas
        diag = self._page.evaluate(
            """() => {
                const rows = [...document.querySelectorAll(
                    'tr[id*="dataTable"], tr[id*="listagem"], tr[id*="rowData"]'
                )];
                const sample = rows.slice(0, 5).map(r => ({
                    id: r.id,
                    cells: [...r.querySelectorAll('td')].length,
                    has_radio: !!r.querySelector('input[type=radio]'),
                    has_checkbox: !!r.querySelector('input[type=checkbox]'),
                    has_select: !!r.querySelector('select'),
                    inputs_inside: [...r.querySelectorAll('input,select')]
                        .map(e => (e.id||e.name||'').split(':').pop()).filter(Boolean).slice(0, 8)
                }));
                // descobrir prefixo comum (até o último ":")
                const prefixos = rows.map(r => r.id.split(':').slice(0,-1).join(':'))
                    .filter(Boolean);
                const prefixo_comum = prefixos.length ? prefixos[0] : null;
                // todos campos editáveis com id contendo gozo/situacao/abono/dobra
                const editaveis = [...document.querySelectorAll('input,select')]
                    .filter(e => /situacao|abono|dobra|gozo|prazo/i.test(e.id||''))
                    .map(e => e.id).slice(0, 40);
                // #80-DD: os ids de `:situacao` (um por linha) vão INTEIROS —
                // `editaveis` é truncado em 40 e cada linha tem ~14 campos, de
                // modo que contar linhas por ele dava no MÁXIMO 3.
                const situacoes = [...document.querySelectorAll('select,input')]
                    .map(e => e.id || '')
                    .filter(id => /:\d+:situacao$/.test(id));
                return {
                    n_rows: rows.length,
                    sample,
                    prefixo_comum,
                    editaveis,
                    situacoes
                };
            }"""
        )
        self.log(f"  ℹ Diagnóstico Férias: {diag.get('n_rows')} linha(s) auto-geradas")
        if diag.get("sample"):
            self.log(f"  ℹ Sample linha[0]: {diag['sample'][0]}")
        if diag.get("editaveis"):
            self.log(f"  ℹ Campos editáveis (até 10): {diag['editaveis'][:10]}")

        prefixo = diag.get("prefixo_comum") or ""
        n_linhas = diag.get("n_rows") or 0

        # Férias rows: tr[id*="dataTable|listagem|rowData"] NÃO corresponde ao DOM real.
        # As linhas auto-geradas usam formulario:j_id106:N:campo — detectar via editaveis.
        if n_linhas == 0:
            import re as _re
            # #80-DD: preferir a lista COMPLETA de `:situacao`; `editaveis` é
            # truncado em 40 ids e ~14 campos por linha faziam a contagem parar
            # em 3 — num contrato de 5 períodos aquisitivos, dois nunca eram
            # vistos ("período aquisitivo NÃO foi informado" em cascata).
            _sit_ids = list(diag.get("situacoes") or [])
            if not _sit_ids:
                _editaveis = diag.get("editaveis", [])
                _sit_ids = [e for e in _editaveis if e.endswith(":situacao")]
            if _sit_ids:
                _m = _re.match(r"^(.+):\d+:situacao$", _sit_ids[0])
                if _m:
                    prefixo = _m.group(1)
                    _indices = []
                    for _sid in _sit_ids:
                        _m2 = _re.match(r"^.+:(\d+):situacao$", _sid)
                        if _m2:
                            _indices.append(int(_m2.group(1)))
                    n_linhas = max(_indices) + 1 if _indices else len(_sit_ids)
                    self.log(
                        f"  ℹ Férias: prefixo real='{prefixo}', {n_linhas} linha(s) "
                        f"(extraído de editaveis)"
                    )

        # #80-DB — mapear PERÍODO AQUISITIVO → LINHA da tabela do PJE-Calc.
        #
        # O casamento por ÍNDICE (`linha i` ⇢ `ferias.periodos[i]`) é errado
        # sempre que a página tem MAIS linhas que a prévia declara: as linhas
        # vêm do CONTRATO, em ordem cronológica, e as primeiras costumam ser os
        # períodos GOZADOS. Marcar as primeiras como INDENIZADAS inverte tudo —
        # e o PJE-Calc recusa a liquidação com "Os períodos de gozo de férias
        # gravados nas ocorrências das verbas não podem divergir dos registros
        # de férias gozadas constantes da página Férias" (0000763-64, com 3
        # linhas × 2 períodos declarados).
        #
        # Só passou a doer agora porque o save das Férias passou a FUNCIONAR
        # (#80-CU/CV): antes o clique caía no botão de importar CSV e a
        # fase inteira era um no-op, então o erro de mapeamento não chegava ao
        # bean.
        from datetime import datetime as _dtf, timedelta as _td_ferias
        def _td_dias(n):
            return _td_ferias(days=n)
        _mapa_linha: dict[int, int] = {}
        try:
            _pas_tabela = self._page.evaluate(
                """(prefixo) => {
                    const out = [];
                    for (const el of document.querySelectorAll("[id*=':situacao']")) {
                        const m = el.id.match(/:(\\d+):situacao$/);
                        if (!m) continue;
                        const tr = el.closest('tr');
                        const txt = tr ? (tr.textContent || '') : '';
                        const datas = txt.match(/\\d{2}\\/\\d{2}\\/\\d{4}/g) || [];
                        out.push({idx: parseInt(m[1], 10), datas: datas.slice(0, 2)});
                    }
                    return out;
                }""",
                prefixo,
            )
        except Exception as _e:
            _pas_tabela = []
            self.log(f"  ⚠ #80-DB leitura dos PAs da tabela: {str(_e)[:110]}")

        if _pas_tabela:
            def _pd(x):
                try:
                    return _dtf.strptime(x, "%d/%m/%Y")
                except Exception:
                    return None

            _linhas_pa = {r["idx"]: _pd(r["datas"][0]) for r in _pas_tabela
                          if r.get("datas")}
            self.log(
                f"  ℹ #80-DB PAs na tabela: "
                f"{ {k: (v.strftime('%d/%m/%Y') if v else '?') for k, v in sorted(_linhas_pa.items())} }"
            )
            _usadas: set[int] = set()
            for _i, _p in enumerate(ferias.periodos):
                _alvo = _pd(_p.periodo_aquisitivo_inicio)
                if not _alvo:
                    continue
                _cand = [(abs((v - _alvo).days), k) for k, v in _linhas_pa.items()
                         if v and k not in _usadas and abs((v - _alvo).days) <= 45]
                if _cand:
                    _cand.sort()
                    _mapa_linha[_i] = _cand[0][1]
                    _usadas.add(_cand[0][1])
            # #80-DE: mapeamento PARCIAL vale. Descartá-lo por inteiro fazia
            # cair no índice SEMPRE, porque o período PROPORCIONAL final nunca
            # tem linha (a aba só lista PAs completos — medido 60/60). Os que
            # casaram são editados pela linha certa; os que não casaram são
            # tratados abaixo, um a um.
            if not _mapa_linha:
                self.log(
                    f"  ⚠ #80-DB nenhum período casou com uma linha por PA "
                    f"({len(ferias.periodos)} declarados × {n_linhas} linhas) — "
                    f"caindo no índice"
                )
            elif len(_mapa_linha) < len(ferias.periodos):
                self.log(
                    f"  ℹ #80-DB {len(_mapa_linha)}/{len(ferias.periodos)} "
                    f"período(s) casaram por PA: {_mapa_linha}"
                )
            elif any(_mapa_linha[k] != k for k in _mapa_linha):
                self.log(f"  ✓ #80-DB linhas remapeadas por PA: {_mapa_linha}")

        # Editar cada período — linha por PA (#80-DB), índice como fallback
        _gozos_declarados: list = []  # #80-EL
        for i, p in enumerate(ferias.periodos):
            self.log(
                f"  → Período {i+1}: aquisitivo "
                f"{p.periodo_aquisitivo_inicio} → {p.periodo_aquisitivo_fim}"
            )
            # #80-DE: o PA PROPORCIONAL final (fim antes de completar o ano)
            # NÃO tem linha na aba — o PJE-Calc só lista períodos COMPLETOS
            # (60/60 no corpus) e trata o proporcional na ocorrência da verba
            # + campo "Prazo das Férias Proporcionais". Não é pendência.
            # Proporcional = o ano aquisitivo NÃO se completa até o
            # desligamento. Medir pelo SPAN declarado não serve: a IA emite
            # `periodo_aquisitivo_fim` do ano cheio (0000228-38 declarou
            # 05/05/2025→04/05/2026 com dispensa em 19/01/2026).
            _proporcional = False
            try:
                _ini_pa = _dtf.strptime(p.periodo_aquisitivo_inicio, "%d/%m/%Y")
                _dem_s = getattr(self.previa.parametros_calculo, "data_demissao", None)
                _dem_pa = _dtf.strptime(_dem_s, "%d/%m/%Y") if _dem_s else None
                if _dem_pa:
                    try:
                        _fim_ano = _ini_pa.replace(year=_ini_pa.year + 1)
                    except ValueError:
                        _fim_ano = _ini_pa.replace(month=2, day=28,
                                                   year=_ini_pa.year + 1)
                    _proporcional = (_fim_ano - _td_dias(1)) > _dem_pa
            except Exception:
                pass
            _sem_linha = (_mapa_linha and i not in _mapa_linha) or \
                         (not _mapa_linha and i >= n_linhas)
            if _sem_linha and _proporcional:
                self.log(
                    f"    ℹ período aquisitivo {p.periodo_aquisitivo_inicio}"
                    f"→{p.periodo_aquisitivo_fim} é PROPORCIONAL — sem linha na "
                    f"aba por definição (#80-DE); apurado na ocorrência da verba"
                )
                continue
            if _sem_linha:
                # ⚠ #80-CU: NUNCA silencioso. Se o período aquisitivo deferido
                # não tem linha, ele NÃO será informado ao PJE-Calc — que então
                # apura as férias do contrato inteiro. Era o que acontecia
                # sempre que a fase caía na navegação por URL (bean Seam sem
                # iniciar() → `#{lista}` vazia).
                self.log(
                    f"    🛑 #80-CU período aquisitivo {p.periodo_aquisitivo_inicio}"
                    f"→{p.periodo_aquisitivo_fim} SEM linha na tabela do PJE-Calc "
                    f"({len(ferias.periodos)} declarados × {n_linhas} linhas) — "
                    f"NÃO será informado; as férias vão apurar fora do deferido"
                )
                if not hasattr(self, "_pendencias_ferias"):
                    self._pendencias_ferias = []
                self._pendencias_ferias.append(
                    f"{p.periodo_aquisitivo_inicio}→{p.periodo_aquisitivo_fim}"
                )
                continue

            # Cascata de seletores para cada campo da linha (#80-DB: a linha é
            # a que TEM esse período aquisitivo, não a de mesmo índice)
            _lin = _mapa_linha.get(i, i)
            row_prefix_candidates = []
            if prefixo:
                # JSF dataTable padrão: prefixo:N:campo
                row_prefix_candidates.append(f"{prefixo}:{_lin}:")
            row_prefix_candidates.extend([
                f"dataTable:{_lin}:",
                f"listagem:{_lin}:",
                f"rowData:{_lin}:",
            ])

            def _try_field(suffixes_per_row, valor_callback, kind="preencher"):
                """Tenta cada combinação prefixo+sufixo até achar campo."""
                for rp in row_prefix_candidates:
                    for suf in suffixes_per_row:
                        full = rp + suf
                        loc = self._page.locator(f"[id$='{full}']")
                        if loc.count() > 0:
                            try:
                                valor_callback(full)
                                return True
                            except Exception:
                                continue
                return False

            # Situação (select ou radio) — select PRIMEIRO para evitar falso-positivo
            # com _marcar_radio(obrigatorio=False) que retorna silenciosamente em selects.
            try:
                _sit_ok = False
                for _rp in row_prefix_candidates:
                    for _suf in ("situacaoFerias", "situacao", "tipoSituacao"):
                        _full_sit = _rp + _suf
                        _loc_sit = self._page.locator(f"select[id$='{_full_sit}']")
                        if _loc_sit.count() > 0:
                            # #80-ES: cada troca dispara um A4J (`mudarSituacao`).
                            # Trocar o que já está certo só multiplica POSTs —
                            # 5 em 1s derrubaram a página (500 "row is
                            # unavailable"). Só troca se difere e ESPERA a
                            # resposta antes da próxima linha.
                            if str(_loc_sit.first.input_value()) == str(p.situacao):
                                self.log(f"  ✓ {_full_sit} já = {p.situacao}")
                            else:
                                try:
                                    with self._page.expect_response(
                                            lambda r: "ferias.jsf" in r.url
                                            and r.request.method == "POST", timeout=10000):
                                        self._selecionar(_full_sit, p.situacao, obrigatorio=False)
                                except FeriasPaginaMortaError:
                                    raise
                                except Exception:
                                    pass  # sem resposta em 10s: o networkidle abaixo cobre
                            _sit_ok = True
                            break
                        if self._page.locator(f"input[type='radio'][id*='{_full_sit}']").count() > 0:
                            self._marcar_radio(_full_sit, p.situacao, obrigatorio=False)
                            _sit_ok = True
                            break
                    if _sit_ok:
                        break
                if not _sit_ok:
                    self.log(f"    ⚠ situacao período {i+1}: campo não localizado")
            except Exception as e:
                self.log(f"    ⚠ situacao período {i+1}: {e}")

            self._aguardar_ajax(2000)
            # #80-ES: a página tinha linhas e não tem mais = "Erro Interno"
            # (o A4J devolveu 500). Não adianta seguir editando.
            if n_linhas > 0 and self._page.locator("select[id$=':situacao']").count() == 0:
                raise FeriasPaginaMortaError(
                    f"sem campos após a situação do período {i+1} — {self._page.url[-60:]}")

            # Dobra (checkbox)
            try:
                for rp in row_prefix_candidates:
                    cb = self._page.locator(f"input[type='checkbox'][id$='{rp}dobra']")
                    if cb.count() > 0:
                        if cb.first.is_checked() != p.dobra:
                            cb.first.click(force=True)
                        break
            except Exception as e:
                self.log(f"    ⚠ dobra período {i+1}: {e}")

            # Abono (checkbox + dias)
            try:
                for rp in row_prefix_candidates:
                    cb = self._page.locator(f"input[type='checkbox'][id$='{rp}abono']")
                    if cb.count() > 0:
                        if cb.first.is_checked() != p.abono:
                            cb.first.click(force=True)
                        if p.abono and p.dias_abono:
                            self._preencher(
                                f"{rp}diasAbono", str(p.dias_abono),
                                obrigatorio=False
                            )
                        break
            except Exception as e:
                self.log(f"    ⚠ abono período {i+1}: {e}")

            # #80-DG — situação NÃO-gozada tem de LIMPAR o gozo auto-gerado.
            #
            # O PJE-Calc pré-preenche o gozo de todo período que ele sugere como
            # GOZADAS (fim do concessivo − (prazo−1)). Quando a sentença diz que
            # aquele período é INDENIZADO, o bot troca a `situacao` — mas o gozo
            # ficava lá. A liquidação então BLOQUEIA com "Os períodos de gozo de
            # férias gravados nas ocorrências das verbas não podem divergir dos
            # registros de férias gozadas constantes da página Férias".
            #
            # Medido no 0000382-56 (10/09/2026), direto no H2:
            #     2019/2020 | G | 2021-07-20   ok
            #     2021/2022 | I | 2023-07-20   ⚠ indenizada COM gozo
            #     2020/2021, 2022/2023, 2023/2024 | I | null
            # A prévia não declara gozo nenhum: o 2023-07-20 é resíduo do
            # auto-preenchimento. Uma linha basta para travar o cálculo.
            _sit_alvo = str(getattr(p, "situacao", "") or "").upper()
            if _sit_alvo not in ("GOZADAS", "PARCIAL_GOZADAS", "GOZADAS_PARCIALMENTE"):
                for rp in row_prefix_candidates:
                    try:
                        _limpos = self._page.evaluate(
                            """(rp) => {
                                let n = 0;
                                for (const j of [1, 2, 3]) {
                                    for (const suf of ['dataInicialDoPeriodoDeGozo' + j,
                                                       'dataFinalDoPeriodoDeGozo' + j]) {
                                        for (const el of document.querySelectorAll(
                                                `input[id$='${rp}${suf}'], input[id$='${rp}${suf}InputDate']`)) {
                                            if (el.value) {
                                                el.value = '';
                                                el.dispatchEvent(new Event('input', {bubbles: true}));
                                                el.dispatchEvent(new Event('change', {bubbles: true}));
                                                n++;
                                            }
                                        }
                                    }
                                }
                                return n;
                            }""",
                            rp,
                        )
                    except Exception:
                        _limpos = 0
                    if _limpos:
                        self.log(
                            f"    ✓ #80-DG {_limpos} campo(s) de gozo limpos "
                            f"(período {i+1} é {_sit_alvo}, não gozado)"
                        )
                        self._aguardar_ajax(2000)
                        break

            # Gozos (até 3)
            for j, gozo in enumerate([p.gozo_1, p.gozo_2, p.gozo_3], start=1):
                if not (gozo and gozo.data_inicio):
                    continue
                for rp in row_prefix_candidates:
                    # #80-DG: o id REAL é `dataInicialDoPeriodoDeGozo{j}` — o
                    # o id antigo (`gozo`+`Inicio…`) não casava com nada, e o
                    # gozo declarado na prévia era descartado em silêncio.
                    _id_ini = f"{rp}dataInicialDoPeriodoDeGozo{j}InputDate"
                    _id_fim = f"{rp}dataFinalDoPeriodoDeGozo{j}InputDate"
                    inicio = self._page.locator(f"input[id$='{_id_ini}']")
                    if inicio.count() == 0:
                        _id_ini = f"{rp}dataInicialDoPeriodoDeGozo{j}"
                        _id_fim = f"{rp}dataFinalDoPeriodoDeGozo{j}"
                        inicio = self._page.locator(f"input[id$='{_id_ini}']")
                    if inicio.count() > 0:
                        try:
                            # #80-EL: escrita VERIFICADA (re-render A4J da
                            # linha anterior pode restaurar o gozo default).
                            _gozos_declarados.append(
                                (i + 1, j, _id_ini, _id_fim,
                                 gozo.data_inicio, gozo.data_fim))
                            self._escrever_gozo_verificado(
                                _id_ini, _id_fim, gozo.data_inicio,
                                gozo.data_fim, rotulo=f"período {i+1} gozo {j}")
                            if gozo.dobra:
                                cb_dobra = self._page.locator(
                                    f"input[type='checkbox']"
                                    f"[id$='{rp}dobraDoPeriodoDeGozo{j}']"
                                )
                                if cb_dobra.count() > 0 and not cb_dobra.first.is_checked():
                                    cb_dobra.first.click(force=True)
                        except Exception as e:
                            self.log(f"    ⚠ gozo {j} período {i+1}: {e}")
                        break

        # UM ÚNICO SAVE no final (manual oficial: "Clicar 'Salvar' após modificações")
        #
        # ⚠ #80-CV — NÃO usar a cascata flex AQUI. NÃO REVERTER.
        # `ferias.xhtml` tem DOIS botões e a cascata casava o errado:
        #   <a4j:commandButton value="Confirmar" actionListener="importarCSV()"
        #                      process="pnlFileUpload">      ← importa CSV
        #   <h:commandButton   value="Salvar"    actionListener="salvar"
        #        onclick="$('formulario:isSalvarFerias').value='true'; ...">
        # Medido no 0000977-55 (09/09/2026): o log dizia
        # `✓ click salvar (cascata flex via value: value:CONFIRMAR)` e a página
        # respondia `Erro. Campo obrigatório: Selecionar Arquivo CSV` — o save
        # das férias NUNCA acontecia, mesmo com a tabela populada e as
        # situações (GOZADAS/INDENIZADAS) já marcadas.
        # O `isSalvarFerias` é o flag que o bean lê p/ tratar como save de
        # férias; sem ele o actionListener não faz o que se espera.
        if n_linhas > 0:
            # #80-EL: save VERIFICADO, retry ×3, recusa → pendência (NÃO REVERTER).
            _ultimo_erro: list[str] = []
            _salvo = False
            for _tent in range(1, 4):
                for (_pi, _gj, _ii, _if, _di, _df) in _gozos_declarados:
                    self._escrever_gozo_verificado(
                        _ii, _if, _di, _df, rotulo=f"período {_pi} gozo {_gj}",
                        silencioso_se_ok=True)
                try:
                    clicou = self._page.evaluate(
                        """() => {
                            const flag = document.querySelector("[id$=':isSalvarFerias']");
                            if (flag) flag.value = 'true';
                            const btns = [...document.querySelectorAll(
                                'input[type=submit],input[type=button],button')];
                            const alvo = btns.find(b =>
                                ((b.value || b.textContent || '').trim().toUpperCase() === 'SALVAR')
                                && b.offsetParent !== null);
                            if (!alvo) return false;
                            alvo.click();
                            return true;
                        }"""
                    )
                except Exception as e:
                    self.log(f"  ⚠ save Férias (tentativa {_tent}/3): {e}")
                    clicou = False
                if not clicou:
                    self.log("  🛑 #80-CV botão 'Salvar' das Férias não encontrado — "
                             "os períodos aquisitivos NÃO serão persistidos")
                    _ultimo_erro = ["botão Salvar não encontrado"]
                    break
                self._aguardar_ajax(10000)
                sucesso = self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False)
                _ultimo_erro = self._mensagens_recusa_ferias()
                if sucesso and not _ultimo_erro:
                    self.log("  ✓ Férias salvas")
                    _salvo = True
                    break
                self._diagnostico_pagina(contexto=f"pós-save Férias (tentativa {_tent}/3)")
                self.log(f"  ⚠ #80-EL save das Férias RECUSADO (tentativa {_tent}/3): "
                         f"{'; '.join(_ultimo_erro) or 'sem mensagem de sucesso'}")
                self._aguardar_servidor_ocioso()
            if not _salvo:
                _motivo = "; ".join(_ultimo_erro) or "sem mensagem de sucesso"
                self.log(f"  🛑 #80-EL aba Férias NÃO salva após 3 tentativas — "
                         f"situações/gozos da prévia NÃO chegaram ao PJE-Calc "
                         f"(a aba fica com a sugestão default): {_motivo}")
                if not hasattr(self, "_pendencias_ferias_save"):
                    self._pendencias_ferias_save = []
                self._pendencias_ferias_save.append(_motivo)
        else:
            self.log("  ℹ Sem linhas de férias para salvar (página vazia)")

        self.log("Fase 2b concluída")

    # ── #80-DO — FGTS: página CONFIRMADA pelo DOM real + releitura do bean ──
    #
    # Sessão b3d85551 (0001156-86, 15/09/2026): o clique no sidebar FGTS caiu em
    # principal.jsf (conversa morta pós-Fase 4); o recovery reabriu o cálculo
    # via Recentes (calculo.jsf) e clicou `li_calculo_fgts` por JS, mas a
    # navegação NÃO aconteceu — e o diagnóstico só CONTAVA radios+checkboxes:
    #   "[DIAG-fgts-retry] radios+checkboxes pós-click-menu: 24"
    # Os 24 eram os de calculo.xhtml (23 selectOneRadio/selectBooleanCheckbox:
    # prescricaoFgts, projetaAvisoIndenizado, sabadoDiaUtil…), não os de
    # fgts.xhtml. Todos os campos do FGTS "não encontrado — pulando" e o
    # "✓ click salvar / Operação realizada com sucesso" foi o SAVE DE DADOS DO
    # CÁLCULO. O PJC saiu com destinoDoFgts=PAGAR e multa=false embora a prévia
    # tivesse multa.ativa=true (sentença condena FGTS + 40%), e o log disse
    # "Fase 8 concluída".
    #
    # Fix (NÃO REVERTER):
    #  1. `_abrir_pagina_fgts`: gate #80-H + clique no sidebar + confirmação
    #     pelo DOM REAL (url fgts.jsf E radios `tipoDeVerba` E checkbox
    #     `multa` — ids de fgts.xhtml); diag dumpa os ids reais quando erra.
    #  2. retry ×3 com `_fechar_e_reabrir_calculo` (conversa nova) — sem URL
    #     direta (fgts.jsf por URL não inicializa o bean, CLAUDE.md).
    #  3. NUNCA clicar Salvar sem a página confirmada — gravaria OUTRA página.
    #  4. releitura do bean pós-save (#80-BK): reabrir a página por clique e
    #     comparar destino/compor/multa/percentual/incidência/467/LC110 com a
    #     prévia; divergência → nova tentativa; no fim, pendência explícita
    #     (`fgts_nao_aplicado`) + guarda pós-PJC (`fgts_divergente`).
    #
    # Protegido por `test_inv155` / `test_inv156`.

    _FGTS_SEL_TIPO_VERBA = "input[type='radio'][id*=':tipoDeVerba']"

    def _abrir_pagina_fgts(self, tentativa: int = 1) -> bool:
        """#80-DO: abre fgts.jsf por CLIQUE no sidebar (Seam init) e CONFIRMA
        pelo DOM real. Retorna False (com dump dos ids reais) se a página
        aberta não for o FGTS."""
        self._aguardar_servidor_ocioso(contexto=f"#80-DO pré-FGTS t{tentativa}")
        if not self._navegar_menu_via_click("li_calculo_fgts"):
            self.log("  ⚠ #80-DO li_calculo_fgts ausente no sidebar (página sem menu do cálculo)")
        self._aguardar_ajax(8000)
        try:
            self._page.wait_for_selector(self._FGTS_SEL_TIPO_VERBA, state="attached", timeout=15000)
        except Exception:
            pass
        try:
            diag = self._page.evaluate(
                """() => {
                    const body = document.body?.textContent || '';
                    const campos = [...document.querySelectorAll('input[type=radio],input[type=checkbox],select')]
                        .map(el => (el.id || el.name || '').replace(/^formulario:/, '').replace(/:\\d+$/, ''))
                        .filter(Boolean);
                    return {
                        url: location.href.slice(-70),
                        tem_500: body.includes('HTTP Status 500') || body.includes('NullPointerException')
                                 || body.includes('Erro Interno no Servidor'),
                        tem_form: !!document.getElementById('formulario'),
                        n_tipo_verba: document.querySelectorAll("input[type=radio][id*=':tipoDeVerba']").length,
                        n_multa: document.querySelectorAll("input[type=checkbox][id$=':multa']").length,
                        campos: [...new Set(campos)].slice(0, 40),
                    };
                }"""
            ) or {}
        except Exception as _e:
            self.log(f"  ⚠ #80-DO diag FGTS falhou: {str(_e)[:120]}")
            return False
        ok = (
            "fgts.jsf" in str(diag.get("url", ""))
            and int(diag.get("n_tipo_verba") or 0) > 0
            and int(diag.get("n_multa") or 0) > 0
            and not diag.get("tem_500")
        )
        self.log(
            f"  [DIAG-fgts] t{tentativa} url=...{diag.get('url')} tem_form={diag.get('tem_form')} "
            f"tem_500={diag.get('tem_500')} radios tipoDeVerba={diag.get('n_tipo_verba')} "
            f"checkbox multa={diag.get('n_multa')} → {'OK' if ok else 'PÁGINA ERRADA'}"
        )
        if not ok:
            self.log(f"  [DIAG-fgts-ids] campos reais da página aberta: {diag.get('campos')}")
        return ok

    def _ler_estado_fgts(self) -> dict:
        """#80-DO: estado dos campos do FGTS como o bean os renderizou
        (ground truth pós-save). Cada entrada: {valor, disabled}."""
        try:
            return self._page.evaluate(
                """() => {
                    const radio = (suf) => {
                        const r = [...document.querySelectorAll("input[type=radio][id*=':" + suf + "']")];
                        const c = r.find(x => x.checked);
                        return {valor: c ? c.value : null, disabled: r.length ? r.every(x => x.disabled) : null, n: r.length};
                    };
                    const cb = (suf) => {
                        const c = document.querySelector("input[type=checkbox][id$=':" + suf + "']");
                        return c ? {valor: c.checked, disabled: c.disabled} : {valor: null, disabled: null};
                    };
                    const sel = (suf) => {
                        const s = document.querySelector("select[id$=':" + suf + "']");
                        return s ? {valor: s.value, disabled: s.disabled} : {valor: null, disabled: null};
                    };
                    return {
                        tipoDeVerba: radio('tipoDeVerba'),
                        comporPrincipal: radio('comporPrincipal'),
                        multa: cb('multa'),
                        tipoDoValorDaMulta: radio('tipoDoValorDaMulta'),
                        multaDoFgts: radio('multaDoFgts'),
                        incidenciaDoFgts: sel('incidenciaDoFgts'),
                        multaDoArtigo467: cb('multaDoArtigo467'),
                        multa10: cb('multa10'),
                        excluirAvisoDaMulta: cb('excluirAvisoDaMulta'),
                    };
                }"""
            ) or {}
        except Exception:
            return {}

    def _fgts_esperado(self) -> dict:
        """#80-DO: o que a prévia manda gravar no FGTS, por id do DOM
        (fgts.xhtml). Campos da multa só entram com `multa.ativa`; percentual e
        incidência só com valor CALCULADA (gridMultaCalculada)."""
        f = self.previa.fgts

        def _v(x):
            if x is None:
                return None
            return x.value if hasattr(x, "value") else str(x)

        esp = {
            "tipoDeVerba": _v(f.tipo_verba),
            "comporPrincipal": _v(f.compor_principal),
            "multa": bool(f.multa.ativa),
            "multaDoArtigo467": bool(getattr(f, "multa_artigo_467", False)),
            "multa10": bool(getattr(f, "multa_10_lc110", False)),
        }
        if f.multa.ativa:
            esp["tipoDoValorDaMulta"] = _v(f.multa.tipo_valor)
            if str(_v(f.multa.tipo_valor) or "").upper() == "CALCULADA":
                esp["multaDoFgts"] = _v(f.multa.percentual)
                esp["incidenciaDoFgts"] = _v(f.incidencia)
            esp["excluirAvisoDaMulta"] = bool(getattr(f.multa, "excluir_aviso_da_multa", False))
        return {k: v for k, v in esp.items() if v is not None}

    @staticmethod
    def _divergencias_fgts(estado: dict, esperado: dict) -> list[str]:
        """#80-DO: compara a releitura do bean com a prévia. Marca campo
        DESABILITADO (deveCobrarMulta=false etc.) para o chamador não repetir
        à toa."""
        out: list[str] = []
        for campo, esp in esperado.items():
            st = (estado or {}).get(campo) or {}
            atual = st.get("valor")
            if atual is None:
                out.append(f"{campo}: campo ausente/sem valor no bean (prévia={esp})")
                continue
            if isinstance(esp, bool):
                iguais = bool(atual) == esp
            else:
                iguais = str(atual).strip().upper() == str(esp).strip().upper()
            if not iguais:
                suf = " [campo DESABILITADO pelo PJE-Calc]" if st.get("disabled") else ""
                out.append(f"{campo}: bean={atual} ≠ prévia={esp}{suf}")
        return out

    def _registrar_pendencia_fgts(self, motivos: list[str]) -> None:
        """#80-DO: acumula a falha do FGTS p/ o relatório final — nunca
        silenciosa."""
        if not hasattr(self, "_pendencias_fgts"):
            self._pendencias_fgts = []
        self._pendencias_fgts.extend(motivos)

    def fase_fgts(self) -> None:
        self.log("Fase 8 — FGTS")
        # #80-DO (ver bloco de comentário acima de `_abrir_pagina_fgts`): a
        # página é CONFIRMADA pelo DOM real antes de qualquer preenchimento;
        # retry ×3 com Fechar+Reabrir; releitura do bean pós-save; falha vira
        # pendência explícita — nunca "Fase 8 concluída" por cima de outra página.
        esperado = self._fgts_esperado()
        confirmado = False
        divergencias: list[str] = []
        for _t80dl in range(1, 4):
            if _t80dl > 1:
                self.log(f"  → #80-DO tentativa {_t80dl}/3 — Fechar+Reabrir + clique no menu FGTS")
                if not self._fechar_e_reabrir_calculo(contexto=f"#80-DO FGTS t{_t80dl}"):
                    self.log("  ⚠ #80-DO Fechar+Reabrir falhou — próxima tentativa")
                    continue
            if not self._abrir_pagina_fgts(_t80dl):
                self.log(
                    "  ⚠ #80-DO página FGTS NÃO carregou — NADA será salvo nesta "
                    "tentativa (Salvar aqui gravaria OUTRA página)"
                )
                continue

            f = self.previa.fgts
            # Cada campo é tolerante (não aborta a fase se faltar um)
            def _safe(callback, msg):
                try:
                    callback()
                except Exception as e:
                    self.log(f"  ⚠ FGTS {msg}: {e}")

            _safe(lambda: self._marcar_radio("tipoDeVerba", f.tipo_verba), "tipoDeVerba")
            # Princípio CLAUDE.md: fidelidade ao JSON. Bot NÃO sobrescreve. Se IA gerou
            # comporPrincipal=NAO, segue NAO. Eventuais erros de extração são tratados
            # no prompt da IA (extraction_v2.py), não no bot.
            _safe(lambda: self._marcar_radio("comporPrincipal", f.compor_principal.value if hasattr(f.compor_principal, 'value') else str(f.compor_principal)), "comporPrincipal")
            _safe(lambda: self._marcar_checkbox("multa", f.multa.ativa), "multa")
            if f.multa.ativa:
                # #80-DO: o checkbox `multa` tem a4j:support onchange que re-renderiza
                # tipoDoValorDaMulta/gridMultaCalculada (fgts.xhtml) — os radios
                # nascem DISABLED e só habilitam após o round-trip. Sem esperar,
                # o click cai num radio disabled e o bean fica com o default.
                self._aguardar_ajax(6000)
                try:
                    self._page.wait_for_function(
                        """() => { const r = document.querySelector("input[type=radio][id*=':tipoDoValorDaMulta']");
                                   return !!r && !r.disabled; }""",
                        timeout=8000,
                    )
                except Exception:
                    self.log("  ⚠ #80-DO radios da multa não habilitaram após marcar 'multa' (deveCobrarMulta=false?)")
                _safe(lambda: self._marcar_radio("tipoDoValorDaMulta", f.multa.tipo_valor), "tipoDoValorDaMulta")
                self._aguardar_ajax(4000)  # reRender gridMultaCalculada/gridMultaInformada
                _safe(lambda: self._marcar_radio("multaDoFgts", f.multa.percentual), "multaDoFgts")
                # o select `incidenciaDoFgts` só existe habilitado com multa
                # marcada (disabled="#{... or not registro.multa}") — fora disso o
                # select_option esperaria actionability à toa.
                _safe(lambda: self._selecionar("incidenciaDoFgts", f.incidencia), "incidenciaDoFgts")
                # #80-EH (0000448-36): "Excluir aviso prévio da multa" é campo real da
                # prévia (`multa.excluir_aviso_da_multa`) e o bot nunca o tocava — o
                # PJC saía com o default true mesmo com a prévia em false (a multa de
                # 40% deixava de incidir sobre o FGTS do aviso). O checkbox re-renderiza
                # após o onchange de incidenciaDoFgts (fgts.xhtml:94/115).
                self._aguardar_ajax(3000)
                _safe(lambda: self._marcar_checkbox("excluirAvisoDaMulta",
                                                    bool(getattr(f.multa, "excluir_aviso_da_multa", False))),
                      "excluirAvisoDaMulta")
            _safe(lambda: self._marcar_checkbox("multaDoArtigo467", f.multa_artigo_467), "multaDoArtigo467")
            _safe(lambda: self._marcar_checkbox("multa10", f.multa_10_lc110), "multa10")

            # Seção "Saldo e/ou Saque" — saldo FGTS já depositado a ser deduzido.
            # Documentado pelo usuário 12/05/2026: NÃO é uma verba Expresso, mas
            # sim um campo da própria página FGTS. Para cada saldo:
            #   1. Preencher data + valor
            #   2. Clicar botão "+" (adicionar) — adiciona à tabela
            #   3. Marcar checkbox "Deduzir do FGTS"
            # #80-BM (0001972-05, 18/07/2026) — NÃO REVERTER: IDs REAIS da seção
            # "Saldo e/ou Saque" (fgts.xhtml:209-247), substituindo os chutes
            # antigos (dataSaldoFGTS/valorSaldoFGTS/heurística de "+") que NUNCA
            # bateram com o DOM:
            #   - Data:  rich:calendar id="competencia" → input `competenciaInputDate`
            #   - Valor: h:inputText id="valor"
            #   - Adicionar: a4j:commandLink id="cmdIncluir" (botaoAddItem)
            #   - Checkbox `deduzirDoFGTS` (CASE exato) nasce DISABLED enquanto
            #     listaDeOperacoes está vazia — a operação PRECISA entrar ANTES.
            # Ground truth: rich:dataTable id="listagem" (painelListaOperacoes).
            saldos = getattr(f, "saldos_a_deduzir", None) or []
            for idx, saldo in enumerate(saldos):
                try:
                    self.log(f"  → #80-BM Saldo FGTS a deduzir [{idx+1}/{len(saldos)}]: {saldo.data} = {saldo.valor_brl}")
                    ok_op = False
                    for _t in range(1, 3):
                        self._preencher("competenciaInputDate", saldo.data, obrigatorio=False)
                        self._preencher("valor", _fmt_br(saldo.valor_brl), obrigatorio=False)
                        try:
                            self._page.locator("a[id$=':cmdIncluir']").first.click(force=True)
                        except Exception:
                            self._page.evaluate(
                                """() => { const a = document.querySelector("a[id$=':cmdIncluir']"); if (a) a.click(); }"""
                            )
                        self._aguardar_ajax(6000)
                        self._page.wait_for_timeout(800)
                        ok_op = bool(self._page.evaluate(
                            """(dt) => {
                                const tb = document.querySelector("table[id$=':listagem']");
                                return !!(tb && tb.textContent.includes(dt));
                            }""",
                            saldo.data,
                        ))
                        if ok_op:
                            self.log("    ✓ #80-BM operação de saldo CONFIRMADA na listagem")
                            break
                        self.log(f"    ⚠ #80-BM operação não apareceu na listagem (tentativa {_t}/2)")
                    if not ok_op:
                        self.log(
                            "    🛑 #80-BM saldo FGTS NÃO adicionado — a dedução "
                            "precisará ser lançada MANUALMENTE na seção FGTS do PJE-Calc"
                        )
                except Exception as e:
                    self.log(f"    ⚠ Falha ao adicionar saldo FGTS: {e}")

            # Marcar checkbox "Deduzir do FGTS" — APÓS a(s) operação(ões), pois o
            # checkbox fica disabled com a lista vazia. Verificação pós-AJAX.
            # A prévia manda nos DOIS sentidos: saldo lançado só para compor a
            # base da multa ("Devido (+) Saldo" — multa de 40% sobre os depósitos
            # já feitos) NÃO é deduzido do FGTS devido. O normalizer garante
            # deduzir_do_fgts=true quando o saldo não teria outro efeito.
            if saldos and not getattr(f, "deduzir_do_fgts", False):
                _safe(lambda: self._marcar_checkbox("deduzirDoFGTS", False), "deduzirDoFGTS")
                self._aguardar_ajax(3000)
                self.log("  ℹ 'Deduzir do FGTS' desmarcado — a prévia lança o saldo sem dedução")
            if getattr(f, "deduzir_do_fgts", False):
                marcado = False
                for cb_suf in ("deduzirDoFGTS", "deduzirDoFgts", "deduzirFGTS"):
                    try:
                        if self._page.locator(f"input[type='checkbox'][id$=':{cb_suf}']").count() == 0:
                            continue
                        try:
                            self._page.wait_for_function(
                                """(suf) => { const cb = [...document.querySelectorAll("input[type=checkbox]")]
                                    .find(c => (c.id||'').endsWith(suf)); return cb && !cb.disabled; }""",
                                arg=cb_suf, timeout=8000,
                            )
                        except Exception:
                            pass
                        self._marcar_checkbox(cb_suf, True)
                        self._aguardar_ajax(3000)
                        marcado = bool(self._page.evaluate(
                            """(suf) => { const cb = [...document.querySelectorAll("input[type=checkbox]")]
                                .find(c => (c.id||'').endsWith(suf)); return !!(cb && cb.checked); }""",
                            cb_suf,
                        ))
                        break
                    except Exception:
                        continue
                self.log(f"  {'✓' if marcado else '🛑'} #80-BM 'Deduzir do FGTS' marcado (confirmado={marcado})")

            _safe(lambda: self._clicar("salvar"), "salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)

            # #80-DO / #80-BK: confirmar pelo RE-RENDER do bean — reabrir a
            # página por clique (gate + Seam init) e reler os campos.
            if not self._abrir_pagina_fgts(_t80dl):
                divergencias = ["página FGTS não recarregou para a releitura do bean pós-save"]
                self.log(f"  ⚠ #80-DO {divergencias[0]}")
                continue
            estado = self._ler_estado_fgts()
            divergencias = self._divergencias_fgts(estado, esperado)
            if not divergencias:
                confirmado = True
                _resumo = ", ".join(f"{k}={v}" for k, v in esperado.items())
                self.log(f"  ✓ #80-DO FGTS CONFIRMADO por releitura do bean: {_resumo}")
                break
            self.log("  ⚠ #80-DO releitura do bean DIVERGE da prévia:")
            for _d in divergencias:
                self.log(f"      • {_d}")
            if divergencias and all("DESABILITADO" in _d for _d in divergencias):
                self.log(
                    "  ℹ #80-DO a divergência está em campo que o PJE-Calc mantém "
                    "desabilitado neste cálculo — repetir não muda; registrando pendência"
                )
                break

        if confirmado:
            self.log("Fase 8 concluída")
        else:
            _motivos = divergencias or ["página FGTS não carregou em 3 tentativas — nada foi salvo"]
            self._registrar_pendencia_fgts(_motivos)
            self.log(
                "🛑 Fase 8 concluída COM PENDÊNCIA — FGTS NÃO aplicado conforme a prévia "
                "(destino/multa/incidência): " + "; ".join(_motivos)
            )

    def fase_contribuicao_social(self) -> None:
        # #80-CE (0000408-54, 28/07/2026): a Fase 9 morria de primeira com
        # "Execution context was destroyed" (evaluate correndo contra navegação
        # Seam em voo — classe do FIX #71) e NÃO tinha retry: a CS inteira era
        # pulada (parâmetros da prévia não aplicados + risco do RN02 na
        # liquidação, pois a página nem é visitada/salva). Retry ×3 com
        # estabilização entre tentativas (mesmo padrão da Fase 11).
        for _tent_cs in range(1, 4):
            try:
                self._fase_contribuicao_social_impl()
                return
            except Exception as _e_cs:
                self.log(f"  ⚠ Fase 9 CS (tentativa {_tent_cs}/3): {str(_e_cs)[:140]}")
                try:
                    self._page.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:
                    pass
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(2500)
        self.log("  🛑 Fase 9 CS falhou após 3 tentativas — CS ficará com defaults do PJE-Calc")

    def _fase_contribuicao_social_impl(self) -> None:
        self.log("Fase 9 — Contribuição Social")
        # Mesmo se o JSON omitir CS, devemos VISITAR + SALVAR a página CS
        # para que o PJE-Calc gere `inssSobreSalariosDevidos.ocorrencias`.
        # Sem essas ocorrências, a regra Drools RN02 dispara erro:
        # "Histórico Salarial X não possui valor cadastrado para todas as
        # ocorrências da Contribuição Social sobre Salários Devidos".
        # Política revisada 19/05/2026.
        somente_visitar = self.previa.contribuicao_social is None
        if somente_visitar:
            self.log("  ℹ CS omitida no JSON — apenas visitar+salvar p/ gerar ocorrências (defaults PJE-Calc)")
        # Click sidebar (Seam init) — URL direta não dispara @PostConstruct do bean
        if not self._navegar_menu_via_click("li_calculo_inss"):
            self._navegar_menu("li_calculo_inss")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1000)
        # Render guard (mesma lógica do FGTS: frame vazia = bean não inicializado)
        _n_cs = self._page.evaluate(
            """() => document.querySelectorAll('input[type=radio],input[type=checkbox]').length"""
        )
        self.log(f"  [DIAG-cs] radios+checkboxes={_n_cs}")
        if _n_cs == 0:
            self.log("  ⚠ Fase 9 CS: bean ausente — tentando reabrir + click menu (Seam init)")
            try:
                if self._reabrir_calculo_via_recentes():
                    clicou = self._page.evaluate("""() => {
                        const li = document.getElementById('li_calculo_inss');
                        if (li) { const a = li.querySelector('a'); if (a) { a.click(); return true; } }
                        return false;
                    }""")
                    if clicou:
                        self._aguardar_ajax(8000)
                        self._capturar_conversation_id()
                    _n_cs_retry = self._page.evaluate(
                        """() => document.querySelectorAll('input[type=radio],input[type=checkbox]').length"""
                    )
                    self.log(f"  [DIAG-cs-retry] radios+checkboxes pós-click-menu: {_n_cs_retry}")
                    if _n_cs_retry == 0:
                        self.log("  ⚠ Fase 9 CS: ainda sem campos — pulando")
                        return
                else:
                    self.log("  ⚠ Reabertura falhou — pulando CS")
                    return
            except Exception as e:
                self.log(f"  ⚠ Falha reabrir para CS: {e} — pulando")
                return
        cs = self.previa.contribuicao_social
        if not somente_visitar:
            self._marcar_checkbox("apurarInssSeguradoDevido", cs.apurar_segurado_devido)
            self._marcar_checkbox("cobrarDoReclamanteDevido", cs.cobrar_do_reclamante_devido)
            self._marcar_checkbox("apurarSalariosPagos", cs.apurar_salarios_pagos)
            self._marcar_radio("aliquotaEmpregado", cs.aliquota_segurado)
            self._marcar_radio("aliquotaEmpregador", cs.aliquota_empregador)
            if cs.aliquota_empregador == "FIXA":
                self._preencher("aliquotaEmpresaFixa", str(cs.aliquota_empresa_fixa_pct or 20), obrigatorio=False)
                self._preencher("aliquotaRatFixa", str(cs.aliquota_rat_fixa_pct or 1), obrigatorio=False)
                self._preencher("aliquotaTerceirosFixa", str(cs.aliquota_terceiros_fixa_pct or 5.8), obrigatorio=False)
        else:
            # Mesmo em modo "somente visitar", precisamos marcar
            # apurarInssSeguradoDevido=true para que o save gere as
            # ocorrências OcorrenciaDeInssSobreSalariosDevidos. Sem isso,
            # o set fica vazio e a regra Drools RN02 dispara.
            self._marcar_checkbox("apurarInssSeguradoDevido", True)
            self._aguardar_ajax(2000)
        try:
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
            self.log("  ✓ CS página salva (ocorrências de inssSobreSalariosDevidos geradas)")
        except Exception as e:
            self.log(f"  ⚠ save CS falhou: {e}")
        # Atividade econômica e períodos do Simples (tela Ocorrências > Regerar)
        if self._aplicar_empregador_cs() and not somente_visitar:
            if not self._navegar_menu_via_click("li_calculo_inss"):
                self._navegar_menu("li_calculo_inss")
            self._aguardar_ajax(8000)
        # Quando somente_visitar=True, retornar aqui (não há sub-páginas a explorar)
        if somente_visitar:
            return

        # Sub-página parametrizar-inss para vinculação histórico→CS
        if cs.apurar_segurado_devido or cs.apurar_salarios_pagos:
            try:
                self._clicar("ocorrencias")
                self._aguardar_ajax(8000)
                self._clicar("recuperarDevidos")
                self._aguardar_ajax(5000)
                self._clicar("copiarDevidos")
                self._aguardar_ajax(5000)

                # Modo manual_por_periodo: aplicar Lote por intervalo
                if (getattr(cs, "vinculacao_historicos_devidos", None) is not None
                        and cs.vinculacao_historicos_devidos.modo == "manual_por_periodo"):
                    for intv in cs.vinculacao_historicos_devidos.intervalos:
                        try:
                            self._preencher("dataInicialInputDate", intv.competencia_inicial)
                            self._preencher("dataFinalInputDate", intv.competencia_final)
                            self._preencher("salariosPago", _fmt_br(intv.valor_base_brl))
                            self._clicar("aplicar")
                            self._aguardar_ajax()
                        except Exception as e:
                            self.log(f"  ⚠ intervalo CS {intv.competencia_inicial}: {e}")

                try:
                    self._clicar("salvar")
                    self._aguardar_ajax(8000)
                    self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
                except Exception as e:
                    self.log(f"  ⚠ save ocorrências CS: {e}")
            except Exception as e:
                self.log(f"  ⚠ Sub-página Ocorrências CS indisponível: {e}")
        else:
            self.log("  ⏭ CS sem apuração — pulando ocorrências")
        self.log("Fase 9 concluída")

    def _aplicar_empregador_cs(self) -> bool:
        """Aplica `previa.empregador_cs` em Contribuição Social > Ocorrências >
        Regerar: "Atividade Econômica" (Alíquota do Empregador = Por Atividade
        Econômica; o PJE-Calc deriva Empresa e SAT da sua tabela) e "Períodos em
        que o RECLAMADO optava pelo SIMPLES". Parte da página inss.jsf já salva.

        DOM confirmado em 06/12/2026 (regerar-inss.xhtml): radio
        `aliquotaEmpregador:0`, textarea `atividadesEconomicas` + suggestionbox
        `suggestionautoCompleteAtividades:suggest` (a escolha grava o id no
        hidden `codigoAtividade`), calendários `dataInicioSimples` /
        `dataTerminoSimples` (MM/AAAA) + `cmdIncluirPeriodoSimples`, tabela
        `listagem`, botão `confirmarGeracao`. Cada passo é relido no DOM.

        Devolve True se navegou para a sub-página (o chamador volta à inss.jsf).
        """
        emp = getattr(self.previa, "empregador_cs", None)
        atividade = (getattr(emp, "atividade_economica", None) or "").strip() if emp else ""
        periodos = list(getattr(emp, "periodos_simples", None) or []) if emp else []
        if not atividade and not periodos:
            return False
        pg, falhas = self._page, []
        self.log(f"  → Empregador (CS): atividade={atividade or '—'} | períodos do Simples={len(periodos)}")
        try:
            self._aguardar_servidor_ocioso("CS empregador")
            pg.locator("[id$=':ocorrencias']").first.click()
            pg.wait_for_selector("[id='formulario:regerar']", timeout=20000)
            self._aguardar_ajax(8000)
            pg.locator("[id='formulario:regerar']").first.click()
            pg.wait_for_selector("[id='formulario:confirmarGeracao']", timeout=20000)
            self._aguardar_ajax(8000)

            if atividade:
                pg.locator("[id='formulario:aliquotaEmpregador:0']").check()
                pg.wait_for_selector("[id='formulario:atividadesEconomicas']", state="visible", timeout=15000)
                self._aguardar_ajax(6000)
                campo = pg.locator("[id='formulario:atividadesEconomicas']")
                campo.click()
                campo.fill("")
                campo.press_sequentially(atividade, delay=30)
                linhas = pg.locator("[id='formulario:suggestionautoCompleteAtividades:suggest'] tr.richfaces_suggestionEntry")
                try:
                    linhas.first.wait_for(state="visible", timeout=10000)
                except Exception:
                    pass
                alvo = None
                for k in range(linhas.count()):
                    if self._norm_ascii(linhas.nth(k).inner_text()) == self._norm_ascii(atividade):
                        alvo = linhas.nth(k)
                        break
                if alvo is None:
                    falhas.append(f"atividade '{atividade}' não está na lista do PJE-Calc")
                else:
                    alvo.click()
                    self._aguardar_ajax(6000)
                    cod = pg.evaluate("() => (document.getElementById('formulario:codigoAtividade') || {}).value || ''")
                    if cod:
                        self.log(f"    ✓ Atividade Econômica = {atividade} (id {cod})")
                    else:
                        falhas.append("atividade escolhida não fixou (codigoAtividade vazio)")

            def _periodos_na_tela():
                return pg.evaluate("""() => { const t = document.getElementById('formulario:listagem');
                    return t ? [...t.querySelectorAll('tbody tr')].map(r => [...r.querySelectorAll('td')]
                        .map(d => d.textContent.trim()).filter(x => /^\\d{2}\\/\\d{4}$/.test(x))).filter(r => r.length === 2) : []; }""")

            for per in periodos:
                ini, fim = per.inicio, per.fim
                if [ini, fim] in _periodos_na_tela():
                    self.log(f"    ✓ Período do Simples {ini}–{fim} já lançado")
                    continue
                for cid, valor in (("dataInicioSimplesInputDate", ini), ("dataTerminoSimplesInputDate", fim)):
                    c = pg.locator(f"[id='formulario:{cid}']")
                    c.click()
                    c.fill("")
                    c.press_sequentially(valor, delay=50)
                    c.press("Tab")
                    pg.wait_for_timeout(400)
                pg.locator("[id='formulario:cmdIncluirPeriodoSimples']").click()
                self._aguardar_ajax(8000)
                pg.wait_for_timeout(800)
                if [ini, fim] in _periodos_na_tela():
                    self.log(f"    ✓ Período do Simples {ini}–{fim} incluído")
                else:
                    falhas.append(f"período do Simples {ini}–{fim} não entrou na tabela")

            if falhas:
                pg.locator("[id='formulario:cancelarGeracao']").first.click()
                self._aguardar_ajax(8000)
            else:
                pg.locator("[id='formulario:confirmarGeracao']").first.click()
                pg.wait_for_selector("[id='formulario:regerar']", timeout=60000)
                self._aguardar_ajax(15000)
                self._clicar("salvar")
                self._aguardar_ajax(10000)
                if self._aguardar_operacao_sucesso(timeout_ms=15000, bloqueante=False):
                    self.log("  ✓ Empregador (CS) aplicado e ocorrências salvas")
                else:
                    falhas.append("save das ocorrências sem mensagem de sucesso")
        except Exception as e:
            falhas.append(f"{type(e).__name__}: {str(e)[:140]}")
        if falhas:
            self.log("  🛑 Empregador (CS) NÃO aplicado — " + "; ".join(falhas)
                     + " — a contribuição do empregador fica com o padrão do PJE-Calc (conferir manualmente)")
        return True

    def fase_imposto_de_renda(self) -> None:
        self.log("Fase 10 — IRPF")
        # SKIP por ausência: idem CS (Fase 9). Quando o JSON omitir
        # imposto_de_renda, os defaults nativos do PJE-Calc valem
        # (apurar=Sim, tributação separada RRA, deduções padrão).
        if self.previa.imposto_de_renda is None:
            self.log("  ⏭ IRPF omitido no JSON — usando defaults do PJE-Calc")
            return
        # Click sidebar (Seam init) — URL direta não dispara @PostConstruct do bean
        if not self._navegar_menu_via_click("li_calculo_irpf"):
            self._navegar_menu("li_calculo_irpf")
        self._aguardar_ajax(8000)
        self._page.wait_for_timeout(1000)
        _n_ir = self._page.evaluate(
            """() => document.querySelectorAll('input[type=radio],input[type=checkbox]').length"""
        )
        self.log(f"  [DIAG-irpf] radios+checkboxes={_n_ir}")
        if _n_ir == 0:
            self.log("  ⚠ Fase 10 IRPF: bean ausente — tentando reabrir + click menu (Seam init)")
            try:
                if self._reabrir_calculo_via_recentes():
                    clicou = self._page.evaluate("""() => {
                        const li = document.getElementById('li_calculo_irpf');
                        if (li) { const a = li.querySelector('a'); if (a) { a.click(); return true; } }
                        return false;
                    }""")
                    if clicou:
                        self._aguardar_ajax(8000)
                        self._capturar_conversation_id()
                    _n_ir_retry = self._page.evaluate(
                        """() => document.querySelectorAll('input[type=radio],input[type=checkbox]').length"""
                    )
                    self.log(f"  [DIAG-irpf-retry] radios+checkboxes pós-click-menu: {_n_ir_retry}")
                    if _n_ir_retry == 0:
                        self.log("  ⚠ Fase 10 IRPF: ainda sem campos — pulando")
                        return
                else:
                    self.log("  ⚠ Reabertura falhou — pulando IRPF")
                    return
            except Exception as e:
                self.log(f"  ⚠ Falha reabrir para IRPF: {e} — pulando")
                return
        ir = self.previa.imposto_de_renda
        self._marcar_checkbox("apurarImpostoRenda", ir.apurar_irpf)
        self._marcar_checkbox("considerarTributacaoEmSeparado", ir.considerar_tributacao_em_separado_rra)
        self._marcar_checkbox("regimeDeCaixa", ir.regime_de_caixa)
        self._marcar_checkbox(
            "deduzirContribuicaoSocialDevidaPeloReclamante", ir.deducoes.contribuicao_social
        )
        self._marcar_checkbox("deduzirPrevidenciaPrivada", ir.deducoes.previdencia_privada)
        self._marcar_checkbox("deduzirPensaoAlimenticia", ir.deducoes.pensao_alimenticia)
        self._marcar_checkbox(
            "deduzirHonorariosDevidosPeloReclamante",
            ir.deducoes.honorarios_devidos_pelo_reclamante,
        )
        if ir.possui_dependentes:
            self._marcar_checkbox("possuiDependentes", True)
            self._preencher("quantidadeDependentes", str(ir.quantidade_dependentes))
        self._clicar("salvar")
        self._aguardar_ajax(8000)
        self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        self.log("Fase 10 concluída")

    # ─── Fases novas (5 seções com schema tipado + skip por omissão) ──────

    def fase_salario_familia(self) -> None:
        """Salário-família — espelha salario-familia.xhtml. SKIP se JSON omitir."""
        self.log("Fase 10a — Salário-Família")
        if self.previa.salario_familia is None:
            self.log("  ⏭ Salário-família omitido no JSON — usando defaults do PJE-Calc")
            return
        sf = self.previa.salario_familia
        if not self._navegar_menu_via_click("li_calculo_salario_familia"):
            self._navegar_menu("li_calculo_salario_familia")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(800)
        try:
            self._marcar_checkbox("apurarSalarioFamilia", sf.apurar)
            self._aguardar_ajax(2000)
            if not sf.apurar:
                self._clicar("salvar")
                self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
                self.log("Fase 10a concluída (apurar=False)")
                return
            self._marcar_radio("comporPrincipal", "SIM" if sf.compor_principal else "NAO")
            self._preencher("quantFilhosMenores14Anos", str(sf.quantidade_filhos_menores_14), obrigatorio=False)
            if sf.tipo_salario_pago:
                self._selecionar("tipoSalarioPago", sf.tipo_salario_pago, obrigatorio=False)
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        except Exception as e:
            self.log(f"  ⚠ Falha Salário-Família: {e}")
        self.log("Fase 10a concluída")

    def fase_seguro_desemprego(self) -> None:
        """Seguro-Desemprego — espelha seguro-desemprego.xhtml. SKIP se omitido."""
        self.log("Fase 10b — Seguro-Desemprego")
        if self.previa.seguro_desemprego is None:
            self.log("  ⏭ Seguro-Desemprego omitido no JSON — defaults PJE-Calc")
            return
        sd = self.previa.seguro_desemprego
        if not self._navegar_menu_via_click("li_calculo_seguro_desemprego"):
            self._navegar_menu("li_calculo_seguro_desemprego")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(800)
        try:
            self._marcar_checkbox("apurarSeguroDesemprego", sd.apurar)
            self._aguardar_ajax(2000)
            if not sd.apurar:
                self._clicar("salvar")
                self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
                self.log("Fase 10b concluída (apurar=False)")
                return
            self._marcar_checkbox("apurarEmpregadoDomestico", sd.apurar_empregado_domestico)
            self._marcar_radio("comporPrincipal", "SIM" if sd.compor_principal else "NAO")
            if sd.numero_parcelas is not None:
                self._preencher("numeroDeParcelas", str(sd.numero_parcelas), obrigatorio=False)
            if sd.solicitacao:
                self._selecionar("solicitacao", sd.solicitacao, obrigatorio=False)
            if sd.tipo_valor:
                self._marcar_radio("valor", sd.tipo_valor)
                self._aguardar_ajax(1500)
                if sd.tipo_valor == "INFORMADO" and sd.valor_informado_brl is not None:
                    self._preencher("valorInformado", _fmt_br(sd.valor_informado_brl), obrigatorio=False)
            if sd.tipo_salario_pago:
                self._selecionar("tipoSalarioPago", sd.tipo_salario_pago, obrigatorio=False)
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        except Exception as e:
            self.log(f"  ⚠ Falha Seguro-Desemprego: {e}")
        self.log("Fase 10b concluída")

    def fase_previdencia_privada(self) -> None:
        """Previdência Privada — espelha previdencia-privada.xhtml."""
        self.log("Fase 10c — Previdência Privada")
        if self.previa.previdencia_privada is None:
            self.log("  ⏭ Previdência Privada omitida — defaults PJE-Calc")
            return
        pp = self.previa.previdencia_privada
        if not self._navegar_menu_via_click("li_calculo_previdencia_privada"):
            self._navegar_menu("li_calculo_previdencia_privada")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(800)
        try:
            self._marcar_checkbox("apurarPrevidenciaPrivada", pp.apurar)
            self._aguardar_ajax(2000)
            if not pp.apurar:
                self._clicar("salvar")
                self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
                self.log("Fase 10c concluída (apurar=False)")
                return
            for periodo in pp.aliquotas:
                try:
                    self._preencher("aliquota", _fmt_br(periodo.aliquota_pct), obrigatorio=False)
                    self._preencher("dataInicioPeriodo", periodo.data_inicio, obrigatorio=False)
                    if periodo.data_fim:
                        self._preencher("dataTerminoPeriodo", periodo.data_fim, obrigatorio=False)
                    self._clicar("cmdIncluirAliquota")
                    self._aguardar_ajax(2000)
                except Exception as e:
                    self.log(f"  ⚠ período Prev.Privada: {e}")
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        except Exception as e:
            self.log(f"  ⚠ Falha Previdência Privada: {e}")
        self.log("Fase 10c concluída")

    def fase_pensao_alimenticia(self) -> None:
        """Pensão Alimentícia — espelha pensao-alimenticia.xhtml."""
        self.log("Fase 10d — Pensão Alimentícia")
        if self.previa.pensao_alimenticia is None:
            self.log("  ⏭ Pensão Alimentícia omitida — defaults PJE-Calc")
            return
        pa = self.previa.pensao_alimenticia
        if not self._navegar_menu_via_click("li_calculo_pensao_alimenticia"):
            self._navegar_menu("li_calculo_pensao_alimenticia")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(800)
        try:
            self._marcar_checkbox("apurarPensaoAlimenticia", pa.apurar)
            self._aguardar_ajax(2000)
            if not pa.apurar:
                self._clicar("salvar")
                self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
                self.log("Fase 10d concluída (apurar=False)")
                return
            if pa.aliquota_pct > 0:
                self._preencher("aliquota", _fmt_br(pa.aliquota_pct), obrigatorio=False)
            self._marcar_checkbox("incidirSobreJuros", pa.incidir_sobre_juros)
            self._clicar("salvar")
            self._aguardar_ajax(8000)
            self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        except Exception as e:
            self.log(f"  ⚠ Falha Pensão Alimentícia: {e}")
        self.log("Fase 10d concluída")

    def fase_multas_indenizacoes(self) -> None:
        """Multas e Indenizações — espelha multas-indenizacoes.xhtml.

        Apenas executa quando há ≥ 1 multa no JSON. SKIP por list vazia.
        """
        self.log("Fase 11b — Multas e Indenizações")
        if not self.previa.multas_indenizacoes:
            self.log("  ⏭ Sem multas/indenizações no JSON")
            return
        if not self._navegar_menu_via_click("li_calculo_multas_e_indenizacoes"):
            self._navegar_menu("li_calculo_multas_e_indenizacoes")
        self._aguardar_ajax(6000)
        self._page.wait_for_timeout(800)
        for m in self.previa.multas_indenizacoes:
            try:
                self._clicar("incluir")
                self._aguardar_ajax(3000)
                self._preencher("descricao", m.descricao, obrigatorio=False)
                self._selecionar("credorDevedor", m.credor_devedor, obrigatorio=False)
                if m.terceiro_nome and "TERCEIRO" in m.credor_devedor:
                    self._preencher("terceiro", m.terceiro_nome, obrigatorio=False)
                self._marcar_radio("valor", m.tipo_valor)
                self._aguardar_ajax(1500)
                if m.tipo_valor == "CALCULADO":
                    self._preencher("aliquota", _fmt_br(m.aliquota_pct or 0), obrigatorio=False)
                    if m.tipo_base:
                        self._selecionar("tipoBaseMulta", m.tipo_base, obrigatorio=False)
                else:
                    self._preencher("valor2", _fmt_br(m.valor_brl or 0), obrigatorio=False)
                    if m.data_vencimento:
                        self._preencher("dataVencimento", m.data_vencimento, obrigatorio=False)
                self._selecionar("correcaoMonetaria", m.correcao_monetaria, obrigatorio=False)
                if m.correcao_monetaria == "OUTRO_INDICE" and m.outro_indice_correcao:
                    self._selecionar("outroIndiceCorrecao", m.outro_indice_correcao, obrigatorio=False)
                self._marcar_checkbox("aplicarJuros", m.aplicar_juros)
                if m.data_juros_a_partir_de:
                    self._preencher("dataJurosAPartirDe", m.data_juros_a_partir_de, obrigatorio=False)
                if m.tipo_cobranca_reclamante and "RECLAMANTE" in m.credor_devedor[-10:]:
                    self._selecionar("tipoCobrancaReclamante", m.tipo_cobranca_reclamante, obrigatorio=False)
                self._clicar("salvar")
                self._aguardar_ajax(5000)
                self._aguardar_operacao_sucesso(timeout_ms=8000, bloqueante=False)
            except Exception as e:
                self.log(f"  ⚠ Falha Multa '{m.descricao}': {e}")
        self.log("Fase 11b concluída")

    def fase_honorarios(self) -> None:
        self.log("Fase 11 — Honorários")
        # CRÍTICO (21/05/2026): Fase 9 (CS) pode terminar com 'Execution context
        # destroyed' deixando navegação pendente. Se Fase 11 navegar imediatamente,
        # cai em 'Navigation interrupted by another navigation'. Estabilizar primeiro.
        self._aguardar_ajax(5000)
        self._page.wait_for_timeout(2000)
        # Retry navegação até 3x se a primeira for interrompida
        nav_ok = False
        for tentativa in range(3):
            try:
                self._navegar_menu("li_calculo_honorarios")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                nav_ok = True
                break
            except Exception as e:
                self.log(f"  ⚠ tentativa {tentativa+1}/3 nav Honorários: {str(e)[:120]}")
                if tentativa < 2:
                    self._page.wait_for_timeout(3000)
        if not nav_ok:
            self.log("  ⚠ Fase 11 Honorários: navegação falhou 3x — pulando")
            return
        # Verificar que a listagem de honorários renderizou (tem botão Incluir)
        _tem_incluir = self._page.evaluate(
            """() => !!(document.querySelector('input[id$=incluir]') ||
               document.querySelector('input[value=Incluir]') ||
               document.querySelector('a[id$=incluir]'))"""
        )
        if not _tem_incluir:
            self.log("  ⚠ Fase 11 Honorários: página sem botão Incluir — pulando")
            return
        for h in self.previa.honorarios:
            self.log(f"  → Processando honorário: {h.tipo_honorario} / {h.tipo_devedor}")
            # #80-BZ-2 (0000042-58): honorário INFORMADO SEM valor real na
            # prévia (a IA emitia placeholder 0,01; o normalizer o zera p/ o
            # calculista informar). Gravar R$ 0,01 no cálculo é ERRADO —
            # recusar ALTO e seguir (o usuário preenche o valor na prévia e
            # re-executa, ou lança manualmente).
            _tv_h = str(getattr(h, "tipo_valor", "") or "").upper()
            if "INFORMAD" in _tv_h:
                try:
                    _vi_h = float(getattr(h, "valor_informado_brl", None) or 0)
                except Exception:
                    _vi_h = 0.0
                if _vi_h <= 0.01:
                    self.log(
                        f"  🛑 #80-BZ-2 honorário {h.tipo_honorario}/{h.tipo_devedor} "
                        f"INFORMADO sem valor real (={getattr(h, 'valor_informado_brl', None)}) — "
                        f"NÃO criado; informe o valor na prévia e re-execute (ou lance manualmente)"
                    )
                    continue
            # ⚠ FIX (ONASSES 0000495-10, 18/06/2026): re-ancorar a listagem de
            # honorários ANTES de CADA 'incluir'. Após o save (ou falha) de um
            # honorário o form fica aberto / a conv Seam churna e o botão
            # 'incluir' some → o 2º honorário era perdido ('Botão não encontrado:
            # incluir') e a página de Honorários ficava vazia. Re-navegar garante
            # a listagem com 'incluir' para cada honorário (≥2 sucumbenciais
            # recíprocos é o caso comum).
            try:
                self._navegar_menu("li_calculo_honorarios")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1000)
            except Exception:
                pass
            try:
                self._clicar("incluir")
            except Exception as e:
                self.log(f"  ⚠ Botão Incluir indisponível para honorário: {e}")
                continue
            self._aguardar_ajax(5000)
            self._page.wait_for_timeout(1000)

            # Selecionar tipo (campo obrigatório)
            try:
                self._selecionar("tpHonorario", h.tipo_honorario)
                self._aguardar_ajax(2000)
            except Exception as e:
                self.log(f"  ⚠ select tpHonorario: {e} — pulando este honorário")
                continue

            # Descrição: usar valor explícito ou gerar default a partir do tipo/devedor
            descricao_final = (h.descricao or "").strip() or f"{h.tipo_honorario} / {h.tipo_devedor}"
            self._preencher("descricao", descricao_final, obrigatorio=False)

            self._marcar_radio("tipoDeDevedor", h.tipo_devedor)
            self._aguardar_ajax(1500)

            # Quando devedor=RECLAMANTE, SEMPRE "Cobrar do reclamante" (nunca
            # "Descontar dos créditos"). ⚠ #80-K (bug recorrente reportado pelo
            # usuário 27/06/2026): o radio `tipoCobrancaReclamante`
            # (honorarios.xhtml:118) só RENDERIZA após o onchange A4J de
            # tipoDeDevedor (pnlParametrosReclamante rendered=#{...eq 'RECLAMANTE'}).
            # O bot marcava cedo demais / a marcação não persistia → ficava o
            # DEFAULT do bean (TipoCobrancaReclamanteEnum.DESCONTAR_CREDITO) →
            # honorário do reclamante saía "descontar dos créditos" (errado).
            # Enum (javap): COBRAR="Cobrar do reclamante" / DESCONTAR_CREDITO=
            # "Descontar dos créditos do reclamante" (o <s:selectItems> usa o
            # NOME da constante como value — confirmado por tipoValor/tipoDeDevedor).
            # Fix: esperar o radio renderizar + marcar COBRAR por value('COBRAR'/'C')
            # OU label("Cobrar do reclamante") via JS + VERIFICAR + retry ×3.
            _devedor = str(getattr(h.tipo_devedor, "value", h.tipo_devedor) or "").upper()
            if _devedor == "RECLAMANTE":
                try:
                    self._page.wait_for_selector(
                        "input[type='radio'][id*='tipoCobrancaReclamante']",
                        state="attached", timeout=8000,
                    )
                except Exception:
                    self.log("  ⚠ #80-K painel tipoCobrancaReclamante não renderizou em 8s")
                _cobr_ok = False
                for _tk in range(1, 4):
                    _cobr_ok = self._page.evaluate(
                        """() => {
                            const rads = [...document.querySelectorAll("input[type=radio][id*='tipoCobrancaReclamante']")];
                            if (!rads.length) return false;
                            const isCobrar = (r) => {
                                const v = (r.value||'').toUpperCase();
                                if (v === 'COBRAR' || v === 'C') return true;
                                // por label: o texto ao lado do radio
                                let t = '';
                                const lbl = r.labels && r.labels[0];
                                if (lbl) t = lbl.textContent || '';
                                if (!t && r.nextSibling) t = (r.nextSibling.textContent || r.nextSibling.nodeValue || '');
                                if (!t && r.parentElement) t = r.parentElement.textContent || '';
                                t = t.toUpperCase();
                                return t.includes('COBRAR DO RECLAMANTE') && !t.includes('DESCONTAR');
                            };
                            const alvo = rads.find(isCobrar);
                            if (!alvo) return false;
                            if (!alvo.checked) {
                                alvo.checked = true;
                                alvo.dispatchEvent(new Event('click', {bubbles: true}));
                                alvo.dispatchEvent(new Event('change', {bubbles: true}));
                            }
                            return alvo.checked === true;
                        }"""
                    )
                    self._aguardar_ajax(1000)
                    if _cobr_ok:
                        break
                    self._page.wait_for_timeout(600)
                self.log(
                    f"  {'✓' if _cobr_ok else '🛑'} #80-K Honorário do RECLAMANTE: "
                    f"cobrança = COBRAR do reclamante (confirmado={_cobr_ok})"
                )

            self._marcar_radio("tipoValor", h.tipo_valor.value)
            self._aguardar_ajax(2000)

            if h.tipo_valor.value == "CALCULADO":
                if h.aliquota_pct is not None:
                    pct = h.aliquota_pct * 100 if h.aliquota_pct < 1 else h.aliquota_pct
                    # ⚠ ID REAL (honorarios.xhtml:148): aliquota (não percentualHonorarios)
                    self._preencher("aliquota", _fmt_br(pct), obrigatorio=False)
                # ⚠ FIX (ONASSES 0000495-10): baseParaApuracao é OBRIGATÓRIO para
                # honorário CALCULADO — sem ela o save falha com "Campo
                # obrigatório: Base para Apuração" e o honorário NÃO é registrado.
                # A IA frequentemente não extrai a base. Default BRUTO (valor
                # bruto da condenação — base padrão dos sucumbenciais
                # "...% sobre o valor da condenação"). Opções do enum:
                # BRUTO | BRUTO_MENOS_CONTRIBUICAO_SOCIAL |
                # BRUTO_MENOS_CONTRIBUICAO_SOCIAL_MENOS_PREVIDENCIA_PRIVADA.
                _base_hon = h.base_para_apuracao or "BRUTO"
                self._selecionar("baseParaApuracao", _base_hon, obrigatorio=False)
            else:
                if h.valor_informado_brl is not None:
                    # ⚠ ID REAL (honorarios.xhtml:212): valor (não valorInformado)
                    # #80-BL (0000092-41, 17/07/2026): o campo `valor` SÓ
                    # RENDERIZA após o re-render A4J do radio tipoValor=
                    # INFORMADO. Sem esperar, o bot pulava ("valor não existe")
                    # e o save era rejeitado ("Campo obrigatório: Valor") —
                    # honorários periciais se perdiam em silêncio.
                    try:
                        self._page.wait_for_selector(
                            "input[id$=':valor']", state="visible", timeout=8000
                        )
                    except Exception:
                        self.log("  ⚠ #80-BL campo valor não renderizou em 8s")
                    self._preencher("valor", _fmt_br(h.valor_informado_brl), obrigatorio=False)
                # #80-BL: honorário INFORMADO (ex.: periciais) exige Data de
                # Vencimento ("Campo obrigatório: Data de Vencimento" no save).
                # O schema não traz o campo — default: data de término do
                # cálculo (mesma referência da liquidação).
                _venc_hon = getattr(h, "data_vencimento", None) or getattr(
                    self.previa.parametros_calculo, "data_termino_calculo", None
                )
                if _venc_hon:
                    self._preencher("dataVencimentoInputDate", _venc_hon, obrigatorio=False)
                    self._preencher("dataVencimento", _venc_hon, obrigatorio=False)

            # Credor: para SUCUMBENCIAIS o credor é sempre o advogado da parte contrária
            credor_nome = h.credor.nome if h.credor else None
            if h.tipo_honorario == "SUCUMBENCIAIS":
                if h.tipo_devedor == "RECLAMANTE":
                    credor_nome = "ADVOGADO DO RECLAMADO"
                elif h.tipo_devedor == "RECLAMADO":
                    credor_nome = "ADVOGADO DO RECLAMANTE"
            if credor_nome:
                self._preencher("nomeCredor", credor_nome, obrigatorio=False)
            # ⚠ #80-P (orientação do usuário 27/06/2026): honorários NÃO
            # registram CPF/documento do credor — basta IDENTIFICAR pelo NOME
            # ("ADVOGADO DO RECLAMANTE" / "ADVOGADO DO RECLAMADO"). O credor
            # sucumbencial é o advogado da parte contrária (genérico, sem CPF na
            # sentença). Preencher o documento era desnecessário e, quando o
            # tipo ia sem número, disparava o "Erro: 19" (validadorDinamico
            # MSG0013) que corrompia o estado Seam. NÃO preencher
            # tipoDocumentoFiscalCredor nem numeroDocumentoFiscalCredor —
            # documento do credor de honorários é intencionalmente OMITIDO.
            self.log("  ⊙ #80-P documento do credor de honorários omitido (só o nome)")
            # ⚠ ID REAL (honorarios.xhtml:373): apurarIRRF (não apurarIr)
            self._marcar_checkbox("apurarIRRF", h.apurar_irrf)

            # #80-BL: save VERIFICADO com retry — antes, "sem sucesso" gerava
            # apenas diagnóstico e o honorário se perdia em silêncio
            # (0000092-41: periciais rejeitados por campos obrigatórios e a
            # fase seguiu com "Fase 11 concluída").
            sucesso = False
            for _th in range(1, 3):
                self._clicar("salvar")
                self._aguardar_ajax(8000)
                sucesso = self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
                if sucesso:
                    break
                _msgs_hon = self._page.evaluate(
                    """() => [...new Set([...document.querySelectorAll('.rich-message, .rich-messages')]
                        .map(e => (e.textContent||'').replace(/\\/\\/<!\\[CDATA\\[[\\s\\S]*$/, '').trim())
                        .filter(t => t && t.length < 200))]"""
                ) or []
                for _m in _msgs_hon[:4]:
                    self.log(f"    ⚠ #80-BL msg JSF: {_m[:150]}")
                # Re-preencher campos que podem ter (re)renderizado só agora
                if h.tipo_valor.value != "CALCULADO":
                    if h.valor_informado_brl is not None:
                        self._preencher("valor", _fmt_br(h.valor_informado_brl), obrigatorio=False)
                    _venc_retry = getattr(h, "data_vencimento", None) or getattr(
                        self.previa.parametros_calculo, "data_termino_calculo", None
                    )
                    if _venc_retry:
                        self._preencher("dataVencimentoInputDate", _venc_retry, obrigatorio=False)
                        self._preencher("dataVencimento", _venc_retry, obrigatorio=False)
                self._page.wait_for_timeout(800)
            if sucesso:
                self.log(f"  ✓ Honorário {h.tipo_honorario}/{h.tipo_devedor} salvo com sucesso")
            else:
                self.log(
                    f"  🛑 #80-BL Honorário {h.tipo_honorario}/{h.tipo_devedor} "
                    f"NÃO SALVO após 2 tentativas — lançar MANUALMENTE no PJE-Calc"
                )
                self._diagnostico_pagina(contexto=f"pós-save Honorário {h.tipo_honorario}/{h.tipo_devedor}")
        self.log("Fase 11 concluída")

    def fase_custas_judiciais(self) -> None:
        self.log("Fase 12 — Custas Judiciais")
        # Estabilizar antes de navegar (evita 'Navigation interrupted' por fase
        # anterior pendente). Retry até 3x.
        self._aguardar_ajax(5000)
        self._page.wait_for_timeout(1500)
        nav_ok = False
        for tentativa in range(3):
            try:
                # Click sidebar (Seam init) — URL direta não dispara @PostConstruct do bean.
                # CRÍTICO: sem isso os campos dataVencimento* não existem na DOM e ficam
                # vazios → liquidação rejeita por "Vencimento deve ser >= {data}".
                if not self._navegar_menu_via_click("li_calculo_custas_judiciais"):
                    self._navegar_menu("li_calculo_custas_judiciais")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1500)
                _n_cst_tmp = self._page.evaluate(
                    """() => document.querySelectorAll('input[type=radio],select').length"""
                )
                if _n_cst_tmp > 5:
                    nav_ok = True
                    break
                self.log(f"  ⚠ tentativa {tentativa+1}/3 Custas: campos={_n_cst_tmp} (esperado >5)")
            except Exception as e:
                self.log(f"  ⚠ tentativa {tentativa+1}/3 nav Custas: {str(e)[:120]}")
            if tentativa < 2:
                self._page.wait_for_timeout(3000)
        _n_cst = self._page.evaluate(
            """() => document.querySelectorAll('input[type=radio],select').length"""
        )
        self.log(f"  [DIAG-custas] campos={_n_cst}")
        if _n_cst == 0:
            self.log("  ⚠ Fase 12 Custas: página sem campos — pulando")
            return
        c = self.previa.custas_judiciais
        self._selecionar("baseParaCustasCalculadas", c.base_para_calculadas)
        # Marcar radios COM espera de AJAX após cada (a4j:support re-renderiza o
        # campo de data correspondente apenas quando o tipo é CALCULADA_*/INFORMADA).
        # Sem essa espera, o campo dataVencimento* não é encontrado na DOM seguinte.
        self._marcar_radio("tipoDeCustasDeConhecimentoDoReclamante", c.custas_conhecimento_reclamante)
        self._aguardar_ajax(3000); self._page.wait_for_timeout(800)
        self._marcar_radio("tipoDeCustasDeConhecimentoDoReclamado", c.custas_conhecimento_reclamado)
        self._aguardar_ajax(3000); self._page.wait_for_timeout(800)
        self._marcar_radio("tipoDeCustasDeLiquidacao", c.custas_liquidacao)
        self._aguardar_ajax(3000); self._page.wait_for_timeout(800)

        # Preencher dataVencimento* — validador do PJE-Calc exige data não-nula
        # quando o tipo correspondente é CALCULADA/INFORMADA.
        _dt_venc = (
            getattr(self.previa.parametros_calculo, "data_ajuizamento", None)
            or getattr(self.previa.parametros_calculo, "data_termino_calculo", None)
        )
        if _dt_venc:
            # Diagnóstico: listar quais dataVencimento* existem agora na DOM
            existem = self._page.evaluate("""() => {
                const result = {};
                ['dataVencimentoConhecimentoDoReclamado','dataVencimentoConhecimentoDoReclamante',
                 'dataVencimentoCustasDeLiquidacao','dataVencimentoCustasFixas'].forEach(f => {
                  result[f] = !!document.getElementById('formulario:' + f);
                  result[f + 'InputDate'] = !!document.getElementById('formulario:' + f + 'InputDate');
                });
                return result;
            }""")
            self.log(f"  [DIAG-custas-datas] {existem}")
            for _fid in [
                "dataVencimentoConhecimentoDoReclamado",
                "dataVencimentoConhecimentoDoReclamante",
                "dataVencimentoCustasDeLiquidacao",
                "dataVencimentoCustasFixas",
            ]:
                self._preencher(f"{_fid}InputDate", _dt_venc, obrigatorio=False)
                self._preencher(_fid, _dt_venc, obrigatorio=False)
            self.log(f"  ✓ dataVencimento custas = {_dt_venc}")
        self._clicar("salvar")
        self._aguardar_ajax(8000)
        self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        self.log("Fase 12 concluída")

    def _add_combinacao_verificada(
        self,
        *,
        select_id: str,
        data_id: str,
        add_id: str,
        listagem_id: str,
        valor: str,
        data_str: str | None,
        label_esperado: str,
        contexto: str,
        checkbox_id: str | None = None,
    ) -> bool:
        """Adiciona UMA linha de combinação (índice OU juros) na Fase 13 e
        VERIFICA contra a dataTable re-renderizada — que reflete o BEAN JSF,
        não o DOM local.

        ⚠ INVARIANTE PERMANENTE — NÃO REVERTER (bug RODRIGO 0000447-51,
        11/06/2026): o fluxo anterior logava "✓ click add" mas o bean recebia
        o DEFAULT do select — combinação de juros persistida como SEM_JUROS
        e combinação de índice nem criada (PJC: combinarOutroIndice=false).
        Causa provável: re-render A4J do rich:calendar (apartirDe...) reseta
        o select para o valor do bean ANTES do add. Mitigação:
          1. data PRIMEIRO, select por ÚLTIMO (minimiza janela de reset);
          2. re-confirmar value do select imediatamente antes do add;
          3. VERIFICAR a linha na listagem renderizada (id listagem_id);
          4. retry ×3 com remoção de linhas "Sem Juros"/erradas da mesma data.
        """
        for tentativa in range(1, 4):
            # 0. Garantir painel aberto — remover a única linha da listagem
            #    desmarca o checkbox combinar* no bean e o painel COLAPSA
            #    (select/add somem do DOM; observado na run 11/06/2026:
            #    "addOutroJuros indisponível" pós-remoção).
            if checkbox_id:
                try:
                    aberto = self._page.evaluate(
                        """(sid) => !!document.querySelector(`select[id$=':${sid}']`)""",
                        select_id,
                    )
                    if not aberto:
                        self.log(f"    ↺ {contexto}: painel colapsado — re-marcando {checkbox_id}")
                        self._marcar_checkbox(checkbox_id, True)
                        self._aguardar_ajax(2000)
                        self._page.wait_for_timeout(500)
                except Exception:
                    pass
            # 1. Data primeiro — fill DIRETO no input do rich:calendar, SEM
            #    type/Tab/eventos.
            #    ⚠ POSTs capturados (diag 11/06/2026):
            #    - o input real é `{data_id}InputDate`; o seletor antigo
            #      [id$='{data_id}'] casava com o SPAN container → data ia
            #      vazia → validação required rejeitava o add;
            #    - click+type+Tab dispara o A4J do calendar → re-render do
            #      painel RESETA o select para o default do bean → linha
            #      "Sem Juros". O fill puro escreve o value sem disparar
            #      A4J; a serialização do submit do add lê o value do DOM
            #      (comprovado: tentativa com fill simples → CONFIRMADA).
            if data_str:
                try:
                    inp = self._page.locator(f"input[id$='{data_id}InputDate']")
                    if inp.count() > 0:
                        inp.first.fill(data_str)
                        self._page.wait_for_timeout(300)
                    else:
                        self._preencher(data_id, data_str, obrigatorio=False)
                        self._aguardar_ajax(2000)
                        self._page.wait_for_timeout(400)
                except Exception as e:
                    self.log(f"    ⚠ {contexto}: data {data_id}InputDate: {e}")
            # 2. Select por último
            self._selecionar(select_id, valor)
            self._aguardar_ajax(1500)
            self._page.wait_for_timeout(300)
            # 3. Re-confirmar DOM (select E data) imediatamente antes do add
            try:
                estado = self._page.evaluate(
                    """([sid, did]) => {
                        const s = document.querySelector(`select[id$=':${sid}']`);
                        const d = document.querySelector(`input[id$=':${did}InputDate']`);
                        return {sel: s ? s.value : null, data: d ? d.value : null};
                    }""",
                    [select_id, data_id],
                )
                if estado.get("sel") != valor:
                    self.log(f"    ⚠ {contexto}: select resetado para '{estado.get('sel')}' — re-selecionando")
                    self._selecionar(select_id, valor)
                    self._page.wait_for_timeout(300)
                if data_str and (estado.get("data") or "") != data_str:
                    self.log(f"    ⚠ {contexto}: data no DOM='{estado.get('data')}' ≠ '{data_str}' — re-preenchendo")
                    inp = self._page.locator(f"input[id$='{data_id}InputDate']")
                    if inp.count() > 0:
                        inp.first.fill(data_str)
                        self._page.wait_for_timeout(300)
            except Exception:
                pass
            # 4. Add
            try:
                self._clicar(add_id)
            except Exception as e:
                self.log(f"    ⚠ {contexto}: {add_id} indisponível: {e}")
                return False
            self._aguardar_ajax(3000)
            self._page.wait_for_timeout(800)
            # 5. Verificar a listagem RENDERIZADA (ground truth do bean)
            try:
                res = self._page.evaluate(
                    """([lid, label, dataStr]) => {
                        const cont = document.querySelector(`[id$=':${lid}']`)
                                  || document.getElementById(lid);
                        if (!cont) return {found: null, resumo: 'listagem não encontrada'};
                        const linhas = [...cont.querySelectorAll('tr')];
                        for (const tr of linhas) {
                            const tds = [...tr.querySelectorAll('td')].map(td => (td.textContent||'').trim());
                            if (!tds.length) continue;
                            const txt = tds.join(' | ');
                            const temLabel = tds.some(t => t === label) || txt.includes(label);
                            const temData = !dataStr || txt.includes(dataStr);
                            if (temLabel && temData) return {found: true, resumo: txt.slice(0,120)};
                        }
                        return {found: false,
                                resumo: linhas.map(tr => (tr.textContent||'').trim().slice(0,60)).slice(0,5).join(' ;; ')};
                    }""",
                    [listagem_id, label_esperado, data_str or ""],
                )
            except Exception as e:
                res = {"found": None, "resumo": str(e)[:120]}
            if res and res.get("found"):
                self.log(f"    ✓ {contexto}: linha CONFIRMADA na listagem [{res.get('resumo','')}]")
                return True
            self.log(
                f"    ⚠ {contexto}: linha NÃO confirmada (tentativa {tentativa}/3) — "
                f"listagem: {str((res or {}).get('resumo'))[:160]}"
            )
            # 6. Remover linhas erradas — APENAS 'Sem Juros' ou linha com a
            # MESMA data e label divergente (preserva fases legítimas de
            # outras datas — caso B tem 2 fases).
            try:
                removidas = self._page.evaluate(
                    """([lid, label, dataStr]) => {
                        const cont = document.querySelector(`[id$=':${lid}']`)
                                  || document.getElementById(lid);
                        if (!cont) return 0;
                        let n = 0;
                        for (const tr of [...cont.querySelectorAll('tr')]) {
                            const txt = (tr.textContent||'');
                            const errada = txt.includes('Sem Juros')
                                || (dataStr && txt.includes(dataStr) && !txt.includes(label));
                            if (!errada) continue;
                            const rm = tr.querySelector(
                                'a[id*="remover"], a[id*="remove"], a.botaoRemoveItem, img[onclick], a[onclick]'
                            );
                            if (rm) { rm.click(); n++; }
                        }
                        return n;
                    }""",
                    [listagem_id, label_esperado, data_str or ""],
                )
                if removidas:
                    self._aguardar_ajax(2500)
                    self._page.wait_for_timeout(500)
                    self.log(f"    ↺ {contexto}: removida(s) {removidas} linha(s) incorreta(s)")
            except Exception:
                pass
        return False

    def fase_correcao_juros_multa(self) -> None:
        self.log("Fase 13 — Correção, Juros e Multa")
        # Estabilizar antes (mesmo padrão Fase 11/12)
        self._aguardar_ajax(5000)
        self._page.wait_for_timeout(1500)
        nav_ok = False
        for tentativa in range(3):
            try:
                # Click sidebar (Seam init) — URL direta não dispara @PostConstruct do bean
                if not self._navegar_menu_via_click("li_calculo_correcao_juros_multa"):
                    self._navegar_menu("li_calculo_correcao_juros_multa")
                self._aguardar_ajax(6000)
                self._page.wait_for_timeout(1500)
                _n_tmp = self._page.evaluate(
                    """() => document.querySelectorAll('select, input[type=checkbox], input[type=radio]').length"""
                )
                if _n_tmp > 10:
                    nav_ok = True
                    break
                self.log(f"  ⚠ tentativa {tentativa+1}/3 Correção: campos={_n_tmp} (esperado >10)")
            except Exception as e:
                self.log(f"  ⚠ tentativa {tentativa+1}/3 nav Correção: {str(e)[:120]}")
            if tentativa < 2:
                self._page.wait_for_timeout(3000)

        _n_campos = self._page.evaluate(
            """() => document.querySelectorAll('select, input[type=checkbox], input[type=radio]').length"""
        )
        self.log(f"  [DIAG-correcao] campos={_n_campos}")
        if _n_campos == 0:
            self.log("  ⚠ Fase 13 Correção: página sem campos — pulando")
            return

        c = self.previa.correcao_juros_multa

        # Mapeamentos JSON → valores DOM REAIS (docs/dom-mapping/dominios-values.json).
        # ⚠ Bug histórico (corrigido 22/05/2026): mapping anterior gerava valores
        # que NÃO EXISTEM no DOM (IPCA_E em vez de IPCAE, SELIC_SIMPLES em vez de
        # SELIC, TABELA_UNICA em vez de TABELA_UNICA_JT_MENSAL) — causava timeout
        # de 30s em select_option. Valores reais conforme enum do servidor:
        #
        #   indiceTrabalhista: TUACDT | TABELA_DEVEDOR_FAZENDA | TABELA_INDEBITO_TRIBUTARIO
        #                    | TABELA_UNICA_JT_MENSAL | TABELA_UNICA_JT_DIARIO
        #                    | TR | IGPM | INPC | IPC | IPCA | IPCAE | IPCAETR
        #                    | SELIC | SELIC_FAZENDA | SELIC_BACEN | SEM_CORRECAO
        _INDICE_MAP = {
            # JSON v2 (com underscores) → DOM enum real (sem underscores)
            "IPCA_E": "IPCAE",
            "IPCA_E_TR": "IPCAETR",
            "IPCAE_TR": "IPCAETR",
            "IGP_M": "IGPM",
            "SELIC_SIMPLES": "SELIC",
            "SELIC_RECEITA": "SELIC_FAZENDA",
            "SELIC_COMPOSTA": "SELIC_BACEN",
            "TABELA_UNICA": "TABELA_UNICA_JT_MENSAL",
            "DEVEDOR_FAZENDA_PUBLICA": "TABELA_DEVEDOR_FAZENDA",
            "REPETICAO_INDEBITO_TRIBUTARIO": "TABELA_INDEBITO_TRIBUTARIO",
            # Pass-through (valores já corretos no JSON)
            "IPCAE": "IPCAE", "IPCAETR": "IPCAETR", "IGPM": "IGPM",
            "INPC": "INPC", "IPC": "IPC", "IPCA": "IPCA", "TR": "TR",
            "SELIC": "SELIC", "SELIC_FAZENDA": "SELIC_FAZENDA",
            "SELIC_BACEN": "SELIC_BACEN",
            "TUACDT": "TUACDT",
            "SEM_CORRECAO": "SEM_CORRECAO",
        }
        # Juros: enum real do servidor (parametros-atualizacao.xhtml usa jurosEnum
        # do enumItems). Valores comuns: PADRAO, CADERNETA_POUPANCA, SIMPLES_0_5_MES,
        # SIMPLES_1_MES, SIMPLES_0_0333333_DIA, SELIC, SELIC_FAZENDA, SELIC_BACEN,
        # FAZENDA_PUBLICA, TAXA_LEGAL.
        _JUROS_MAP = {
            "JUROS_PADRAO": "PADRAO",
            "JUROS_POUPANCA": "CADERNETA_POUPANCA",
            "JUROS_MEIO_PORCENTO": "SIMPLES_0_5_MES",
            "JUROS_UM_PORCENTO": "SIMPLES_1_MES",
            "JUROS_ZERO_TRINTA_TRES": "SIMPLES_0_0333333_DIA",
            "SELIC_SIMPLES": "SELIC",
            "SELIC_RECEITA": "SELIC_FAZENDA",
            "SELIC_COMPOSTA": "SELIC_BACEN",
            # Pass-through
            "PADRAO": "PADRAO",
            "CADERNETA_POUPANCA": "CADERNETA_POUPANCA",
            "SELIC": "SELIC", "SELIC_FAZENDA": "SELIC_FAZENDA",
            "SELIC_BACEN": "SELIC_BACEN",
            "FAZENDA_PUBLICA": "FAZENDA_PUBLICA",
            "TAXA_LEGAL": "TAXA_LEGAL",
            # TRD (art. 39 caput Lei 8.177/91 — juros da fase pré-judicial,
            # modelo ADC 58 / TST E-ED-RR-20407). Enum DOM confirmado via PJC
            # THAÍS 10/06/2026: <juros>TRD_SIMPLES</juros>.
            "TRD_SIMPLES": "TRD_SIMPLES",
            "TRD_COMPOSTOS": "TRD_COMPOSTOS",
            "SEM_JUROS": "SEM_JUROS",
        }
        # baseDeJurosDasVerbas: enum REAL extraído de BaseDeJurosDasVerbasEnum
        # (pjecalc-negocio JAR, 11/06/2026 — bug RODRIGO: map anterior gerava
        # "VERBA"/"VERBA_MENOS_CS", values inexistentes → timeout 30s no
        # select_option): VERBAS | VERBA_INSS | VERBA_INSS_PP.
        # (= schema v2 — identidade; aliases antigos mantidos para compat.)
        _BASE_JUROS_MAP = {
            "VERBAS": "VERBAS",
            "VERBA_INSS": "VERBA_INSS",
            "VERBA_INSS_PP": "VERBA_INSS_PP",
            # aliases legados (revertem para o enum real)
            "VERBA": "VERBAS",
            "VERBA_MENOS_CS": "VERBA_INSS",
            "VERBA_MENOS_CS_MENOS_PP": "VERBA_INSS_PP",
        }
        _FGTS_CORR_MAP = {
            "UTILIZAR_INDICE_TRABALHISTA": "INDICE_TRABALHISTA",
            "UTILIZAR_INDICE_JAM": "JAM",
            "UTILIZAR_INDICE_JAM_E_TRABALHISTA": "JAM_MAIS_TRABALHISTA",
        }

        # ⚠ IDs REAIS do template parametros-atualizacao.xhtml (não os legados).
        # A página tem 2 abas: "Dados Gerais" (default) e "Dados Específicos".
        # Quase TODOS os IDs estavam errados no código anterior.

        # ── Aba "Dados Gerais": Índice Trabalhista ───────────────────────────
        # ID real: indiceTrabalhista (NÃO indiceCorrecao).
        indice_val = _INDICE_MAP.get(c.indice_trabalhista, c.indice_trabalhista)
        self._selecionar("indiceTrabalhista", indice_val)
        self._aguardar_ajax(1000)

        # ── Combinar com segundo índice (workflow JSF: checkbox → select →
        # data → clicar BOTÃO "+" addOutroIndice).
        # Schema v2 usa: combinar_outro_indice / indice_combinado / data_inicio_combinacao.
        # IDs reais: combinarOutroIndice, outroIndiceTrabalhista,
        # apartirDeOutroIndice, addOutroIndice (link).
        combinar_indice = (
            getattr(c, "combinar_outro_indice", False)
            or getattr(c, "combinar_com_outro_indice", False)
        )
        segundo = (
            getattr(c, "indice_combinado", None)
            or getattr(c, "segundo_indice", None)
            or getattr(c, "indice_correcao_pos", None)
        )
        data_inicio_2 = (
            getattr(c, "data_inicio_combinacao", None)
            or getattr(c, "data_inicio_segundo_indice", None)
        )
        # Labels humanos do IndiceMonetarioEnum (extraídos do JAR 11/06/2026)
        # — usados na VERIFICAÇÃO da linha adicionada na listagem renderizada.
        _LABEL_INDICE = {
            "IPCA": "IPCA", "IPCAE": "IPCA-E", "IPCAETR": "IPCA-E/TR",
            "TR": "TR", "IGPM": "IGP-M", "INPC": "INPC", "IPC": "IPC",
            "SELIC": "SELIC (Receita Federal)", "SELIC_FAZENDA": "SELIC",
            "SELIC_BACEN": "SELIC Composta",
        }
        if combinar_indice and segundo:
            self._marcar_checkbox("combinarOutroIndice", True)
            self._aguardar_ajax(2000)
            _seg_dom = _INDICE_MAP.get(segundo, segundo)
            ok_idx = self._add_combinacao_verificada(
                select_id="outroIndiceTrabalhista",
                data_id="apartirDeOutroIndice",
                add_id="addOutroIndice",
                listagem_id="listagemIndicesCombinados",
                valor=_seg_dom,
                data_str=data_inicio_2,
                label_esperado=_LABEL_INDICE.get(_seg_dom, _seg_dom),
                contexto=f"Correção combinada {segundo}",
                checkbox_id="combinarOutroIndice",
            )
            if ok_idx:
                self.log(f"  ✓ Correção combinada: {segundo} a partir de {data_inicio_2}")
            else:
                self.log(f"  🛑 Correção combinada {segundo}@{data_inicio_2} NÃO persistiu após 3 tentativas")

        # ── Ignorar Taxa Negativa ────────────────────────────────────────────
        ignorar_neg = getattr(c, "ignorar_taxa_negativa", None)
        if ignorar_neg is not None:
            self._marcar_checkbox("ignorarTaxaNegativa", bool(ignorar_neg))

        # ── Tabela de Juros (ID real: juros — NÃO taxaJuros) ─────────────────
        # (aplicarJurosFasePreJudicial é configurado mais abaixo, lendo c.aplicar_juros_fase_pre_judicial)
        juros_val = _JUROS_MAP.get(c.juros, c.juros)
        self._selecionar("juros", juros_val)
        self._aguardar_ajax(1000)

        # ── Aplicar Juros na Fase Pré-Judicial (controla se TabelaJuros aplica
        # DESDE o vencimento — modelo CLT — ou SÓ a partir do ajuizamento — Fazenda).
        # ID real: aplicarJurosFasePreJudicial (checkbox).
        try:
            aplicar_pre = bool(getattr(c, "aplicar_juros_fase_pre_judicial", True))
            self._marcar_checkbox("aplicarJurosFasePreJudicial", aplicar_pre)
            self._aguardar_ajax(800)
        except Exception:
            pass

        # ── Combinar com Outras Tabelas de Juros (N fases, modelo ADC 58 + TST
        # E-ED-RR-20407 + Lei 14.905). Schema v2:
        #   c.juros_combinacoes: list[FaseJuros{data_inicio, tabela, descricao?}]
        # IDs JSF:
        #   combinarOutroJuros (checkbox — marcar UMA vez se há combinações)
        #   outroJuros (select da tabela)
        #   apartirDeOutroJuros (date input)
        #   addOutroJuros (link "+" — adiciona linha na tabela acumulada)
        #
        # Compat legacy: ainda lê campos antigos (juros_combinar/outro_juros/...)
        # SE juros_combinacoes estiver vazio.
        fases_juros: list = list(getattr(c, "juros_combinacoes", []) or [])
        if not fases_juros:
            # Modo legacy — converter 1 combinação antiga em uma fase única
            _legacy_combinar = (
                getattr(c, "juros_combinar", False)
                or getattr(c, "combinar_com_outro_juros", False)
                or getattr(c, "combinar_outro_juros", False)
            )
            _legacy_outro = (
                getattr(c, "juros_combinado", None)
                or getattr(c, "outro_juros", None)
            )
            _legacy_de = (
                getattr(c, "juros_combinado_data_inicio", None)
                or getattr(c, "outro_juros_a_partir_de", None)
            )
            if _legacy_combinar and _legacy_outro:
                class _F:
                    def __init__(self, data_inicio, tabela):
                        self.data_inicio = data_inicio
                        self.tabela = tabela
                        self.descricao = None
                fases_juros = [_F(_legacy_de or "", _legacy_outro)]

        # ⚠ FIDELIDADE (26/05/2026): se juros_combinacoes está vazio mas
        # PJE-Calc tem state anterior (cálculo reaberto), bot deve LIMPAR
        # combinações antigas — não basta "não adicionar novas".
        # Estratégia:
        # 1. Se fases_juros == [] e DOM tem rows na tabela de combinações,
        #    clicar nos ícones ❌ para remover cada linha
        # 2. Em seguida desmarcar checkbox combinarOutroJuros (se possível)
        try:
            removidas = self._page.evaluate("""() => {
                // Procurar todos links/imagens de "remover" na tabela de combinações de juros
                // (ações da listaDeCombinacaoDeJuros)
                const btns = [...document.querySelectorAll(
                    'a[id*="removerCombinacaoDeJuros"], img[src*="trash"]'
                )];
                // Heurística adicional: links/buttons em rows da tabela de juros
                let n = 0;
                for (const b of btns) {
                    try {
                        b.click();
                        n++;
                    } catch(_) {}
                }
                return n;
            }""")
            if removidas:
                self.log(f"  ↺ Removidas {removidas} combinações antigas de juros")
                self._aguardar_ajax(2500)
                self._page.wait_for_timeout(800)
        except Exception:
            pass

        if not fases_juros:
            # Desmarcar combinarOutroJuros (estava marcado por state anterior)
            try:
                checked = self._page.evaluate("""() => {
                    const cb = document.querySelector("input[type='checkbox'][id$=':combinarOutroJuros']");
                    return cb ? cb.checked : false;
                }""")
                if checked:
                    self._marcar_checkbox("combinarOutroJuros", False)
                    self._aguardar_ajax(1500)
                    self.log("  ↺ combinarOutroJuros desmarcado (sem juros_combinacoes no JSON)")
            except Exception:
                pass

        if fases_juros:
            try:
                self._marcar_checkbox("combinarOutroJuros", True)
                self._aguardar_ajax(1500)
            except Exception as e:
                self.log(f"  ⚠ combinarOutroJuros checkbox falhou: {e}")
            # Labels humanos do JurosEnum (extraídos do JAR 11/06/2026) —
            # usados na VERIFICAÇÃO da linha adicionada na listagem renderizada.
            _LABEL_JUROS = {
                "TAXA_LEGAL": "Taxa Legal",
                "SELIC": "SELIC (Receita Federal)",
                "SELIC_FAZENDA": "SELIC",
                "SELIC_BACEN": "SELIC Composta",
                "PADRAO": "Juros Padrão",
                "CADERNETA_POUPANCA": "Juros Caderneta de Poupança",
                "FAZENDA_PUBLICA": "Juros Fazenda Pública",
                "TRD_SIMPLES": "TRD",
                "TRD_COMPOSTOS": "TRD",
            }
            for idx, fase in enumerate(fases_juros):
                tabela_in = getattr(fase, "tabela", None) or (fase.get("tabela") if isinstance(fase, dict) else None)
                data_in = getattr(fase, "data_inicio", None) or (fase.get("data_inicio") if isinstance(fase, dict) else None)
                desc = getattr(fase, "descricao", None) or (fase.get("descricao") if isinstance(fase, dict) else None)
                if not tabela_in:
                    self.log(f"  ⚠ fase juros[{idx}]: sem tabela — pulando")
                    continue
                tabela_dom = _JUROS_MAP.get(tabela_in, tabela_in)
                # ⚠ Bug RODRIGO 11/06/2026: o fluxo anterior (select → dispatch
                # change → sanity DOM → add) persistia SEM_JUROS no bean.
                # Agora: helper com data primeiro + verificação da listagem
                # renderizada + retry (ver _add_combinacao_verificada).
                ok_juros = self._add_combinacao_verificada(
                    select_id="outroJuros",
                    data_id="apartirDeOutroJuros",
                    add_id="addOutroJuros",
                    listagem_id="listagemJurosCombinados",
                    valor=tabela_dom,
                    data_str=data_in,
                    label_esperado=_LABEL_JUROS.get(tabela_dom, tabela_dom),
                    contexto=f"Juros fase {idx+1} ({tabela_in})",
                    checkbox_id="combinarOutroJuros",
                )
                desc_log = f" [{desc}]" if desc else ""
                if ok_juros:
                    self.log(f"  ✓ Juros fase {idx+1}: {tabela_in} a partir de {data_in or '(início)'}{desc_log}")
                else:
                    self.log(f"  🛑 Juros fase {idx+1} ({tabela_in}@{data_in}) NÃO persistiu após 3 tentativas")

        # ── Trocar para Aba "Dados Específicos" (onde estão baseDeJurosDasVerbas,
        # indiceDeCorrecaoDoFGTS, custas, previdência privada). A aba tem id
        # `tabDadosEspecificos`. Em rich:tabPanel com switchType=client, basta
        # clicar no header da aba.
        try:
            _clicked = self._page.evaluate("""() => {
                // Procurar header da aba "Dados Específicos"
                const headers = [...document.querySelectorAll('td.rich-tab-header, .rich-tabhdr')];
                for (const h of headers) {
                    const txt = (h.textContent||'').trim();
                    if (/Dados\\s+Espec[íi]ficos/i.test(txt)) {
                        h.click();
                        return true;
                    }
                }
                // Fallback: tentar clicar via link interno
                const link = document.querySelector('a[id$="tabDadosEspecificos"]');
                if (link) { link.click(); return 'link'; }
                return false;
            }""")
            if _clicked:
                self._aguardar_ajax(1500)
                self.log(f"  ✓ trocou para aba Dados Específicos ({_clicked})")
        except Exception as e:
            self.log(f"  ⚠ troca de aba falhou: {e}")

        # ── Base de Juros das Verbas (aba 2) ─────────────────────────────────
        base_val = _BASE_JUROS_MAP.get(c.base_juros_verbas, c.base_juros_verbas)
        self._selecionar("baseDeJurosDasVerbas", base_val)

        # ── FGTS: Correção (ID real: indiceDeCorrecaoDoFGTS — radio) ─────────
        fgts_c = getattr(c, "fgts", None)
        if fgts_c:
            fc_raw = (
                fgts_c.get("indice_correcao") if isinstance(fgts_c, dict)
                else getattr(fgts_c, "indice_correcao", None)
            )
            if fc_raw:
                self._marcar_radio("indiceDeCorrecaoDoFGTS", _FGTS_CORR_MAP.get(fc_raw, fc_raw))

        # ── Lei 11.941/2009 (CS) ─────────────────────────────────────────────
        lei11941 = getattr(c, "lei_11941", None)
        if lei11941:
            lei_ativa = (
                lei11941.get("correcao_ativa", False) if isinstance(lei11941, dict)
                else getattr(lei11941, "correcao_ativa", False)
            )
            self._marcar_checkbox("lei11941", bool(lei_ativa))

        # ── Previdência Privada ──────────────────────────────────────────────
        pp = getattr(c, "previdencia_privada", None)
        if pp:
            aplicar_juros_pp = (
                pp.get("aplicar_juros", False) if isinstance(pp, dict)
                else getattr(pp, "aplicar_juros", False)
            )
            indice_pp = (
                pp.get("indice_correcao") if isinstance(pp, dict)
                else getattr(pp, "indice_correcao", None)
            )
            self._marcar_checkbox("jurosPrevidenciaPrivada", bool(aplicar_juros_pp))
            if indice_pp:
                _pp_map = {"UTILIZAR_INDICE_TRABALHISTA": "TRABALHISTA"}
                self._selecionar("indicePrevidenciaPrivada", _pp_map.get(indice_pp, "TRABALHISTA"))

        # ── Custas ───────────────────────────────────────────────────────────
        custas_c = getattr(c, "custas", None)
        if custas_c:
            corr_ativa = (
                custas_c.get("correcao_ativa", False) if isinstance(custas_c, dict)
                else getattr(custas_c, "correcao_ativa", False)
            )
            juros_ativos = (
                custas_c.get("juros_ativos", False) if isinstance(custas_c, dict)
                else getattr(custas_c, "juros_ativos", False)
            )
            indice_custas = (
                custas_c.get("indice_correcao") if isinstance(custas_c, dict)
                else getattr(custas_c, "indice_correcao", None)
            )
            self._marcar_checkbox("atualizarCustas", bool(corr_ativa))
            if corr_ativa:
                self._aguardar_ajax(2000)
                if indice_custas:
                    _c_map = {"UTILIZAR_INDICE_TRABALHISTA": "TRABALHISTA"}
                    self._selecionar("indiceCustas", _c_map.get(indice_custas, "TRABALHISTA"))
            self._marcar_checkbox("jurosCustas", bool(juros_ativos))

        self._clicar("salvar")
        self._aguardar_ajax(8000)
        self._aguardar_operacao_sucesso(timeout_ms=10000, bloqueante=False)
        self.log("Fase 13 concluída")

    def fase_liquidar_e_exportar(self) -> str | None:
        """Liquida o cálculo e baixa o arquivo .PJC final."""
        self.log("Fase 14 — Liquidar + Exportar")
        self._sonda_escopo("B-pre-liquidar")

        # ── 14.0 GUARD anti-PJC-fantasma (#73, ONASSES 0000495-10, 18/06/2026) ──
        # Se a sentença tem verbas mas a fase de Verbas abortou (ex.: "Execution
        # context was destroyed" no loop Manual), o cálculo fica SEM NENHUMA verba
        # e exportar produz um PJC-fantasma (~6KB) que o bot reportava como
        # "sucesso" — pior que travar, porque o PJC inválido passa despercebido.
        # Conferir a listagem de verbas ANTES de liquidar: se esperávamos verbas
        # e a listagem está VAZIA, NÃO exportar — falhar alto (retorna None →
        # webapp não vê PJC_GERADO → run marcado como falha).
        try:
            _esperadas = len(self.previa.verbas_principais or [])
        except Exception:
            _esperadas = 0
        if _esperadas > 0:
            def _contar_verbas_listadas() -> int:
                try:
                    self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1000)
                    _snap = self.capturar_snapshot_listagem_verbas()
                    if not isinstance(_snap, dict):
                        return -1
                    return len(_snap.get("linhas", []) or [])
                except Exception as _e:
                    self.log(f"  ⚠ guard verbas: falha ao contar listagem: {str(_e)[:120]}")
                    return -1
            _n = _contar_verbas_listadas()
            if _n == 0:
                # double-check: re-navegar e recontar (evita falso-positivo por
                # listagem que não renderizou na 1ª passada)
                _n = _contar_verbas_listadas()
            self.log(f"  [DIAG-liq] verbas esperadas={_esperadas} listadas={_n}")
            if _n == 0:
                self.log(
                    "  🛑 ABORTANDO liquidação/exportação: a sentença tem "
                    f"{_esperadas} verba(s) mas a listagem do cálculo está VAZIA "
                    "(a fase de Verbas falhou — provável 'Execution context "
                    "destroyed'). Exportar agora geraria um PJC inválido sem "
                    "verbas. Run marcado como FALHA — re-execute para retomar."
                )
                return None

        # ── 14.0b ESCOPO DEFERIDO — aplicar AQUI, imediatamente antes do
        # Liquidar (#80-CM). NÃO mover de volta para o fim da Fase 4.
        #
        # Diagnóstico por sondas (0000772-26, 04/09/2026, DIAG_ESCOPO):
        #   A (fim da Fase 4, pós-filtro)  → 20/12/2022 ativo=False val='0,00'
        #   B (início da Fase 14)          → 20/12/2022 ativo=True  val=''
        #   C (pós-liquidação)             → 20/12/2022 ativo=True  val='1.084,11'
        #
        # O save do filtro PERSISTE (A confirma, em navegação nova). Quem o
        # desfaz são os **Regerar Ocorrências GLOBAIS** que rodam entre as duas
        # fases (correções pós-Recentes, 'Regerar pós-ocorrências SALDO DE
        # SALÁRIO', 'Regerar Férias'): desde o #76c o Regerar marca
        # `selecionarTodos` — sem isso ele é no-op —, então regerar por causa de
        # QUALQUER verba recria as ocorrências do 13º e reativa as competências
        # não deferidas. Entre B e o Liquidar não há Regerar algum (verificado
        # no log), por isso este é o único ponto seguro do fluxo.
        try:
            for _v in (self.previa.verbas_principais or []):
                if getattr(_v.parametros, "janela_ocorrencias_inicio", None):
                    self._filtrar_ocorrencias_por_janela(_v)
                # #80-CX: férias — escopo por período aquisitivo (chave = índice
                # da linha; a data é ambígua quando duas ocorrências a dividem)
                if getattr(_v.parametros, "caracteristica", None) == "FERIAS":
                    try:
                        self._filtrar_ferias_por_periodo_aquisitivo(_v)
                    except Exception as _ef:
                        self.log(f"  ⚠ #80-CX férias: {str(_ef)[:140]}")
        except Exception as _e:
            self.log(f"  ⚠ escopo deferido pré-Liquidar: {str(_e)[:150]}")
        # Devido/Pago por competência (`ocorrencias_override.valores_mensais`):
        # ÚLTIMA edição da verba — depois de todo Regerar e dos filtros acima.
        for _v in (self.previa.verbas_principais or []):
            try:
                self._aplicar_valores_mensais_principal(_v)
            except Exception as _e:
                self.log(f"  🛑 ocorrências por competência de '{_v.nome_pjecalc}': {str(_e)[:150]}")
                self._registrar_pendencia_ocorrencias(
                    _v.nome_pjecalc or "?", "—", f"erro ao aplicar: {str(_e)[:100]}")
        self._sonda_escopo("B2-pos-filtro-pre-liquidar")
        # #80-EG (0000448-36, 3ª execução, 09/10/2026): os saves das grades de
        # escopo (13º janela + férias #80-CX, um atrás do outro) deixam o
        # servidor regerando; a âncora Verbas logo em seguida pegou
        # LockTimeout (template-conteudo.xhtml rendered=emModoListagem) e matou
        # a conversa — o Liquidar abriu SEM registro e o POST deu 500
        # (liquidacao.xhtml #{registro.data}: 'registro' resolved to null).
        # Fechar+Reabrir dá conversa NOVA com o cálculo commitado (mesmo
        # remédio do "Fechar (pré-Liquidar)" que roda ANTES dos filtros).
        if getattr(self, "_filtros_escopo_salvaram", False):
            try:
                self._aguardar_servidor_ocioso(contexto="pós-filtros de escopo (#80-EG)")
                self._fechar_e_reabrir_calculo("pós-filtros de escopo (#80-EG)")
            except Exception as _e:
                self.log(f"  ⚠ Fechar+Reabrir pós-filtros de escopo: {str(_e)[:120]}")

        # ── 14a. Navegar para Liquidar via sidebar JSF ─────────────────────
        # Sempre passar pelo Dados do Cálculo primeiro para garantir que
        # estamos no contexto do cálculo (sidebar Operações renderiza).
        self.log(f"  [DIAG-liq] conv_id no início: {self._calculo_conversation_id}")
        # #80-DX (0000348-36, 29/09/2026): âncora = Verbas por CLIQUE (Seam
        # init) — o mesmo padrão do Fechar (#80-AW). A âncora antiga (Dados do
        # Cálculo por URL direta) deixava o click do Liquidar inerte (#80-AU)
        # e, neste caso, o POST de calculo.jsf foi redirecionado a
        # logon.jsf → principal.jsf: 180s perdidos + conversa descartada.
        try:
            self._aguardar_servidor_ocioso(contexto="âncora Liquidar (#80-DX)")
            if not self._navegar_menu_via_click("li_calculo_verbas"):
                self._navegar_menu("li_calculo_verbas")
                self._navegar_menu_via_click("li_calculo_verbas")
            self._page.wait_for_selector("#li_operacoes_liquidar", state="attached", timeout=20000)
        except Exception as _e:
            self.log(f"  ⚠ #80-DX âncora Verbas pré-Liquidar: {str(_e)[:100]}")
        self.log(f"  [DIAG-liq] conv_id após âncora Verbas: {self._calculo_conversation_id}")

        # ── 14b. Navegar para Liquidar via sidebar JSF ─────────────────────
        # #80-AY: gate ANTES do 1º click — se o servidor ainda mastiga a op
        # anterior, o click do Liquidar entra direto na contenção de lock.
        self._aguardar_servidor_ocioso(contexto="pré-click Liquidar (#80-AY)")
        # Estratégia em cascata para localizar Liquidar
        nav_ok = self._page.evaluate(
            """() => {
                // 1. li#li_operacoes_liquidar > a (ID confirmado em ambas versões)
                const li1 = document.getElementById('li_operacoes_liquidar');
                if (li1) {
                    const a = li1.querySelector('a');
                    if (a) { a.click(); return 'li_operacoes_liquidar'; }
                }
                // 2. <a> com texto exato 'Liquidar' dentro de li com 'operacoes' no id
                const links = [...document.querySelectorAll('a')];
                for (const a of links) {
                    const txt = (a.textContent || '').replace(/\\s+/g,' ').trim();
                    const li = a.closest('li');
                    if (txt === 'Liquidar' && li && li.id && li.id.includes('operacoes')) {
                        a.click();
                        return 'text-li-operacoes';
                    }
                }
                // 3. Qualquer <a> com texto 'Liquidar' (último recurso)
                for (const a of links) {
                    const txt = (a.textContent || '').replace(/\\s+/g,' ').trim();
                    if (txt === 'Liquidar' && a.id && (a.id.includes('menu') || a.id.includes('j_id'))) {
                        a.click();
                        return 'text-any';
                    }
                }
                return null;
            }"""
        )
        if not nav_ok:
            self.log("  ⚠ Sidebar 'Liquidar' não localizado — tentando URL nav")
            try:
                if self._calculo_conversation_id:
                    url_liq = (
                        f"{self.pjecalc_url}/pages/calculo/liquidacao.jsf"
                        f"?conversationId={self._calculo_conversation_id}"
                    )
                    self._page.goto(url_liq, wait_until="domcontentloaded", timeout=15000)
                    self._aguardar_ajax(15000)
                    self._capturar_conversation_id()
                    nav_ok = "url-nav-fallback"
            except Exception as e:
                self.log(f"  ⚠ URL nav Liquidar: {e}")
        if not nav_ok:
            raise RuntimeError("Sidebar 'Liquidar' não localizado")
        self.log(f"  ✓ Navegação Liquidar via: {nav_ok}")
        # #80-AY (0000544-51, 6 runs + java.log): o iniciar() do
        # apresentadorLiquidacao é @Synchronized e, em cálculo PESADO (8 verbas
        # + 11 reflexos), demora MINUTOS (Drools). O 1º click pega o lock e
        # trabalha; cada RE-CLICK estoura LockTimeoutException (~1s) engolida
        # no AJAX — página parada, sem mensagem, e os retries ALIMENTAVAM a
        # contenção (mesmo padrão #80-G/V). Fix: clicar UMA vez e ESPERAR
        # PACIENTEMENTE (poll até ~3min) a navegação acontecer, SEM re-click.
        self.log("  ⏳ #80-AY aguardando iniciar() da Liquidação (lock @Synchronized, até 180s)...")
        for _p in range(1, 19):  # 18 × 10s ≈ 180s
            self._page.wait_for_timeout(10000)
            if "liquidacao.jsf" in (self._page.url or ""):
                break
            if _p % 6 == 0:
                self.log(f"  ⏳ #80-AY ainda aguardando Liquidação carregar ({_p*10}s)...")
        self._aguardar_ajax(15000)
        self._page.wait_for_timeout(2000)

        # ── 14b'. #80-AU — VERIFICAR que a navegação ACONTECEU (NÃO REVERTER)
        # Bug reprodutível (0000544-51, 2/2 runs): o JS a.click() no
        # li_operacoes_liquidar era disparado mas a página FICAVA em
        # calculo.jsf (Dados) — a navegação anterior tinha sido por URL-nav
        # direto, que NÃO inicializa o bean Seam (limitação documentada), e o
        # click ficava INERTE. O bot assumia sucesso e falhava 90s depois com
        # 'Botão não encontrado: liquidar'. Verificar a URL e recuperar:
        # (1) re-init do sidebar via CLICK (Seam @Begin) + re-click NATIVO
        #     (trusted event — invariante 3) no Liquidar;
        # (2) fallback URL goto liquidacao.jsf?conversationId.
        # Sucesso REAL = página de liquidação COM FORM (radios/botão) — a URL
        # sozinha engana: goto liquidacao.jsf carrega a página VAZIA (bean
        # ApresentadorLiquidacao não inicializa por URL — run v3: n_radios=0,
        # 'Botão não encontrado: liquidar').
        def _form_liquidacao_ok() -> bool:
            try:
                self._page.wait_for_selector(
                    "input[id$=':liquidar'], "
                    "input[type='radio'][id*='indicesAcumulados']",
                    state="attached", timeout=15000,
                )
                return True
            except Exception:
                return False

        _liq_ok = ("liquidacao.jsf" in (self._page.url or "")) and _form_liquidacao_ok()
        if not _liq_ok:
            # #80-AW: espelhar o padrão do FECHAR (que funciona TODA vez):
            # ancorar em verba-calculo.jsf via CLICK (Seam init) e dar JS CLICK
            # no li_operacoes_liquidar (JS click funciona em âncora de menu
            # colapsado; click NATIVO exige visibilidade e falhava). Run v3
            # provou: JS click direto de calculo.jsf (Dados) é inerte; do
            # verba-calculo click-navegado, o Fechar navega sempre.
            _diag_menu_logado = False
            for _t in range(1, 4):
                self.log(
                    f"  ↻ #80-AW Liquidar não carregou (url={self._page.url[-50:]}) "
                    f"— re-âncora verba-calculo + JS click (tentativa {_t}/3)"
                )
                try:
                    self._aguardar_servidor_ocioso(contexto="pré-Liquidar (#80-AW)")
                    if not self._navegar_menu_via_click("li_calculo_verbas"):
                        self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1500)
                    # #80-AX DIAG (uma vez): anatomia do menu Operações — ground
                    # truth de por que o click é inerte (li ausente? invisível?
                    # onclick de que tipo?).
                    if not _diag_menu_logado:
                        try:
                            _anat = self._page.evaluate(
                                """() => [...document.querySelectorAll("li[id*='peracoes']")]
                                    .map(li => { const a = li.querySelector('a');
                                        return {id: li.id, vis: li.offsetParent !== null,
                                            aId: a ? (a.id || '-') : null,
                                            txt: a ? (a.textContent||'').trim().slice(0,18) : null,
                                            href: a ? (a.getAttribute('href')||'').slice(0,35) : null,
                                            oc: a ? ((a.getAttribute('onclick')||'').slice(0,90) || null) : null}; })"""
                            )
                            self.log(f"  🔎 #80-AX menu Operações: {_anat}")
                        except Exception:
                            pass
                        _diag_menu_logado = True
                    self._navegar_menu_via_click("li_operacoes_liquidar")
                    # #80-AY: poll paciente pós-click (iniciar() @Synchronized
                    # demora minutos em cálculo pesado) — re-click realimenta
                    # a contenção de lock; esperar é a única jogada correta.
                    for _p in range(1, 10):  # 9 × 10s ≈ 90s por tentativa
                        self._page.wait_for_timeout(10000)
                        if "liquidacao.jsf" in (self._page.url or ""):
                            break
                    # #80-AX estratégias extras se o JS click não navegou:
                    # (D) onclick-exec via new Function (padrão do bot p/ links
                    #     A4J); (E) jsfcljs manual pelo id do <a> (POST completo).
                    if "liquidacao.jsf" not in (self._page.url or ""):
                        _r = self._page.evaluate(
                            """() => {
                                const li = document.getElementById('li_operacoes_liquidar');
                                const a = li ? li.querySelector('a') : null;
                                if (!a) return 'sem-a';
                                const oc = a.getAttribute('onclick');
                                if (oc) { try { new Function(oc).call(a); return 'onclick-exec'; } catch(e) { return 'oc-erro:'+e.message.slice(0,50); } }
                                if (a.id && typeof jsfcljs === 'function' && document.forms[0]) {
                                    jsfcljs(document.forms[0], {[a.id]: a.id}, '');
                                    return 'jsfcljs:'+a.id;
                                }
                                if (a.href && !a.href.endsWith('#')) { location.href = a.href; return 'href-nav'; }
                                return 'sem-estrategia';
                            }"""
                        )
                        self.log(f"  ↪ #80-AX estratégia extra Liquidar: {_r}")
                        # #80-DX: o onclick-exec NAVEGOU (access log: GET
                        # liquidacao.jsf 10:40:13 e 10:41:48), mas a URL era
                        # lida 2s depois, antes do novo documento comitar — o
                        # bot declarava falha e SAÍA da Liquidação. Poll da URL.
                        for _q in range(60):  # até ~30s
                            if "liquidacao.jsf" in (self._page.url or ""):
                                break
                            self._page.wait_for_timeout(500)
                        self._aguardar_ajax(12000)
                        self._page.wait_for_timeout(2000)
                    # #80-AX-2: se o submit rodou mas a URL não mudou, o servidor
                    # provavelmente RECUSOU abrir a Liquidação (validação/
                    # pendência) devolvendo a MESMA view com mensagem JSF que
                    # não líamos — capturar as mensagens é o ground truth.
                    if "liquidacao.jsf" not in (self._page.url or ""):
                        try:
                            _msgs = self._page.evaluate(
                                """() => [...document.querySelectorAll(
                                    '.rf-msgs-sum, .rf-msgs-detail, .rich-messages li, '
                                    + \"span[id$='Erro'], .mensagemErro, .rich-message-detail, \"
                                    + '.errorMessage, li.rich-msgs-err')]
                                    .map(e => (e.textContent||'').trim())
                                    .filter(t => t.length > 3).slice(0, 8)"""
                            )
                            if _msgs:
                                self.log(f"  🔎 #80-AX-2 mensagens JSF pós-click Liquidar: {_msgs}")
                            else:
                                self.log("  🔎 #80-AX-2 sem mensagens JSF visíveis pós-click")
                        except Exception:
                            pass
                except Exception as _e:
                    self.log(f"  ⚠ #80-AW tentativa {_t}: {str(_e)[:100]}")
                if "liquidacao.jsf" in (self._page.url or "") and _form_liquidacao_ok():
                    _liq_ok = True
                    break
        if not _liq_ok:
            # Última cartada: conversa pode estar exaurida — reabrir via
            # Recentes (conv fresca edit-mode) e repetir o padrão do Fechar.
            self.log("  ↪ #80-AW última cartada: reabrir via Recentes + JS click Liquidar")
            try:
                if self._reabrir_calculo_via_recentes():
                    if not self._navegar_menu_via_click("li_calculo_verbas"):
                        self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1500)
                    self._navegar_menu_via_click("li_operacoes_liquidar")
                    self._page.wait_for_timeout(2000)
                    _liq_ok = ("liquidacao.jsf" in (self._page.url or "")) and _form_liquidacao_ok()
            except Exception as _e:
                self.log(f"  ⚠ #80-AW Recentes+Liquidar: {str(_e)[:100]}")
        if not _liq_ok:
            raise RuntimeError(
                "#80-AU/AW: página de Liquidação NÃO carregou o form (radios/"
                f"botão) após click, re-âncoras e Recentes (url: {self._page.url[-70:]}). "
                "Re-execute a automação."
            )
        self.log("  ✓ #80-AU página de Liquidação confirmada (liquidacao.jsf + form)")

        # ── 14c. Preencher form de Liquidação ──────────────────────────────
        liq = self.previa.liquidacao
        if liq.data_de_liquidacao:
            self._preencher("dataDeLiquidacaoInputDate", liq.data_de_liquidacao, obrigatorio=False)

        # Aguardar render completo da página de Liquidação. AJAX inicial após
        # navegação pelo sidebar pode levar até 15s — sem este wait, radios
        # ainda não estão no DOM e o diagnóstico volta vazio.
        try:
            self._page.wait_for_selector(
                "input[type='radio'][id*='indicesAcumulados'], "
                "input[type='radio'][name*='indicesAcumulados']",
                state="attached", timeout=15000
            )
            self.log("  ✓ Radios indicesAcumulados renderizados no DOM")
        except Exception:
            self.log("  ⚠ Radios indicesAcumulados não apareceram em 15s — diagnóstico:")
            # Dump completo da página para entender o que falta
            try:
                _dump = self._page.evaluate(
                    """() => ({
                        url: location.href.split('?')[0].split('/').pop(),
                        n_radios: document.querySelectorAll('input[type=radio]').length,
                        n_inputs: document.querySelectorAll('input').length,
                        ids_radios: [...document.querySelectorAll('input[type=radio]')]
                            .map(r => r.id||r.name).slice(0,10),
                        title: document.title,
                        msgs: [...document.querySelectorAll('.rf-msgs,.rich-messages,.error,.warning')]
                            .map(e => (e.textContent||'').trim().slice(0,80)).filter(Boolean).slice(0,5)
                    })"""
                )
                self.log(f"  [DIAG-liq-radios] {_dump}")
            except Exception:
                pass

        # Diagnóstico: dumpar radios indicesAcumulados na página atual
        radios_diag = self._page.evaluate(
            """() => {
                return [...document.querySelectorAll('input[type="radio"]')]
                    .filter(r => (r.id||'').includes('indicesAcumulados') || (r.name||'').includes('indicesAcumulados'))
                    .map(r => {
                        const label = document.querySelector(`label[for="${r.id.replace(/[^\\w-]/g, c => '\\\\' + c)}"]`);
                        return {id: r.id, name: r.name, value: r.value, label: label ? label.textContent.replace(/\\s+/g, ' ').trim() : null};
                    });
            }"""
        )
        if radios_diag:
            self.log(f"  📋 Radios indicesAcumulados disponíveis: {radios_diag}")

        if liq.indices_acumulados:
            self._marcar_radio("indicesAcumulados", liq.indices_acumulados)
            # Fallback: se ainda não marcou, clicar no primeiro radio (default = MES_SUBSEQUENTE_AO_VENCIMENTO)
            try:
                already_checked = self._page.evaluate(
                    """() => [...document.querySelectorAll('input[type="radio"]')]
                        .filter(r => (r.id||'').includes('indicesAcumulados') || (r.name||'').includes('indicesAcumulados'))
                        .some(r => r.checked)"""
                )
                if not already_checked:
                    clicou = self._page.evaluate(
                        """() => {
                            const r = [...document.querySelectorAll('input[type="radio"]')]
                                .filter(r => (r.id||'').includes('indicesAcumulados') || (r.name||'').includes('indicesAcumulados'))[0];
                            if (r) { r.click(); return r.value; }
                            return null;
                        }"""
                    )
                    if clicou:
                        self.log(f"  ✓ radio indicesAcumulados marcado no primeiro (fallback): {clicou}")
            except Exception as e:
                self.log(f"  ⚠ fallback indicesAcumulados: {e}")

        # ── 14d. Clicar Liquidar e aguardar (não-bloqueante, padrão Calc Machine) ──
        self.log("  → Clicando no botão de liquidar...")
        self._clicar("liquidar")
        self.log("  → Liquidação iniciada, aguardando término (pode demorar para cálculos grandes)...")
        # Aguardar a mensagem "Operação realizada" — se não vier em 90s, prosseguir
        # com aviso (igual Calc Machine). NÃO travar a automação na liquidação.
        try:
            self._page.wait_for_load_state("networkidle", timeout=90000)
        except Exception:
            self.log("  ⚠ Liquidação ainda em processamento (network não estabilizou em 90s) — prosseguindo")
        sucesso_liq = self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
        if not sucesso_liq:
            erro = self._verificar_erro_jsf()
            if erro:
                self.log(f"  ⚠ JSF reportou erro: {erro[:200]}")

        # Verificar resultado da liquidação. A página liquidacao.xhtml renderiza
        # uma seção "Pendências do Cálculo" SEMPRE que houver erros OU alertas,
        # com:
        #   <input id="*:totalErros"   value="N"> — bloqueantes (X vermelho)
        #   <input id="*:totalAlertas" value="N"> — não-bloqueantes (⚠ amarelo)
        # Cada item de pendência tem class:
        #   .validacaoErro   → bloqueante (impede a liquidação)
        #   .validacaoAlerta → não impede (informativo)
        #   .validacaoSucesso → "não há pendências" (liquidação OK)
        #
        # CRÍTICO: a automação SÓ deve travar e oferecer edição manual quando
        # totalErros > 0. Alertas amarelos não impedem a liquidação e devem
        # ser apenas registrados no log.
        _JS_LIQ = """() => {
            // ─ Totalizadores da tela liquidacao.xhtml ─────────────────────
            const totErrosEl = document.querySelector('input[id$=":totalErros"], input[id$="totalErros"]');
            const totAlertasEl = document.querySelector('input[id$=":totalAlertas"], input[id$="totalAlertas"]');
            const totalErros = totErrosEl ? (parseInt(totErrosEl.value, 10) || 0) : null;
            const totalAlertas = totAlertasEl ? (parseInt(totAlertasEl.value, 10) || 0) : null;

            // ─ Itens de erro (bloqueantes) e alerta (não bloqueantes) ─────
            const erros = [...document.querySelectorAll('.validacaoErro')]
                .map(el => (el.textContent || '').replace(/\\s+/g, ' ').trim())
                .filter(t => t && !/^erro:\\s*impede/i.test(t));  // exclui legenda
            const alertas = [...document.querySelectorAll('.validacaoAlerta')]
                .map(el => (el.textContent || '').replace(/\\s+/g, ' ').trim())
                .filter(t => t && !/^alerta:\\s*n[ãa]o impede/i.test(t));  // exclui legenda
            const sucesso_painel = !!document.querySelector('.validacaoSucesso');

            // ─ Mensagens JSF complementares (rf-msgs) ─────────────────────
            const msgs = [...document.querySelectorAll('.rf-msgs-detail,.rf-msgs-sum,.ui-messages-error-summary,.rich-messages-label')]
                .map(e => (e.textContent||'').trim()).filter(t => t).slice(0, 10);
            const msgs_lower = msgs.map(m => m.toLowerCase()).join('\\n');
            const has_sucesso_msg = msgs.some(m =>
                /opera[cç][ãa]o realizada com sucesso/i.test(m)
                || /liquida[cç][ãa]o realizada/i.test(m)
            );
            const body = document.body?.textContent || '';
            const has_real_error =
                body.includes('HTTP Status 500')
                || body.includes('NullPointerException')
                || body.toLowerCase().includes('erro inesperado')
                || msgs_lower.includes('erro:');

            return {
                totalErros, totalAlertas,
                erros: [...new Set(erros)].slice(0, 30),
                alertas: [...new Set(alertas)].slice(0, 30),
                sucesso_painel,
                msgs, tem_erro_500: has_real_error, tem_sucesso: has_sucesso_msg
            };
        }"""
        _liq_result = self._page.evaluate(_JS_LIQ)

        # Normalizar: se a tela renderizou totalizadores, usamos eles como
        # fonte da verdade. Se ainda não renderizou (race AJAX), usamos só
        # mensagens JSF como fallback.
        _tE = _liq_result['totalErros']
        _tA = _liq_result['totalAlertas']
        _erros_lista = _liq_result['erros'] or []
        _alertas_lista = _liq_result['alertas'] or []
        self.log(
            f"  [DIAG-liquidar] totalErros={_tE} totalAlertas={_tA} "
            f"painel_sucesso={_liq_result['sucesso_painel']} "
            f"msg_sucesso={_liq_result['tem_sucesso']} "
            f"erro_500={_liq_result['tem_erro_500']}"
        )
        self._sonda_escopo("C-pos-liquidar")
        if _erros_lista:
            self.log(f"  [DIAG-liquidar] erros[{len(_erros_lista)}]: {_erros_lista[:3]}")
        if _alertas_lista:
            self.log(f"  [DIAG-liquidar] alertas[{len(_alertas_lista)}]: {_alertas_lista[:3]}")

        # Decisão:
        #   - Erro 500 / NPE → falha técnica (raise sem oferecer edição manual)
        #   - Sucesso explícito (mensagem JSF OU painel.validacaoSucesso) → OK
        #   - totalErros > 0 → BLOQUEANTE → oferecer edição manual com lista de erros
        #   - totalErros == 0 (com ou sem alertas) → prosseguir; alertas só são logados
        if _liq_result['tem_erro_500']:
            # #80-BX (0000852-87, 22/07/2026) — NÃO REVERTER: o 500 aqui era
            # "identifier 'registro' resolved to null" — a CONVERSA da página
            # morreu durante a liquidação LONGA (16 verbas, Drools por
            # minutos), mas o processamento continua/commita server-side. Em
            # vez de desistir, reabrir via Recentes (conversa fresca),
            # re-liquidar com o servidor calmo e re-avaliar (×6, 60s entre).
            _bx_ok = False
            # #80-BY-20 (runs 10-11 MARCELA): com 26 reflexos ativos a
            # liquidação computa por 20-30min; reabrir cedo INTERROMPE o
            # Drools (lição do próprio #80-BX-2) e o botão nunca renderiza em
            # 3min. Espera LONGA antes do 1º reopen + espaçamento maior.
            self.log("  ⏳ #80-BY-20 liquidação pesada em curso — aguardando 5min antes do 1º reopen")
            self._page.wait_for_timeout(300000)
            for _bx in range(1, 7):
                self.log(f"  ⚠ #80-BX erro técnico no render da liquidação — reopen {_bx}/6 em 120s")
                self._page.wait_for_timeout(120000)
                try:
                    self._aguardar_servidor_ocioso(contexto=f"#80-BX reopen {_bx}")
                    if not self._fechar_e_reabrir_calculo(f"#80-BX pós-500 liquidação ({_bx}/6)"):
                        continue
                    self._navegar_menu_via_click("li_operacoes_liquidar")
                    self._aguardar_ajax(10000)
                    self._page.wait_for_timeout(3000)
                    _liq_result = self._page.evaluate(_JS_LIQ)
                    if _liq_result['tem_erro_500'] or (
                        _liq_result['totalErros'] is None
                        and not _liq_result['sucesso_painel']
                        and not _liq_result['tem_sucesso']
                    ):
                        # página aberta mas sem resultado — re-liquidar em
                        # servidor calmo. ⚠ #80-BX-2 (2ª run 0000852-87):
                        # esperar só 60s e REABRIR interrompia a própria
                        # liquidação (16 verbas = minutos de Drools; BX1-6
                        # sempre None). POLL PACIENTE NO LUGAR: até 8min,
                        # sem navegar, re-avaliando a cada 15s.
                        try:
                            # #80-BX-3 (3ª run 0000852-87): pós-reopen a página
                            # ainda está no iniciar() (@Synchronized) — o botão
                            # liquidar demora a existir; o _clicar lançava e o
                            # except engolia (6 reopens sem NUNCA re-liquidar).
                            # Esperar o form real até 3min; se não vier, log e
                            # próximo reopen.
                            _btn_liq = False
                            # #80-BY-20: 3min → 10min (o iniciar() espera o
                            # lock da liquidação pesada liberar)
                            for _bw in range(1, 61):
                                if self._page.locator(
                                    "input[id$=':liquidar'], a[id$=':liquidar']"
                                ).count() > 0:
                                    _btn_liq = True
                                    break
                                self._page.wait_for_timeout(10000)
                            if not _btn_liq:
                                self.log("    ⚠ #80-BX-3 botão liquidar não apareceu em 10min — próximo reopen")
                                continue
                            try:
                                _liq_cfg = getattr(self.previa, "liquidacao", None)
                                _iac = getattr(_liq_cfg, "indices_acumulados", None) if _liq_cfg else None
                                if _iac:
                                    self._marcar_radio("indicesAcumulados", _iac)
                            except Exception:
                                pass
                            self._clicar("liquidar")
                            self._aguardar_ajax(10000)
                            for _pp in range(1, 33):
                                self._page.wait_for_timeout(15000)
                                _liq_result = self._page.evaluate(_JS_LIQ)
                                if (_liq_result['tem_erro_500']
                                        or _liq_result['totalErros'] is not None
                                        or _liq_result['sucesso_painel']
                                        or _liq_result['tem_sucesso']):
                                    self.log(f"    ⏳ #80-BX-2 conclusivo após ~{_pp*15}s de poll")
                                    break
                        except Exception:
                            pass
                    self.log(
                        f"  [DIAG-liquidar/BX{_bx}] totalErros={_liq_result['totalErros']} "
                        f"painel={_liq_result['sucesso_painel']} erro_500={_liq_result['tem_erro_500']}"
                    )
                    if not _liq_result['tem_erro_500'] and (
                        _liq_result['totalErros'] is not None
                        or _liq_result['sucesso_painel'] or _liq_result['tem_sucesso']
                    ):
                        _bx_ok = True
                        _tE = _liq_result['totalErros']
                        _tA = _liq_result['totalAlertas']
                        _erros_lista = _liq_result['erros'] or []
                        _alertas_lista = _liq_result['alertas'] or []
                        self.log(f"  ✓ #80-BX liquidação recuperada pós-500 (reopen {_bx})")
                        break
                except Exception as _e:
                    self.log(f"    ⚠ #80-BX reopen {_bx}: {str(_e)[:120]}")
            if not _bx_ok:
                raise RuntimeError(f"Liquidação retornou erro técnico: {_liq_result['msgs']}")
        if _liq_result['tem_sucesso'] or _liq_result['sucesso_painel'] or (
            _tE == 0 and _tA == 0 and not _erros_lista
        ):
            self.log("  ✓ Liquidação OK (sem pendências bloqueantes)")
            if _alertas_lista:
                self.log(f"  ⚠ {len(_alertas_lista)} alerta(s) não-bloqueante(s) registrados — não impedem a liquidação:")
                for _idx, _a in enumerate(_alertas_lista[:10], start=1):
                    self.log(f"    {_idx}. {_a[:180]}")
        elif _tE and _tE > 0:
            # CASO CRÍTICO: liquidação bloqueada por erros REAIS marcados com
            # X vermelho no painel "Pendências do Cálculo".
            self.log(f"  ✗ Liquidação BLOQUEADA — totalErros={_tE} (alertas={_tA or 0} ignorados)")
            # Erros bloqueantes têm prioridade absoluta. Mensagens JSF entram
            # como complemento se a lista de erros estiver vazia (improvável).
            pendencias = _erros_lista or _liq_result['msgs']
            # Capturar detalhes das pendências — clicar em "Verificar Pendências" ou
            # navegar para sidebar/popup com a tabela de pendências detalhadas.
            try:
                self._page.evaluate("""
                    () => {
                      // Tentar clicar em qualquer link/botão de "Verificar Pendências"
                      const cands = [...document.querySelectorAll('a, input, button')]
                        .filter(el => /verificar.*pend[êe]nc|listar.*pend[êe]nc|pend[êe]nc/i.test(
                          (el.value || el.textContent || '').trim()
                        ));
                      if (cands[0]) cands[0].click();
                    }
                """)
                self._aguardar_ajax(3000)
            except Exception:
                pass
            # Capturar TODAS as tabelas/listas de pendências detalhadas
            detalhes_pendencias: list[str] = []
            try:
                detalhes = self._page.evaluate("""() => {
                    const result = {linhas: [], tabelas: [], modal: null};
                    // Linhas de tabela com pendência (rich-table)
                    document.querySelectorAll('table.rich-table tr, table[id*="pendenc"] tr, table[id*="Pendenc"] tr').forEach(tr => {
                      const cells = [...tr.querySelectorAll('td,th')].map(c => (c.textContent||'').trim()).filter(t => t);
                      if (cells.length) result.linhas.push(cells.join(' | '));
                    });
                    // Texto de modais/dialogs
                    const modal = document.querySelector('.rf-pp-cnt, .rich-modalpanel-content, .ui-dialog-content');
                    if (modal) result.modal = (modal.textContent||'').trim().substring(0, 2000);
                    // Spans com classe de detalhe
                    document.querySelectorAll('.rich-message-detail, .rf-msg-det, .rf-msgs-det').forEach(el => {
                      const t = (el.textContent||'').trim();
                      if (t.length > 5 && t.length < 500) result.tabelas.push(t);
                    });
                    return result;
                }""")
                self.log(f"  [DIAG-pendencias] tabela_linhas={len(detalhes.get('linhas', []))}")
                for ln in (detalhes.get('linhas') or [])[:30]:
                    self.log(f"  [DIAG-pendencias] {ln[:300]}")
                    detalhes_pendencias.append(ln[:300])
                for tb in (detalhes.get('tabelas') or [])[:10]:
                    self.log(f"  [DIAG-pendencias] detail: {tb[:250]}")
                    detalhes_pendencias.append(tb[:250])
                if detalhes.get('modal'):
                    self.log(f"  [DIAG-pendencias] modal: {detalhes['modal']}")
            except Exception as e:
                self.log(f"  ⚠ Falha capturar detalhes de pendências: {e}")

            # ── RETRY: segunda tentativa após capturar pendências ────────────
            # Usuário escolheu "2 tentativas antes do link manual" — algumas
            # pendências são transitórias (race AJAX) e desaparecem ao tentar
            # de novo após pequena espera.
            if not getattr(self, "_liq_retry_done", False):
                self._liq_retry_done = True
                self.log("  → Pendências detectadas — 2ª tentativa de liquidação após 3s")
                self._page.wait_for_timeout(3000)
                try:
                    self._clicar("liquidar")
                    self._aguardar_ajax(15000)
                    self._aguardar_operacao_sucesso(timeout_ms=20000, bloqueante=False)
                    _liq2 = self._page.evaluate("""() => {
                        const totErrosEl2 = document.querySelector('input[id$=":totalErros"], input[id$="totalErros"]');
                        const totalErros2 = totErrosEl2 ? (parseInt(totErrosEl2.value, 10) || 0) : null;
                        const erros2 = [...document.querySelectorAll('.validacaoErro')]
                            .map(el => (el.textContent || '').replace(/\\s+/g, ' ').trim())
                            .filter(t => t && !/^erro:\\s*impede/i.test(t));
                        const msgs = [...document.querySelectorAll('.rf-msgs-detail,.rf-msgs-sum')]
                            .map(e => (e.textContent||'').trim()).filter(t => t);
                        return {
                            totalErros: totalErros2,
                            erros: [...new Set(erros2)].slice(0, 20),
                            ok: msgs.some(m => /opera[cç][ãa]o realizada com sucesso|liquida[cç][ãa]o realizada/i.test(m))
                                || !!document.querySelector('.validacaoSucesso'),
                        };
                    }""")
                    # Liquidação OK se sucesso explícito + nenhum erro bloqueante.
                    # totalErros pode ser null (painel não-renderizado = sem pendências).
                    _erros2 = _liq2.get('erros') or []
                    _tE2 = _liq2.get('totalErros')
                    if _liq2.get('ok') and (not _tE2 or _tE2 == 0) and not _erros2:
                        self.log("  ✓ 2ª tentativa de liquidação OK — prosseguindo para exportação")
                        sucesso_liq = True
                        pendencias = []
                    else:
                        if _erros2:
                            self.log(f"  ⚠ 2ª tentativa ainda com {len(_erros2)} erro(s) bloqueante(s)")
                            # Atualizar lista de pendências com os erros da 2ª tentativa
                            pendencias = _erros2
                        else:
                            self.log("  ⚠ 2ª tentativa não confirmou sucesso — oferecendo edição manual")
                except Exception as e:
                    self.log(f"  ⚠ Erro 2ª tentativa: {e}")

            # Se ainda houver pendência após retry → emitir evento [MANUAL_EDIT_REQUIRED]
            if pendencias:
                self._capturar_conversation_id()
                conv = self._calculo_conversation_id or "?"
                # URL passada via proxy do app (mesma origem que o frontend usa)
                edit_url = f"/pjecalc/pages/calculo/calculo.jsf?conversationId={conv}"
                # Screenshot da tela da pendência ANTES de navegar para verbas,
                # para diagnóstico humano. Path determinístico por sessão.
                try:
                    import pathlib as _pl, os as _os
                    sessao_pre = self.sessao_id or _os.environ.get("PJECALC_SESSAO_ID") or getattr(
                        self.previa, "_sessao_id", None
                    ) or "unknown"
                    snap_dir_pre = _pl.Path("/tmp/pjecalc_snapshots")
                    snap_dir_pre.mkdir(parents=True, exist_ok=True)
                    shot_path = snap_dir_pre / f"{sessao_pre}_pendencia.png"
                    self._page.screenshot(path=str(shot_path), full_page=True)
                    self.log(f"  📸 Screenshot pendência: {shot_path}")
                except Exception as e:
                    self.log(f"  ⚠ Screenshot pendência falhou: {e}")
                # Capturar snapshot INICIAL da listagem de Verbas para futuro
                # DOM-diff quando o usuário concluir a edição manual. Navega
                # primeiro para Verbas, captura, e persiste em filesystem.
                snapshot_inicial = None
                try:
                    self._navegar_menu("li_calculo_verbas")
                    self._aguardar_ajax(6000)
                    self._page.wait_for_timeout(800)
                    snapshot_inicial = self.capturar_snapshot_listagem_verbas()
                    # Persistir no sistema de arquivos para o endpoint de diff
                    # ler depois (path determinístico por sessão).
                    import json as _json, pathlib as _pl, os as _os
                    sessao = self.sessao_id or _os.environ.get("PJECALC_SESSAO_ID") or getattr(
                        self.previa, "_sessao_id", None
                    ) or "unknown"
                    # Salvar em DOIS locais: volume persistente (sobrevive restart)
                    # + /tmp (compat. com versões anteriores). O endpoint de diff
                    # busca em cascade.
                    snap_dirs = [
                        _pl.Path("data/calculations/_snapshots"),
                        _pl.Path("/app/data/calculations/_snapshots"),
                        _pl.Path("/tmp/pjecalc_snapshots"),
                    ]
                    payload_snapshot = _json.dumps({
                        "conv": conv,
                        "url": edit_url,
                        "snapshot": snapshot_inicial,
                    }, ensure_ascii=False)
                    paths_salvos: list[str] = []
                    for snap_dir in snap_dirs:
                        try:
                            snap_dir.mkdir(parents=True, exist_ok=True)
                            snap_path = snap_dir / f"{sessao}_inicial.json"
                            snap_path.write_text(payload_snapshot, encoding="utf-8")
                            paths_salvos.append(str(snap_path))
                        except Exception as _e_dir:
                            self.log(f"  ⚠ Snapshot dir {snap_dir} skipped: {_e_dir}")
                    if paths_salvos:
                        self.log(f"  ✓ Snapshot inicial salvo em {len(paths_salvos)} local(is): {paths_salvos[0]} ({len(snapshot_inicial.get('linhas', []))} verbas)")
                    else:
                        self.log("  ⚠ Nenhum local de snapshot disponível para gravar")
                except Exception as e:
                    self.log(f"  ⚠ Snapshot inicial falhou: {e}")
                payload = {
                    "url": edit_url,
                    "conversationId": conv,
                    "pendencias": pendencias[:10],
                    "detalhes": detalhes_pendencias[:30],
                    "snapshot_capturado": snapshot_inicial is not None,
                }
                # Marcador especial reconhecido pelo SSE/frontend
                import json as _json
                self.log(f"[MANUAL_EDIT_REQUIRED] {_json.dumps(payload, ensure_ascii=False)}")
                # Bloco legível com cada pendência enumerada — visível no log
                # mesmo que o frontend perca o evento [MANUAL_EDIT_REQUIRED].
                self.log("")
                self.log("┌─ 📋 PENDÊNCIAS BLOQUEANTES DA LIQUIDAÇÃO ─" + "─" * 20)
                _todas_pendencias = pendencias + [
                    d for d in detalhes_pendencias if d not in pendencias
                ]
                if not _todas_pendencias:
                    self.log("│  (PJE-Calc não retornou texto explícito — investigar logs do JBoss)")
                for _idx, _p in enumerate(_todas_pendencias[:15], start=1):
                    # Quebrar mensagens muito longas em múltiplas linhas
                    _texto = str(_p).strip()
                    if len(_texto) > 110:
                        _texto = _texto[:107] + "..."
                    self.log(f"│  {_idx:>2}. {_texto}")
                self.log("└" + "─" * 60)
                self.log("")
                self.log(
                    "  ⚠ Liquidação bloqueada por pendências. Use o link de edição manual "
                    "para corrigir os parâmetros diretamente no PJE-Calc Cidadão. Esta é a "
                    "última alternativa — todos os demais dados já foram preenchidos pela "
                    "automação; faça apenas as correções pontuais para finalizar."
                )
                # Enriquece a mensagem do RuntimeError com as 5 primeiras
                # pendências para que apareçam em [FIM DA EXECUÇÃO ERRO] também
                # — usuário não precisa rolar os logs até achar.
                _resumo_pend = " | ".join(
                    [str(p).strip()[:90] for p in _todas_pendencias[:5]]
                ) or "sem texto explícito do PJE-Calc"
                raise RuntimeError(
                    f"Liquidação bloqueada por pendências após 2 tentativas. "
                    f"Pendências: {_resumo_pend}. "
                    f"Edição manual oferecida ao usuário (painel acima)."
                )
        else:
            # Sem mensagens conclusivas — assumimos OK (alertas não-bloqueadores)
            self.log("  ✓ Liquidação OK (sem mensagens bloqueadoras)")

        # Capturar conv_id pós-liquidação — Seam pode ter redirecionado para nova conv
        self._capturar_conversation_id()
        _conv_pos_liq = self._calculo_conversation_id
        self.log(f"  [DIAG-liq] conv_id pós-liquidação: {_conv_pos_liq}")

        # ── 14d. Navegar para Exportar ─────────────────────────────────────────
        # ESTRATÉGIA: sidebar PRIMEIRO (enquanto ainda estamos na página de liquidação
        # que tem o contexto Seam correto com calculoAberto inicializado).
        # URL nav direto causa NPE Java:244 porque exportacao.jsf abre nova conv
        # sem calculoAberto. Sidebar navega dentro da conv ativa.

        def _tentar_sidebar_exportar() -> str | None:
            """Tenta clicar Exportar via sidebar; retorna chave-diagnóstico ou None."""
            resultado = self._page.evaluate(
                """() => {
                    // DIAG: dump sidebar items para diagnóstico
                    const sidebarItems = [...document.querySelectorAll('li[id^=li_]')]
                        .map(li => li.id).join(',');
                    const li1 = document.getElementById('li_operacoes_exportar');
                    if (li1) { const a = li1.querySelector('a'); if (a) { a.click(); return 'li_operacoes_exportar'; } }
                    const links = [...document.querySelectorAll('a')];
                    for (const a of links) {
                        const txt = (a.textContent || '').replace(/\\s+/g,' ').trim();
                        const li = a.closest('li');
                        if (txt === 'Exportar' && li && li.id && li.id.includes('operacoes')) {
                            a.click(); return 'text-li-operacoes';
                        }
                    }
                    for (const a of links) {
                        const txt = (a.textContent || '').replace(/\\s+/g,' ').trim();
                        if (txt === 'Exportar') { a.click(); return 'text-any:' + (a.id || 'noId').slice(0,30); }
                    }
                    // Retornar null mas com DIAG de sidebar para debug
                    return null;
                }"""
            )
            # DIAG: log sidebar state when not found
            if not resultado:
                _sidebar_diag = self._page.evaluate(
                    """() => [...document.querySelectorAll('li[id^=li_]')].map(li => li.id)"""
                )
                self.log(f"  [DIAG-sidebar-exportar] items={_sidebar_diag[:15]}")
            return resultado

        def _verificar_exportacao_ok() -> dict:
            return self._page.evaluate("""() => {
                const body = document.body?.textContent || '';
                return {
                    url: location.href.slice(-70),
                    tem_form: !!document.getElementById('formulario'),
                    tem_500: body.includes('HTTP Status 500') || body.includes('NullPointerException'),
                    tem_export_btn: !!(document.querySelector('input[id$=exportar]') ||
                        document.querySelector('input[value=Exportar]')),
                    tem_erro_5: body.includes('Erro: 5') || body.includes('erro: 5')
                };
            }""")

        nav_exp = None

        # PRE-CHECK: se estamos em liquidacao.jsf, o sidebar click NÃO navega
        # para exportacao.jsf (a conv de liquidação não transiciona para exportação).
        # Solução: Recentes reopen (→ calculo.jsf com conv fresca) ANTES do sidebar.
        # A partir de calculo.jsf a conv está em edit-mode e o sidebar navega corretamente.
        _url_atual_pre = self._page.url
        _em_liquidacao = "liquidacao.jsf" in _url_atual_pre
        if _em_liquidacao:
            self.log(f"  ℹ Pre-check: liquidacao.jsf — Recentes reopen para conv fresca pré-export (#80-T)")
            try:
                # #80-BY-10/13 (MARCELA runs 6-7): (run 6) o reopen falhava 1×
                # e o fallback usava a CONV DA LIQUIDAÇÃO → "Erro: 8"; (run 7)
                # o reopen deu conv fresca MAS o sidebar caiu em principal.jsf
                # (conv morreu com o Drools quente) e o fallback usou a conv
                # VELHA → Fase E HTTP 500. Ciclo completo REOPEN+SIDEBAR até
                # ×3, com gate de servidor ocioso antes de cada rodada — cada
                # rodada usa uma conversa NOVA.
                for _t_reo in range(1, 4):
                    self._aguardar_servidor_ocioso(contexto=f"#80-BY-10 pré-reopen export {_t_reo}")
                    ok_rec_pre = self._reabrir_calculo_via_recentes()
                    if not ok_rec_pre:
                        self.log(f"  ⏳ #80-BY-10 Recentes reopen pré-export falhou — retry {_t_reo}/3")
                        self._page.wait_for_timeout(5000)
                        continue
                    self.log(f"  ✓ Recentes reopen pré-export (conv={self._calculo_conversation_id}) — sidebar Exportar...")
                    self._aguardar_ajax(8000)
                    self._page.wait_for_timeout(1500)
                    _sid_pre = _tentar_sidebar_exportar()
                    if not _sid_pre:
                        self.log(f"  ⚠ Sidebar pós-Recentes-pre: li_operacoes_exportar não encontrado — rodada {_t_reo}/3")
                        continue
                    self._aguardar_ajax(15000)
                    self._page.wait_for_timeout(2000)
                    _diag_pre = _verificar_exportacao_ok()
                    self.log(f"  [DIAG-exp] recentes-pre+sidebar={_sid_pre} {_diag_pre}")
                    if (not _diag_pre.get('tem_500') and not _diag_pre.get('tem_erro_5')
                            and _diag_pre.get('tem_export_btn')):
                        nav_exp = f"recentes-pre+sidebar:{_sid_pre}"
                        break
                    self.log(f"  ⚠ #80-BY-13 sidebar caiu fora da exportação (rodada {_t_reo}/3) — novo reopen")
            except Exception as e_pre:
                self.log(f"  ⚠ Recentes reopen pré-export: {e_pre}")
            # Se pre-check teve sucesso, pula sidebar normal (estratégia 1) e vai direto p/ 2-4

        # 1ª tentativa: sidebar estando na página de resultado da liquidação
        # (PULADA se pré-check em liquidacao.jsf — sidebar não navega nesse estado)
        if not _em_liquidacao:
            self.log("  → Tentando nav Exportar via sidebar (pós-liquidação)...")
            try:
                nav_exp = _tentar_sidebar_exportar()
                if nav_exp:
                    self._aguardar_ajax(15000)
                    self._page.wait_for_timeout(2000)
                    _diag_exp = _verificar_exportacao_ok()
                    self.log(f"  [DIAG-exp] sidebar={nav_exp} {_diag_exp}")
                    _cond_exp = bool(_diag_exp.get('tem_500') or _diag_exp.get('tem_erro_5') or not _diag_exp.get('tem_export_btn'))
                    self.log(f"  [DEBUG-exp] tem_export_btn={_diag_exp.get('tem_export_btn')!r} cond={_cond_exp}")
                    if _cond_exp:
                        self.log("  ⚠ Sidebar→Exportar sem botão/erro — tentando URL nav")
                        nav_exp = None  # vai tentar URL nav (estratégia 2-4)
            except Exception as e:
                self.log(f"  ⚠ Sidebar exportar erro: {e}")
                nav_exp = None

        # 2ª tentativa: URL nav — #80-BY-13: usar a conv MAIS FRESCA (a do
        # reopen, quando houve), não a da liquidação (dá "Erro: 8"/500 no
        # Exportar — run 7 usou a conv velha 792 em vez da fresca 797).
        _conv_export = self._calculo_conversation_id or _conv_pos_liq
        if not nav_exp and _conv_export:
            self.log(f"  → Tentando URL nav exportacao.jsf?conversationId={_conv_export}")
            url_exp = (
                f"{self.pjecalc_url}/pages/calculo/exportacao.jsf"
                f"?conversationId={_conv_export}"
            )
            try:
                self._page.goto(url_exp, wait_until="domcontentloaded", timeout=15000)
                self._aguardar_ajax(15000)
                self._page.wait_for_timeout(1500)
                _diag_exp = _verificar_exportacao_ok()
                self.log(f"  [DIAG-exp] url-nav {_diag_exp}")
                if not _diag_exp['tem_500'] and not _diag_exp['tem_erro_5'] and _diag_exp['tem_form']:
                    nav_exp = "url-nav-direto"
            except Exception as e:
                self.log(f"  ⚠ URL nav Exportar: {e}")

        # 3ª tentativa: dados_do_calculo → sidebar novamente (re-inicializa beans)
        if not nav_exp:
            self.log("  → Tentando reabrir cálculo via Dados do Cálculo + sidebar Exportar")
            try:
                self._navegar_menu("li_calculo_dados_do_calculo")
                self._aguardar_ajax(8000)
                self._page.wait_for_timeout(1500)
                _sid3 = _tentar_sidebar_exportar()
                if _sid3:
                    self._aguardar_ajax(15000)
                    self._page.wait_for_timeout(2000)
                    _diag3 = _verificar_exportacao_ok()
                    self.log(f"  [DIAG-exp] dados+sidebar={_sid3} {_diag3}")
                    if not _diag3['tem_500'] and not _diag3['tem_erro_5']:
                        nav_exp = f"dados+sidebar:{_sid3}"
            except Exception as e:
                self.log(f"  ⚠ Tentativa 3 (dados+sidebar): {e}")

        # 4ª tentativa: principal.jsf → Recentes (pós-liquidação) → sidebar Exportar
        # Após liquidação o calc está no H2 com estado LIQUIDADO.
        # Tentar reabrir via Recentes para obter nova conv em edit-mode onde
        # calculoAberto.calculo está corretamente populado.
        if not nav_exp:
            self.log("  → Tentativa 4: principal.jsf → Recentes → conv_edit → Exportar")
            try:
                ok_rec4 = self._reabrir_calculo_via_recentes()
                if ok_rec4:
                    self.log(f"  ✓ Reaberto via Recentes — conv={self._calculo_conversation_id}")
                    # Agora navegar para o Exportar via sidebar
                    _sid4 = _tentar_sidebar_exportar()
                    if not _sid4:
                        # Sidebar pode não mostrar Exportar ainda — navegar para calculo.jsf primeiro
                        self._navegar_menu("li_calculo_dados_do_calculo")
                        self._aguardar_ajax(5000)
                        _sid4 = _tentar_sidebar_exportar()
                    if _sid4:
                        self._aguardar_ajax(15000)
                        self._page.wait_for_timeout(2000)
                        _diag4 = _verificar_exportacao_ok()
                        self.log(f"  [DIAG-exp] recentes+sidebar={_sid4} {_diag4}")
                        if not _diag4['tem_500']:
                            nav_exp = f"recentes+sidebar:{_sid4}"
                    # Fallback: URL nav com nova conv
                    if not nav_exp and self._calculo_conversation_id:
                        url_exp4 = (
                            f"{self.pjecalc_url}/pages/calculo/exportacao.jsf"
                            f"?conversationId={self._calculo_conversation_id}"
                        )
                        self._page.goto(url_exp4, wait_until="domcontentloaded", timeout=15000)
                        self._aguardar_ajax(15000)
                        self._page.wait_for_timeout(1500)
                        _diag4b = _verificar_exportacao_ok()
                        self.log(f"  [DIAG-exp] recentes+url-nav {_diag4b}")
                        if not _diag4b['tem_500'] and not _diag4b['tem_erro_5'] and _diag4b['tem_form']:
                            nav_exp = f"recentes+url-nav"
            except Exception as e4:
                self.log(f"  ⚠ Tentativa 4 (recentes pós-liq): {e4}")

        if not nav_exp:
            raise RuntimeError("Exportar não localizado após 4 tentativas (sidebar, URL-nav, dados+sidebar, recentes)")
        self.log(f"  ✓ Navegação Exportar via: {nav_exp}")

        # ── 14f. Clicar Exportar e capturar .PJC ───────────────────────────
        # Estratégia: capturar response binário via expect_response
        from datetime import datetime as _dt

        ts = _dt.now().strftime("%Y%m%d_%H%M%S")
        num_limpo = self.previa.processo.numero_processo.replace("-", "").replace(".", "")
        nome_pjc = f"PROCESSO_{num_limpo}_{ts}.pjc"
        # Usar volume persistente para sobreviver a restarts/deploys.
        # Candidatos em ordem: volume Docker mapeado → fallback /tmp (dev local).
        for _candidate in [Path("/app/data/calculations/pjc_exports"), Path("/tmp/pjecalc_exports")]:
            try:
                _candidate.mkdir(parents=True, exist_ok=True)
                out_dir = _candidate
                break
            except OSError:
                continue
        else:
            out_dir = Path("/tmp/pjecalc_exports")
            out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / nome_pjc

        try:
            # Localizar botão Exportar — cascata de seletores (v1 confirma
            # que pode ser type='submit' OU type='button'; class='botao').
            btn = None
            for sel in [
                "input[type='submit'][id$=':exportar']",
                "input[type='button'][id$=':exportar']",
                "input[id$=':exportar'][value='Exportar']",
                "input.botao[value='Exportar']",
                "input[value='Exportar'][type='submit']",
                "input[value='Exportar']",
            ]:
                loc = self._page.locator(sel)
                if loc.count() > 0 and loc.first.is_visible():
                    btn = loc.first
                    self.log(f"  → Botão Exportar: {sel}")
                    break
            if not btn:
                # Diagnóstico: dump inputs visíveis na página
                _diag = self._page.evaluate(
                    """() => [...document.querySelectorAll('input[type=submit],input[type=button]')]
                        .filter(e => e.offsetParent)
                        .map(e => `${e.id}=${e.value}`).slice(0, 15)"""
                )
                raise RuntimeError(f"Botão Exportar não encontrado. Inputs visíveis: {_diag}")

            # Fase A — CRÍTICO: expect_download PRÉ-REGISTRADO antes do clique.
            # O botão Exportar dispara um POST A4J (text/xml) que contém um
            # <script> inline com jsfcljs(...) que auto-dispara o download ZIP
            # DURANTE o processamento AJAX — antes de qualquer polling reagir.
            # expect_response capturava só o text/xml (não o ZIP); expect_download
            # é registrado antes do clique e captura o evento download corretamente.
            import pathlib as _pl
            pjc_bytes = None
            try:
                with self._page.expect_download(timeout=25000) as _dl_info:
                    btn.click(force=True)
                _dl = _dl_info.value
                _dl_path = _dl.path()
                if _dl_path:
                    pjc_bytes = _pl.Path(_dl_path).read_bytes()
                    self.log(f"  ✓ Fase A capturou .PJC via download event: {len(pjc_bytes)} bytes")
                else:
                    self.log(f"  ⚠ Fase A: download.path() vazio — tentando Fase E")
            except Exception as e_a:
                self.log(f"  ⚠ Fase A expect_download: {str(e_a)[:120]} — tentando Fase E")

            # Fase B + E: aguardar linkDownloadArquivo aparecer + disparar jsfcljs
            if not pjc_bytes:
                # Poll por linkDownloadArquivo (até 45s — server pode ser lento)
                link_ok = False
                for i in range(90):
                    if self._page.locator("[id$='linkDownloadArquivo']").count() > 0:
                        link_ok = True
                        self.log(f"  ✓ linkDownloadArquivo detectado após {i*0.5:.1f}s")
                        break
                    self._page.wait_for_timeout(500)

                if link_ok:
                    try:
                        with self._page.expect_response(
                            lambda r: (
                                "exportacao.jsf" in r.url
                                and r.request.method == "POST"
                            ),
                            timeout=60000,
                        ) as resp_info:
                            metodo = self._page.evaluate(
                                """() => {
                                    const form = document.getElementById('formulario');
                                    if (form && typeof jsfcljs === 'function') {
                                        jsfcljs(form, {'formulario:linkDownloadArquivo':'formulario:linkDownloadArquivo'}, '');
                                        return 'jsfcljs';
                                    }
                                    const link = document.querySelector("[id$='linkDownloadArquivo']");
                                    if (link) { link.click(); return 'click'; }
                                    return null;
                                }"""
                            )
                            self.log(f"  → Fase E método: {metodo}")
                        resp = resp_info.value
                        ct = resp.headers.get("content-type", "")
                        cd = resp.headers.get("content-disposition", "")
                        self.log(f"  → Fase E HTTP {resp.status} content-type={ct} disposition={cd[:80]}")
                        body = resp.body()
                        if body and body[:2] == b"PK":
                            pjc_bytes = body
                            self.log(f"  ✓ Fase E capturou .PJC: {len(pjc_bytes)} bytes")
                    except Exception as e_e:
                        self.log(f"  ⚠ Fase E: {str(e_e)[:200]}")
                else:
                    self.log(f"  ⚠ linkDownloadArquivo não apareceu em 45s")
                    # Diagnóstico: dump elementos presentes na página
                    try:
                        _diag = self._page.evaluate("""() => {
                            const ids = [...document.querySelectorAll('[id]')]
                                .map(e => e.id).filter(Boolean);
                            const inputs = [...document.querySelectorAll('input,a,button')]
                                .filter(e => e.offsetParent)
                                .map(e => (e.id || e.textContent?.trim()?.slice(0,20) || '?') + ':' + e.tagName);
                            const msgs = [...document.querySelectorAll('.rf-msgs,.rf-msg,.rich-messages,span[class*=error],span[class*=warn]')]
                                .map(e => e.textContent.trim().slice(0,100)).filter(Boolean);
                            return {
                                url: location.href.split('?')[0].split('/').pop(),
                                ids: ids.filter(i => i.includes('Download') || i.includes('export') || i.includes('link')).slice(0,10),
                                inputs: inputs.slice(0,15),
                                msgs: msgs.slice(0,5)
                            };
                        }""")
                        self.log(f"  [DIAG-export] {_diag}")
                    except Exception:
                        pass

                    # Fase F: POST direto com parâmetros jsfcljs do linkDownloadArquivo
                    try:
                        _vstate = self._page.evaluate("""() => {
                            const f = document.getElementById('formulario');
                            if (!f) return null;
                            const vs = f.querySelector('[name="javax.faces.ViewState"]');
                            return vs ? vs.value : null;
                        }""")
                        if _vstate:
                            self.log(f"  → Fase F: POST direto com ViewState ({len(_vstate)} chars)")
                            with self._page.expect_response(
                                lambda r: "exportacao.jsf" in r.url and r.request.method == "POST",
                                timeout=60000,
                            ) as _rf_info:
                                self._page.evaluate(f"""() => {{
                                    const form = document.getElementById('formulario');
                                    if (!form) return;
                                    const addHidden = (n, v) => {{
                                        let el = form.querySelector('[name="' + n + '"]');
                                        if (!el) {{ el = document.createElement('input'); el.type='hidden'; el.name=n; form.appendChild(el); }}
                                        el.value = v;
                                    }};
                                    addHidden('formulario:linkDownloadArquivo', 'formulario:linkDownloadArquivo');
                                    form.submit();
                                }}""")
                            _rf = _rf_info.value
                            _fb = _rf.body()
                            self.log(f"  → Fase F: HTTP {_rf.status} ct={_rf.headers.get('content-type','')[:40]} {len(_fb)} bytes")
                            if _fb and _fb[:2] == b"PK":
                                pjc_bytes = _fb
                                self.log(f"  ✓ Fase F capturou .PJC: {len(pjc_bytes)} bytes")
                    except Exception as e_f:
                        self.log(f"  ⚠ Fase F: {str(e_f)[:150]}")

            if not pjc_bytes:
                raise RuntimeError("Falha ao capturar download .PJC: Fase A, E e F timeout")
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"Falha ao capturar download .PJC: {e}")

        # Validar header ZIP
        if not pjc_bytes or pjc_bytes[:2] != b"PK":
            raise RuntimeError(
                f".PJC inválido (não é ZIP): {len(pjc_bytes) if pjc_bytes else 0} bytes, "
                f"prefixo={pjc_bytes[:10] if pjc_bytes else b''!r}"
            )

        dest.write_bytes(pjc_bytes)
        self._pjc_path = str(dest)
        self.log(f"✓ PJC gerado: {self._pjc_path} ({len(pjc_bytes)} bytes)")

        # #80-AK — GUARDA DE FIDELIDADE PRÉVIA↔PJC (NÃO REVERTER):
        # reconciliar TODAS as verbas e reflexos declarados na prévia contra o
        # que efetivamente entrou no PJC exportado. Sem esta guarda, um reflexo
        # que falha no meio da automação era perdido SILENCIOSAMENTE (só um
        # aviso mid-log) e o PJC saía incompleto sem que ninguém percebesse.
        # Regra do usuário (RODRIGO 0000905-05): "deve haver fidelidade 100%
        # entre a prévia e a automação". A guarda é READ-ONLY (não bloqueia o
        # export — o PJC parcial ainda serve de base) mas torna a lacuna
        # EXPLÍCITA, estruturada e persistida no log da run.
        try:
            # #80-CB: resultado guardado no bot p/ o webapp persistir e a
            # página do processo exibir o que falta p/ 100% de fidelidade.
            self._fidelidade_resultado = self._reconciliar_fidelidade_pjc(pjc_bytes)
        except Exception as _e:
            self.log(f"  ⚠ #80-AK reconciliação de fidelidade falhou: {str(_e)[:150]}")

        # #80-CG — GUARDA DE ESCOPO DEFERIDO (13º/férias proporcionais).
        # Best-effort: nunca quebra o export.
        try:
            _esc = self._verificar_escopo_deferido_pjc(pjc_bytes)
            if isinstance(getattr(self, "_fidelidade_resultado", None), dict):
                self._fidelidade_resultado["escopo_deferido"] = _esc
            else:
                self._fidelidade_resultado = {"escopo_deferido": _esc}
        except Exception as _e:
            self.log(f"  ⚠ #80-CG guarda de escopo deferido falhou: {str(_e)[:150]}")

        # Relatório do Cálculo em PDF (Operações > Imprimir). Roda DEPOIS do
        # .PJC gravado: falha aqui nunca derruba o PJC, mas é sempre logada.
        try:
            self._gerar_relatorio_pdf(dest.with_suffix(".pdf"))
        except Exception as _e:
            self.log(f"  🛑 Relatório PDF não gerado: {str(_e)[:200]} — "
                     "o .PJC está pronto; o relatório pode ser impresso no PJE-Calc "
                     "(Operações > Imprimir).")

        return self._pjc_path

    # ─── Relatório do Cálculo (PDF) ────────────────────────────────────────

    def _abrir_pagina_relatorio(self) -> bool:
        """Abre Operações > Imprimir (relatorio-calculo.jsf) por CLIQUE no menu.

        A URL direta não invoca o bean Seam (mesma regra do Exportar). A página
        só conta como aberta com o radio `formatoSaida` E o botão
        `imprimirConsolidado` no DOM (relatorio-calculo.xhtml).
        """
        self._aguardar_servidor_ocioso(contexto="relatório PDF")
        clicou = self._page.evaluate(
            """() => {
                // id REAL do item (auditoria do DOM, TRT7 01/05/2026):
                // `li_calculo_relatorios`, rótulo "Imprimir". O id inferido
                // `li_operacoes_imprimir` não existe — o relatório nunca era
                // gerado ("item Imprimir não está no menu").
                for (const id of ['li_calculo_relatorios', 'li_operacoes_imprimir', 'li_calculo_imprimir']) {
                    const li = document.getElementById(id);
                    const a = li && li.querySelector('a');
                    if (a) { a.click(); return id; }
                }
                for (const a of document.querySelectorAll('li[id^=li_calculo] a, li[id^=li_operacoes] a')) {
                    const t = (a.textContent || '').replace(/\\s+/g, ' ').trim();
                    if (t === 'Imprimir') { a.click(); return 'texto:' + a.closest('li').id; }
                }
                return null;
            }"""
        )
        if not clicou:
            _ids = self._page.evaluate(
                "() => [...document.querySelectorAll('li[id^=li_]')].map(li => li.id)"
            )
            self.log(f"  ⚠ Relatório: item Imprimir não está no menu — itens={_ids[:20]}")
            return False
        try:
            self._page.wait_for_selector(
                "[id$='imprimirConsolidado']", state="attached", timeout=30000
            )
            self._page.wait_for_selector(
                "input[name$='formatoSaida']", state="attached", timeout=10000
            )
        except Exception:
            self.log(f"  ⚠ Relatório: página não carregou após o clique ({clicou}) "
                     f"— URL {self._page.url[-70:]}")
            return False
        self.log(f"  ✓ Página Relatório do Cálculo aberta ({clicou})")
        return True

    def _capturar_pdf_relatorio(self) -> bytes | None:
        """Marca PDF + todos os relatórios habilitados e clica Imprimir.

        Como no Exportar, o re-render A4J do botão traz um <script> que
        dispara `jsfcljs(linkDownloadConsolidado)` na hora: o download só é
        capturado com o listener registrado ANTES do clique.
        """
        marcados = self._page.evaluate(
            """() => {
                const pdf = [...document.querySelectorAll("input[type=radio][name$='formatoSaida']")]
                    .find(r => r.value === 'PDF');
                if (!pdf) return {pdf: false, n: 0};
                pdf.checked = true;
                let n = 0;
                for (const cb of document.querySelectorAll("input[type=checkbox][name$='tipoDeRelatorio']")) {
                    if (!cb.disabled) { cb.checked = true; n++; }
                }
                return {pdf: pdf.checked, n};
            }"""
        )
        if not marcados.get("pdf"):
            raise RuntimeError("opção PDF não encontrada em 'Formato de Saída'")
        if not marcados.get("n"):
            raise RuntimeError("nenhum relatório habilitado em 'Selecione para imprimir'")
        self.log(f"  → Relatório: formato PDF, {marcados['n']} seção(ões) marcada(s)")

        import pathlib as _pl
        btn = self._page.locator("[id$='imprimirConsolidado']").first
        try:
            with self._page.expect_download(timeout=180000) as _dl_info:
                btn.click(force=True)
            _p = _dl_info.value.path()
            if _p:
                return _pl.Path(_p).read_bytes()
        except Exception as e:
            self.log(f"  ⚠ Relatório: download não veio do clique ({str(e)[:120]}) — tentando o link")
        # Fallback: o link de download já renderizado (s:span downloadConsolidadoDisponivel)
        if self._page.locator("[id$='linkDownloadConsolidado']").count() > 0:
            with self._page.expect_download(timeout=120000) as _dl_info:
                self._page.evaluate(
                    """() => {
                        const f = document.getElementById('formulario');
                        jsfcljs(f, {'formulario:linkDownloadConsolidado':'formulario:linkDownloadConsolidado'}, '');
                    }"""
                )
            _p = _dl_info.value.path()
            if _p:
                return _pl.Path(_p).read_bytes()
        msgs = self._page.evaluate(
            """() => [...document.querySelectorAll('.rich-messages, .rf-msgs, span[class*=error]')]
                .map(e => e.textContent.trim().slice(0, 120)).filter(Boolean).slice(0, 3)"""
        )
        raise RuntimeError(f"PJE-Calc não devolveu o arquivo do relatório (mensagens: {msgs})")

    def _gerar_relatorio_pdf(self, dest: Path) -> str:
        """Gera o Relatório do Cálculo em PDF (manual §22.2) e grava em `dest`.

        Até 3 tentativas; a partir da 2ª reabre o cálculo pelos Recentes
        (conversa nova). Só aceita bytes que começam com `%PDF`.
        """
        self.log("Fase 15 — Relatório do Cálculo (PDF)")
        ultimo_erro = "página Imprimir não abriu"
        for tentativa in range(1, 4):
            if tentativa > 1:
                self.log(f"  ↻ Relatório PDF: tentativa {tentativa}/3 com o cálculo reaberto")
                self._aguardar_servidor_ocioso(contexto="relatório PDF reabertura")
                if not self._reabrir_calculo_via_recentes():
                    ultimo_erro = "não reabriu o cálculo pelos Recentes"
                    continue
                self._aguardar_ajax(8000)
            if not self._abrir_pagina_relatorio():
                continue
            try:
                pdf = self._capturar_pdf_relatorio()
            except Exception as e:
                ultimo_erro = str(e)[:200]
                self.log(f"  ⚠ Relatório PDF: {ultimo_erro}")
                continue
            if not pdf or pdf[:4] != b"%PDF":
                ultimo_erro = (f"arquivo devolvido não é PDF "
                               f"({len(pdf) if pdf else 0} bytes, início {pdf[:8] if pdf else b''!r})")
                self.log(f"  ⚠ Relatório PDF: {ultimo_erro}")
                continue
            dest.write_bytes(pdf)
            self._relatorio_pdf_path = str(dest)
            self.log(f"RELATORIO_PDF_GERADO:{dest}")
            self.log(f"✓ Relatório do Cálculo em PDF: {dest.name} ({len(pdf)} bytes)")
            return str(dest)
        raise RuntimeError(f"após 3 tentativas: {ultimo_erro}")

    def get_relatorio_pdf_path(self) -> str | None:
        return self._relatorio_pdf_path

    def _verificar_escopo_deferido_pjc(self, pjc_bytes: bytes) -> dict:
        """#80-CG — GUARDA DE ESCOPO DEFERIDO (13º / Férias). READ-ONLY.

        Compara as OCORRÊNCIAS efetivamente valoradas no PJC exportado contra o
        escopo que a sentença deferiu, e denuncia competências pagas a maior.

        Motivação (auditoria 03/09/2026, 516 prévias / 201 PJCs / 24 diffs):
        o problema recorrente relatado pelo usuário — "a sentença defere 13º ou
        férias PROPORCIONAIS e o cálculo inclui todas as competências do
        contrato" — passou silenciosamente em 13 de 13 cálculos com janela.
        Confirmado contra PJC definitivo em 6 processos (R$ 25,6 mil + R$ 8,3 mil
        no 0001107-45). Nenhum alerta do PJE-Calc pega isso: a liquidação fecha
        com totalErros=0 porque as ocorrências extras são internamente válidas —
        só não foram condenadas.

        Critérios:
        - 13º com `janela_ocorrencias_*`: qualquer ocorrência VALORADA com data
          fora da janela é excesso (o calculista zera essas — 0001107-45).
        - FÉRIAS (PERIODO_AQUISITIVO): o nº de ocorrências valoradas não pode
          exceder o nº de períodos aquisitivos deferidos em `ferias.periodos`
          (+1 para o proporcional da rescisão). Não zera automaticamente — a
          escolha de QUAL ocorrência corresponde a QUAL período aquisitivo não é
          derivável com segurança da grade; aqui a guarda APONTA para revisão.
        """
        import zipfile as _zip
        import io as _io
        import datetime as _dtm
        import xml.etree.ElementTree as _ET

        res = {"excessos_13": [], "ferias_suspeitas": [], "ok": True}
        try:
            z = _zip.ZipFile(_io.BytesIO(pjc_bytes))
            root = _ET.fromstring(z.read(z.namelist()[0]).decode("iso-8859-1", "replace"))
        except Exception as _e:
            self.log(f"  ⚠ #80-CG não consegui ler o PJC: {str(_e)[:120]}")
            return res

        def _ms(txt):
            # #80-DT (0001065-93, 16/09/2026): o PJC grava meia-noite BRT em
            # ms; o container roda em UTC, então fromtimestamp() devolvia
            # 03:00 — e "09/06/2026 03:00" caía FORA da janela cujo fim é
            # 09/06/2026 00:00. O gate acusava "13º a maior R$ 1.192,02" para a
            # ocorrência que era exatamente a deferida. Converter no fuso do
            # PJE-Calc (UTC−3) e descartar o tzinfo p/ comparar com as datas
            # da prévia (naive).
            try:
                return _dtm.datetime.fromtimestamp(
                    int(txt) / 1000, tz=_dtm.timezone(_dtm.timedelta(hours=-3))
                ).replace(tzinfo=None)
            except Exception:
                return None

        def _num(txt):
            try:
                return float(txt)
            except Exception:
                return 0.0

        # ── indexa as verbas do PJC: descricao → (caracteristica, ocorrências) ──
        pjc_verbas = []
        for el in root.iter():
            if el.tag not in ("Calculada", "Informada"):
                continue
            de = el.find("descricao")
            car = el.find("caracteristica")
            if de is None or not (de.text or "").strip():
                continue
            ocs = []
            oc = el.find("ocorrencias")
            if oc is not None:
                for lst in oc:
                    for it in lst:
                        dd = {c.tag: (c.text or "") for c in it}
                        dt = _ms(dd.get("dataInicial", ""))
                        if dt is None:
                            continue
                        ocs.append({"data": dt, "valor": _num(dd.get("devido", "0")),
                                    "pago": _num(dd.get("pago", "0")),
                                    "ativa": (dd.get("ativo", "true") or "true").strip().lower() != "false",
                                    "avos": dd.get("quantidade", ""),
                                    # #80-CT: o PJC carrega o período aquisitivo
                                    # de cada ocorrência de férias — é a chave
                                    # que casa ocorrência ↔ ferias.periodos.
                                    "pa_fim": _ms(dd.get("dataFinalPeriodoAquisitivo", "")),
                                    "pa_ini": _ms(dd.get("dataInicialPeriodoAquisitivo", ""))})
            _pi_el, _pf_el = el.find("periodoInicial"), el.find("periodoFinal")
            _pi = _ms(_pi_el.text) if _pi_el is not None and _pi_el.text else None
            _pf = _ms(_pf_el.text) if _pf_el is not None and _pf_el.text else None
            pjc_verbas.append({
                "desc": self._norm_desc_fidelidade(de.text),
                "carac": (car.text or "") if car is not None else "",
                "ocs": ocs,
                "pi": _pi.strftime("%d/%m/%Y") if _pi else None,
                "pf": _pf.strftime("%d/%m/%Y") if _pf else None,
            })

        def _casar(nome: str):
            alvo = self._norm_desc_fidelidade(nome or "")
            if not alvo:
                return None
            for pv in pjc_verbas:
                if pv["desc"] == alvo or pv["desc"].startswith(alvo[:48]):
                    return pv
            return None

        # ── 13º: ocorrências valoradas fora da janela deferida ──
        for v in (self.previa.verbas_principais or []):
            p = v.parametros
            ji = getattr(p, "janela_ocorrencias_inicio", None)
            jf = getattr(p, "janela_ocorrencias_fim", None)
            if not ji or not jf:
                continue
            try:
                ji_d = _dtm.datetime.strptime(ji, "%d/%m/%Y")
                jf_d = _dtm.datetime.strptime(jf, "%d/%m/%Y")
            except Exception:
                continue
            pv = _casar(v.nome_pjecalc or getattr(v, "expresso_alvo", "") or "")
            if not pv:
                continue
            fora = [o for o in pv["ocs"]
                    if not (ji_d <= o["data"] <= jf_d) and abs(o["valor"]) > 0.004]
            if fora:
                res["ok"] = False
                res["excessos_13"].append({
                    "verba": v.nome_pjecalc,
                    "janela": f"{ji}–{jf}",
                    "ocorrencias": [
                        {"data": o["data"].strftime("%d/%m/%Y"),
                         "avos": o["avos"][:5], "valor": round(o["valor"], 2)}
                        for o in fora
                    ],
                    "total_excesso": round(sum(o["valor"] for o in fora), 2),
                })

        # ── FÉRIAS: nº de ocorrências valoradas vs períodos aquisitivos deferidos ──
        try:
            pas = list(getattr(self.previa.ferias, "periodos", None) or [])
        except Exception:
            pas = []
        if pas:
            for v in (self.previa.verbas_principais or []):
                p = v.parametros
                if getattr(p, "caracteristica", None) != "FERIAS":
                    continue
                pv = _casar(v.nome_pjecalc or getattr(v, "expresso_alvo", "") or "")
                if not pv:
                    continue
                valoradas = [o for o in pv["ocs"] if abs(o["valor"]) > 0.004]
                # #80-CS: estimar os avos DEFERIDOS a partir de ferias.periodos
                # p/ o aviso apontar QUAIS ocorrências conferir, não só "N para
                # M períodos". A estimativa é aproximada (±1 avo: medida contra
                # o PJC definitivo do 0001107-45 deu 18 onde o calculista
                # manteve 19; no 0000772-26 deu 12 onde a sentença defere 13),
                # por isso NÃO decide nada — só orienta a conferência humana.
                _alvo_avos = 0
                for _pa in pas:
                    if str(getattr(_pa, "situacao", "") or "").upper() == "GOZADAS":
                        continue
                    _i = _dtm.datetime.strptime(_pa.periodo_aquisitivo_inicio, "%d/%m/%Y") \
                        if getattr(_pa, "periodo_aquisitivo_inicio", None) else None
                    _f = _dtm.datetime.strptime(_pa.periodo_aquisitivo_fim, "%d/%m/%Y") \
                        if getattr(_pa, "periodo_aquisitivo_fim", None) else None
                    if not _i or not _f or _f < _i:
                        continue
                    _n = (_f.year - _i.year) * 12 + (_f.month - _i.month)
                    if _f.day - _i.day + 1 >= 15:
                        _n += 1
                    _n = max(0, min(12, _n))
                    _alvo_avos += _n * (2 if getattr(_pa, "dobra", False) else 1)
                _ger_avos = 0.0
                for _o in valoradas:
                    try:
                        _ger_avos += float(_o["avos"])
                    except Exception:
                        pass
                # ⚠ Limiar = nº de PAs deferidos, SEM tolerância (#80-CG).
                # Medido nos 13 pares gerado↔definitivo disponíveis: com "+1
                # para o proporcional da rescisão" o gate perde os DOIS casos
                # reais (0000565-27 R$ 4.186,84 e 0001972-05 R$ 2.018,94); sem
                # tolerância pega ambos ao custo de 2 alarmes falsos (0000200-70
                # e 0000833-81, onde 1 PA legitimamente rende 2 ocorrências).
                # Como o gate é READ-ONLY e não bloqueia o export, recall vale
                # mais que precisão: um alarme falso custa uma conferência, um
                # silêncio custa dinheiro no título executivo.
                # NÃO afrouxar para len(pas)+1 sem antes remedir o corpus.
                limite = len(pas)
                # ── #80-CT: casar por PERÍODO AQUISITIVO quando o PJC o traz ──
                # Valida 4/4 contra o PJC definitivo do 0001107-45: as duas
                # ocorrências que o calculista manteve são exatamente as cujo PA
                # consta de `ferias.periodos`; as duas que ele zerou têm PA de
                # anos não deferidos. Tolerância de 45 dias no fim do PA porque
                # a data declarada pela IA diverge da apurada pelo PJE-Calc
                # (0000772-26: declarado 01/05/2026, apurado 08/06/2026) —
                # 45 dias não alcança o PA vizinho, que dista um ano.
                # #80-EM: casa também pelo INÍCIO do PA (derivado da admissão,
                # não se desloca). O FIM do PA proporcional é estendido pela
                # projeção do aviso (0001484-16: declarado 03/12/2026, apurado
                # 01/02/2027 = 60 dias) e o gate acusava a ocorrência DEFERIDA.
                _pa_decl = []
                for _pa in pas:
                    if str(getattr(_pa, "situacao", "") or "").upper() == "GOZADAS":
                        continue
                    _pf = getattr(_pa, "periodo_aquisitivo_fim", None)
                    _pi_d = getattr(_pa, "periodo_aquisitivo_inicio", None)
                    try:
                        _f = _dtm.datetime.strptime(_pf, "%d/%m/%Y") if _pf else None
                    except Exception:
                        _f = None
                    try:
                        _i = _dtm.datetime.strptime(_pi_d, "%d/%m/%Y") if _pi_d else None
                    except Exception:
                        _i = None
                    if _f or _i:
                        _pa_decl.append((_i, _f))
                _fora_pa = None
                if _pa_decl and all(o.get("pa_fim") for o in valoradas):
                    _casa = lambda o: any(
                        (f is not None and abs((o["pa_fim"] - f).days) <= 45)
                        or (i is not None and o.get("pa_ini") is not None
                            and abs((o["pa_ini"] - i).days) <= 45)
                        for (i, f) in _pa_decl)
                    _dentro = [o for o in valoradas if _casa(o)]
                    # se NADA casou, a declaração não corresponde ao apurado —
                    # reportar como inconclusivo em vez de acusar tudo
                    if _dentro:
                        _fora_pa = [o for o in valoradas if not _casa(o)]
                if _fora_pa is not None:
                    if _fora_pa:
                        res["ok"] = False
                        res["ferias_suspeitas"].append({
                            "verba": v.nome_pjecalc,
                            "periodos_aquisitivos_deferidos": len(pas),
                            "ocorrencias_valoradas": len(valoradas),
                            "criterio": "periodo_aquisitivo",
                            "total_excesso": round(sum(o["valor"] for o in _fora_pa), 2),
                            "ocorrencias": [
                                {"data": o["data"].strftime("%d/%m/%Y"),
                                 "avos": o["avos"][:5], "valor": round(o["valor"], 2),
                                 "pa": (o["pa_ini"].strftime("%d/%m/%Y") + "→" +
                                        o["pa_fim"].strftime("%d/%m/%Y"))
                                       if o.get("pa_ini") and o.get("pa_fim") else "?"}
                                for o in _fora_pa
                            ],
                        })
                    continue
                if len(valoradas) > limite:
                    res["ok"] = False
                    res["ferias_suspeitas"].append({
                        "verba": v.nome_pjecalc,
                        "periodos_aquisitivos_deferidos": len(pas),
                        "ocorrencias_valoradas": len(valoradas),
                        "avos_gerados": round(_ger_avos, 2),
                        "avos_deferidos_aprox": _alvo_avos,
                        "excesso_aprox": round(max(0.0, _ger_avos - _alvo_avos), 2),
                        "ocorrencias": [
                            {"data": o["data"].strftime("%d/%m/%Y"),
                             "avos": o["avos"][:5], "valor": round(o["valor"], 2)}
                            for o in valoradas
                        ],
                    })

        # ── PERÍODO DE CADA VERBA: prévia vs PJC (#80-CI) ──
        # Regra arquitetural do projeto: a automação APENAS APLICA o JSON que
        # passou pela prévia. Logo, período divergente = save de parâmetros que
        # não aconteceu — a verba ficou com o default do Expresso (período do
        # contrato inteiro), o que infla verbas rescisórias (SALDO/AVISO/MULTA).
        #
        # Medido no corpus (03/09/2026): 20 dos 90 PJCs comparáveis têm ao menos
        # uma verba com período diferente do da prévia, e é sempre a verba que
        # ficou SEM o `comentarios` — ou seja, a que perdeu o save. No extremo
        # (0001919-24, 16/05/2026) NENHUMA das 8 verbas recebeu parâmetros: o
        # 13º deferido só para 2025 saiu com o contrato inteiro (17/12/2021→
        # 20/10/2025) e liquidou 4 anos de avos. Nada acusava isso.
        #
        # Comparação por CONJUNTO de períodos por nome: o PJC repete a mesma
        # verba aninhada dentro da baseVerba dos reflexos (XStream) e a prévia
        # pode ter homônimas (ex.: 4× FÉRIAS + 1/3, uma por período aquisitivo).
        _per_pjc: dict[str, set] = {}
        for pv_ in pjc_verbas:
            if pv_["pi"]:
                _per_pjc.setdefault(pv_["desc"], set()).add((pv_["pi"], pv_["pf"]))
        for v in (self.previa.verbas_principais or []):
            p = v.parametros
            ei = getattr(p, "periodo_inicio", None)
            ef = getattr(p, "periodo_fim", None)
            if not ei:
                continue
            alvo = self._norm_desc_fidelidade(
                v.nome_pjecalc or getattr(v, "expresso_alvo", "") or "")
            if not alvo:
                continue
            achados = _per_pjc.get(alvo)
            if not achados:
                # verba ausente do PJC → é o relatório de fidelidade #80-AK que
                # reporta; não duplicar aqui.
                continue
            if (ei, ef) in achados:
                continue
            res["ok"] = False
            res.setdefault("periodos_divergentes", []).append({
                "verba": v.nome_pjecalc,
                "previa": f"{ei}→{ef}",
                "pjc": "; ".join(f"{a}→{b}" for a, b in sorted(achados)),
            })

        # ── DEVIDO/PAGO POR COMPETÊNCIA: prévia (valores_mensais) × PJC ──
        # 11/12/2026: o 13º com `valores_mensais` saiu 3× com pago 0 em todas as
        # ocorrências e a conferência dizia ok — só olhava verbas e reflexos.
        for v in (self.previa.verbas_principais or []):
            itens = self._valores_mensais_da_verba(v)
            if not itens:
                continue
            pv = _casar(v.nome_pjecalc or getattr(v, "expresso_alvo", "") or "")
            if not pv:
                continue  # verba ausente do PJC: é o #80-AK que reporta
            _linhas = [{"idx": i, "mes": o["data"].strftime("%m/%Y"), **o}
                       for i, o in enumerate(sorted(pv["ocs"], key=lambda o: o["data"]))]
            _pares, _falt = self._casar_ocorrencias_por_competencia(_linhas, itens)
            _div = []
            for o in _falt:
                _div.append({"verba": v.nome_pjecalc, "competencia": str(o.mes), "campo": "ocorrência",
                             "previa": "prevista", "pjc": "não existe"})
            _casadas = set()
            for r, o in _pares:
                _casadas.add(r["idx"])
                _pg = float(getattr(o, "valor_pago", 0) or 0)
                if abs(r["pago"] - _pg) > 0.01:
                    _div.append({"verba": v.nome_pjecalc, "competencia": r["mes"], "campo": "pago",
                                 "previa": round(_pg, 2), "pjc": round(r["pago"], 2)})
                _dv = getattr(o, "valor_devido", None)
                if _dv is not None and abs(r["valor"] - float(_dv)) > 0.01:
                    _div.append({"verba": v.nome_pjecalc, "competencia": r["mes"], "campo": "devido",
                                 "previa": round(float(_dv), 2), "pjc": round(r["valor"], 2)})
            # competência NÃO listada: o pago só pode vir do Valor Pago global
            _vp = getattr(v.parametros, "valor_pago", None)
            _vpt = getattr(_vp, "tipo", None)
            _global = (float(getattr(_vp, "valor_brl", 0) or 0) > 0
                       or str(getattr(_vpt, "value", _vpt) or "").upper().endswith("CALCULADO"))
            if not _global:
                for r in _linhas:
                    if r["idx"] not in _casadas and abs(r["pago"]) > 0.01:
                        _div.append({"verba": v.nome_pjecalc, "competencia": r["mes"], "campo": "pago",
                                     "previa": 0.0, "pjc": round(r["pago"], 2)})
            if _div:
                res["ok"] = False
                res.setdefault("ocorrencias_divergentes", []).extend(_div)
        _poc = list(getattr(self, "_pendencias_ocorrencias", []) or [])
        if _poc:
            res["ok"] = False
            res["ocorrencias_nao_aplicadas"] = _poc

        # ── #80-DN: cartão de ponto — meses do período SEM apuração no PJC ──
        # (0001156-86: 11/2025–04/2026 com Hs Trabalhadas/Hs EXT/Hs
        # Interjornada = 0 em todas as colunas → HE 50% e INTERVALO
        # INTERJORNADAS liquidaram a MENOR). Nenhum alerta do PJE-Calc pega
        # isso: a liquidação fecha com totalErros=0 e quantidade zero.
        try:
            _cz = self._cartao_meses_zerados_pjc(root)
        except Exception as _e:
            _cz = []
            self.log(f"  ⚠ #80-DN guarda do cartão de ponto falhou: {str(_e)[:120]}")
        if _cz:
            res["ok"] = False
            res["cartao_meses_zerados"] = _cz
        _pc = list(getattr(self, "_pendencias_cartao", []) or [])
        if _pc:
            res["ok"] = False
            res["cartoes_nao_apurados"] = _pc

        # ── #80-DO: FGTS do PJC × prévia (destino/multa/percentual/incidência) ──
        try:
            _fd = self._fgts_divergente_pjc(root)
        except Exception as _e:
            _fd = []
            self.log(f"  ⚠ #80-DO guarda do FGTS falhou: {str(_e)[:120]}")
        if _fd:
            res["ok"] = False
            res["fgts_divergente"] = _fd
        _pfg = list(getattr(self, "_pendencias_fgts", []) or [])
        if _pfg:
            res["ok"] = False
            res["fgts_nao_aplicado"] = _pfg

        # ── #80-CU: períodos aquisitivos que não chegaram ao PJE-Calc ──
        _pf = list(getattr(self, "_pendencias_ferias", []) or [])
        if _pf:
            res["ok"] = False
            res["ferias_nao_informadas"] = _pf
        # ── #80-EL: save da aba Férias recusado após 3 tentativas ──
        _pfs = list(getattr(self, "_pendencias_ferias_save", []) or [])
        if _pfs:
            res["ok"] = False
            res["ferias_save_recusado"] = _pfs

        # ── #80-EQ: histórico default (ÚLTIMA REMUNERAÇÃO) com CS marcada ──
        _phd = list(getattr(self, "_pendencias_historico_default", []) or [])
        if _phd:
            res["ok"] = False
            res["historico_default_com_cs"] = _phd

        # ── pendências acumuladas na fase de verbas (escopo não aplicado) ──
        pend = list(getattr(self, "_pendencias_escopo", []) or [])
        if pend:
            res["ok"] = False
            res["pendencias_aplicacao"] = pend

        # ── log explícito ──
        if res["ok"]:
            self.log("  ✓ #80-CG escopo deferido conferido no PJC (13º/férias) — sem excesso")
        else:
            self.log("  ⚠️ #80-CG ESCOPO/PERÍODO — o PJC diverge do que a sentença deferiu:")
            for e in res["excessos_13"]:
                self.log(f"      • {e['verba']} (deferido {e['janela']}): "
                         f"{len(e['ocorrencias'])} ocorrência(s) a maior = R$ {e['total_excesso']:,.2f}")
                for o in e["ocorrencias"]:
                    self.log(f"          – {o['data']} | {o['avos']} avos | R$ {o['valor']:,.2f}")
            for f in res["ferias_suspeitas"]:
                if f.get("criterio") == "periodo_aquisitivo":
                    self.log(f"      • {f['verba']}: {len(f['ocorrencias'])} ocorrência(s) de período "
                             f"aquisitivo NÃO deferido = R$ {f['total_excesso']:,.2f} — zere estas:")
                    for o in f["ocorrencias"]:
                        self.log(f"          – {o['data']} | {o['avos']} avos | "
                                 f"R$ {o['valor']:,.2f} | PA {o['pa']}")
                    continue
                self.log(f"      • {f['verba']}: {f['ocorrencias_valoradas']} ocorrência(s) valoradas "
                         f"para {f['periodos_aquisitivos_deferidos']} período(s) aquisitivo(s) deferido(s) "
                         f"— {f.get('avos_gerados')} avos gerados x ~{f.get('avos_deferidos_aprox')} "
                         f"deferidos (excesso ~{f.get('excesso_aprox')} avos). "
                         f"⚠ estimativa ±1 avo: confira ANTES de zerar")
                for o in f["ocorrencias"]:
                    self.log(f"          – {o['data']} | {o['avos']} avos | R$ {o['valor']:,.2f}")
            for pv_ in res.get("periodos_divergentes", []):
                self.log(f"      • {pv_['verba']}: período da prévia {pv_['previa']} "
                         f"NÃO chegou ao PJC (lá está {pv_['pjc']}) — save de "
                         f"parâmetros dessa verba não persistiu")
            for _m in res.get("ferias_save_recusado", []):
                self.log(f"      • #80-EL aba Férias NÃO salva ({_m}) — situações e "
                         f"gozos da prévia não chegaram ao PJE-Calc; ocorrências de "
                         f"férias seguem os gozos DEFAULT")
            for _m in res.get("historico_default_com_cs", []):
                self.log(f"      • #80-EQ histórico default com CS marcada ({_m}) — "
                         f"desmarque 'Contribuição Social' no histórico no PJE-Calc")
            for _p in res.get("ferias_nao_informadas", []):
                self.log(f"      • período aquisitivo {_p} NÃO foi informado na seção "
                         f"Férias do PJE-Calc — as férias apuram fora do deferido")
            for pd in res.get("pendencias_aplicacao", []):
                self.log(f"      • escopo NÃO aplicado em {pd['verba']} ({pd['janela']}): {pd['motivo']}")
            for _od in res.get("ocorrencias_divergentes", []):
                self.log(f"      • {_od['verba']} — ocorrência {_od['competencia']}: {_od['campo']} "
                         f"da prévia = {_od['previa']} × PJC = {_od['pjc']}")
            for _on in res.get("ocorrencias_nao_aplicadas", []):
                self.log(f"      • {_on['verba']} — ocorrência {_on['competencia']} NÃO lançada "
                         f"pela automação: {_on['motivo']}")
            for _cz in res.get("cartao_meses_zerados", []):
                self.log(f"      • #80-DN cartão de ponto {_cz['cartao']}: {len(_cz['meses'])} mês(es) "
                         f"SEM apuração no PJC ({', '.join(_cz['meses'])}) — verbas "
                         f"IMPORTADA_DO_CARTAO subapuradas; apurar o cartão no PJE-Calc e "
                         f"Regerar Ocorrências")
            for _pc in res.get("cartoes_nao_apurados", []):
                self.log(f"      • #80-DN cartão {_pc['cartao']} ({_pc['periodo']}) NÃO apurado "
                         f"pela automação: {_pc['motivo']}")
            for _fd in res.get("fgts_divergente", []):
                self.log(f"      • #80-DO FGTS {_fd['campo']}: PJC={_fd['pjc']} ≠ prévia={_fd['previa']}")
            for _pf2 in res.get("fgts_nao_aplicado", []):
                self.log(f"      • #80-DO FGTS não aplicado pela automação: {_pf2}")
            if res.get("periodos_divergentes"):
                self.log("      → o período de uma verba só muda por save de parâmetros: "
                         "corrija-o no PJE-Calc e Regerar Ocorrências (Sobrescrever) "
                         "para a verba voltar a apurar dentro do deferido")
            self.log("      → revise os itens acima no PJE-Calc antes de incorporar o cálculo")
        return res

    def _cartao_meses_zerados_pjc(self, root) -> list[dict]:
        """#80-DN — guarda READ-ONLY: meses do período de cada cartão da prévia
        cujas ocorrências de cartão no PJC (`OcorrenciaDoCartaoDePonto`, uma por
        coluna: Hs Trabalhadas / Hs EXT / Hs Intrajornada / Hs Interjornada /
        Dias Trabalhado) estão TODAS zeradas ou ausentes.

        Validado: no PJC gerado do 0001156-86 acusa exatamente 11/2025–04/2026
        (cartão 2/2 não apurado); no PJC definitivo do calculista, silêncio.
        """
        import datetime as _dtm
        por_mes: dict[str, float] = {}
        for oc in root.iter("OcorrenciaDoCartaoDePonto"):
            d = oc.find("dataOcorrencia")
            v = oc.find("valor")
            try:
                # #80-DT: fuso do PJE-Calc (UTC−3), não o do container
                dt = _dtm.datetime.fromtimestamp(
                    int((d.text or "").strip()) / 1000,
                    tz=_dtm.timezone(_dtm.timedelta(hours=-3)),
                ).replace(tzinfo=None)
            except Exception:
                continue
            try:
                val = abs(float((v.text or "0").strip())) if v is not None else 0.0
            except Exception:
                val = 0.0
            mes = dt.strftime("%m/%Y")
            por_mes[mes] = max(por_mes.get(mes, 0.0), val)
        if not por_mes:
            # PJC sem ocorrências de cartão: ou não há cartão na prévia, ou o
            # cartão não foi salvo (#80-BF já denuncia) — não acusar aqui.
            return []
        cartoes = list(getattr(self.previa, "cartoes_de_ponto", None) or [])
        if not cartoes and getattr(self.previa, "cartao_de_ponto", None):
            cartoes = [self.previa.cartao_de_ponto]
        out: list[dict] = []
        for cp in cartoes:
            di = getattr(cp, "data_inicial", None)
            df = getattr(cp, "data_final", None)
            meses = self._meses_entre(di, df)
            zerados = [m for m in meses if por_mes.get(m, 0.0) <= 0.0]
            if zerados:
                out.append({"cartao": f"{di}→{df}", "meses": zerados})
        return out

    def _fgts_divergente_pjc(self, root) -> list[dict]:
        """#80-DO — guarda READ-ONLY: parâmetros do `<Fgts>` do PJC × prévia.
        Compara só o que a prévia manda (`_fgts_esperado`): destino, compor,
        multa, tipo/percentual/incidência da multa, art. 467, LC 110."""
        fg = None
        for el in root.iter("Fgts"):
            if el.find("destinoDoFgts") is not None:
                fg = el
                break
        if fg is None:
            return []
        mapa = {
            "tipoDeVerba": "destinoDoFgts",
            "comporPrincipal": "comporPrincipal",
            "multa": "multa",
            "tipoDoValorDaMulta": "tipoDoValorDaMulta",
            "multaDoFgts": "multaDoFgts",
            "incidenciaDoFgts": "incidenciaDoFgts",
            "multaDoArtigo467": "multaDoArtigo467",
            "multa10": "multa10",
        }
        out: list[dict] = []
        for campo, esp in self._fgts_esperado().items():
            tag = mapa.get(campo)
            el = fg.find(tag) if tag else None
            if el is None or el.text is None:
                continue
            atual = el.text.strip()
            if isinstance(esp, bool):
                ok = (atual.lower() == "true") == esp
            else:
                ok = atual.upper() == str(esp).upper()
            if not ok:
                out.append({"campo": tag, "previa": esp, "pjc": atual})
        return out

    @staticmethod
    def _norm_desc_fidelidade(s: str) -> str:
        """Normaliza uma descrição p/ comparação prévia↔PJC: decodifica
        entidades HTML, remove acentos, mantém só A-Z0-9 e espaço, uppercase."""
        import html as _html
        import re as _re
        import unicodedata as _ud
        if not s:
            return ""
        t = _html.unescape(str(s))
        t = _ud.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")
        t = _re.sub(r"[^A-Za-z0-9 ]", " ", t)
        t = _re.sub(r"\s+", " ", t).strip().upper()
        return t

    # #80-BY-17: "MAIS" é stopword — a prévia diz "Ferias MAIS 1/3" e o rótulo
    # do PJE-Calc "FÉRIAS + 1/3" (o + não vira token); com MAIS exigido no
    # subset, FÉRIAS nunca casava → desmarcador o matava como "extra" e o BK o
    # pulava em silêncio (run 9: FÉRIAS/RSR mortos em todas as verbas cedo).
    _STOP_FID = {"SOBRE", "DE", "DA", "DO", "E", "A", "O", "AO", "NA", "NO", "COM", "MAIS"}

    def _tokens_fidelidade(self, s: str) -> frozenset:
        """Tokens significativos de uma descrição, p/ match por subconjunto.

        #80-BR (0000771-41): normalizar ORDINAIS — o PJC grava "13º SALÁRIO"
        (NFKD → token "13O") e a prévia "13 Salario" (token "13") → o subset
        nunca batia e o guarda acusava falso FALTANTE + falso EXTRA do MESMO
        reflexo. Mesmo fix do matcher de checkbox (#80-AT)."""
        import re as _re
        n = self._norm_desc_fidelidade(s)
        toks = set()
        for t in n.split():
            t = _re.sub(r"^(\d+)[OA]$", r"\1", t)
            if len(t) > 1 and t not in self._STOP_FID:
                toks.add(t)
            elif t.isdigit():
                toks.add(t)
        # #80-BY-17: a prévia usa a sigla "RSR"; o PJE-Calc escreve por extenso
        # ("REPOUSO SEMANAL REMUNERADO [E FERIADO]") — expandir p/ o subset casar.
        if "RSR" in toks:
            toks.discard("RSR")
            toks.update({"REPOUSO", "SEMANAL", "REMUNERADO"})
        return frozenset(toks)

    def _reconciliar_fidelidade_pjc(self, pjc_bytes: bytes) -> dict:
        """#80-AK — compara verbas+reflexos da prévia contra o PJC exportado.

        ⚠ #80-AN (RODRIGO 0000905-05): o PJC guarda o nome COMPLETO do reflexo
        em `<nome>` ("REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS
        50%") e uma `<descricao>` TRUNCADA a 50 sem o "SOBRE X". A 1ª versão só
        lia `<descricao>` + match por prefixo → (a) falso "RSR faltante" (rótulo
        do painel tem "E FERIADO" que a prévia não tem) e (b) reflexo "X SOBRE Y"
        casava o PRINCIPAL "X" (prefixo). Reescrito: lê `<nome>` E `<descricao>`;
        match por SUBCONJUNTO DE TOKENS (o reflexo exige os tokens do tipo E do
        principal, então não casa o principal sozinho). Além de FALTANTES,
        detecta DUPLICADOS e EXTRAS (reflexo ativo no PJC que não estava na
        prévia — over-emissão, ex.: multa 477 não deferida).

        READ-ONLY. Retorna {verbas_faltantes, reflexos_faltantes, reflexos_extras,
        reflexos_duplicados, ok}."""
        import zipfile as _zip
        import io as _io
        import re as _re

        try:
            z = _zip.ZipFile(_io.BytesIO(pjc_bytes))
            xml = z.read(z.namelist()[0]).decode("iso-8859-1", "replace")
        except Exception as _e:
            self.log(f"  ⚠ #80-AK não consegui ler o PJC: {str(_e)[:120]}")
            return {"verbas_faltantes": [], "reflexos_faltantes": [],
                    "reflexos_extras": [], "reflexos_duplicados": [], "ok": True}

        # Strings candidatas do PJC (nome completo + descricao) p/ match de verba.
        pjc_nomes = _re.findall(r"<nome>(.*?)</nome>", xml, _re.S)
        pjc_descs = _re.findall(r"<descricao>(.*?)</descricao>", xml, _re.S)
        pjc_strings = [s for s in (pjc_nomes + pjc_descs) if s and s.strip()]
        # #80-CC (0000127-78): o match de VERBA não pode usar strings de
        # REFLEXO ("... SOBRE ...") — o 13º SALÁRIO INEXISTENTE passava como
        # presente casando "13º SALÁRIO SOBRE HORAS EXTRAS 50%" (falso 8/8; a
        # verba Manual perdida sumia do relatório de fidelidade).
        pjc_tokens = [
            self._tokens_fidelidade(s) for s in pjc_strings
            if " SOBRE " not in self._norm_desc_fidelidade(s)
        ]
        pjc_tokens = [t for t in pjc_tokens if t]

        # Reflexos ATIVOS do PJC. #80-BY-3 (MARCELA 0000852-87): PJCs reais
        # trazem <ativo> EXPLÍCITO no bloco do Reflexo — candidato com <nome>
        # completo mas ativo=false NÃO está ativo. A heurística anterior
        # ("<nome> não-vazio = ativo") reportou "37 ativos" num PJC em que os
        # 37 estavam false, MASCARANDO a perda total dos reflexos. Sem <ativo>
        # no bloco (fixtures/versões antigas), mantém a heurística do nome.
        refl_ativos_raw = []
        # Com o repouso na BASE de outro reflexo (OJ 394), o XStream serializa
        # a definição do reflexo de repouso ANINHADA dentro do reflexo que o
        # usa; o corte por regex fechava o bloco no </Reflexo> interno e o
        # repouso sumia (falso "faltante"). Ler a árvore; regex só se falhar.
        _blocos_regex = True
        try:
            import xml.etree.ElementTree as _ET
            _raiz = _ET.fromstring(z.read(z.namelist()[0]))
            for _el in _raiz.iter("Reflexo"):
                _nm = (_el.findtext("nome") or "").strip()
                if not _nm or " SOBRE " not in self._norm_desc_fidelidade(_nm):
                    continue
                if (_el.findtext("ativo") or "").strip() == "false":
                    continue
                refl_ativos_raw.append(_nm)
            _blocos_regex = False
        except Exception:
            refl_ativos_raw = []
        for bloco in (_re.findall(r"<Reflexo>(.*?)</Reflexo>", xml, _re.S) if _blocos_regex else []):
            m = _re.search(r"<nome>(.*?)</nome>", bloco, _re.S)
            nm = (m.group(1).strip() if m and m.group(1) else "")
            if not nm or " SOBRE " not in self._norm_desc_fidelidade(nm):
                continue
            m_at = _re.search(r"<ativo>(true|false)</ativo>", bloco)
            if m_at and m_at.group(1) == "false":
                continue
            refl_ativos_raw.append(nm)
        # OJ 394: com o repouso na base, o PJE-Calc renomeia o reflexo para
        # "<reflexo> SOBRE <verba> E REPOUSO SEMANAL REMUNERADO E FERIADO". O
        # sufixo é a BASE somada, não outro reflexo — sem tirá-lo, o 13º/férias/
        # aviso casavam o reflexo de repouso (falso "faltante" + "×3").
        _suf_base = _re.compile(
            r"(?<=\S)\s+E\s+REPOUSO\s+SEMANAL\s+REMUNERADO(\s+E\s+FERIADO)?\s*$", _re.I)
        refl_ativos = [(nm, self._tokens_fidelidade(
                            _suf_base.sub("", nm) if _re.search(r"\sSOBRE\s.+\sE\s+REPOUSO", nm, _re.I) else nm))
                       for nm in refl_ativos_raw]

        def _match_tokens(cand_tokens: frozenset, universo) -> bool:
            if not cand_tokens:
                return False
            for t in universo:
                if cand_tokens <= t:
                    return True
            return False

        verbas_faltantes: list[str] = []
        n_verbas = 0

        try:
            verbas = self.previa.verbas_principais or []
        except Exception:
            verbas = []
        previa_reflexos: list[tuple[str, list]] = []  # (label, variantes de tokens)
        for v in verbas:
            n_verbas += 1
            v_toks = [self._tokens_fidelidade(c) for c in
                      (getattr(v, "nome_pjecalc", None), getattr(v, "expresso_alvo", None)) if c]
            if not any(_match_tokens(t, pjc_tokens) for t in v_toks if t):
                verbas_faltantes.append(getattr(v, "nome_pjecalc", "?"))
            for r in (getattr(v, "reflexos", None) or []):
                r_label = getattr(r, "nome", None) or getattr(r, "expresso_reflex_alvo", "?")
                r_toks = [self._tokens_fidelidade(c) for c in
                          (getattr(r, "expresso_reflex_alvo", None), getattr(r, "nome", None)) if c]
                previa_reflexos.append((r_label, [t for t in r_toks if t]))
        n_reflexos = len(previa_reflexos)

        # #80-BY-3: atribuição 1-para-1 por MELHOR AJUSTE — cada reflexo ativo
        # do PJC vai para o reflexo da prévia de MENOR excedente de tokens. O
        # modelo anterior (hits independentes por subconjunto) gerava
        # DUPLICADOS falsos: "RSR sobre HE 50%" casava também "RSR sobre HE
        # 50% - INTERVALO INTERJORNADA" (nome superset de outra verba),
        # reportando ×2 onde não há duplicação. Duplicado REAL (Manual +
        # Expresso do mesmo reflexo) segue flagrado: as duas entradas caem no
        # MESMO reflexo da prévia.
        atribuicao: list[list[int]] = [[] for _ in previa_reflexos]
        nao_atribuidos: list[int] = []
        for i, (_nm, t) in enumerate(refl_ativos):
            best_j, best_extra = None, None
            for j, (_lbl, variantes) in enumerate(previa_reflexos):
                for rt in variantes:
                    if rt and rt <= t:
                        extra = len(t - rt)
                        if best_extra is None or extra < best_extra:
                            best_j, best_extra = j, extra
            if best_j is None:
                nao_atribuidos.append(i)
            else:
                atribuicao[best_j].append(i)

        reflexos_faltantes = [lbl for (lbl, _v), hits in zip(previa_reflexos, atribuicao)
                              if not hits]
        reflexos_duplicados = [f"{lbl} (×{len(hits)})"
                               for (lbl, _v), hits in zip(previa_reflexos, atribuicao)
                               if len(hits) >= 2]

        # #80-AS: com fgts.multa_artigo_467=true na prévia, os reflexos
        # "MULTA DO ARTIGO 467 SOBRE X" são ativados LEGITIMAMENTE pela flag
        # (não constam como reflexos na prévia) — não reportá-los como EXTRAS.
        _idx_467: set[int] = set()
        try:
            _fgts = getattr(self.previa, "fgts", None)
            if _fgts is not None and getattr(_fgts, "multa_artigo_467", False):
                _t467 = self._tokens_fidelidade("MULTA DO ARTIGO 467 DA CLT")
                for i in nao_atribuidos:
                    if _t467 <= refl_ativos[i][1]:
                        _idx_467.add(i)
        except Exception:
            pass
        reflexos_extras = [refl_ativos[i][0] for i in nao_atribuidos if i not in _idx_467]

        # ── relatório estruturado ──
        self.log("  ── #80-AK FIDELIDADE PRÉVIA↔PJC ──")
        self.log(f"     verbas: {n_verbas - len(verbas_faltantes)}/{n_verbas} no PJC | "
                 f"reflexos prévia: {n_reflexos - len(reflexos_faltantes)}/{n_reflexos} no PJC | "
                 f"reflexos ativos no PJC: {len(refl_ativos)}")
        problema = bool(verbas_faltantes or reflexos_faltantes or reflexos_extras or reflexos_duplicados)
        if verbas_faltantes:
            self.log(f"  ⚠️ VERBAS FALTANTES no PJC ({len(verbas_faltantes)}): "
                     + "; ".join(verbas_faltantes))
        if reflexos_faltantes:
            self.log(f"  ⚠️ REFLEXOS FALTANTES no PJC ({len(reflexos_faltantes)}): "
                     + "; ".join(reflexos_faltantes))
        if reflexos_duplicados:
            self.log(f"  ⚠️ REFLEXOS DUPLICADOS no PJC ({len(reflexos_duplicados)}): "
                     + "; ".join(reflexos_duplicados) + " — dupla contagem de valor")
        if reflexos_extras:
            self.log(f"  ⚠️ REFLEXOS EXTRAS no PJC ({len(reflexos_extras)}) — ativos "
                     "mas NÃO estavam na prévia (over-emissão; confira se a sentença "
                     "os determina): " + "; ".join(reflexos_extras))
        if problema:
            self.log("  ⚠️ PJC EXPORTADO PORÉM SEM FIDELIDADE 100% — revise os itens "
                     "acima no PJE-Calc ou re-execute a automação.")
        else:
            self.log("  ✓ #80-AK fidelidade 100%: verbas e reflexos da prévia no PJC, "
                     "sem duplicados nem extras.")
        return {
            "verbas_faltantes": verbas_faltantes,
            "reflexos_faltantes": reflexos_faltantes,
            "reflexos_extras": reflexos_extras,
            "reflexos_duplicados": reflexos_duplicados,
            "ok": not problema,
        }

    def get_pjc_path(self) -> str | None:
        return self._pjc_path


# ─── Snapshot externo para correção manual (DOM-diff) ──────────────────────

def capturar_snapshot_final_listagem(
    conv_id: str,
    numero_processo: str | None = None,
    pjecalc_url: str = "http://localhost:9257/pjecalc",
    log_fn: Callable[[str], None] | None = None,
) -> dict:
    """Abre Playwright efêmero, navega para a listagem de Verbas e captura
    o snapshot atual. Tenta 2 estratégias em cascata:

    1. URL direta `verba-calculo.jsf?conversationId={conv_id}` — funciona
       quando a conv Seam ainda está em modo edição com o cálculo aberto.
    2. Fallback via Home → Recentes (duplo-click no cálculo) → sidebar
       Verbas. Necessário quando a conv original expirou ou perdeu contexto.
    """
    from playwright.sync_api import sync_playwright
    _log = log_fn or (lambda m: logger.info(m))
    snap: dict = {"linhas": [], "reflexos_ativos": [], "mensagens": [], "erro": None}

    def _coletar(page) -> dict:
        return page.evaluate("""() => {
            const trs = [...document.querySelectorAll('tr')];
            const linhas = trs
                .filter(tr => tr.querySelector('input[id*=":verbaSelecionada"]'))
                .map(tr => (tr.textContent||'').replace(/\\s+/g,' ').trim())
                .filter(t => t);
            const reflexos = [...document.querySelectorAll('input[id*=":listaReflexo:"][id$=":ativo"]')]
                .filter(c => c.checked)
                .map(c => c.id);
            const total_el = document.querySelector('[id*=":totalDevido"], [id*=":total"], [id$=":valorTotal"]');
            const total = total_el ? (total_el.value || total_el.textContent || '').trim() : null;
            const msgs = [...document.querySelectorAll('.rf-msgs-detail,.rf-msgs-sum,.rich-message-detail')]
                .map(e => (e.textContent||'').trim()).filter(t => t).slice(0, 10);
            return {linhas, reflexos_ativos: reflexos, valor_total: total, mensagens: msgs, url: location.href.split('#')[0]};
        }""")

    with sync_playwright() as pw:
        try:
            browser = pw.firefox.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            # Estratégia 1: URL direta com conv_id original
            url_verbas = (
                f"{pjecalc_url}/pages/calculo/verba/verba-calculo.jsf"
                f"?conversationId={conv_id}"
            )
            page.goto(url_verbas, wait_until="domcontentloaded", timeout=20000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            page.wait_for_timeout(1500)
            snap = _coletar(page)
            snap["estrategia"] = "url-direta"

            # Estratégia 2: listagem vazia → conv pode ter expirado. Reabrir
            # via Recentes (duplo-click) + sidebar Verbas.
            if not snap.get("linhas") and numero_processo:
                _log(f"  ⚠ Listagem vazia em conv={conv_id} — tentando reabrir via Recentes")
                page.goto(f"{pjecalc_url}/pages/principal.jsf", wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1500)
                # Procurar select de Recentes (não-vazio) e fazer dblclick no item certo
                reaberto = page.evaluate("""(numProc) => {
                    const SKIP = new Set(['selAcheFacil']);
                    let target = null;
                    for (const s of document.querySelectorAll('select')) {
                        if (SKIP.has(s.name) || SKIP.has(s.id)) continue;
                        if (s.size > 1 && (s.name||'').startsWith('formulario:')) { target = s; break; }
                    }
                    if (!target) return null;
                    const opts = [...target.options];
                    const idx = opts.findIndex(o => (o.text||'').includes(numProc));
                    if (idx < 0) return null;
                    target.selectedIndex = idx;
                    target.options[idx].selected = true;
                    target.dispatchEvent(new Event('change', {bubbles: true}));
                    target.dispatchEvent(new MouseEvent('dblclick', {bubbles: true, cancelable: true}));
                    target.options[idx].dispatchEvent(new MouseEvent('dblclick', {bubbles: true, cancelable: true}));
                    return idx;
                }""", numero_processo)
                if reaberto is not None:
                    try:
                        page.wait_for_load_state("networkidle", timeout=15000)
                    except Exception:
                        pass
                    page.wait_for_timeout(2000)
                    # Capturar nova conv da URL
                    m = page.evaluate("() => location.href.match(/conversationId=(\\d+)/)?.[1] || null")
                    if m:
                        page.goto(
                            f"{pjecalc_url}/pages/calculo/verba/verba-calculo.jsf?conversationId={m}",
                            wait_until="domcontentloaded", timeout=15000,
                        )
                        try:
                            page.wait_for_load_state("networkidle", timeout=8000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)
                        snap = _coletar(page)
                        snap["estrategia"] = f"recentes-reabrir:conv={m}"
                    else:
                        _log("  ⚠ Reabertura via Recentes não mudou URL (sem conv nova)")
                else:
                    _log(f"  ⚠ Processo {numero_processo} não encontrado nos Recentes")
            browser.close()
        except Exception as e:
            _log(f"  ⚠ capturar_snapshot_final_listagem: {e}")
            snap["erro"] = str(e)
    return snap


def computar_diff_snapshots(inicial: dict, final: dict) -> dict:
    """Calcula diferenças entre dois snapshots da listagem de verbas.

    Retorna dict com:
      - `verbas_alteradas`: linhas que mudaram (texto da TR)
      - `verbas_adicionadas`: linhas novas no final
      - `verbas_removidas`: linhas que sumiram
      - `reflexos_adicionados`: ids de reflexo marcados depois
      - `reflexos_removidos`: ids de reflexo desmarcados
      - `valor_total_antes` / `valor_total_depois`
    """
    set_ini = set(inicial.get("linhas", []) or [])
    set_fim = set(final.get("linhas", []) or [])
    ref_ini = set(inicial.get("reflexos_ativos", []) or [])
    ref_fim = set(final.get("reflexos_ativos", []) or [])
    return {
        "verbas_adicionadas": sorted(list(set_fim - set_ini)),
        "verbas_removidas": sorted(list(set_ini - set_fim)),
        "verbas_alteradas": [],  # comparação fuzzy fica para v2 (mesmo nome, params diferentes)
        "reflexos_adicionados": sorted(list(ref_fim - ref_ini)),
        "reflexos_removidos": sorted(list(ref_ini - ref_fim)),
        "valor_total_antes": inicial.get("valor_total"),
        "valor_total_depois": final.get("valor_total"),
    }
