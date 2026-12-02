"""Fase 4 – Ingestor de telemetria.

Lê a base tratada em ordem temporal e envia cada leitura, como transação JSON-RPC,
a todos os contratos implantados que monitoram aquele nó. Mede, por transação:

  - latência de envio      : tempo de resposta da chamada eth_sendTransaction
  - latência de confirmação: tempo entre o envio e a disponibilidade do recibo
                             (transação incluída em bloco), medido no cliente
  - bloco, gás usado e status (1 = sucesso, 0 = revertida)

Um fio (thread) envia as transações no ritmo pedido; outro coleta os recibos.
Assim, a taxa de envio não depende do tempo de confirmação.

Uso (depois de python src/deploy.py):
    python src/ingestor.py                     # envia tudo, o mais rápido possível
    python src/ingestor.py --taxa 10           # 10 transações por segundo
    python src/ingestor.py --limite 500        # só as primeiras 500 transações
    python src/ingestor.py --regras SLA3       # só para o contrato do SLA3
    python src/ingestor.py --rotulo exp_t10_r1 # nome do experimento nos arquivos de saída

Saídas: resultados/logs/<rotulo>.csv (uma linha por transação) e <rotulo>_resumo.json.
Se o contrato já recebeu leituras, as anteriores ao último timestamp registrado são
puladas (permite retomar uma ingestão interrompida).
"""
from __future__ import annotations

import argparse
import json
import queue
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from web3 import Web3
from web3.exceptions import TransactionNotFound

from blockchain import URL_PADRAO, conectar
from comum import DIR_RESULTADOS, VARIAVEIS, carregar_tratado, escalar
from deploy import carregar_implantacao, contrato_de

DIR_LOGS = DIR_RESULTADOS / "logs"
GAS_POR_TRANSACAO = 500_000   # teto fixo: evita uma chamada extra de estimativa por transação
INTERVALO_CONSULTA_S = 0.005  # intervalo entre consultas de recibo (resolução da medida)
TEMPO_MAX_RECIBO_S = 120
# Se o recibo não aparece e o nó também não reconhece mais a transação (nem como pendente),
# ela foi descartada pelo nó. Verificado a cada VERIFICACAO_DESCARTE_S, após CARENCIA_DESCARTE_S do envio.
CARENCIA_DESCARTE_S = 2.0
VERIFICACAO_DESCARTE_S = 0.5
ERRO_DESCARTE = "descartada pelo nó (transação desapareceu sem recibo)"


def montar_plano(w3: Web3, implantacao: dict[str, Any], df: pd.DataFrame,
                 ids: list[str] | None = None, limite: int | None = None) -> tuple[list[dict], dict[str, int]]:
    """Lista ordenada de transações a enviar e quantas leituras foram puladas por contrato."""
    regs = [r for r in implantacao["contratos"] if not ids or r["id"] in ids]
    if not regs:
        raise ValueError("Nenhum contrato selecionado. Confira --regras e resultados/implantacao.json.")
    contratos = {r["id"]: contrato_de(w3, r) for r in regs}
    ultimo = {r["id"]: contratos[r["id"]].functions.ultimoTimestamp().call() for r in regs}
    pulados = {r["id"]: 0 for r in regs}

    plano = []
    for linha in df.itertuples(index=False):
        for r in regs:
            if r["node_id"] != linha.node_id:
                continue
            ts = int(linha.timestamp)
            if ts <= ultimo[r["id"]]:
                pulados[r["id"]] += 1
                continue
            plano.append({
                "id_regra": r["id"], "contrato": contratos[r["id"]], "id_leitura": int(linha.id),
                "node_id": int(linha.node_id), "timestamp": ts,
                "valores": [escalar(getattr(linha, v)) for v in VARIAVEIS],
            })
            if limite and len(plano) >= limite:
                return plano, pulados
    return plano, pulados


