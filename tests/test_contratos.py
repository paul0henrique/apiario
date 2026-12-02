"""Comportamento dos contratos gerados no Ganache, com leituras forjadas.

Cada cenário é executado no contrato E no avaliador Python (gabarito), e os dois
precisam produzir a mesma sequência de eventos.
"""
import pytest
from web3.exceptions import ContractLogicError

from avaliador import AvaliadorRegra
from blockchain import eventos_emitidos, publicar, registrar_leitura
from comum import escalar

T0 = 1_735_000_000


def leitura(temperature=35.5, humidity=62.0, weight=27.0, voltage=4.0):
    return {"temperature": escalar(temperature), "humidity": escalar(humidity),
            "weight": escalar(weight), "voltage": escalar(voltage)}


def executar(w3, compilar_regra, regra, sequencia):
    """Envia a sequência [(dt, leitura)] ao contrato e ao avaliador; devolve os eventos dos dois."""
    contrato, _ = publicar(w3, compilar_regra(regra))
    av = AvaliadorRegra(regra)
    esperado = []
    for dt, lt in sequencia:
        registrar_leitura(contrato, regra["node_id"], T0 + dt, lt)
        r = av.registrar(regra["node_id"], T0 + dt, lt)
        if r:
            esperado.append(regra["acao"]["evento"] if r == "disparo" else "RegraNormalizada")
    obtido = [e["evento"] for e in eventos_emitidos(contrato, regra["acao"]["evento"])]
    return contrato, obtido, esperado


SLA3 = {"node_id": 3, "conectivo": "E",
        "condicoes": [{"tipo": "limiar", "variavel": "voltage", "operador": "<", "valor": 3.5}],
        "acao": {"evento": "ManutencaoBateria", "notificar_atuador": False}}

SLA1 = {"node_id": 1, "conectivo": "E",
        "condicoes": [{"tipo": "limiar", "variavel": "weight", "operador": ">", "valor": 27.5},
                      {"tipo": "faixa", "variavel": "humidity", "minimo": 60.0, "maximo": 65.0}],
        "acao": {"evento": "LoteProntoColheita", "notificar_atuador": False}}

SLA2 = {"node_id": 3, "conectivo": "OU",
        "condicoes": [{"tipo": "limiar", "variavel": "temperature", "operador": "<", "valor": 32.0},
                      {"tipo": "variacao", "variavel": "weight", "sentido": "queda",
                       "magnitude": 5.0, "janela_segundos": 3600}],
        "acao": {"evento": "AlertaSaudeColonia", "notificar_atuador": True}}


def test_limiar_dispara_por_borda(w3, compilar_regra):
    seq = [(0, leitura(voltage=3.6)), (600, leitura(voltage=3.49)), (1200, leitura(voltage=3.3)),
           (1800, leitura(voltage=3.5)), (2400, leitura(voltage=3.4))]
    contrato, obtido, esperado = executar(w3, compilar_regra, SLA3, seq)
    assert obtido == esperado == ["ManutencaoBateria", "RegraNormalizada", "ManutencaoBateria"]
    assert contrato.functions.totalLeituras().call() == 5
    assert contrato.functions.totalDisparos().call() == 2


def test_conjuncao_com_faixa_inclusiva(w3, compilar_regra):
    seq = [(0, leitura(weight=27.6, humidity=59.99)),   # umidade fora
           (600, leitura(weight=27.6, humidity=60.0)),  # limite inclusivo -> dispara
           (1200, leitura(weight=27.5, humidity=62.0)), # peso não é > 27,5 -> normaliza
           (1800, leitura(weight=28.0, humidity=65.0)), # limite superior inclusivo -> dispara
           (2400, leitura(weight=28.0, humidity=65.01))]
    _, obtido, esperado = executar(w3, compilar_regra, SLA1, seq)
    assert obtido == esperado == ["LoteProntoColheita", "RegraNormalizada",
                                  "LoteProntoColheita", "RegraNormalizada"]


def test_queda_de_peso_dentro_da_janela(w3, compilar_regra):
    seq = [(0, leitura(weight=55.0)), (600, leitura(weight=54.0)),
           (1200, leitura(weight=49.9)),  # 55,0 - 49,9 = 5,1 > 5 -> dispara
           (1800, leitura(weight=49.9))]  # ainda dentro da janela de 55,0
    contrato, obtido, esperado = executar(w3, compilar_regra, SLA2, seq)
    assert obtido == esperado == ["AlertaSaudeColonia"]
    notificacoes = contrato.events.NotificacaoAtuador().get_logs(from_block=0)
    assert len(notificacoes) == 1 and notificacoes[0]["args"]["acao"] == "AlertaSaudeColonia"


def test_queda_exatamente_no_limite_nao_dispara(w3, compilar_regra):
    seq = [(0, leitura(weight=55.0)), (600, leitura(weight=50.0))]  # queda = 5,0, não > 5
    _, obtido, esperado = executar(w3, compilar_regra, SLA2, seq)
    assert obtido == esperado == []


def test_queda_fora_da_janela_nao_dispara(w3, compilar_regra):
    seq = [(0, leitura(weight=55.0)), (3600, leitura(weight=49.0))]  # exatamente 1 h depois
    _, obtido, esperado = executar(w3, compilar_regra, SLA2, seq)
    assert obtido == esperado == []


def test_janela_esquece_leitura_antiga_e_normaliza(w3, compilar_regra):
    seq = [(0, leitura(weight=55.0)), (1800, leitura(weight=49.0)),  # dispara
           (3700, leitura(weight=49.0))]  # 55,0 saiu da janela -> normaliza
    _, obtido, esperado = executar(w3, compilar_regra, SLA2, seq)
    assert obtido == esperado == ["AlertaSaudeColonia", "RegraNormalizada"]


def test_disjuncao_por_temperatura(w3, compilar_regra):
    seq = [(0, leitura(temperature=32.0)), (600, leitura(temperature=31.99)), (1200, leitura(temperature=33.0))]
    _, obtido, esperado = executar(w3, compilar_regra, SLA2, seq)
    assert obtido == esperado == ["AlertaSaudeColonia", "RegraNormalizada"]


def test_restricoes_de_seguranca(w3, compilar_regra):
    contrato, _ = publicar(w3, compilar_regra(SLA3))
    registrar_leitura(contrato, 3, T0, leitura())
    with pytest.raises(ContractLogicError, match="no invalido"):
        registrar_leitura(contrato, 1, T0 + 10, leitura())
    with pytest.raises(ContractLogicError, match="fora de ordem"):
        registrar_leitura(contrato, 3, T0, leitura())
    with pytest.raises(ContractLogicError, match="apenas o operador"):
        registrar_leitura(contrato, 3, T0 + 10, leitura(), conta=w3.eth.accounts[1])


def test_hashes_de_proveniencia(w3, compilar_regra):
    from eth_utils import keccak
    texto = "Se a tensão do nó 3 for menor que 3,5 V, registre manutenção."
    contrato, _ = publicar(w3, compilar_regra(SLA3, "Prov", texto))
    assert contrato.functions.HASH_TEXTO().call() == keccak(texto.encode("utf-8"))
    assert contrato.functions.NODE_ID().call() == 3
