"""Validação da representação intermediária e determinismo do gerador (sem blockchain)."""
import copy

import pytest

from comum import DIR_REGRAS
from gerador import gerar_codigo
import regra as mod_regra
from regra import ErroRegra

BASE = {
    "node_id": 1,
    "conectivo": "E",
    "condicoes": [{"tipo": "limiar", "variavel": "voltage", "operador": "<", "valor": 3.5}],
    "acao": {"evento": "ManutencaoBateria", "notificar_atuador": False},
}


@pytest.mark.parametrize("arquivo", sorted(DIR_REGRAS.glob("*.json")), ids=lambda p: p.stem)
def test_slas_sao_validos(arquivo):
    meta, r = mod_regra.carregar(arquivo)
    assert meta["texto"]
    assert r["node_id"] >= 1


def test_fora_de_escopo_e_rejeitado():
    with pytest.raises(ErroRegra, match="fora do escopo"):
        mod_regra.validar({"fora_de_escopo": True, "motivo": "regra sobre preço do mel"})


@pytest.mark.parametrize("mutacao, trecho", [
    (lambda r: r["condicoes"][0].update(variavel="pressao"), "esquema"),
    (lambda r: r["condicoes"][0].update(operador="!="), "esquema"),
    (lambda r: r["acao"].update(evento="Alerta; selfdestruct"), "esquema"),
    (lambda r: r["acao"].update(evento="alerta"), "esquema"),
    (lambda r: r.update(extra=1), "esquema"),
    (lambda r: r.update(conectivo="OU"), "única condição"),
    (lambda r: r["condicoes"][0].update(valor=3.555), "casas decimais"),
    (lambda r: r.update(condicoes=[{"tipo": "faixa", "variavel": "humidity", "minimo": 70, "maximo": 60}]), "minimo"),
    (lambda r: r.update(condicoes=[{"tipo": "variacao", "variavel": "weight", "sentido": "queda",
                                    "magnitude": 5, "janela_segundos": 10}]), "esquema"),
])
def test_regras_invalidas_sao_rejeitadas(mutacao, trecho):
    r = copy.deepcopy(BASE)
    mutacao(r)
    with pytest.raises(ErroRegra, match=trecho):
        mod_regra.validar(r)


def test_gerador_e_deterministico():
    assert gerar_codigo(BASE, "X", "texto") == gerar_codigo(copy.deepcopy(BASE), "X", "texto")


def test_hash_muda_quando_regra_muda():
    outra = copy.deepcopy(BASE)
    outra["condicoes"][0]["valor"] = 3.4
    assert gerar_codigo(BASE, "X") != gerar_codigo(outra, "X")


def test_valores_em_ponto_fixo_no_codigo():
    assert "voltage < 350;" in gerar_codigo(BASE, "X")