def _coletor(url: str, fila: "queue.Queue", saida: list[dict]) -> None:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    while True:
        item = fila.get()
        if item is None:
            return
        if item["tx_hash"]:
            limite = time.perf_counter() + TEMPO_MAX_RECIBO_S
            ultima_verificacao = 0.0
            while True:
                try:
                    recibo = w3.eth.get_transaction_receipt(item["tx_hash"])
                    item["t_recibo"] = time.perf_counter()
                    item.update(bloco=recibo["blockNumber"], gas_usado=recibo["gasUsed"], status=recibo["status"])
                    break
                except TransactionNotFound:
                    agora = time.perf_counter()
                    if agora - item["t_aceite"] > CARENCIA_DESCARTE_S and agora - ultima_verificacao > VERIFICACAO_DESCARTE_S:
                        ultima_verificacao = agora
                        try:
                            w3.eth.get_transaction(item["tx_hash"])
                        except TransactionNotFound:
                            item["erro"] = ERRO_DESCARTE
                            break
                    if agora > limite:
                        item["erro"] = "timeout aguardando recibo"
                        break
                    time.sleep(INTERVALO_CONSULTA_S)
        saida.append(item)


def ingerir(w3: Web3, url: str, plano: list[dict], taxa: float = 0.0, conta: str | None = None,
            progresso: bool = True) -> pd.DataFrame:
    """Envia o plano no ritmo pedido (taxa em transações/s; 0 = sem pausa) e devolve o log."""
    conta = conta or w3.eth.accounts[0]
    fila: "queue.Queue" = queue.Queue()
    coletados: list[dict] = []
    fio = threading.Thread(target=_coletor, args=(url, fila, coletados), daemon=True)
    fio.start()

    t0 = time.perf_counter()
    relogio0 = time.time()
    for i, tx in enumerate(plano):
        if taxa > 0:
            alvo = t0 + i / taxa
            espera = alvo - time.perf_counter()
            if espera > 0:
                time.sleep(espera)
        item = {k: tx[k] for k in ("id_regra", "id_leitura", "node_id", "timestamp")}
        item.update(tx_hash=None, erro="", bloco=None, gas_usado=None, status=None, t_recibo=None)
        item["t_envio"] = time.perf_counter()
        try:
            h = tx["contrato"].functions.registrarLeitura(tx["node_id"], tx["timestamp"], *tx["valores"]) \
                .transact({"from": conta, "gas": GAS_POR_TRANSACAO})
            item["tx_hash"] = h
        except Exception as e:  # erro de rede, nó fora do ar, rejeição no envio
            item["erro"] = f"{type(e).__name__}: {e}"[:300]
        item["t_aceite"] = time.perf_counter()
        fila.put(item)
        if progresso and (i + 1) % 1000 == 0:
            print(f"  {i + 1}/{len(plano)} transações enviadas ({time.perf_counter() - t0:.1f} s)")
    fila.put(None)
    fio.join()

    log = pd.DataFrame(coletados)
    if log.empty:
        return log
    log["tx_hash"] = log["tx_hash"].map(lambda h: h.hex() if h is not None else "")
    log["inicio_unix"] = relogio0
    log["t_envio_s"] = log["t_envio"] - t0
    log["latencia_envio_ms"] = (log["t_aceite"] - log["t_envio"]) * 1000
    log["latencia_confirmacao_ms"] = (log["t_recibo"] - log["t_envio"]) * 1000
    log["t_recibo_s"] = log["t_recibo"] - t0
    colunas = ["id_regra", "id_leitura", "node_id", "timestamp", "tx_hash", "t_envio_s", "t_recibo_s",
               "latencia_envio_ms", "latencia_confirmacao_ms", "bloco", "gas_usado", "status", "erro", "inicio_unix"]
    return log[colunas]


