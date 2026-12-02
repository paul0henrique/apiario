"""Fase 6: interface Streamlit executada de ponta a ponta (sem navegador), num Ganache temporário.

Os arquivos que a interface grava (implantacao.json, regras geradas, logs) vão para uma pasta
temporária, para não alterar os resultados reais do projeto.
"""
import json
from pathlib import Path

import pytest

st_testing = pytest.importorskip("streamlit.testing.v1")
APP = str(Path(__file__).resolve().parent.parent / "src" / "app.py")


@pytest.fixture
def isolado(tmp_path, monkeypatch):
    import deploy
    import extrator
    import ingestor
    import llm
    # Ignora o .env do projeto: o teste simula uma máquina SEM chave do LLM
    monkeypatch.setattr(llm, "carregar_env", lambda *a, **k: None)
    monkeypatch.setattr(deploy, "ARQ_IMPLANTACAO", tmp_path / "implantacao.json")
    monkeypatch.setattr(extrator, "DIR_GERADAS", tmp_path / "geradas")
    monkeypatch.setattr(ingestor, "DIR_LOGS", tmp_path / "logs")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVEDOR", "gemini")
    return tmp_path


def _botao(at, rotulo):
    return next(b for b in at.button if b.label == rotulo)


def _textos(at):
    return " ".join(str(e.value) for e in [*at.success, *at.info, *at.warning, *at.error])


def test_fluxo_completo_pela_interface(w3, isolado):
    at = st_testing.AppTest.from_file(APP, default_timeout=120)
    at.run()
    assert not at.exception
    at.sidebar.text_input[0].set_value(w3.provider.endpoint_uri).run()
    assert "Conectado" in _textos(at)
    assert "LLM indisponível" in _textos(at)          # sem chave: a interface continua utilizável

    # Aba 1: modo manual (sem LLM) — regra de queda de peso no nó 2
    regra = {"node_id": 2, "conectivo": "E",
             "condicoes": [{"tipo": "variacao", "variavel": "weight", "sentido": "queda",
                            "magnitude": 3, "janela_segundos": 1800}],
             "acao": {"evento": "PossivelEnxameacao", "notificar_atuador": True}}
    next(t for t in at.text_area if t.label == "JSON").set_value(json.dumps(regra)).run()
    _botao(at, "Validar e usar esta regra").click().run()
    assert not at.exception
    assert "Regra pronta" in _textos(at)

    # Aba 2: código e compilação aparecem; publicar
    assert any("contract Sla4" in c.value for c in at.code)
    assert "Compilou sem erros" in _textos(at)
    _botao(at, "Publicar na blockchain").click().run()
    assert not at.exception
    assert "Contrato publicado" in _textos(at)
    assert (isolado / "geradas" / "sla4.json").exists()
    assert json.loads((isolado / "implantacao.json").read_text())["contratos"][0]["id"] == "SLA4"

    # Aba 3: enviar leituras e conferir
    _botao(at, "Enviar leituras").click().run()
    assert not at.exception
    _botao(at, "Conferir").click().run()
    assert not at.exception
    assert "coincidem com o gabarito" in _textos(at)

    from comum import DIR_CONTRATOS
    (DIR_CONTRATOS / "Sla4.sol").unlink(missing_ok=True)
    (DIR_CONTRATOS / "build" / "Sla4.json").unlink(missing_ok=True)


def test_json_invalido_mostra_erro_sem_quebrar(w3, isolado):
    at = st_testing.AppTest.from_file(APP, default_timeout=60)
    at.run()
    next(t for t in at.text_area if t.label == "JSON").set_value('{"node_id": 1, "conectivo": "TALVEZ"}').run()
    _botao(at, "Validar e usar esta regra").click().run()
    assert not at.exception
    assert "esquema" in _textos(at)


def test_atalho_publica_os_tres_slas(w3, isolado):
    at = st_testing.AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.sidebar.text_input[0].set_value(w3.provider.endpoint_uri).run()
    _botao(at, "Publicar SLAs 1–3").click().run()
    assert not at.exception
    ids = [r["id"] for r in json.loads((isolado / "implantacao.json").read_text())["contratos"]]
    assert ids == ["SLA1", "SLA2", "SLA3"]
    assert any("Contratos implantados" in s.value for s in at.subheader)
