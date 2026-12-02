"""Fase 4: deploy -> ingestor -> conferência, num Ganache temporário."""
from comum import DIR_REGRAS, carregar_tratado
from conferir import conferir
from deploy import implantar
from ingestor import ingerir, montar_plano, resumir


def test_fluxo_deploy_ingestao_conferencia(w3):
    implantacao = {"contratos": implantar(w3, sorted(DIR_REGRAS.glob("*.json")))}
    assert {r["id"] for r in implantacao["contratos"]} == {"SLA1", "SLA2", "SLA3"}
    assert all(r["gas_deploy"] > 0 for r in implantacao["contratos"])

    df = carregar_tratado()
    url = w3.provider.endpoint_uri
    plano, _ = montar_plano(w3, implantacao, df, limite=400)
    log = ingerir(w3, url, plano, taxa=0, progresso=False)
    resumo = resumir(log, 0)
    assert resumo["transacoes"] == 400 and resumo["taxa_sucesso"] == 1.0
    assert log.latencia_confirmacao_ms.notna().all()

    # retomada: as leituras já registradas são puladas
    plano2, pulados = montar_plano(w3, implantacao, df, limite=100)
    assert sum(pulados.values()) == 400
    ingerir(w3, url, plano2, taxa=50, progresso=False)

    resultado, divergencias = conferir(w3, implantacao, df)
    assert resultado.ok.all(), resultado.to_string()
    assert divergencias.empty
    assert resultado.leituras_registradas.sum() == 500


def test_regra_extraida_vai_ate_a_blockchain(w3, tmp_path):
    """Texto -> (LLM simulado) -> JSON -> contrato publicado -> leituras -> conferência."""
    import json
    from extrator import extrair, salvar_regra
    from llm import provedor_simulado

    texto = "Se a tensão do nó 3 ficar abaixo de 3,6 V, registre bateria baixa."
    resposta = {"node_id": 3, "conectivo": "E",
                "condicoes": [{"tipo": "limiar", "variavel": "voltage", "operador": "<", "valor": 3.6}],
                "acao": {"evento": "BateriaBaixa", "notificar_atuador": False}}
    res = extrair(texto, provedor_simulado({texto: resposta}))
    arq = salvar_regra(res, "SLA9", tmp_path)

    implantacao = {"contratos": implantar(w3, [arq])}
    df = carregar_tratado()
    plano, _ = montar_plano(w3, implantacao, df, limite=300)
    ingerir(w3, w3.provider.endpoint_uri, plano, progresso=False)
    resultado, divergencias = conferir(w3, implantacao, df)
    assert resultado.ok.all() and divergencias.empty
    assert json.loads(arq.read_text(encoding="utf-8"))["origem"]["provedor"] == "simulado"

    from comum import DIR_CONTRATOS
    (DIR_CONTRATOS / "Sla9.sol").unlink(missing_ok=True)
    (DIR_CONTRATOS / "build" / "Sla9.json").unlink(missing_ok=True)
