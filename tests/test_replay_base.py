"""Reprodução da base tratada completa nos contratos dos três SLAs.

Verifica que os eventos registrados na blockchain coincidem, um a um, com o
gabarito calculado em Python. Este teste antecipa o "marco 1" da Fase 4.
Demora alguns minutos; rode só ele com:  pytest -m replay
"""
import pytest

from avaliador import gabarito, leituras_do_no
from blockchain import eventos_emitidos, publicar, registrar_leitura
from comum import DIR_REGRAS, carregar_tratado
import regra as mod_regra


@pytest.mark.replay
@pytest.mark.parametrize("arquivo", sorted(DIR_REGRAS.glob("*.json")), ids=lambda p: p.stem)
def test_eventos_on_chain_iguais_ao_gabarito(w3, compilar_regra, arquivo):
    meta, regra = mod_regra.carregar(arquivo)
    df = carregar_tratado()
    contrato, _ = publicar(w3, compilar_regra(regra, meta["id"], meta["texto"]))

    ultimo = None
    for _, ts, lt in leituras_do_no(df, regra["node_id"]):
        ultimo = registrar_leitura(contrato, regra["node_id"], ts, lt, aguardar=False)
    w3.eth.wait_for_transaction_receipt(ultimo)

    esperado = gabarito(regra, df)
    obtido = eventos_emitidos(contrato, regra["acao"]["evento"])
    assert contrato.functions.totalLeituras().call() == int((df.node_id == regra["node_id"]).sum())
    assert [(e["evento"], e["timestamp"]) for e in obtido] == \
           list(zip(esperado.evento, esperado.timestamp.astype(int)))
