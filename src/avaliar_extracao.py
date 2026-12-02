"""Fase 5 – Avaliação da extração semântica (QP1).

Envia cada regra de avaliacao/conjunto_regras.json ao LLM e compara a resposta com o
JSON de referência. As respostas ficam guardadas: se a execução for interrompida (por
exemplo, por limite de uso da API), rodar de novo com o mesmo --rotulo continua de onde parou.

Métricas:
  - validade      : % de respostas que obedecem ao esquema (regra ou fora de escopo)
  - acerto exato  : regra idêntica à referência (nó, conectivo, condições, notificar_atuador);
                    a ordem das condições e o nome do evento não importam
  - equivalência comportamental: a regra extraída, avaliada sobre a base real, produz exatamente
                    os mesmos disparos que a referência (mesmo quando o JSON difere). Fica indeterminada,
                    e fora do cálculo, quando nem a referência nem a regra extraída disparam na base
  - condições     : precisão, revocação e F1 (uma condição só conta se todos os parâmetros baterem)
  - por campo     : acurácia de node_id, conectivo, notificar_atuador e nome do evento (informativo)
  - fora de escopo: regras fora de escopo corretamente rejeitadas e regras válidas rejeitadas por engano
  - compilação    : % das regras extraídas cujo contrato gerado compila

Uso:
    python src/avaliar_extracao.py                          # provedor/modelo do .env
    python src/avaliar_extracao.py --rotulo gemini_r1 --intervalo 5
    python src/avaliar_extracao.py --repeticoes 3           # mede a estabilidade das respostas

Saídas em resultados/extracao/<rotulo>/: respostas.jsonl, detalhes.csv, metricas.json, relatorio.md
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from statistics import mean, pstdev
from typing import Any

import pandas as pd

from avaliador import gabarito
from comum import DIR_RESULTADOS, RAIZ, carregar_tratado, escalar
from compilar import compilar_codigo
from extrator import ResultadoExtracao, extrair, prompt_sistema, versao_prompt
from gerador import gerar_codigo
from llm import Provedor, obter_provedor

ARQ_CONJUNTO = RAIZ / "avaliacao" / "conjunto_regras.json"
DIR_EXTRACAO = DIR_RESULTADOS / "extracao"


# ---------------------------------------------------------------------------
# Comparação de uma resposta com a referência
# ---------------------------------------------------------------------------
def chave_condicao(c: dict[str, Any]) -> tuple:
    """Forma canônica de uma condição (valores na escala de ponto fixo, para comparar sem erro de arredondamento)."""
    if c["tipo"] == "limiar":
        return ("limiar", c["variavel"], c["operador"], escalar(c["valor"]))
    if c["tipo"] == "faixa":
        return ("faixa", c["variavel"], escalar(c["minimo"]), escalar(c["maximo"]))
    return ("variacao", c["variavel"], c["sentido"], escalar(c["magnitude"]), int(c["janela_segundos"]))


def _assinatura_eventos(regra: dict, df: pd.DataFrame) -> list[tuple[str, int]]:
    g = gabarito(regra, df)
    return [("disparo" if e != "RegraNormalizada" else "normalizacao", int(t)) for e, t in zip(g.evento, g.timestamp)]


def comparar(esperado: dict, resultado: dict, df: pd.DataFrame, nos_com_dados: set[int],
             cache_eventos: dict) -> dict[str, Any]:
    situacao = resultado["situacao"]
    linha: dict[str, Any] = {"situacao": situacao, "valida": situacao in ("regra", "fora_de_escopo")}
    esperado_fora = bool(esperado.get("fora_de_escopo"))
    linha["esperado_fora"] = esperado_fora
    linha["previsto_fora"] = situacao == "fora_de_escopo"

    if esperado_fora:
        linha["acerto_exato"] = situacao == "fora_de_escopo"
        return linha

    pred = resultado["regra"] if situacao == "regra" else None
    cond_esp = [chave_condicao(c) for c in esperado["condicoes"]]
    linha["n_cond_esperadas"] = len(cond_esp)
    if pred is None:
        linha.update(acerto_exato=False, equivalente=False, n_cond_previstas=0, cond_corretas=0,
                     node_ok=False, conectivo_ok=False, notificar_ok=False, evento_ok=False, compila=None)
        return linha

    cond_pred = [chave_condicao(c) for c in pred["condicoes"]]
    restantes = list(cond_esp)
    corretas = 0
    for c in cond_pred:
        if c in restantes:
            restantes.remove(c)
            corretas += 1
    uma_so = len(cond_esp) == 1 and len(cond_pred) == 1
    linha.update(
        n_cond_previstas=len(cond_pred),
        cond_corretas=corretas,
        node_ok=pred["node_id"] == esperado["node_id"],
        conectivo_ok=uma_so or pred["conectivo"] == esperado["conectivo"],
        notificar_ok=pred["acao"]["notificar_atuador"] == esperado["acao"]["notificar_atuador"],
        evento_ok=pred["acao"]["evento"] == esperado["acao"]["evento"],
    )
    conds_iguais = sorted(cond_pred) == sorted(cond_esp)
    linha["acerto_exato"] = bool(linha["node_ok"] and linha["conectivo_ok"] and linha["notificar_ok"] and conds_iguais)

    # Equivalência comportamental sobre a base real
    if linha["acerto_exato"]:
        linha["equivalente"] = True
    elif esperado["node_id"] in nos_com_dados and pred["node_id"] == esperado["node_id"]:
        chave = json.dumps(esperado, sort_keys=True)
        if chave not in cache_eventos:
            cache_eventos[chave] = _assinatura_eventos(esperado, df)
        ev_esp = cache_eventos[chave]
        ev_pred = _assinatura_eventos(pred, df)
        if not ev_esp and not ev_pred:
            linha["equivalente"] = None  # nenhuma das duas dispara na base: não há como distinguir
        else:
            linha["equivalente"] = (ev_esp == ev_pred) and \
                pred["acao"]["notificar_atuador"] == esperado["acao"]["notificar_atuador"]
    else:
        linha["equivalente"] = False

    try:
        compilar_codigo(gerar_codigo(pred, "Avaliacao"), "Avaliacao.sol")
        linha["compila"] = True
    except Exception:  # noqa: BLE001
        linha["compila"] = False
    return linha


# ---------------------------------------------------------------------------
# Agregação das métricas
# ---------------------------------------------------------------------------
def _taxa(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def metricas(det: pd.DataFrame) -> dict[str, Any]:
    regras = det[~det.esperado_fora]
    fora = det[det.esperado_fora]
    tp = int(regras.cond_corretas.fillna(0).sum())
    n_prev = int(regras.n_cond_previstas.fillna(0).sum())
    n_esp = int(regras.n_cond_esperadas.fillna(0).sum())
    prec = tp / n_prev if n_prev else 0.0
    rev = tp / n_esp if n_esp else 0.0
    extraidas = regras[regras.situacao == "regra"]
    compilou = extraidas.compila.dropna()
    return {
        "total": len(det),
        "regras_validas_no_conjunto": len(regras),
        "fora_de_escopo_no_conjunto": len(fora),
        "respostas_validas_esquema": _taxa(int(det.valida.sum()), len(det)),
        "acerto_exato_regras": _taxa(int(regras.acerto_exato.sum()), len(regras)),
        "equivalencia_comportamental": _taxa(int(regras.equivalente.dropna().astype(bool).sum()),
                                             int(regras.equivalente.notna().sum())),
        "equivalencia_avaliadas": int(regras.equivalente.notna().sum()),
        "condicoes": {"precisao": round(prec, 4), "revocacao": round(rev, 4),
                      "f1": round(2 * prec * rev / (prec + rev), 4) if prec + rev else 0.0,
                      "corretas": tp, "previstas": n_prev, "esperadas": n_esp},
        "por_campo": {c: _taxa(int(extraidas[f"{c}_ok"].sum()), len(extraidas))
                      for c in ("node", "conectivo", "notificar", "evento")},
        "fora_de_escopo": {
            "rejeicao_correta": _taxa(int(fora.previsto_fora.sum()), len(fora)),
            "regras_validas_rejeitadas": int(regras.previsto_fora.sum()),
            "precisao_rejeicao": _taxa(int(fora.previsto_fora.sum()), int(det.previsto_fora.sum())),
        },
        "compilacao": _taxa(int(compilou.sum()), len(compilou)),
        "acerto_por_categoria": {cat: _taxa(int(g.acerto_exato.sum()), len(g)) for cat, g in det.groupby("categoria")},
        "latencia_media_ms": round(float(det.latencia_ms.dropna().mean()), 1) if det.latencia_ms.notna().any() else None,
        "tokens_entrada_medio": round(float(det.tokens_entrada.dropna().mean()), 1) if det.tokens_entrada.notna().any() else None,
        "tokens_saida_medio": round(float(det.tokens_saida.dropna().mean()), 1) if det.tokens_saida.notna().any() else None,
    }


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------
def carregar_conjunto(caminho: Path = ARQ_CONJUNTO) -> list[dict[str, Any]]:
    return json.loads(caminho.read_text(encoding="utf-8"))["itens"]


def executar(provedor: Provedor, rotulo: str, repeticoes: int = 1, intervalo: float = 0.0,
             conjunto: list[dict] | None = None, destino: Path = DIR_EXTRACAO, verbose: bool = True) -> dict:
    conjunto = conjunto or carregar_conjunto()
    pasta = destino / rotulo
    pasta.mkdir(parents=True, exist_ok=True)
    arq_resp = pasta / "respostas.jsonl"

    feitas: dict[tuple[str, int], dict] = {}
    if arq_resp.exists():
        for linha in arq_resp.read_text(encoding="utf-8").splitlines():
            r = json.loads(linha)
            if r["situacao"] != "erro_chamada":
                feitas[(r["id"], r["repeticao"])] = r
    modelos_anteriores = {(r["provedor"], r["modelo"]) for r in feitas.values()}
    if modelos_anteriores and modelos_anteriores != {(provedor.nome, provedor.modelo)}:
        raise RuntimeError(
            f"A pasta resultados/extracao/{rotulo} já tem respostas de {sorted(modelos_anteriores)}, "
            f"mas o modelo atual é {provedor.nome}/{provedor.modelo}. Misturar modelos invalidaria a avaliação: "
            f"use outro --rotulo para este modelo.")

    sistema = prompt_sistema()
    pendentes = [(it, rep) for rep in range(1, repeticoes + 1) for it in conjunto if (it["id"], rep) not in feitas]
    if verbose and feitas:
        print(f"Retomando: {len(feitas)} respostas já registradas; {len(pendentes)} pendentes.")
    with arq_resp.open("a", encoding="utf-8") as f:
        for k, (it, rep) in enumerate(pendentes):
            if k and intervalo:
                time.sleep(intervalo)
            res: ResultadoExtracao = extrair(it["texto"], provedor, sistema)
            reg = {"id": it["id"], "repeticao": rep, **res.para_dict()}
            f.write(json.dumps(reg, ensure_ascii=False) + "\n")
            f.flush()
            if res.situacao != "erro_chamada":
                feitas[(it["id"], rep)] = reg
            if verbose:
                print(f"  [{rep}] {it['id']}: {res.situacao}{' — ' + res.erro[:70] if res.erro else ''}")
            if res.situacao == "erro_chamada" and "CotaDiariaEsgotada" in res.erro:
                print(f"\n{res.erro.split(': ', 1)[1][:260]}")
                print(f"As respostas obtidas estão salvas. Quando a cota renovar, rode de novo com --rotulo {rotulo}.")
                break

    faltando = [(it["id"], rep) for rep in range(1, repeticoes + 1) for it in conjunto if (it["id"], rep) not in feitas]
    if faltando:
        raise RuntimeError(f"{len(faltando)} respostas não foram obtidas (erros de chamada). "
                           f"Rode de novo com --rotulo {rotulo} para tentar só as que faltam.")

    df = carregar_tratado()
    nos = set(int(n) for n in df.node_id.unique())
    cache: dict = {}
    linhas = []
    for rep in range(1, repeticoes + 1):
        for it in conjunto:
            r = feitas[(it["id"], rep)]
            linha = {"id": it["id"], "repeticao": rep, "categoria": it["categoria"], "texto": it["texto"],
                     **comparar(it["esperado"], r, df, nos, cache),
                     "latencia_ms": r["latencia_ms"], "tokens_entrada": r["tokens_entrada"],
                     "tokens_saida": r["tokens_saida"], "erro": r["erro"],
                     "resposta": json.dumps(r["regra"], ensure_ascii=False) if r["regra"] else r["resposta_bruta"]}
            linhas.append(linha)
    det = pd.DataFrame(linhas)
    det.to_csv(pasta / "detalhes.csv", index=False)

    por_rep = [metricas(det[det.repeticao == rep]) for rep in range(1, repeticoes + 1)]
    estabilidade = None
    if repeticoes > 1:
        iguais = det.groupby("id").resposta.nunique().eq(1).mean()
        estabilidade = round(float(iguais), 4)
    resumo = {
        "rotulo": rotulo, "provedor": provedor.nome, "modelo": provedor.modelo,
        "temperatura": provedor.temperatura, "prompt": versao_prompt(), "repeticoes": repeticoes,
        "data": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "metricas": por_rep[0] if repeticoes == 1 else _media_metricas(por_rep),
        "metricas_por_repeticao": por_rep if repeticoes > 1 else None,
        "estabilidade_respostas": estabilidade,
    }
    (pasta / "metricas.json").write_text(json.dumps(resumo, indent=2, ensure_ascii=False), encoding="utf-8")
    (pasta / "relatorio.md").write_text(relatorio_md(resumo, det), encoding="utf-8")
    return resumo


def _media_metricas(lista: list[dict]) -> dict:
    """Média das métricas numéricas de primeiro e segundo nível entre repetições."""
    def combinar(valores):
        if all(isinstance(v, (int, float)) or v is None for v in valores):
            nums = [v for v in valores if v is not None]
            return {"media": round(mean(nums), 4), "desvio": round(pstdev(nums), 4)} if nums else None
        if all(isinstance(v, dict) for v in valores):
            return {k: combinar([v.get(k) for v in valores]) for k in valores[0]}
        return valores[0]
    return combinar(lista)


def _fmt(v, pct: bool = True) -> str:
    if v is None:
        return "–"
    if isinstance(v, dict) and "media" in v:
        return f"{v['media']:.1%} ± {v['desvio']:.1%}" if pct else f"{v['media']:.1f} ± {v['desvio']:.1f}"
    if pct and isinstance(v, (int, float)):
        return f"{v:.1%}"
    return f"{v:.1f}" if isinstance(v, float) else str(v)


def _n(v) -> str:
    return str(int(v['media'])) if isinstance(v, dict) else str(v)


def relatorio_md(resumo: dict, det: pd.DataFrame) -> str:
    m = resumo["metricas"]
    c, fe, pc = m["condicoes"], m["fora_de_escopo"], m["por_campo"]
    linhas = [
        f"# Avaliação da extração — {resumo['rotulo']}", "",
        f"Modelo: **{resumo['provedor']} / {resumo['modelo']}** · temperatura {resumo['temperatura']} · "
        f"prompt `{resumo['prompt']}` · {resumo['repeticoes']} repetição(ões) · {resumo['data']}", "",
        "| Métrica | Valor |", "|---|---|",
        f"| Respostas válidas pelo esquema | {_fmt(m['respostas_validas_esquema'])} |",
        f"| Acerto exato (regras válidas, n={_n(m['regras_validas_no_conjunto'])}) | {_fmt(m['acerto_exato_regras'])} |",
        f"| Equivalência comportamental na base (n={_n(m['equivalencia_avaliadas'])}) | {_fmt(m['equivalencia_comportamental'])} |",
        f"| Condições — precisão / revocação / F1 | {_fmt(c['precisao'])} / {_fmt(c['revocacao'])} / {_fmt(c['f1'])} |",
        f"| Campo node_id / conectivo / notificar_atuador | {_fmt(pc['node'])} / {_fmt(pc['conectivo'])} / {_fmt(pc['notificar'])} |",
        f"| Nome do evento igual à referência (informativo) | {_fmt(pc['evento'])} |",
        f"| Fora de escopo corretamente rejeitadas | {_fmt(fe['rejeicao_correta'])} |",
        f"| Regras válidas rejeitadas por engano | {_fmt(fe['regras_validas_rejeitadas'], pct=False)} |",
        f"| Contratos gerados que compilam | {_fmt(m['compilacao'])} |",
        f"| Latência média do LLM (ms) | {_fmt(m['latencia_media_ms'], pct=False)} |",
    ]
    if resumo.get("estabilidade_respostas") is not None:
        linhas.append(f"| Regras com resposta idêntica em todas as repetições | {resumo['estabilidade_respostas']:.1%} |")
    linhas += ["", "## Acerto exato por categoria", "", "| Categoria | Acerto |", "|---|---|"]
    linhas += [f"| {k} | {_fmt(v)} |" for k, v in m["acerto_por_categoria"].items()]
    erros = det[~det.acerto_exato]
    linhas += ["", f"## Respostas sem acerto exato ({len(erros)})", ""]
    if erros.empty:
        linhas.append("Nenhuma.")
    else:
        linhas += ["| Id | Rep. | Situação | Equivalente? | Resposta |", "|---|---|---|---|---|"]
        for e in erros.itertuples():
            eq = "–" if e.esperado_fora or pd.isna(e.equivalente) else ("sim" if e.equivalente else "não")
            resp = str(e.resposta).replace("|", "\\|")[:180]
            linhas.append(f"| {e.id} | {e.repeticao} | {e.situacao} | {eq} | `{resp}` |")
    return "\n".join(linhas) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--provedor", default=None)
    p.add_argument("--modelo", default=None)
    p.add_argument("--rotulo", default=None, help="nome da pasta de resultados (padrão: provedor_modelo)")
    p.add_argument("--repeticoes", type=int, default=1)
    p.add_argument("--intervalo", type=float, default=4.0,
                   help="segundos entre chamadas (respeita o limite por minuto do plano gratuito; padrão 4)")
    args = p.parse_args()

    try:
        prov = obter_provedor(args.provedor, args.modelo)
    except (RuntimeError, ValueError, ImportError) as e:
        raise SystemExit(f"Erro: {e}")
    rotulo = args.rotulo or f"{prov.nome}_{prov.modelo}".replace("/", "-").replace(":", "-")
    n = len(carregar_conjunto()) * args.repeticoes
    print(f"Avaliando {prov.nome} / {prov.modelo} em {n} chamadas (prompt {versao_prompt()})...")
    resumo = executar(prov, rotulo, args.repeticoes, args.intervalo)
    print("\n" + (DIR_EXTRACAO / rotulo / "relatorio.md").read_text(encoding="utf-8").split("## Acerto exato por categoria")[0])
    print(f"Resultados em resultados/extracao/{rotulo}/")


if __name__ == "__main__":
    main()
