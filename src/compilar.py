"""Fase 3 – Compilação dos contratos gerados com solc (via py-solc-x).

Uso:
    python src/compilar.py              # compila contratos/*.sol
    python src/compilar.py contratos/Sla1.sol

Saída: contratos/build/<Nome>.json com abi, bytecode e metadados de compilação.
Na primeira execução, o py-solc-x baixa o compilador da versão exigida.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import solcx

from comum import DIR_CONTRATOS
from gerador import VERSAO_SOLIDITY

DIR_BUILD = DIR_CONTRATOS / "build"


def garantir_solc(versao: str = VERSAO_SOLIDITY) -> None:
    if versao not in {str(v) for v in solcx.get_installed_solc_versions()}:
        print(f"Instalando solc {versao}...")
        solcx.install_solc(versao)
    solcx.set_solc_version(versao, silent=True)


def compilar_codigo(codigo: str, nome_arquivo: str = "Contrato.sol") -> dict[str, Any]:
    """Compila um código-fonte e devolve {nome_contrato: {abi, bytecode, ...}}."""
    garantir_solc()
    entrada = {
        "language": "Solidity",
        "sources": {nome_arquivo: {"content": codigo}},
        "settings": {
            "optimizer": {"enabled": True, "runs": 200},
            "evmVersion": "paris",
            "outputSelection": {"*": {"*": ["abi", "evm.bytecode.object", "evm.gasEstimates"]}},
        },
    }
    saida = solcx.compile_standard(entrada)
    erros = [e for e in saida.get("errors", []) if e["severity"] == "error"]
    if erros:
        raise RuntimeError("\n".join(e["formattedMessage"] for e in erros))
    avisos = [e["formattedMessage"] for e in saida.get("errors", []) if e["severity"] == "warning"]
    resultado = {}
    for nome, dados in saida["contracts"][nome_arquivo].items():
        resultado[nome] = {
            "abi": dados["abi"],
            "bytecode": "0x" + dados["evm"]["bytecode"]["object"],
            "gas_estimado": dados["evm"].get("gasEstimates", {}),
            "solc": VERSAO_SOLIDITY,
            "avisos": avisos,
        }
    return resultado


def compilar_arquivo(caminho: str | Path) -> Path:
    caminho = Path(caminho)
    resultado = compilar_codigo(caminho.read_text(encoding="utf-8"), caminho.name)
    DIR_BUILD.mkdir(parents=True, exist_ok=True)
    nome, dados = next(iter(resultado.items()))
    saida = DIR_BUILD / f"{nome}.json"
    saida.write_text(json.dumps(dados, indent=2), encoding="utf-8")
    return saida


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("arquivos", nargs="*")
    args = p.parse_args()
    arquivos = [Path(a) for a in args.arquivos] or sorted(DIR_CONTRATOS.glob("*.sol"))
    for arq in arquivos:
        saida = compilar_arquivo(arq)
        dados = json.loads(saida.read_text())
        tam = (len(dados["bytecode"]) - 2) // 2
        aviso = f", {len(dados['avisos'])} aviso(s)" if dados["avisos"] else ""
        print(f"{arq.name}: OK ({tam} bytes de bytecode{aviso}) -> {saida.relative_to(DIR_CONTRATOS.parent)}")


if __name__ == "__main__":
    main()
