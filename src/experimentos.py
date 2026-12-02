"""Fase 7 – Experimentos de desempenho (latência, vazão, taxa de sucesso e gás).

Roda sozinho todas as combinações de MODO DE MINERAÇÃO x TAXA DE ENVIO x REPETIÇÃO.
Para cada (modo, repetição) o script sobe um Ganache NOVO numa porta própria (8546,
para não interferir com o Ganache que você usa na porta 8545), publica os três SLAs e
executa as taxas em ordem aleatória (sorteio com semente fixa, para não favorecer
nenhuma taxa pela ordem). Ao final, consolida tudo e gera tabelas e gráficos.

Uso:
    python src/experimentos.py                      # configuração completa (~30–40 min)
    python src/experimentos.py --rapido             # teste curto (~2 min) para conferir se tudo funciona
    python src/experimentos.py --repeticoes 3 --duracao 20 --rotulo exp_curto
    python src/experimentos.py --so-graficos --rotulo exp_rpg   # refaz só tabelas/gráficos

Saídas em resultados/experimentos/<rotulo>/:
    ambiente.json        máquina, sistema, versões (Python, Node, Ganache, solc, web3)
    execucoes.csv        uma linha por execução (modo, repetição, taxa) com todas as métricas
    agregado.csv         média, desvio padrão e IC95% por modo x taxa
    gas_por_regra.csv    gás por leitura de cada SLA
    tabela_desempenho.tex, tabela_gas.tex   tabelas prontas para o LaTeX
    fig_latencia.pdf/.png, fig_vazao.pdf/.png, fig_cdf_latencia.pdf/.png, fig_gas.pdf/.png
    logs/                log por transação de cada execução
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from blockchain import conectar
from comum import DIR_REGRAS, DIR_RESULTADOS, carregar_tratado
from deploy import implantar
from ingestor import ingerir, montar_plano, resumir

DIR_EXP = DIR_RESULTADOS / "experimentos"
MODOS = {
    "instantanea": {"rotulo": "Mineração instantânea", "args": ["--miner.instamine", "eager"]},
    "bloco_1s": {"rotulo": "Bloco a cada 1 s", "args": ["--miner.blockTime", "1"]},
}
TAXA_MAXIMA = 0  # 0 = sem pausa entre envios (satura o nó)
TX_TAXA_MAXIMA = 2000

# Valores críticos da distribuição t de Student (bicaudal, 95%) por graus de liberdade
_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262,
        10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 19: 2.093, 24: 2.064, 29: 2.045}


def t95(gl: int) -> float:
    if gl <= 0:
        return float("nan")
    chaves = sorted(_T95)
    return _T95[max(k for k in chaves if k <= gl)] if gl < 30 else 1.96


# ---------------------------------------------------------------------------
# Ambiente
# ---------------------------------------------------------------------------
def _cmd(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:  # noqa: BLE001
        return "?"


def descrever_ambiente() -> dict:
    mem = "?"
    if sys.platform == "darwin":
        bytes_ = _cmd(["sysctl", "-n", "hw.memsize"])
        cpu = _cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
        sistema = f"macOS {_cmd(['sw_vers', '-productVersion'])}"
        mem = f"{int(bytes_) / 2**30:.0f} GB" if bytes_.isdigit() else "?"
    else:
        cpu = platform.processor() or "?"
        sistema = f"{platform.system()} {platform.release()}"
        try:
            for linha in Path("/proc/meminfo").read_text().splitlines():
                if linha.startswith("MemTotal"):
                    mem = f"{int(linha.split()[1]) / 2**20:.0f} GB"
                if not cpu or cpu == "?":
                    pass
            for linha in Path("/proc/cpuinfo").read_text().splitlines():
                if linha.startswith("model name"):
                    cpu = linha.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
    import solcx
    import web3
    return {
        "sistema": sistema, "processador": cpu, "nucleos": os.cpu_count(), "memoria": mem,
        "arquitetura": platform.machine(), "python": platform.python_version(),
        "node": _cmd(["node", "--version"]), "ganache": _cmd([shutil.which("ganache") or "ganache", "--version"]),
        "web3py": web3.__version__, "solc": "0.8.24",
        "py_solc_x": getattr(solcx, "__version__", "?"),
    }


# ---------------------------------------------------------------------------
# Ganache
# ---------------------------------------------------------------------------
def _porta_livre(preferida: int) -> int:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", preferida))
            return preferida
        except OSError:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


class Ganache:
    def __init__(self, modo: str, porta: int):
        exe = shutil.which("ganache")
        if not exe:
            raise SystemExit("Ganache não encontrado. Instale com: npm install -g ganache@7")
        self.porta = _porta_livre(porta)
        self.url = f"http://127.0.0.1:{self.porta}"
        self.proc = subprocess.Popen(
            [exe, "--server.port", str(self.porta), "--wallet.deterministic", "--logging.quiet",
             "--chain.chainId", "1337", *MODOS[modo]["args"]],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def __enter__(self):
        for _ in range(120):
            try:
                self.w3 = conectar(self.url)
                return self
            except ConnectionError:
                time.sleep(0.5)
        self.proc.kill()
        raise RuntimeError("Ganache não respondeu")

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------
def executar(pasta: Path, modos: list[str], taxas: list[float], repeticoes: int, duracao: float,
             porta: int, semente: int) -> pd.DataFrame:
    df = carregar_tratado()
    regras = sorted(DIR_REGRAS.glob("*.json"))
    (pasta / "logs").mkdir(parents=True, exist_ok=True)
    arq_exec = pasta / "execucoes.csv"
    linhas = pd.read_csv(arq_exec).to_dict("records") if arq_exec.exists() else []
    feitas = {(r["modo"], int(r["repeticao"]), float(r["taxa_alvo"])) for r in linhas}
    implantacoes = []
    rng = random.Random(semente)

    total = len(modos) * repeticoes * len(taxas)
    n = len(feitas)
    for modo in modos:
        for rep in range(1, repeticoes + 1):
            ordem = taxas[:]
            rng.shuffle(ordem)
            if all((modo, rep, float(t)) in feitas for t in ordem):
                continue
            with Ganache(modo, porta) as g:
                inicio = time.perf_counter()
                regs = implantar(g.w3, regras)
                implantacoes += [{"modo": modo, "repeticao": rep, "regra": r["id"], "gas_deploy": r["gas_deploy"],
                                  "tempo_deploy_s": r["tempo_deploy_s"]} for r in regs]
                impl = {"contratos": regs}
                for taxa in ordem:
                    if (modo, rep, float(taxa)) in feitas:
                        continue
                    limite = TX_TAXA_MAXIMA if taxa == TAXA_MAXIMA else max(30, int(round(taxa * duracao)))
                    plano, _ = montar_plano(g.w3, impl, df, limite=limite)
                    n += 1
                    rot = "máxima" if taxa == TAXA_MAXIMA else f"{taxa:g} tx/s"
                    print(f"[{n}/{total}] {MODOS[modo]['rotulo']} · repetição {rep} · taxa {rot} · {len(plano)} transações")
                    log = ingerir(g.w3, g.url, plano, float(taxa), progresso=False)
                    nome = f"{modo}_r{rep}_t{'max' if taxa == TAXA_MAXIMA else f'{taxa:g}'}"
                    log.to_csv(pasta / "logs" / f"{nome}.csv", index=False)
                    res = resumir(log, float(taxa))
                    lc = res["latencia_confirmacao_ms"]
                    linhas.append({
                        "modo": modo, "repeticao": rep, "taxa_alvo": float(taxa), "transacoes": res["transacoes"],
                        "sucesso": res["sucesso"], "taxa_sucesso": res["taxa_sucesso"],
                        "revertidas": res["revertidas"], "falhas_envio": res["falhas_envio"], "timeouts": res["timeouts"],
                        "descartadas": res["descartadas"], "taxa_descarte": res["taxa_descarte"],
                        "taxa_envio_efetiva": res["taxa_envio_efetiva_tps"], "vazao_tps": res["vazao_tps"],
                        "duracao_s": res["duracao_s"], "blocos": res["blocos"],
                        "tx_por_bloco": round(res["sucesso"] / res["blocos"], 2) if res["blocos"] else float("nan"),
                        "lat_envio_media_ms": res["latencia_envio_ms"]["media"],
                        "lat_media_ms": lc["media"], "lat_desvio_ms": lc["desvio"], "lat_p50_ms": lc["p50"],
                        "lat_p95_ms": lc["p95"], "lat_p99_ms": lc["p99"], "lat_max_ms": lc["max"],
                        "log": f"logs/{nome}.csv",
                    })
                    pd.DataFrame(linhas).to_csv(arq_exec, index=False)
                    print(f"      sucesso {res['taxa_sucesso']:.1%} · descartadas {res['descartadas']} · vazão {res['vazao_tps']} tx/s · "
                          f"latência média {lc['media']} ms (p95 {lc['p95']})")
                print(f"      repetição concluída em {time.perf_counter() - inicio:.0f} s")
    if implantacoes:
        arq_dep = pasta / "deploy.csv"
        antigo = pd.read_csv(arq_dep) if arq_dep.exists() else pd.DataFrame()
        pd.concat([antigo, pd.DataFrame(implantacoes)], ignore_index=True).to_csv(arq_dep, index=False)
    return pd.DataFrame(linhas)


# ---------------------------------------------------------------------------
# Consolidação
# ---------------------------------------------------------------------------
METRICAS = ["vazao_tps", "taxa_envio_efetiva", "lat_media_ms", "lat_p50_ms", "lat_p95_ms", "lat_p99_ms",
            "taxa_sucesso", "taxa_descarte", "tx_por_bloco", "lat_envio_media_ms"]


def agregar(execucoes: pd.DataFrame) -> pd.DataFrame:
    linhas = []
    if "descartadas" not in execucoes:
        execucoes = execucoes.assign(descartadas=0, taxa_descarte=0.0)
    execucoes = execucoes.fillna({"descartadas": 0, "taxa_descarte": 0.0})
    for (modo, taxa), g in execucoes.groupby(["modo", "taxa_alvo"]):
        linha = {"modo": modo, "taxa_alvo": taxa, "n": len(g), "transacoes_total": int(g.transacoes.sum()),
                 "revertidas_total": int(g.revertidas.sum()), "falhas_envio_total": int(g.falhas_envio.sum()),
                 "descartadas_total": int(g.descartadas.sum()) if "descartadas" in g else 0}
        for m in METRICAS:
            v = g[m].astype(float)
            media, desvio = v.mean(), v.std(ddof=1) if len(v) > 1 else 0.0
            linha[f"{m}_media"] = media
            linha[f"{m}_desvio"] = desvio
            linha[f"{m}_ic95"] = t95(len(v) - 1) * desvio / math.sqrt(len(v)) if len(v) > 1 else float("nan")
        linhas.append(linha)
    ordem = {m: i for i, m in enumerate(MODOS)}
    ag = pd.DataFrame(linhas)
    ag["_o"] = ag.modo.map(ordem)
    ag["_t"] = ag.taxa_alvo.replace({TAXA_MAXIMA: 1e9})
    return ag.sort_values(["_o", "_t"]).drop(columns=["_o", "_t"]).reset_index(drop=True)


def gas_por_regra(pasta: Path, execucoes: pd.DataFrame) -> pd.DataFrame:
    logs = [pd.read_csv(pasta / f) for f in execucoes.log]
    tudo = pd.concat(logs, ignore_index=True)
    ok = tudo[tudo.status == 1]
    g = ok.groupby("id_regra").gas_usado.agg(["mean", "median", "min", "max", "count"]).reset_index()
    g.columns = ["regra", "gas_medio", "gas_mediano", "gas_min", "gas_max", "transacoes"]
    dep = pasta / "deploy.csv"
    if dep.exists():
        d = pd.read_csv(dep).groupby("regra").gas_deploy.mean().rename("gas_deploy").reset_index()
        g = g.merge(d, on="regra", how="left")
    return g


def _rot_taxa(t: float) -> str:
    return "Máx." if t == TAXA_MAXIMA else f"{t:g}"


def tabelas_latex(pasta: Path, ag: pd.DataFrame, gas: pd.DataFrame) -> None:
    linhas = [r"\begin{tabular}{l r r r r r r r}", r"\toprule",
              r"\textbf{Modo} & \textbf{Taxa alvo} & \textbf{Vazão (tx/s)} & \textbf{Latência média (ms)} & "
              r"\textbf{P95 (ms)} & \textbf{Tx/bloco} & \textbf{Sucesso} & \textbf{Descartadas} \\", r"\midrule"]
    anterior = None
    for r in ag.itertuples():
        modo = MODOS[r.modo]["rotulo"] if r.modo != anterior else ""
        if anterior and r.modo != anterior:
            linhas.append(r"\midrule")
        anterior = r.modo
        def pm(m):
            ic = getattr(r, f"{m}_ic95")
            return f"{getattr(r, f'{m}_media'):.1f}" + ("" if math.isnan(ic) else f" $\\pm$ {ic:.1f}")
        linhas.append(f"{modo} & {_rot_taxa(r.taxa_alvo)} & {pm('vazao_tps')} & {pm('lat_media_ms')} & "
                      f"{pm('lat_p95_ms')} & {getattr(r, 'tx_por_bloco_media'):.1f} & "
                      f"{100 * getattr(r, 'taxa_sucesso_media'):.1f}\\% & {r.descartadas_total} \\\\")
    linhas += [r"\bottomrule", r"\end{tabular}"]
    (pasta / "tabela_desempenho.tex").write_text("\n".join(linhas) + "\n", encoding="utf-8")

    linhas = [r"\begin{tabular}{l r r r r}", r"\toprule",
              r"\textbf{Regra} & \textbf{Gás de \textit{deploy}} & \textbf{Gás médio por leitura} & "
              r"\textbf{Mín.} & \textbf{Máx.} \\", r"\midrule"]
    for r in gas.itertuples():
        dep = f"{r.gas_deploy:,.0f}".replace(",", ".") if "gas_deploy" in gas.columns else "--"
        linhas.append(f"{r.regra} & {dep} & {r.gas_medio:,.0f} & {r.gas_min:,} & {r.gas_max:,} \\\\".replace(",", "."))
    linhas += [r"\bottomrule", r"\end{tabular}"]
    (pasta / "tabela_gas.tex").write_text("\n".join(linhas) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Gráficos (paleta categórica validada: azul #2a78d6, laranja #eb6834; tinta e grade neutras)
# ---------------------------------------------------------------------------
COR = {"instantanea": "#2a78d6", "bloco_1s": "#eb6834"}
MARCADOR = {"instantanea": "o", "bloco_1s": "s"}
LINHA = {"instantanea": "-", "bloco_1s": "--"}
TINTA, TINTA2, MUDO, GRADE, EIXO = "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7"


def _estilo(ax, titulo_y: str, titulo_x: str | None = None):
    ax.set_facecolor("white")
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    for lado in ("left", "bottom"):
        ax.spines[lado].set_color(EIXO)
    ax.tick_params(colors=MUDO, labelcolor=TINTA2, labelsize=9)
    ax.grid(axis="y", color=GRADE, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.set_ylabel(titulo_y, color=TINTA2, fontsize=10)
    if titulo_x:
        ax.set_xlabel(titulo_x, color=TINTA2, fontsize=10)


def graficos(pasta: Path, execucoes: pd.DataFrame, ag: pd.DataFrame, gas: pd.DataFrame) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "sans-serif", "font.size": 10, "pdf.fonttype": 42})

    taxas = [t for t in sorted(ag.taxa_alvo.unique(), key=lambda t: 1e9 if t == TAXA_MAXIMA else t)]
    pos = {t: i for i, t in enumerate(taxas)}
    rotulos = [("Máx." if t == TAXA_MAXIMA else f"{t:g}") for t in taxas]

    def salvar(fig, nome):
        fig.tight_layout()
        for ext in ("pdf", "png"):
            fig.savefig(pasta / f"{nome}.{ext}", dpi=200, facecolor="white")
        plt.close(fig)

    # 1) Latência de confirmação (média e P95) por taxa
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    for modo, g in ag.groupby("modo", sort=False):
        x = [pos[t] for t in g.taxa_alvo]
        ax.errorbar(x, g.lat_media_ms_media, yerr=g.lat_media_ms_ic95.fillna(0), color=COR[modo],
                    marker=MARCADOR[modo], linestyle=LINHA[modo], linewidth=2, markersize=7, capsize=3,
                    label=f"{MODOS[modo]['rotulo']} (média)")
        ax.plot(x, g.lat_p95_ms_media, color=COR[modo], marker=MARCADOR[modo], linestyle=":", linewidth=1.2,
                markersize=5, markerfacecolor="white", label=f"{MODOS[modo]['rotulo']} (P95)")
    ax.set_yscale("log")
    ax.set_xticks(range(len(taxas)), rotulos)
    _estilo(ax, "Latência de confirmação (ms, escala log)", "Taxa de envio alvo (transações/s)")
    ax.legend(frameon=False, fontsize=8, labelcolor=TINTA2)
    salvar(fig, "fig_latencia")

    # 2) Vazão efetiva x taxa alvo (com a referência ideal y = x)
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    fixas = [t for t in taxas if t != TAXA_MAXIMA]
    ax.plot([pos[t] for t in fixas], fixas, color=MUDO, linestyle=(0, (1, 2)), linewidth=1.2, label="Ideal (vazão = taxa alvo)")
    for modo, g in ag.groupby("modo", sort=False):
        x = [pos[t] for t in g.taxa_alvo]
        ax.errorbar(x, g.vazao_tps_media, yerr=g.vazao_tps_ic95.fillna(0), color=COR[modo], marker=MARCADOR[modo],
                    linestyle=LINHA[modo], linewidth=2, markersize=7, capsize=3, label=MODOS[modo]["rotulo"])
        ultimo = g.iloc[-1]
        ax.annotate(f"{ultimo.vazao_tps_media:.0f}", (pos[ultimo.taxa_alvo], ultimo.vazao_tps_media),
                    textcoords="offset points", xytext=(8, -3), fontsize=8, color=TINTA2)
    ax.set_xticks(range(len(taxas)), rotulos)
    _estilo(ax, "Vazão efetiva (transações/s)", "Taxa de envio alvo (transações/s)")
    ax.legend(frameon=False, fontsize=8, labelcolor=TINTA2)
    salvar(fig, "fig_vazao")

    # 3) CDF da latência na maior taxa fixa
    alvo = max(fixas) if fixas else taxas[-1]
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    for modo in [m for m in MODOS if m in execucoes.modo.unique()]:
        sel = execucoes[(execucoes.modo == modo) & (execucoes.taxa_alvo == alvo)]
        lat = pd.concat([pd.read_csv(pasta / f) for f in sel.log]).query("status == 1").latencia_confirmacao_ms
        if lat.empty:
            continue
        v = np.sort(lat.to_numpy())
        ax.plot(v, np.arange(1, len(v) + 1) / len(v), color=COR[modo], linestyle=LINHA[modo], linewidth=2,
                label=MODOS[modo]["rotulo"])
    ax.set_xscale("log")
    ax.set_ylim(0, 1.02)
    _estilo(ax, "Proporção acumulada", f"Latência de confirmação (ms, escala log) — taxa alvo {alvo:g} tx/s")
    ax.grid(axis="x", color=GRADE, linewidth=0.6)
    ax.legend(frameon=False, fontsize=8, labelcolor=TINTA2, loc="center")
    salvar(fig, "fig_cdf_latencia")

    # 4) Gás médio por leitura, por regra (uma só medida: uma só cor, com rótulos de valor)
    fig, ax = plt.subplots(figsize=(5.2, 3.2))
    barras = ax.bar(gas.regra, gas.gas_medio, color=COR["instantanea"], width=0.55)
    for b, v in zip(barras, gas.gas_medio):
        ax.annotate(f"{v:,.0f}".replace(",", "."), (b.get_x() + b.get_width() / 2, v), textcoords="offset points",
                    xytext=(0, 3), ha="center", fontsize=9, color=TINTA)
    _estilo(ax, "Gás médio por leitura")
    ax.set_ylim(0, gas.gas_medio.max() * 1.18)
    from matplotlib.ticker import FuncFormatter
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}".replace(",", ".")))
    salvar(fig, "fig_gas")


def consolidar(pasta: Path) -> None:
    execucoes = pd.read_csv(pasta / "execucoes.csv")
    ag = agregar(execucoes)
    ag.to_csv(pasta / "agregado.csv", index=False)
    gas = gas_por_regra(pasta, execucoes)
    gas.to_csv(pasta / "gas_por_regra.csv", index=False)
    tabelas_latex(pasta, ag, gas)
    graficos(pasta, execucoes, ag, gas)
    print("\nResumo (média por modo e taxa):")
    cols = ["modo", "taxa_alvo", "n", "vazao_tps_media", "lat_media_ms_media", "lat_p95_ms_media",
            "tx_por_bloco_media", "taxa_sucesso_media"]
    print(ag[cols].round(2).to_string(index=False))
    print("\nGás por leitura:")
    print(gas.round(0).to_string(index=False))
    print(f"\nTabelas e gráficos em {pasta.relative_to(DIR_RESULTADOS.parent)}/")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--rotulo", default="exp_rpg")
    p.add_argument("--modos", default=",".join(MODOS), help="instantanea,bloco_1s")
    p.add_argument("--taxas", default="1,10,50,100,0", help="transações/s; 0 = taxa máxima")
    p.add_argument("--repeticoes", type=int, default=5)
    p.add_argument("--duracao", type=float, default=30, help="segundos de envio por execução (taxas fixas)")
    p.add_argument("--porta", type=int, default=8546)
    p.add_argument("--semente", type=int, default=42)
    p.add_argument("--rapido", action="store_true", help="teste curto: 1 repetição, 5 s por taxa")
    p.add_argument("--so-graficos", action="store_true", help="só refaz tabelas e gráficos a partir de execucoes.csv")
    a = p.parse_args()

    pasta = DIR_EXP / (a.rotulo + ("_rapido" if a.rapido else ""))
    pasta.mkdir(parents=True, exist_ok=True)
    if not a.so_graficos:
        if a.rapido:
            a.repeticoes, a.duracao = 1, 5
            global TX_TAXA_MAXIMA
            TX_TAXA_MAXIMA = 300
        modos = [m.strip() for m in a.modos.split(",") if m.strip()]
        taxas = [float(t) for t in a.taxas.split(",")]
        config = {"modos": modos, "taxas": taxas, "repeticoes": a.repeticoes, "duracao_s": a.duracao,
                  "tx_taxa_maxima": TX_TAXA_MAXIMA, "semente": a.semente, "regras": ["SLA1", "SLA2", "SLA3"],
                  "gas_por_transacao": 500_000, "intervalo_consulta_recibo_ms": 5}
        (pasta / "ambiente.json").write_text(json.dumps({"ambiente": descrever_ambiente(), "configuracao": config,
                                                          "data": time.strftime("%Y-%m-%dT%H:%M:%S")},
                                                         indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Ambiente: {json.loads((pasta / 'ambiente.json').read_text())['ambiente']}")
        executar(pasta, modos, taxas, a.repeticoes, a.duracao, a.porta, a.semente)
    consolidar(pasta)


if __name__ == "__main__":
    main()
