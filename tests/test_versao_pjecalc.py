"""Distribuição do PJE-Calc (pjecalc-dist) e rotina de atualização das tabelas.

20/12/2026: 2.14.0 → 2.16.0. A atualização anterior (05/2026, 2.15.1) trocou só
os JARs sobre o banco antigo: as "tabelas" da EC 136/2025 são VIEWS no banco da
versão nova e foram criadas vazias pelo hbm2ddl → NPE ao salvar Correção e
Juros. Estes testes prendem as peças que têm de andar juntas.
"""
import re
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
WEBAPP = RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc"
LIB = WEBAPP / "WEB-INF/lib"


def _versao_dos_jars() -> set[str]:
    return {re.search(r"-(\d+\.\d+\.\d+)\.jar$", j.name).group(1) for j in LIB.glob("pjecalc-*.jar")}


def test_tres_jars_da_mesma_versao_e_paginas_da_mesma_versao():
    nomes = sorted(j.name.rsplit("-", 1)[0] for j in LIB.glob("pjecalc-*.jar"))
    assert nomes == ["pjecalc-base", "pjecalc-integracao", "pjecalc-negocio"]  # sem sobra de versão antiga
    versoes = _versao_dos_jars()
    assert len(versoes) == 1, versoes
    v = versoes.pop()
    msgs = (WEBAPP / "WEB-INF/classes/messages.properties").read_text(encoding="latin-1")
    assert f"versao={v}" in msgs


def test_persistence_lista_as_entidades_que_o_jar_tem():
    """`exclude-unlisted-classes`: entidade do JAR fora do persistence.xml (ou o
    contrário) derruba o início do Tomcat ou o primeiro save que a usa."""
    px = (WEBAPP / "WEB-INF/classes/META-INF/persistence.xml").read_text(encoding="latin-1")
    jar = zipfile.ZipFile(next(LIB.glob("pjecalc-negocio-*.jar")))
    no_jar = set(jar.namelist())
    listadas = re.findall(r"<class>([\w.]+)</class>", px)
    assert listadas
    for c in listadas:
        assert c.replace(".", "/") + ".class" in no_jar, f"{c} está no persistence.xml e não no JAR"
    for c in ("IndicePrecatorioEC1362025", "JurosPrecatorioEC1362025"):
        tem = any(n.endswith(f"/{c}.class") for n in no_jar)
        assert tem == (c in px), c
    assert 'name="hibernate.hbm2ddl.auto" value="update"' in px


def test_ajustes_locais_do_projeto_sobrevivem_a_troca_de_versao():
    comp = (WEBAPP / "WEB-INF/components.xml").read_text(encoding="latin-1")
    assert 'default-flush-mode="AUTO"' in comp and 'concurrent-request-timeout="120000"' in comp
    ctx = (WEBAPP / "META-INF/context.xml").read_text(encoding="latin-1")
    assert "jdbc:h2:tcp://localhost:9092/./pjecalc" in ctx           # H2 em modo servidor
    verba = (WEBAPP / "pages/calculo/verba/verba-calculo.xhtml").read_text(encoding="latin-1")
    assert '<s:conversationPropagation type="join"/>' in verba
    srv = (RAIZ / "pjecalc-dist/tomcat/conf/server.xml").read_text(encoding="latin-1")
    assert 'deployXML="true"' in srv


def test_banco_base_acompanha_a_imagem_e_nao_o_volume():
    """Em produção `.dados` é volume e esconde o que a imagem traz ali: o banco
    base tem de ir numa pasta fora dele e o script de início tem de preferi-lo."""
    df = (RAIZ / "Dockerfile").read_text()
    assert "cp .dados/pjecalc.h2.db h2-base/pjecalc.h2.db" in df
    sh = (RAIZ / "iniciarPjeCalc.sh").read_text()
    i_base = sh.index('H2_BASE_IMAGEM="$PJECALC_DIR/h2-base/pjecalc.h2.db"')
    i_copia = sh.index('cp -f "$H2_TEMPLATE" "$H2_DB"')
    assert i_base < i_copia and 'H2_TEMPLATE="$H2_BASE_IMAGEM"' in sh[i_base:i_copia]
    assert (RAIZ / "pjecalc-dist/.dados/pjecalc.h2.db").stat().st_size > 5_000_000


