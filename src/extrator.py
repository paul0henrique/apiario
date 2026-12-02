"""Fase 5 – Extração semântica: regra em português -> representação intermediária (JSON).

O LLM só interpreta a língua. A resposta é validada pelo mesmo esquema e pelas mesmas
verificações semânticas das Fases 2 e 3; só uma regra válida segue para o gerador.

Uso:
    python src/extrator.py "Se a tensão do nó 3 for menor que 3,5 V, registre manutenção da bateria."
    python src/extrator.py "<regra>" --salvar SLA4      # grava regras/geradas/sla4.json
    python src/extrator.py "<regra>" --provedor ollama --modelo llama3.1:8b

Depois de --salvar, a regra pode ser publicada com:
    python src/deploy.py regras/geradas/sla4.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from comum import DIR_REGRAS, RAIZ
from llm import Provedor, obter_provedor
import regra as mod_regra

ARQ_PROMPT = RAIZ / "prompts" / "extracao_v1.txt"
DIR_GERADAS = DIR_REGRAS / "geradas"


def prompt_sistema(caminho: Path = ARQ_PROMPT) -> str:
    return caminho.read_text(encoding="utf-8")


def versao_prompt(caminho: Path = ARQ_PROMPT) -> str:
    """Identificador do prompt usado: nome do arquivo + 12 primeiros caracteres do SHA-256."""
    return f"{caminho.stem}@{hashlib.sha256(caminho.read_bytes()).hexdigest()[:12]}"


@dataclass
class ResultadoExtracao:
    texto: str
    situacao: str            # regra | fora_de_escopo | json_invalido | esquema_invalido | erro_chamada
    regra: dict | None
    resposta_bruta: str
    erro: str
    latencia_ms: float | None
    tokens_entrada: int | None
    tokens_saida: int | None
    provedor: str
    modelo: str

    def para_dict(self) -> dict[str, Any]:
        return asdict(self)


def interpretar_resposta(bruta: str) -> tuple[str, dict | None, str]:
    """Converte o texto devolvido pelo LLM em (situacao, regra_ou_objeto, erro)."""
    texto = bruta.strip()
    texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto, flags=re.IGNORECASE)
    ini, fim = texto.find("{"), texto.rfind("}")
    if ini < 0 or fim <= ini:
        return "json_invalido", None, "resposta sem objeto JSON"
    try:
        obj = json.loads(texto[ini:fim + 1])
    except json.JSONDecodeError as e:
        return "json_invalido", None, f"JSON malformado: {e}"
    if not isinstance(obj, dict):
        return "json_invalido", None, "a resposta não é um objeto JSON"
    if obj.get("fora_de_escopo") is True:
        erros = list(mod_regra._VALIDADOR.iter_errors(obj))
        return ("fora_de_escopo", obj, "") if not erros else ("esquema_invalido", obj, erros[0].message)
    try:
        return "regra", mod_regra.validar(obj), ""
    except mod_regra.ErroRegra as e:
        return "esquema_invalido", obj, str(e)


def extrair(texto: str, provedor: Provedor, sistema: str | None = None) -> ResultadoExtracao:
    sistema = sistema or prompt_sistema()
    try:
        r = provedor.completar(sistema, f"Regra: {texto.strip()}")
    except Exception as e:  # noqa: BLE001
        return ResultadoExtracao(texto, "erro_chamada", None, "", f"{type(e).__name__}: {e}"[:500],
                                 None, None, None, provedor.nome, provedor.modelo)
    situacao, obj, erro = interpretar_resposta(r.texto)
    return ResultadoExtracao(texto, situacao, obj, r.texto, erro, round(r.latencia_ms, 1),
                             r.tokens_entrada, r.tokens_saida, provedor.nome, provedor.modelo)


def salvar_regra(resultado: ResultadoExtracao, id_regra: str, destino: Path = DIR_GERADAS) -> Path:
    if resultado.situacao != "regra":
        raise ValueError(f"Não há regra válida para salvar (situação: {resultado.situacao}).")
    destino.mkdir(parents=True, exist_ok=True)
    arq = destino / f"{id_regra.lower()}.json"
    dados = {"id": id_regra, "texto": resultado.texto, "regra": resultado.regra,
             "origem": {"provedor": resultado.provedor, "modelo": resultado.modelo, "prompt": versao_prompt()}}
    arq.write_text(json.dumps(dados, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return arq


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("texto", help="regra em português, entre aspas")
    p.add_argument("--provedor", default=None, help="gemini (padrão), anthropic ou ollama")
    p.add_argument("--modelo", default=None)
    p.add_argument("--salvar", metavar="ID", default=None, help="grava a regra em regras/geradas/<id>.json")
    args = p.parse_args()

    try:
        prov = obter_provedor(args.provedor, args.modelo)
    except (RuntimeError, ValueError, ImportError) as e:
        raise SystemExit(f"Erro: {e}")
    res = extrair(args.texto, prov)
    print(f"Modelo: {prov.nome} / {prov.modelo}   |   prompt: {versao_prompt()}   |   {res.latencia_ms} ms")
    print(f"Situação: {res.situacao}")
    if res.situacao == "regra":
        print(f"Interpretação: {mod_regra.descrever(res.regra)}")
        print(json.dumps(res.regra, indent=2, ensure_ascii=False))
        if args.salvar:
            arq = salvar_regra(res, args.salvar)
            print(f"\nRegra salva em {arq.relative_to(RAIZ)}. Para publicar: python src/deploy.py {arq.relative_to(RAIZ)}")
    elif res.situacao == "fora_de_escopo":
        print(f"Motivo: {res.regra.get('motivo', '-')}")
    else:
        print(f"Erro: {res.erro}")
        if res.resposta_bruta:
            print(f"Resposta do modelo:\n{res.resposta_bruta}")


if __name__ == "__main__":
    main()
