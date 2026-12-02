"""Definições compartilhadas entre preparação da base, gabarito, gerador e ingestor.

Tudo o que precisa ser IDÊNTICO entre o gabarito (Python) e o contrato (Solidity)
fica aqui: escala de ponto fixo, conversão de tempo, variáveis válidas e tamanho
da janela temporal.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

RAIZ = Path(__file__).resolve().parent.parent
DIR_DADOS = RAIZ / "dados"
DIR_REGRAS = RAIZ / "regras"
DIR_SCHEMA = RAIZ / "schema"
DIR_TEMPLATES = RAIZ / "templates"
DIR_CONTRATOS = RAIZ / "contratos"
DIR_RESULTADOS = RAIZ / "resultados"

ARQ_ORIGINAL = DIR_DADOS / "apiario_original.csv"
ARQ_TRATADO = DIR_DADOS / "apiario_tratado.csv"

# Solidity não tem ponto flutuante: todo valor físico é multiplicado por ESCALA
# e arredondado para inteiro antes de ser enviado ao contrato (40,25 kg -> 4025).
ESCALA = 100

# Variáveis que um contrato pode monitorar na PoC (ordem = ordem dos parâmetros
# da função registrarLeitura no contrato).
VARIAVEIS = ("temperature", "humidity", "weight", "voltage")

UNIDADES = {
    "temperature": "°C",
    "humidity": "% UR",
    "weight": "kg",
    "voltage": "V",
    "ext_temperature": "°C",
    "ext_humidity": "% UR",
}

# Quantidade máxima de leituras anteriores guardadas pelo contrato para avaliar
# condições do tipo "variacao" (janela deslizante). O gabarito usa o mesmo valor.
TAM_JANELA = 16


def escalar(valor: float) -> int:
    """Converte um valor físico para o inteiro em ponto fixo usado on-chain."""
    return int(round(float(valor) * ESCALA))


def para_timestamp(serie_tempo: pd.Series) -> pd.Series:
    """Converte o campo time da base em segundos Unix (inteiros).

    O campo original não traz fuso horário; ele é tratado como UTC apenas para
    gerar um número monotônico. A ordem e as diferenças de tempo não dependem
    dessa escolha.
    """
    t = pd.to_datetime(serie_tempo, format="ISO8601")
    return (t - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)


def carregar_tratado() -> pd.DataFrame:
    df = pd.read_csv(ARQ_TRATADO)
    return df.sort_values(["timestamp", "node_id"]).reset_index(drop=True)
