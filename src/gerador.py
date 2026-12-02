"""Fase 3 – Geração de código Solidity a partir da representação intermediária.

A geração é determinística: a mesma regra produz sempre o mesmo arquivo .sol.
Nenhum texto livre vindo do LLM entra no código; apenas valores validados pelo
esquema (números, nomes de variáveis de uma lista fechada, operadores de uma lista
fechada e um nome de evento restrito a [A-Za-z0-9]).

Uso:
    python src/gerador.py regras/sla1.json [regras/sla2.json ...]
    python src/gerador.py --todas
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from eth_utils import keccak
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from comum import DIR_CONTRATOS, DIR_REGRAS, DIR_TEMPLATES, ESCALA, TAM_JANELA, escalar
import regra as mod_regra

VERSAO_SOLIDITY = "0.8.24"

_env = Environment(
    loader=FileSystemLoader(DIR_TEMPLATES),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def json_canonico(regra: dict[str, Any]) -> str:
    return json.dumps(regra, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hex(dados: bytes) -> str:
    return "0x" + keccak(dados).hex().removeprefix("0x")


def _expressao(c: dict[str, Any]) -> tuple[str, str]:
    """Devolve (expressão Solidity, comentário legível) para uma condição."""
    v = c["variavel"]
    if c["tipo"] == "limiar":
        return f"{v} {c['operador']} {escalar(c['valor'])}", f"limiar: {v} {c['operador']} {c['valor']:g}"
    if c["tipo"] == "faixa":
        lo, hi = escalar(c["minimo"]), escalar(c["maximo"])
        return f"({v} >= {lo} && {v} <= {hi})", f"faixa: {c['minimo']:g} <= {v} <= {c['maximo']:g}"
    mag, jan = escalar(c["magnitude"]), int(c["janela_segundos"])
    if c["sentido"] == "queda":
        expr = f"(_maximoJanela_{v}(timestamp, {v}, {jan}) - {v} > {mag})"
    else:
        expr = f"({v} - _minimoJanela_{v}(timestamp, {v}, {jan}) > {mag})"
    return expr, f"variacao: {c['sentido']} de {v} > {c['magnitude']:g} em {jan} s"


def nome_contrato(id_regra: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]", "", id_regra.title()) or "Regra"
    return base if base[0].isalpha() else f"Regra{base}"


def gerar_codigo(regra: dict[str, Any], id_regra: str = "Regra", texto: str = "") -> str:
    """Valida a regra e devolve o código-fonte Solidity."""
    regra = mod_regra.validar(regra)
    condicoes = []
    for c in regra["condicoes"]:
        expr, desc = _expressao(c)
        condicoes.append({"expressao": expr, "descricao": desc})
    juntor = " && " if regra["conectivo"] == "E" else " || "
    variaveis_janela = sorted({c["variavel"] for c in regra["condicoes"] if c["tipo"] == "variacao"})

    return _env.get_template("contrato_sla.sol.j2").render(
        id_regra=id_regra,
        descricao=mod_regra.descrever(regra),
        nome_contrato=nome_contrato(id_regra),
        versao_solidity=VERSAO_SOLIDITY,
        escala=ESCALA,
        node_id=int(regra["node_id"]),
        hash_texto=_hex(texto.encode("utf-8")),
        hash_regra=_hex(json_canonico(regra).encode("utf-8")),
        condicoes=condicoes,
        expressao_final=juntor.join(f"c{i}" for i in range(len(condicoes))),
        variaveis_janela=variaveis_janela,
        tam_janela=TAM_JANELA,
        evento=regra["acao"]["evento"],
        notificar_atuador=bool(regra["acao"]["notificar_atuador"]),
    )


def gerar_arquivo(caminho_regra: str | Path, destino: Path = DIR_CONTRATOS) -> Path:
    meta, regra = mod_regra.carregar(caminho_regra)
    codigo = gerar_codigo(regra, meta["id"], meta["texto"])
    destino.mkdir(parents=True, exist_ok=True)
    saida = destino / f"{nome_contrato(meta['id'])}.sol"
    saida.write_text(codigo, encoding="utf-8")
    return saida


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("regras", nargs="*", help="arquivos JSON de regra")
    p.add_argument("--todas", action="store_true", help="gera todas as regras de regras/")
    args = p.parse_args()
    arquivos = sorted(DIR_REGRAS.glob("*.json")) if args.todas else [Path(a) for a in args.regras]
    if not arquivos:
        p.error("informe arquivos de regra ou use --todas")
    for arq in arquivos:
        print(f"{arq.name} -> {gerar_arquivo(arq).relative_to(DIR_CONTRATOS.parent)}")


if __name__ == "__main__":
    main()
