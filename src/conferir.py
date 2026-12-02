"""Fase 4 – Conferência: eventos registrados na blockchain x gabarito (QP2).

Para cada contrato implantado, lê os eventos emitidos (ação e RegraNormalizada) e
compara com o gabarito calculado em Python sobre as mesmas leituras. Como o contrato
é uma máquina de estados causal, o gabarito de uma ingestão parcial é exatamente o
trecho do gabarito completo até o último timestamp registrado no contrato.

Uso:
    python src/conferir.py

Saídas: resultados/conferencia.md (tabela para o relatório) e
        resultados/conferencia_divergencias.csv (vazio quando tudo coincide).
"""
from __future__ import annotations

import argparse

import pandas as pd

from avaliador import gabarito
from blockchain import URL_PADRAO, conectar, eventos_emitidos
from comum import DIR_RESULTADOS, carregar_tratado
from deploy import carregar_implantacao, contrato_de


def conferir(w3, implantacao: dict, df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    linhas, divergencias = [], []
    for reg in implantacao["contratos"]:
        contrato = contrato_de(w3, reg)
        ultimo = contrato.functions.ultimoTimestamp().call()
        n_registradas = contrato.functions.totalLeituras().call()

        esperado = gabarito(reg["regra"], df)
        esperado = esperado[esperado.timestamp <= ultimo]
        n_esperadas = int(((df.node_id == reg["node_id"]) & (df.timestamp <= ultimo)).sum())
        conj_esp = set(zip(esperado.evento, esperado.timestamp.astype(int)))

        obtido = eventos_emitidos(contrato, reg["evento"])
        conj_obt = {(e["evento"], int(e["timestamp"])) for e in obtido}

        acertos = conj_esp & conj_obt
        for ev, ts in sorted(conj_esp - conj_obt):
            divergencias.append({"regra": reg["id"], "tipo": "faltou na blockchain", "evento": ev, "timestamp": ts})
        for ev, ts in sorted(conj_obt - conj_esp):
            divergencias.append({"regra": reg["id"], "tipo": "sobrou na blockchain", "evento": ev, "timestamp": ts})

        disparos_esp = sum(1 for ev, _ in conj_esp if ev == reg["evento"])
        disparos_obt = sum(1 for ev, _ in conj_obt if ev == reg["evento"])
        precisao = len(acertos) / len(conj_obt) if conj_obt else (1.0 if not conj_esp else 0.0)
        revocacao = len(acertos) / len(conj_esp) if conj_esp else (1.0 if not conj_obt else 0.0)
        linhas.append({
            "regra": reg["id"],
            "leituras_registradas": n_registradas,
            "leituras_esperadas": n_esperadas,
            "disparos_esperados": disparos_esp,
            "disparos_obtidos": disparos_obt,
            "eventos_esperados": len(conj_esp),
            "eventos_obtidos": len(conj_obt),
            "coincidentes": len(acertos),
            "precisao": precisao,
            "revocacao": revocacao,
            "ok": n_registradas == n_esperadas and conj_esp == conj_obt,
        })
    return pd.DataFrame(linhas), pd.DataFrame(divergencias, columns=["regra", "tipo", "evento", "timestamp"])


def tabela_md(resultado: pd.DataFrame) -> str:
    cab = ("| Regra | Leituras registradas | Disparos esperados | Disparos na blockchain | "
           "Eventos esperados | Eventos na blockchain | Coincidentes | Precisão | Revocação | Situação |\n"
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|\n")
    corpo = "".join(
        f"| {r.regra} | {r.leituras_registradas} de {r.leituras_esperadas} | {r.disparos_esperados} | "
        f"{r.disparos_obtidos} | {r.eventos_esperados} | {r.eventos_obtidos} | {r.coincidentes} | "
        f"{r.precisao:.2%} | {r.revocacao:.2%} | {'OK' if r.ok else 'DIVERGENTE'} |\n"
        for r in resultado.itertuples())
    return cab + corpo


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default=URL_PADRAO)
    args = p.parse_args()

    w3 = conectar(args.url)
    resultado, divergencias = conferir(w3, carregar_implantacao(), carregar_tratado())
    md = ("# Conferência: eventos na blockchain x gabarito\n\n"
          "Eventos comparados pelo par (nome do evento, timestamp da leitura). "
          "Precisão = coincidentes / eventos na blockchain; revocação = coincidentes / eventos esperados.\n\n"
          + tabela_md(resultado))
    (DIR_RESULTADOS / "conferencia.md").write_text(md, encoding="utf-8")
    divergencias.to_csv(DIR_RESULTADOS / "conferencia_divergencias.csv", index=False)

    print(tabela_md(resultado))
    if divergencias.empty:
        print("Todos os eventos registrados na blockchain coincidem com o gabarito.")
    else:
        print(f"{len(divergencias)} divergência(s) em resultados/conferencia_divergencias.csv")
        if (resultado.leituras_registradas < resultado.leituras_esperadas).any():
            print("Atenção: há leituras que não foram registradas (transações revertidas ou não enviadas).")


if __name__ == "__main__":
    main()
