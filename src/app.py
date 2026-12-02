"""Fase 6 – Interface web (Streamlit).

Uso (com o Ganache aberto em outro terminal):
    streamlit run src/app.py

Três abas, na ordem do fluxo da proposta:
  1. Regra    – escreve a regra em português; o LLM extrai o JSON; o operador revisa (e pode corrigir)
  2. Contrato – código Solidity gerado, compilação e publicação na blockchain
  3. Painel   – envio das leituras do apiário, eventos registrados, atuador e conferência com o gabarito
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from blockchain import URL_PADRAO, conectar, eventos_emitidos
from comum import DIR_REGRAS, ESCALA, UNIDADES, VARIAVEIS, carregar_tratado
from compilar import compilar_codigo
from conferir import conferir
from deploy import ARQ_IMPLANTACAO, carregar_implantacao, contrato_de, implantar, salvar
from extrator import DIR_GERADAS, extrair, versao_prompt
from gerador import gerar_codigo, nome_contrato
from ingestor import DIR_LOGS, ingerir, montar_plano
from llm import carregar_env, obter_provedor
import regra as mod_regra

st.set_page_config(page_title="Contratos inteligentes a partir de regras — Apiário IoT", layout="wide")
carregar_env()

NOMES_VAR = {"temperature": "Temperatura interna", "humidity": "Umidade interna",
             "weight": "Peso", "voltage": "Tensão da bateria"}
EXEMPLOS = {
    "(escrever do zero)": "",
    "Possível enxameação (nó 2)": "Se o peso do nó 2 cair mais de 3 kg em 30 minutos, registre possível enxameação e notifique o atuador.",
    "Bateria fraca (nó 1)": "Se a tensão da bateria do nó 1 estiver entre 3,0 V e 3,4 V, registre bateria fraca.",
    "Falha no nó (nó 2)": "Se a tensão do nó 2 for menor ou igual a 3,3 V ou a temperatura interna for menor que 30 °C, registre falha no nó e acione o atuador.",
    "Fora de escopo (média)": "Se a média de peso do nó 2 na última semana for maior que 45 kg, registre boa produção.",
}
for arq in sorted(DIR_REGRAS.glob("*.json")):
    d = json.loads(arq.read_text(encoding="utf-8"))
    EXEMPLOS[f"{d['id']} (regra do projeto)"] = d["texto"]

estado = st.session_state
estado.setdefault("regra", None)          # regra validada, pronta para virar contrato
estado.setdefault("texto", "")
estado.setdefault("extracao", None)       # último resultado do LLM
estado.setdefault("registro", None)       # último contrato publicado pela interface


# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def base_tratada() -> pd.DataFrame:
    df = carregar_tratado()
    df["instante"] = pd.to_datetime(df["timestamp"], unit="s")
    return df


def obter_w3(url: str):
    try:
        return conectar(url)
    except Exception:  # noqa: BLE001
        return None


def proximo_id() -> str:
    usados = {p.stem.upper() for p in DIR_REGRAS.glob("*.json")} | {p.stem.upper() for p in DIR_GERADAS.glob("*.json")}
    n = 4
    while f"SLA{n}" in usados:
        n += 1
    return f"SLA{n}"


def implantacao_atual(w3) -> dict | None:
    if not ARQ_IMPLANTACAO.exists() or w3 is None:
        return None
    dados = carregar_implantacao()
    validos = []
    for r in dados["contratos"]:
        try:
            if w3.eth.get_code(r["endereco"]) not in (b"", b"\x00"):
                validos.append(r)
        except Exception:  # noqa: BLE001
            pass
    dados["contratos"] = validos
    return dados


def salvar_regra_interface(id_regra: str, texto: str, regra: dict, origem: dict) -> Path:
    DIR_GERADAS.mkdir(parents=True, exist_ok=True)
    arq = DIR_GERADAS / f"{id_regra.lower()}.json"
    arq.write_text(json.dumps({"id": id_regra, "texto": texto, "regra": regra, "origem": origem},
                              indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return arq


# ---------------------------------------------------------------------------
# Barra lateral: conexão e configuração
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("Configuração")
    url = st.text_input("Nó da blockchain", value=URL_PADRAO,
                        help="Ganache em linha de comando: porta 8545. Ganache com janela: porta 7545.")
    w3 = obter_w3(url)
    if w3:
        st.success(f"Conectado · chain id {w3.eth.chain_id} · bloco {w3.eth.block_number}")
    else:
        st.error("Sem conexão. Abra o Ganache: `ganache --wallet.deterministic --chain.chainId 1337`")

    try:
        prov_cfg = obter_provedor()
        st.info(f"LLM: **{prov_cfg.nome} / {prov_cfg.modelo}**\n\nPrompt: `{versao_prompt()}`")
    except Exception as e:  # noqa: BLE001
        prov_cfg = None
        st.warning(f"LLM indisponível: {e}\n\nUse o modo *JSON manual* na aba 1.")

    st.divider()
    st.caption("Atalho: publica os três SLAs do projeto (substitui a lista de contratos implantados).")
    if st.button("Publicar SLAs 1–3", disabled=w3 is None, width="stretch"):
        with st.spinner("Gerando, compilando e publicando..."):
            regs = implantar(w3, sorted(DIR_REGRAS.glob("*.json")))
            salvar(regs, w3)
        st.success(f"{len(regs)} contratos publicados.")

st.title("Gerador de contratos inteligentes a partir de regras em linguagem natural")
st.caption("Prova de conceito · Apiário IoT (UFC) · PPGCC/IFCE")

aba_regra, aba_contrato, aba_painel = st.tabs(["1 · Regra", "2 · Contrato", "3 · Painel"])

# ---------------------------------------------------------------------------
# Aba 1: regra em linguagem natural -> JSON revisado
# ---------------------------------------------------------------------------
with aba_regra:
    st.subheader("Escreva a regra operacional em português")
    exemplo = st.selectbox("Exemplos", list(EXEMPLOS), key="exemplo")
    texto = st.text_area("Regra", value=EXEMPLOS[exemplo] or estado.texto, height=100, key=f"texto_{exemplo}")
    col1, col2 = st.columns([1, 3])
    with col1:
        interpretar = st.button("Interpretar com o LLM", type="primary", disabled=not texto.strip() or prov_cfg is None)
    with col2:
        st.caption("O modelo converte a regra em uma representação estruturada (JSON). "
                   "Você revisa antes de qualquer coisa ir para a blockchain.")

    if interpretar:
        with st.spinner("Consultando o modelo..."):
            res = extrair(texto, prov_cfg)
        estado.extracao = res
        estado.texto = texto
        estado.regra = None

    res = estado.extracao
    if res is not None and res.texto == texto:
        if res.situacao == "regra":
            st.success(f"**Interpretação:** {mod_regra.descrever(res.regra)}")
        elif res.situacao == "fora_de_escopo":
            st.warning(f"**Fora do escopo suportado:** {res.regra.get('motivo', '-')}. "
                       "Nenhum contrato será gerado para esta regra.")
        else:
            st.error(f"**Não foi possível interpretar** ({res.situacao}): {res.erro}")
        st.caption(f"{res.provedor} / {res.modelo} · {res.latencia_ms or 0:.0f} ms")

    st.markdown("#### Revisão")
    inicial = res.regra if (res is not None and res.situacao == "regra" and res.texto == texto) else None
    with st.expander("JSON da regra (edite se precisar corrigir; também serve como modo manual, sem LLM)",
                     expanded=inicial is not None):
        modelo_json = inicial or {"node_id": 1, "conectivo": "E",
                                  "condicoes": [{"tipo": "limiar", "variavel": "voltage", "operador": "<", "valor": 3.5}],
                                  "acao": {"evento": "MeuEvento", "notificar_atuador": False}}
        json_txt = st.text_area("JSON", value=json.dumps(modelo_json, indent=2, ensure_ascii=False),
                                height=260, key=f"json_{hash(json.dumps(modelo_json, sort_keys=True))}")
        id_regra = st.text_input("Identificador da regra", value=proximo_id())
        if st.button("Validar e usar esta regra"):
            try:
                regra = mod_regra.validar(json.loads(json_txt))
                origem = {"provedor": res.provedor, "modelo": res.modelo, "prompt": versao_prompt()} \
                    if inicial is not None and regra == inicial else {"provedor": "manual", "modelo": "-", "prompt": "-"}
                if inicial is not None and regra != inicial:
                    origem["corrigida_pelo_operador"] = True
                estado.regra = {"id": id_regra.strip() or proximo_id(), "texto": texto, "regra": regra, "origem": origem}
                st.success(f"Regra pronta: {mod_regra.descrever(regra)}. Siga para a aba **2 · Contrato**.")
            except json.JSONDecodeError as e:
                st.error(f"JSON malformado: {e}")
            except mod_regra.ErroRegra as e:
                st.error(str(e))

# ---------------------------------------------------------------------------
# Aba 2: código, compilação e publicação
# ---------------------------------------------------------------------------
with aba_contrato:
    if estado.regra is None:
        st.info("Primeiro valide uma regra na aba **1 · Regra**.")
    else:
        r = estado.regra
        st.subheader(f"{r['id']} · {mod_regra.descrever(r['regra'])}")
        codigo = gerar_codigo(r["regra"], r["id"], r["texto"])
        c1, c2 = st.columns([3, 2])
        with c1:
            st.markdown("**Código Solidity gerado** (determinístico: a mesma regra gera sempre o mesmo código)")
            st.code(codigo, language="solidity")
        with c2:
            st.markdown("**Compilação**")
            try:
                build = next(iter(compilar_codigo(codigo, f"{nome_contrato(r['id'])}.sol").values()))
                st.success(f"Compilou sem erros · {(len(build['bytecode']) - 2) // 2} bytes de *bytecode*")
                if build["avisos"]:
                    st.warning(f"{len(build['avisos'])} aviso(s) do compilador")
            except Exception as e:  # noqa: BLE001
                build = None
                st.error(f"Erro de compilação:\n\n{e}")

            st.markdown("**Publicação**")
            st.caption("Grava a regra em `regras/geradas/`, publica o contrato e o acrescenta à lista de contratos implantados.")
            if st.button("Publicar na blockchain", type="primary", disabled=build is None or w3 is None):
                with st.spinner("Publicando..."):
                    arq = salvar_regra_interface(r["id"], r["texto"], r["regra"], r["origem"])
                    regs = implantar(w3, [arq])
                    salvar(regs, w3, acrescentar=True)
                estado.registro = regs[0]
                st.success("Contrato publicado. Acompanhe na aba **3 · Painel**.")
            if estado.registro and estado.registro["id"] == r["id"]:
                g = estado.registro
                st.markdown(f"- Endereço: `{g['endereco']}`\n- Bloco: {g['bloco_deploy']} · Gás: {g['gas_deploy']:,}\n"
                            f"- Hash do texto: `{g['hash_texto'][:18]}…`\n- Hash da regra: `{g['hash_regra'][:18]}…`")

# ---------------------------------------------------------------------------
# Aba 3: ingestão, eventos, atuador e conferência
# ---------------------------------------------------------------------------
with aba_painel:
    impl = implantacao_atual(w3)
    if w3 is None:
        st.info("Conecte-se ao Ganache (barra lateral).")
    elif not impl or not impl["contratos"]:
        st.info("Nenhum contrato publicado nesta blockchain. Publique uma regra (aba 2) ou use **Publicar SLAs 1–3**.")
    else:
        df = base_tratada()
        regs = impl["contratos"]
        resumo = []
        for g in regs:
            c = contrato_de(w3, g)
            resumo.append({"Regra": g["id"], "Nó": g["node_id"], "Descrição": g["descricao"],
                           "Leituras": c.functions.totalLeituras().call(),
                           "de": int((df.node_id == g["node_id"]).sum()),
                           "Disparos": c.functions.totalDisparos().call(),
                           "Ativa agora": "sim" if c.functions.condicaoAtiva().call() else "não",
                           "Endereço": g["endereco"]})
        st.subheader("Contratos implantados")
        st.dataframe(pd.DataFrame(resumo), hide_index=True, width="stretch")

        st.markdown("#### Enviar leituras do apiário")
        c1, c2, c3 = st.columns(3)
        escolhidos = c1.multiselect("Contratos", [g["id"] for g in regs], default=[g["id"] for g in regs])
        limite = c2.number_input("Máximo de transações", min_value=10, max_value=20000, value=500, step=100)
        taxa = c3.number_input("Taxa (tx/s; 0 = máxima)", min_value=0.0, max_value=500.0, value=0.0, step=10.0)
        if st.button("Enviar leituras", type="primary", disabled=not escolhidos):
            plano, _ = montar_plano(w3, impl, df, escolhidos, int(limite))
            if not plano:
                st.info("Esses contratos já receberam todas as leituras da base.")
            else:
                barra = st.progress(0.0, text="Enviando...")
                logs, lote = [], 200
                for i in range(0, len(plano), lote):
                    logs.append(ingerir(w3, url, plano[i:i + lote], float(taxa), progresso=False))
                    barra.progress(min(1.0, (i + lote) / len(plano)), text=f"{min(i + lote, len(plano))}/{len(plano)} transações")
                log = pd.concat(logs, ignore_index=True)
                DIR_LOGS.mkdir(parents=True, exist_ok=True)
                log.to_csv(DIR_LOGS / time.strftime("interface_%Y%m%d-%H%M%S.csv"), index=False)
                ok = (log.status == 1).mean()
                st.success(f"{len(log)} transações · sucesso {ok:.1%} · latência média "
                           f"{log.latencia_confirmacao_ms.mean():.0f} ms · gás médio {log.gas_usado.mean():,.0f}")
                st.rerun()

        st.divider()
        st.markdown("#### Eventos registrados")
        sel = st.selectbox("Regra", [g["id"] for g in regs], key="painel_regra")
        g = next(x for x in regs if x["id"] == sel)
        c = contrato_de(w3, g)
        eventos = eventos_emitidos(c, g["evento"])
        ultimo = c.functions.ultimoTimestamp().call()

        vars_regra = list(dict.fromkeys(cd["variavel"] for cd in g["regra"]["condicoes"]))
        var = st.radio("Variável no gráfico", vars_regra, horizontal=True, format_func=lambda v: NOMES_VAR[v])
        serie = df[(df.node_id == g["node_id"]) & (df.timestamp <= ultimo)][["instante", var]]
        if serie.empty:
            st.info("Ainda não há leituras registradas neste contrato.")
        else:
            linha = alt.Chart(serie).mark_line(strokeWidth=1).encode(
                x=alt.X("instante:T", title=None, axis=alt.Axis(format="%d/%m")),
                y=alt.Y(f"{var}:Q", title=f"{NOMES_VAR[var]} ({UNIDADES[var]})", scale=alt.Scale(zero=False)))
            camadas = [linha]
            limiares = []
            for cd in g["regra"]["condicoes"]:
                if cd["variavel"] != var:
                    continue
                if cd["tipo"] == "limiar":
                    limiares.append({"valor": cd["valor"], "rotulo": f"{cd['operador']} {cd['valor']:g}"})
                elif cd["tipo"] == "faixa":
                    limiares += [{"valor": cd["minimo"], "rotulo": f"mín. {cd['minimo']:g}"},
                                 {"valor": cd["maximo"], "rotulo": f"máx. {cd['maximo']:g}"}]
            if limiares:
                lim = pd.DataFrame(limiares)
                camadas.append(alt.Chart(lim).mark_rule(color="#7f8c8d", strokeDash=[2, 2]).encode(y="valor:Q"))
                camadas.append(alt.Chart(lim).mark_text(align="left", dx=4, dy=-6, color="#7f8c8d", fontSize=11)
                               .encode(y="valor:Q", text="rotulo:N", x=alt.value(0)))
            if eventos:
                ev = pd.DataFrame([{"instante": pd.to_datetime(e["timestamp"], unit="s"),
                                    "tipo": "Disparo" if e["evento"] != "RegraNormalizada" else "Normalização"}
                                   for e in eventos])
                camadas.append(alt.Chart(ev).mark_rule(strokeDash=[4, 3]).encode(
                    x="instante:T",
                    color=alt.Color("tipo:N", title="Evento",
                                    scale=alt.Scale(domain=["Disparo", "Normalização"], range=["#c0392b", "#27ae60"]))))
            st.altair_chart(alt.layer(*camadas).properties(height=280), width="stretch")

        if eventos:
            tabela = pd.DataFrame([{
                "Instante da leitura": pd.to_datetime(e["timestamp"], unit="s"),
                "Evento": e["evento"],
                "Bloco": e["bloco"],
                **({NOMES_VAR[v]: e[v] / ESCALA for v in VARIAVEIS} if e["evento"] != "RegraNormalizada" else {}),
            } for e in eventos])
            st.dataframe(tabela.astype(object).where(tabela.notna(), "–"), hide_index=True, width="stretch")
        else:
            st.caption("Nenhum evento emitido até agora.")

        if g["regra"]["acao"]["notificar_atuador"]:
            notif = c.events.NotificacaoAtuador().get_logs(from_block=0)
            st.markdown("#### Atuador")
            if notif:
                ultimo_n = notif[-1]["args"]
                st.error(f"🔔 Atuador acionado {len(notif)} vez(es). Último acionamento: leitura de "
                         f"{pd.to_datetime(ultimo_n['timestamp'], unit='s')} ({ultimo_n['acao']}).")
            else:
                st.success("Atuador em repouso: nenhuma notificação até agora.")

        st.divider()
        st.markdown("#### Conferência com o gabarito")
        st.caption("Compara os eventos registrados na blockchain com os calculados diretamente sobre a base (até a última leitura enviada).")
        if st.button("Conferir"):
            resultado, divergencias = conferir(w3, impl, df.drop(columns=["instante"]))
            tabela_conf = resultado.assign(precisao=resultado.precisao.map("{:.0%}".format),
                                           revocacao=resultado.revocacao.map("{:.0%}".format),
                                           ok=resultado.ok.map({True: "OK", False: "DIVERGENTE"})).rename(columns={
                "regra": "Regra", "leituras_registradas": "Leituras registradas", "leituras_esperadas": "Leituras esperadas",
                "disparos_esperados": "Disparos esperados", "disparos_obtidos": "Disparos na blockchain",
                "eventos_esperados": "Eventos esperados", "eventos_obtidos": "Eventos na blockchain",
                "coincidentes": "Coincidentes", "precisao": "Precisão", "revocacao": "Revocação", "ok": "Situação"})
            st.dataframe(tabela_conf, hide_index=True, width="stretch")
            if divergencias.empty:
                st.success("Todos os eventos registrados na blockchain coincidem com o gabarito.")
            else:
                st.error(f"{len(divergencias)} divergência(s)")
                st.dataframe(divergencias, hide_index=True)
