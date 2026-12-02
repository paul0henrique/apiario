"""Gabarito: avalia uma regra diretamente sobre a base tratada, sem blockchain.

Este módulo reproduz, em Python e com os MESMOS inteiros em ponto fixo, a lógica
que o contrato gerado executa on-chain. Ele responde: "em quais leituras a regra
deveria disparar?". Os eventos emitidos pelo contrato são depois comparados com
esta saída (QP2).

Semântica (idêntica à do template Solidity):
  - Somente leituras do node_id da regra, em ordem crescente de timestamp.
  - limiar : valor <op> limiar
  - faixa  : minimo <= valor <= maximo
  - variacao/queda  : max(janela) - valor > magnitude
    variacao/aumento: valor - min(janela) > magnitude
    janela = leitura atual + até TAM_JANELA leituras anteriores com t_i > t - janela_segundos
  - Disparo por borda: o evento da ação é emitido quando a regra passa de falsa para
    verdadeira; "RegraNormalizada" é emitido quando volta a ser falsa.

Uso:
    python src/avaliador.py            # gera resultados/gabarito_<ID>.csv para regras/*.json
"""
from __future__ import annotations

import operator
from collections import deque
from typing import Any, Iterable

import pandas as pd

from comum import DIR_REGRAS, DIR_RESULTADOS, TAM_JANELA, VARIAVEIS, carregar_tratado, escalar
import regra as mod_regra

_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq}


class AvaliadorRegra:
    """Máquina de estados equivalente ao contrato gerado para uma regra."""

    def __init__(self, regra: dict[str, Any]):
        self.regra = regra
        self.ativa = False
        self.ultimo_ts = 0
        vars_janela = {c["variavel"] for c in regra["condicoes"] if c["tipo"] == "variacao"}
        self.janelas = {v: deque(maxlen=TAM_JANELA) for v in vars_janela}

    def _condicao(self, c: dict[str, Any], ts: int, leitura: dict[str, int]) -> bool:
        v = leitura[c["variavel"]]
        if c["tipo"] == "limiar":
            return _OPS[c["operador"]](v, escalar(c["valor"]))
        if c["tipo"] == "faixa":
            return escalar(c["minimo"]) <= v <= escalar(c["maximo"])
        janela = [x for (t, x) in self.janelas[c["variavel"]] if t + c["janela_segundos"] > ts]
        if c["sentido"] == "queda":
            return max([v, *janela]) - v > escalar(c["magnitude"])
        return v - min([v, *janela]) > escalar(c["magnitude"])

    def registrar(self, node_id: int, ts: int, leitura: dict[str, int]) -> str | None:
        """Processa uma leitura (já em inteiros). Devolve 'disparo', 'normalizacao' ou None."""
        if node_id != self.regra["node_id"]:
            raise ValueError("leitura de outro nó")
        if ts <= self.ultimo_ts:
            raise ValueError("timestamp fora de ordem")
        self.ultimo_ts = ts

        resultados = [self._condicao(c, ts, leitura) for c in self.regra["condicoes"]]
        for var, fila in self.janelas.items():
            fila.append((ts, leitura[var]))
        satisfeita = all(resultados) if self.regra["conectivo"] == "E" else any(resultados)

        if satisfeita and not self.ativa:
            self.ativa = True
            return "disparo"
        if not satisfeita and self.ativa:
            self.ativa = False
            return "normalizacao"
        return None


def leituras_do_no(df: pd.DataFrame, node_id: int) -> Iterable[tuple[int, int, dict[str, int]]]:
    """Gera (id, timestamp, leitura_em_inteiros) para um nó, em ordem temporal."""
    g = df[df.node_id == node_id].sort_values("timestamp")
    for linha in g.itertuples(index=False):
        yield int(linha.id), int(linha.timestamp), {v: escalar(getattr(linha, v)) for v in VARIAVEIS}


def gabarito(regra: dict[str, Any], df: pd.DataFrame, evento: str | None = None) -> pd.DataFrame:
    """Lista de eventos esperados para a regra na base."""
    av = AvaliadorRegra(regra)
    nome = evento or regra["acao"]["evento"]
    eventos = []
    for id_linha, ts, leitura in leituras_do_no(df, regra["node_id"]):
        r = av.registrar(regra["node_id"], ts, leitura)
        if r:
            eventos.append({"id_leitura": id_linha, "timestamp": ts,
                            "evento": nome if r == "disparo" else "RegraNormalizada", **leitura})
    return pd.DataFrame(eventos, columns=["id_leitura", "timestamp", "evento", *VARIAVEIS])


def main() -> None:
    df = carregar_tratado()
    DIR_RESULTADOS.mkdir(exist_ok=True)
    resumo = []
    for arq in sorted(DIR_REGRAS.glob("*.json")):
        meta, r = mod_regra.carregar(arq)
        gab = gabarito(r, df)
        gab.to_csv(DIR_RESULTADOS / f"gabarito_{meta['id']}.csv", index=False)
        n_leituras = int((df.node_id == r["node_id"]).sum())
        disparos = int((gab.evento == r["acao"]["evento"]).sum())
        resumo.append((meta["id"], mod_regra.descrever(r), n_leituras, disparos, len(gab) - disparos))
    print(f"{'Regra':6} {'Leituras':>8} {'Disparos':>8} {'Normaliz.':>9}  Descrição")
    for rid, desc, n, d, nz in resumo:
        print(f"{rid:6} {n:8d} {d:8d} {nz:9d}  {desc}")


if __name__ == "__main__":
    main()