def resumir(log: pd.DataFrame, taxa_alvo: float) -> dict[str, Any]:
    n = len(log)
    ok = log[log.status == 1]
    falha_envio = int((log.tx_hash == "").sum())
    revertidas = int((log.status == 0).sum())
    timeouts = int(log.erro.str.contains("timeout").sum())
    descartadas = int((log.erro == ERRO_DESCARTE).sum())
    duracao = float(log.t_recibo_s.max() - log.t_envio_s.min()) if len(ok) else float("nan")
    lat = ok.latencia_confirmacao_ms

    def pct(s: pd.Series, q: float) -> float:
        return round(float(np.percentile(s, q)), 2) if len(s) else float("nan")

    return {
        "transacoes": n,
        "sucesso": len(ok),
        "taxa_sucesso": round(len(ok) / n, 6) if n else float("nan"),
        "falhas_envio": falha_envio,
        "revertidas": revertidas,
        "timeouts": timeouts,
        "descartadas": descartadas,
        "taxa_descarte": round(descartadas / n, 6) if n else float("nan"),
        "taxa_alvo_tps": taxa_alvo,
        "taxa_envio_efetiva_tps": round(n / float(log.t_envio_s.max()), 2) if n > 1 and log.t_envio_s.max() > 0 else float("nan"),
        "vazao_tps": round(len(ok) / duracao, 2) if duracao and duracao > 0 else float("nan"),
        "duracao_s": round(duracao, 3),
        "blocos": int(log.bloco.nunique()),
        "latencia_envio_ms": {"media": round(float(log.latencia_envio_ms.mean()), 2),
                              "p50": pct(log.latencia_envio_ms, 50), "p95": pct(log.latencia_envio_ms, 95)},
        "latencia_confirmacao_ms": {"media": round(float(lat.mean()), 2), "desvio": round(float(lat.std()), 2),
                                    "p50": pct(lat, 50), "p95": pct(lat, 95), "p99": pct(lat, 99),
                                    "max": round(float(lat.max()), 2) if len(lat) else float("nan")},
        "gas_por_regra": {k: {"media": round(float(g.mean()), 1), "min": int(g.min()), "max": int(g.max())}
                          for k, g in ok.groupby("id_regra").gas_usado},
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default=URL_PADRAO)
    p.add_argument("--taxa", type=float, default=0.0, help="transações por segundo (0 = sem pausa)")
    p.add_argument("--limite", type=int, default=None, help="número máximo de transações")
    p.add_argument("--regras", nargs="*", default=None, help="IDs das regras (ex.: SLA1 SLA3)")
    p.add_argument("--rotulo", default=None, help="nome do experimento nos arquivos de saída")
    p.add_argument("--conta", type=int, default=0)
    args = p.parse_args()

    w3 = conectar(args.url)
    implantacao = carregar_implantacao()
    plano, pulados = montar_plano(w3, implantacao, carregar_tratado(), args.regras, args.limite)
    if any(pulados.values()):
        print(f"Leituras já registradas anteriormente (puladas): {pulados}")
    if not plano:
        print("Nada a enviar: os contratos já receberam todas as leituras. Rode deploy.py para recomeçar.")
        return
    print(f"Enviando {len(plano)} transações para {sorted({t['id_regra'] for t in plano})} "
          f"(taxa {'máxima' if args.taxa <= 0 else f'{args.taxa:g} tx/s'})...")

    log = ingerir(w3, args.url, plano, args.taxa, w3.eth.accounts[args.conta])
    resumo = resumir(log, args.taxa)
    resumo.update(no=w3.client_version, chain_id=w3.eth.chain_id, url=args.url,
                  regras=sorted(log.id_regra.unique().tolist()), limite=args.limite)

    rotulo = args.rotulo or time.strftime("ingestao_%Y%m%d-%H%M%S")
    DIR_LOGS.mkdir(parents=True, exist_ok=True)
    log.to_csv(DIR_LOGS / f"{rotulo}.csv", index=False)
    (DIR_LOGS / f"{rotulo}_resumo.json").write_text(json.dumps(resumo, indent=2, ensure_ascii=False), encoding="utf-8")

    lc = resumo["latencia_confirmacao_ms"]
    print(f"\nTransações: {resumo['transacoes']}  |  sucesso: {resumo['taxa_sucesso']:.2%}  |  "
          f"revertidas: {resumo['revertidas']}  |  descartadas pelo nó: {resumo['descartadas']}  |  "
          f"falhas de envio: {resumo['falhas_envio']}")
    print(f"Vazão: {resumo['vazao_tps']} tx/s em {resumo['duracao_s']} s ({resumo['blocos']} blocos)")
    print(f"Latência de confirmação (ms): média {lc['media']}  p50 {lc['p50']}  p95 {lc['p95']}  máx {lc['max']}")
    for rid, g in resumo["gas_por_regra"].items():
        print(f"Gás por leitura {rid}: média {g['media']:.0f} (mín {g['min']}, máx {g['max']})")
    print(f"\nLog: {(DIR_LOGS / f'{rotulo}.csv').relative_to(DIR_RESULTADOS.parent)}")


if __name__ == "__main__":
    main()
