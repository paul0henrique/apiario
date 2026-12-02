"""Infraestrutura de testes: sobe um Ganache temporário e compila contratos sob demanda."""
from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from blockchain import conectar  # noqa: E402
from compilar import compilar_codigo  # noqa: E402
from gerador import gerar_codigo  # noqa: E402


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def w3():
    ganache = shutil.which("ganache")
    if not ganache:
        pytest.skip("Ganache não encontrado (instale com: npm install -g ganache)")
    porta = _porta_livre()
    proc = subprocess.Popen(
        [ganache, "--server.port", str(porta), "--wallet.deterministic", "--logging.quiet",
         "--chain.chainId", "1337", "--miner.instamine", "eager"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{porta}"
    for _ in range(60):
        try:
            cliente = conectar(url)
            break
        except ConnectionError:
            time.sleep(0.5)
    else:
        proc.kill()
        raise RuntimeError("Ganache não respondeu")
    yield cliente
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="session")
def compilar_regra():
    cache: dict[str, dict] = {}

    def _compilar(regra: dict, id_regra: str = "Teste", texto: str = "") -> dict:
        codigo = gerar_codigo(regra, id_regra, texto)
        if codigo not in cache:
            cache[codigo] = next(iter(compilar_codigo(codigo, f"{id_regra}.sol").values()))
        return cache[codigo]

    return _compilar
