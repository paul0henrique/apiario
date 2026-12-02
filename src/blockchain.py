"""Funções mínimas de acesso à blockchain (web3.py), usadas nos testes e na Fase 4."""
from __future__ import annotations

from typing import Any

from web3 import Web3
from web3.contract import Contract

from comum import VARIAVEIS

URL_PADRAO = "http://127.0.0.1:8545"


def conectar(url: str = URL_PADRAO) -> Web3:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    if not w3.is_connected():
        raise ConnectionError(f"Não foi possível conectar ao nó em {url}. O Ganache está rodando?")
    return w3


def publicar(w3: Web3, build: dict[str, Any], conta: str | None = None) -> tuple[Contract, dict[str, Any]]:
    """Publica um contrato compilado. Devolve (contrato, recibo do deploy)."""
    conta = conta or w3.eth.accounts[0]
    fabrica = w3.eth.contract(abi=build["abi"], bytecode=build["bytecode"])
    tx = fabrica.constructor().transact({"from": conta})
    recibo = w3.eth.wait_for_transaction_receipt(tx)
    return w3.eth.contract(address=recibo["contractAddress"], abi=build["abi"]), dict(recibo)


def registrar_leitura(contrato: Contract, node_id: int, timestamp: int, leitura: dict[str, int],
                      conta: str | None = None, aguardar: bool = True):
    """Envia uma leitura (valores já em inteiros de ponto fixo)."""
    conta = conta or contrato.w3.eth.accounts[0]
    args = [node_id, timestamp, *(leitura[v] for v in VARIAVEIS)]
    tx = contrato.functions.registrarLeitura(*args).transact({"from": conta})
    return contrato.w3.eth.wait_for_transaction_receipt(tx) if aguardar else tx


def eventos_emitidos(contrato: Contract, nome_evento_acao: str) -> list[dict[str, Any]]:
    """Eventos da ação e de normalização, em ordem de bloco/log."""
    saida = []
    for nome in (nome_evento_acao, "RegraNormalizada"):
        for log in getattr(contrato.events, nome)().get_logs(from_block=0):
            saida.append({"bloco": log["blockNumber"], "indice": log["logIndex"],
                          "evento": nome, **dict(log["args"])})
    return sorted(saida, key=lambda e: (e["bloco"], e["indice"]))
