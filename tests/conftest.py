import pytest


@pytest.fixture(autouse=True)
def _sem_senha_nos_testes(monkeypatch):
    """TestClient chega como 'testclient' (não-loopback): sem isto o middleware
    de senha bloquearia todos os testes do webapp. test_acesso religa a proteção."""
    monkeypatch.setenv("APP_AUTH", "off")


@pytest.fixture(autouse=True)
def _sem_consulta_externa_de_cnpj(monkeypatch):
    """Nenhum teste consulta a Receita de verdade; quem testa a consulta
    substitui `_buscar_cnpj` pelo seu próprio dublê."""
    import modules.consulta_reclamada as cr

    def _sem_rede(cnpj):
        raise RuntimeError("consulta externa desligada nos testes")
    monkeypatch.setattr(cr, "_buscar_cnpj", _sem_rede)
