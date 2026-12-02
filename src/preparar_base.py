"""Fase 1 – Preparação e caracterização da base do apiário.

Uso:
    python src/preparar_base.py

Entrada : dados/apiario_original.csv  (exportação bruta da plataforma)
Saídas  : dados/apiario_tratado.csv   (base limpa e recortada)
          resultados/estatisticas_base.md (tabelas para o relatório)
          resultados/funil_limpeza.csv     (quantas linhas cada etapa removeu)

Etapas de limpeza (cada uma registrada no funil):
  1. Pacotes válidos: id_sensor == 2 e node_id em {1, 2, 3, 4}. Os demais valores
     de node_id/id_sensor são pacotes corrompidos na transmissão.
  2. Recorte temporal e de nós: a partir de 2024-12-09, nós 1, 2 e 3. Antes dessa
     data as balanças marcavam ~1 kg (sem colmeia, fase de instalação); o nó 4
     nunca registrou peso de colmeia e é excluído.
  3. Faixas físicas plausíveis: valores fora delas (inclusive 0, que o firmware usa
     quando o sensor falha) viram ausentes.
  4. Linhas completas: mantém apenas leituras com as quatro variáveis monitoradas.
  5. Remoção de picos isolados (filtro de Hampel por nó e variável), que preserva
     mudanças de patamar reais (colheita, enxameação) e remove ruído de 1–2 amostras.
  6. Timestamps duplicados por nó são removidos.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from comum import (
    ARQ_ORIGINAL, ARQ_TRATADO, DIR_RESULTADOS, TAM_JANELA, UNIDADES, VARIAVEIS,
    para_timestamp,
)

NOS_VALIDOS = [1, 2, 3, 4]
SENSOR_VALIDO = 2
INICIO_RECORTE = "2024-12-09"
NOS_RECORTE = [1, 2, 3]

# (mínimo exclusivo, máximo inclusivo)
FAIXAS = {
    "temperature": (0.0, 60.0),
    "humidity": (0.0, 100.0),
    "weight": (5.0, 150.0),
    "voltage": (0.5, 15.0),
    "ext_temperature": (0.0, 60.0),
    "ext_humidity": (0.0, 100.0),
}

# Filtro de Hampel: janela de 2*K+1 leituras, limiar de T desvios (MAD robusto).
HAMPEL_K = 5
HAMPEL_T = 3.0
# Piso do desvio robusto por variável, para não marcar como pico a variação
# natural em séries muito estáveis.
HAMPEL_PISO = {"temperature": 0.2, "humidity": 1.0, "weight": 0.1, "voltage": 0.05}


def hampel(serie: pd.Series, variavel: str) -> pd.Series:
    janela = 2 * HAMPEL_K + 1
    mediana = serie.rolling(janela, center=True, min_periods=1).median()
    desvio = (serie - mediana).abs()
    mad = desvio.rolling(janela, center=True, min_periods=1).median() * 1.4826
    return desvio > HAMPEL_T * mad.clip(lower=HAMPEL_PISO[variavel])


def preparar() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    bruto = pd.read_csv(ARQ_ORIGINAL)
    funil = [("Base original", len(bruto))]

    df = bruto[(bruto.id_sensor == SENSOR_VALIDO) & bruto.node_id.isin(NOS_VALIDOS)].copy()
    funil.append(("1. Pacotes válidos (sensor 2, nós 1–4)", len(df)))

    df["time"] = pd.to_datetime(df["time"], format="ISO8601")
    df = df[(df.time >= INICIO_RECORTE) & df.node_id.isin(NOS_RECORTE)].copy()
    funil.append((f"2. Recorte: nós 1–3 a partir de {INICIO_RECORTE}", len(df)))
    recorte = df.copy()

    for col, (vmin, vmax) in FAIXAS.items():
        df.loc[(df[col] <= vmin) | (df[col] > vmax), col] = np.nan
    faixas = df.copy()

    df = df.dropna(subset=list(VARIAVEIS))
    funil.append(("3–4. Faixas físicas + linhas completas", len(df)))

    df = df.sort_values(["node_id", "time"])
    pico = pd.Series(False, index=df.index)
    for var in VARIAVEIS:
        pico |= df.groupby("node_id")[var].transform(lambda s, v=var: hampel(s, v))
    df = df[~pico]
    funil.append(("5. Remoção de picos isolados (Hampel)", len(df)))

    df["timestamp"] = para_timestamp(df["time"].astype(str))
    df = df.drop_duplicates(subset=["node_id", "timestamp"])
    funil.append(("6. Timestamps duplicados removidos", len(df)))

    df = df.sort_values(["timestamp", "node_id"])
    df["time"] = df["time"].dt.strftime("%Y-%m-%dT%H:%M:%S.%f").str[:-3]
    colunas = ["id", "node_id", "time", "timestamp", *VARIAVEIS, "ext_temperature", "ext_humidity"]
    return df[colunas].reset_index(drop=True), pd.DataFrame(funil, columns=["etapa", "linhas"]), faixas


def estatisticas(tratado: pd.DataFrame, faixas: pd.DataFrame, funil: pd.DataFrame) -> str:
    t = pd.to_datetime(tratado["time"])
    linhas = ["# Estatísticas da base do apiário (gerado por preparar_base.py)", ""]

    linhas += ["## Funil de limpeza", "", "| Etapa | Linhas |", "|---|---:|"]
    linhas += [f"| {e} | {n} |" for e, n in funil.itertuples(index=False)]

    linhas += ["", "## Tabela 2 – Características da base tratada", "",
               "| Característica | Valor |", "|---|---|",
               "| Origem | Apiário monitorado pela UFC (exportação pública de 2025-01-17) — confirmar |",
               f"| Período do recorte | {t.min():%d/%m/%Y} a {t.max():%d/%m/%Y} |",
               f"| Registros na base original | {funil.linhas.iloc[0]} |",
               f"| Registros após limpeza | {len(tratado)} |",
               f"| Nós no recorte | {', '.join(map(str, sorted(tratado.node_id.unique())))} |"]
    for n, g in tratado.groupby("node_id"):
        dt = g.timestamp.diff()
        linhas.append(f"| Nó {n}: leituras / intervalo mediano | {len(g)} / {dt.median() / 60:.1f} min |")

    linhas += ["", "## Tabela 3 – Estatística descritiva por nó (base tratada)", "",
               "| Nó | Variável | Unidade | Mín. | P5 | Mediana | P95 | Máx. | Média | Desvio |",
               "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for n, g in tratado.groupby("node_id"):
        for var in VARIAVEIS:
            s = g[var]
            linhas.append(
                f"| {n} | `{var}` | {UNIDADES[var]} | {s.min():.2f} | {s.quantile(.05):.2f} | "
                f"{s.median():.2f} | {s.quantile(.95):.2f} | {s.max():.2f} | {s.mean():.2f} | {s.std():.2f} |")

    linhas += ["", "## Variáveis externas (recorte, valores fisicamente plausíveis)", "",
               "| Variável | Unidade | Válidos | Mediana | Mín. | Máx. |", "|---|---|---:|---:|---:|---:|"]
    for var in ("ext_temperature", "ext_humidity"):
        s = faixas[var].dropna()
        linhas.append(f"| `{var}` | {UNIDADES[var]} | {len(s)} ({len(s) / len(faixas):.0%}) | "
                      f"{s.median():.2f} | {s.min():.2f} | {s.max():.2f} |")

    # Verificação do tamanho da janela do contrato
    maior = 0
    for _, g in tratado.groupby("node_id"):
        ts = g.timestamp.to_numpy()
        inicio = np.searchsorted(ts, ts - 3600, side="right")
        maior = max(maior, int((np.arange(len(ts)) - inicio).max()))
    linhas += ["", "## Verificação da janela temporal do contrato", "",
               f"Maior número de leituras anteriores dentro de 1 hora, em qualquer nó: **{maior}** "
               f"(o contrato guarda até {TAM_JANELA}; "
               f"{'suficiente' if maior <= TAM_JANELA else 'INSUFICIENTE — aumentar TAM_JANELA'})."]
    return "\n".join(linhas) + "\n"


def main() -> None:
    tratado, funil, faixas = preparar()
    DIR_RESULTADOS.mkdir(exist_ok=True)
    tratado.to_csv(ARQ_TRATADO, index=False)
    funil.to_csv(DIR_RESULTADOS / "funil_limpeza.csv", index=False)
    (DIR_RESULTADOS / "estatisticas_base.md").write_text(estatisticas(tratado, faixas, funil), encoding="utf-8")
    print(funil.to_string(index=False))
    print(f"\nBase tratada salva em {ARQ_TRATADO.relative_to(ARQ_TRATADO.parents[1])}")


if __name__ == "__main__":
    main()
