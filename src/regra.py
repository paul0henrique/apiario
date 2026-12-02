"""Carregamento e validação da representação intermediária (JSON) de uma regra.

A validação tem duas camadas:
  1. Estrutural: o JSON obedece a schema/regra.schema.json.
  2. Semântica: verificações que o JSON Schema não expressa (faixa invertida,
     valores que perdem precisão na escala de ponto fixo, conectivo coerente).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from comum import DIR_SCHEMA, ESCALA, escalar

_SCHEMA = json.loads((DIR_SCHEMA / "regra.schema.json").read_text(encoding="utf-8"))
_VALIDADOR = jsonschema.Draft202012Validator(_SCHEMA)


class ErroRegra(ValueError):
    """A regra não pode ser convertida em contrato."""


def _sem_perda(valor: float, campo: str) -> None:
    if abs(escalar(valor) / ESCALA - valor) > 1e-9:
        raise ErroRegra(f"{campo}={valor} tem mais casas decimais do que a escala suporta (1/{ESCALA}).")


def validar(regra: dict[str, Any]) -> dict[str, Any]:
    """Valida a regra e a devolve. Lança ErroRegra se for inválida ou fora de escopo."""
    erros = sorted(_VALIDADOR.iter_errors(regra), key=lambda e: list(e.path))
    if erros:
        detalhes = "; ".join(f"{'/'.join(map(str, e.path)) or '(raiz)'}: {e.message}" for e in erros[:5])
        raise ErroRegra(f"JSON não obedece ao esquema: {detalhes}")
    if regra.get("fora_de_escopo"):
        raise ErroRegra(f"Regra fora do escopo suportado: {regra.get('motivo', 'sem motivo informado')}")

    if len(regra["condicoes"]) == 1 and regra["conectivo"] != "E":
        raise ErroRegra('Com uma única condição, o conectivo deve ser "E".')
    for i, c in enumerate(regra["condicoes"]):
        if c["tipo"] == "limiar":
            _sem_perda(c["valor"], f"condicoes[{i}].valor")
        elif c["tipo"] == "faixa":
            _sem_perda(c["minimo"], f"condicoes[{i}].minimo")
            _sem_perda(c["maximo"], f"condicoes[{i}].maximo")
            if c["minimo"] > c["maximo"]:
                raise ErroRegra(f"condicoes[{i}]: minimo ({c['minimo']}) maior que maximo ({c['maximo']}).")
        elif c["tipo"] == "variacao":
            _sem_perda(c["magnitude"], f"condicoes[{i}].magnitude")
    return regra


def carregar(caminho: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lê um arquivo de regra. Aceita o formato completo {id, texto, regra} ou só a regra.

    Devolve (metadados, regra_validada).
    """
    dados = json.loads(Path(caminho).read_text(encoding="utf-8"))
    if "regra" in dados:
        meta = {"id": dados.get("id", Path(caminho).stem.upper()), "texto": dados.get("texto", "")}
        regra = dados["regra"]
    else:
        meta = {"id": Path(caminho).stem.upper(), "texto": ""}
        regra = dados
    return meta, validar(regra)


def descrever(regra: dict[str, Any]) -> str:
    """Descrição legível da regra, usada na interface para revisão humana."""
    nomes = {"temperature": "temperatura", "humidity": "umidade", "weight": "peso", "voltage": "tensão"}
    un = {"temperature": "°C", "humidity": "%", "weight": "kg", "voltage": "V"}
    partes = []
    for c in regra["condicoes"]:
        v, u = nomes[c["variavel"]], un[c["variavel"]]
        if c["tipo"] == "limiar":
            partes.append(f"{v} {c['operador']} {c['valor']:g} {u}")
        elif c["tipo"] == "faixa":
            partes.append(f"{c['minimo']:g} {u} ≤ {v} ≤ {c['maximo']:g} {u}")
        else:
            partes.append(f"{c['sentido']} de {v} > {c['magnitude']:g} {u} em {c['janela_segundos'] // 60} min")
    junta = " E " if regra["conectivo"] == "E" else " OU "
    acao = regra["acao"]["evento"] + (" + notificar atuador" if regra["acao"]["notificar_atuador"] else "")
    return f"Nó {regra['node_id']} · {junta.join(partes)} → {acao}"