def test_premissas_de_calculo_lidas_no_bytecode_valem_na_versao_atual():
    jar = zipfile.ZipFile(next(LIB.glob("pjecalc-negocio-*.jar")))
    calc = jar.read("br/jus/trt8/pjecalc/negocio/dominio/calculo/Calculo.class")
    # multa devida ao reclamante entra no bruto (base de honorários e custas)
    assert b"getValorTotalMultasDoTipoReclamanteReclamado" in calc
    juros = jar.read("br/jus/trt8/pjecalc/negocio/constantes/JurosEnum.class")
    for v in (b"TRD_SIMPLES", b"TAXA_LEGAL", b"SELIC", b"SEM_JUROS"):   # usados na Fase 13
        assert v in juros


# ── rotina de atualização das tabelas ────────────────────────────────────────

def _rodar(resultados, no_ar=True):
    from modules import tabelas_pjecalc as tab
    fila, esperas, chamadas = [], [], []

    def atualizar():
        chamadas.append(1)
        r = resultados[len(chamadas) - 1]
        if isinstance(r, Exception):
            raise r
        return r

    tab.rotina(lambda: no_ar, lambda: fila.append("entra"), lambda: fila.append("sai"),
               dormir=esperas.append, atualizar=atualizar, voltas=len(resultados))
    return fila, esperas, chamadas


def test_rotina_semanal_quando_atualiza_e_no_mesmo_dia_quando_falha(monkeypatch):
    from modules import tabelas_pjecalc as tab
    gravados = []
    monkeypatch.setattr(tab, "gravar_estado", lambda r: gravados.append(r) or r)
    fila, esperas, _ = _rodar([{"ok": True, "regional": "TRT7", "segundos": 20},
                               {"ok": False, "regional": "TRT7", "mensagem": "Regional fora do ar"},
                               RuntimeError("navegador caiu")])
    assert esperas == [tab.INTERVALO_OK_S, tab.INTERVALO_FALHA_S, tab.INTERVALO_FALHA_S]
    assert fila == ["entra", "sai"] * 3          # a vez na fila é devolvida mesmo com erro
    assert gravados[2]["ok"] is False and "navegador caiu" in gravados[2]["mensagem"]


def test_rotina_nao_toca_o_pjecalc_fora_do_ar(monkeypatch):
    from modules import tabelas_pjecalc as tab
    monkeypatch.setattr(tab, "gravar_estado", lambda r: r)
    fila, esperas, chamadas = _rodar([{"ok": True}], no_ar=False)
    assert chamadas == [] and fila == [] and esperas == [60]


def test_atualizacao_das_tabelas_usa_a_fila_unica_dos_calculos():
    w = (RAIZ / "webapp.py").read_text()
    i = w.index("def _tabelas_ocupar_fila")
    trecho = w[i:w.index("def _processos_visiveis", i)]
    assert "_fila_exec.append(_sid)" in trecho and "_lock_de_outro(_sid)" in trecho
    assert "_fila_exec.remove(_sid)" in trecho and "_fila_cond.notify_all()" in trecho
    assert 'os.path.isdir("/opt/pjecalc")' in trecho      # só no servidor, nunca em teste


def test_estado_da_atualizacao_e_gravado_e_lido(tmp_path):
    from modules import tabelas_pjecalc as tab
    arq = tmp_path / "x" / "estado.json"
    tab.gravar_estado({"ok": True, "regional": "TRT7", "segundos": 20}, arq)
    lido = tab.ler_estado(arq)
    assert lido["ok"] is True and lido["regional"] == "TRT7" and lido["quando"]
    assert tab.ler_estado(tmp_path / "nao_existe.json") is None


def test_tabelas_ja_em_dia_nao_e_falha():
    """20/12/2026, 1ª rodada no servidor: com o banco base já atualizado o
    PJE-Calc responde com um Alerta, sem "sucesso" — a rotina esperou 10 min e
    registrou falha."""
    from modules.tabelas_pjecalc import interpretar_resposta as ler
    r = ler("Alerta.  Você já possui as tabelas auxiliares nacionais e regionais mais recentes "
            "disponíveis. Pode ser que as novas tabelas para o mês corrente ainda não tenham sido "
            "disponibilizadas pelo Regional fornecedor.")
    assert r["ok"] is True and r["atualizou"] is False and "mais recentes" in r["mensagem"]
    assert ler("Sucesso. Operação realizada com sucesso.") == {
        "ok": True, "atualizou": True, "mensagem": "Operação realizada com sucesso."}
    r = ler("Erro. Tente novamente mais tarde. Se o problema persistir, entre em contato")
    assert r["ok"] is False and "Tente novamente" in r["mensagem"]
    assert ler("")["ok"] is False
