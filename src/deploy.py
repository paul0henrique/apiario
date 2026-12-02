"""Fase 4 – Publicação (deploy) dos contratos no nó Ganache.

Para cada regra: gera o Solidity, compila, publica e registra o resultado em
resultados/implantacao.json (endereço, gás do deploy, bloco, hashes de proveniência).
Esse arquivo é lido pelo ingestor e pelo conferidor.

Uso (com o Ganache já rodando):
    python src/deploy.py                         # todas as regras de regras/
    python src/deploy.py regras/sla2.json        # só uma
    python src/deploy.py --url http://127.0.0.1:7545   # Ganache com janela (GUI) usa a porta 7545
    python src/deploy.py regras/geradas/sla4.json --acrescentar   # mantém os contratos já implantados
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from web3 import Web3

from blockchain import URL_PADRAO, conectar, publicar
from comum import DIR_REGRAS, DIR_RESULTADOS
from compilar import compilar_arquivo
from gerador import gerar_arquivo
import regra as mod_regra

ARQ_IMPLANTACAO = DIR_RESULTADOS / "implantacao.json"


def implantar(w3: Web3, arquivos: list[Path], conta: str | None = None) -> list[dict[str, Any]]:
    conta = conta or w3.eth.accounts[0]
    registros = []
    for arq in arquivos:
        meta, r = mod_regra.carregar(arq)
        sol = gerar_arquivo(arq)
        build_path = compilar_arquivo(sol)
        build = json.loads(build_path.read_text(encoding="utf-8"))
        inicio = time.perf_counter()
        contrato, recibo = publicar(w3, build, conta)
        duracao = time.perf_counter() - inicio
        registros.append({
            "id": meta["id"],
            "texto": meta["texto"],
            "descricao": mod_regra.descrever(r),
            "regra": r,
            "contrato": sol.stem,
            "endereco": contrato.address,
            "operador": conta,
            "node_id": r["node_id"],
            "evento": r["acao"]["evento"],
            "build": str(build_path.relative_to(DIR_RESULTADOS.parent)),
            "tx_deploy": recibo["transactionHash"].hex(),
            "bloco_deploy": recibo["blockNumber"],
            "gas_deploy": recibo["gasUsed"],
            "tempo_deploy_s": round(duracao, 4),
            "hash_texto": "0x" + contrato.functions.HASH_TEXTO().call().hex().removeprefix("0x"),
            "hash_regra": "0x" + contrato.functions.HASH_REGRA().call().hex().removeprefix("0x"),
        })
    return registros


def salvar(registros: list[dict[str, Any]], w3: Web3, destino: Path | None = None,
           acrescentar: bool = False) -> None:
    destino = destino or ARQ_IMPLANTACAO
    destino.parent.mkdir(parents=True, exist_ok=True)
    if acrescentar and destino.exists():
        anteriores = json.loads(destino.read_text(encoding="utf-8"))
        if anteriores.get("chain_id") == w3.eth.chain_id:
            novos = {r["id"] for r in registros}
            registros = [r for r in anteriores["contratos"] if r["id"] not in novos] + registros
    dados = {
        "chain_id": w3.eth.chain_id,
        "cliente": w3.client_version,
        "data": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "contratos": registros,
    }
    destino.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def carregar_implantacao(caminho: Path | None = None) -> dict[str, Any]:
    caminho = caminho or ARQ_IMPLANTACAO
    if not caminho.exists():
        raise FileNotFoundError(f"{caminho} não existe. Rode antes: python src/deploy.py")
    return json.loads(caminho.read_text(encoding="utf-8"))


def contrato_de(w3: Web3, registro: dict[str, Any]):
    """Reconstrói o objeto de contrato a partir de um registro de implantacao.json."""
    build = json.loads((DIR_RESULTADOS.parent / registro["build"]).read_text(encoding="utf-8"))
    return w3.eth.contract(address=registro["endereco"], abi=build["abi"])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("regras", nargs="*", help="arquivos de regra (padrão: todos de regras/)")
    p.add_argument("--url", default=URL_PADRAO, help=f"endereço do nó (padrão {URL_PADRAO})")
    p.add_argument("--conta", type=int, default=0, help="índice da conta do nó usada como operador")
    p.add_argument("--acrescentar", action="store_true",
                   help="acrescenta aos contratos já registrados em implantacao.json em vez de substituí-los")
    args = p.parse_args()

    w3 = conectar(args.url)
    arquivos = [Path(a) for a in args.regras] or sorted(DIR_REGRAS.glob("*.json"))
    registros = implantar(w3, arquivos, w3.eth.accounts[args.conta])
    salvar(registros, w3, acrescentar=args.acrescentar)

    print(f"Nó: {w3.client_version} (chain id {w3.eth.chain_id})")
    print(f"{'Regra':6} {'Endereço':42} {'Gás deploy':>10} {'Bloco':>6}")
    for r in registros:
        print(f"{r['id']:6} {r['endereco']:42} {r['gas_deploy']:10d} {r['bloco_deploy']:6d}")
    print(f"\nImplantação salva em {ARQ_IMPLANTACAO.relative_to(DIR_RESULTADOS.parent)}")


if __name__ == "__main__":
    main()
