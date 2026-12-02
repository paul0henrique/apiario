"""Fase 5: interpretação das respostas do LLM e métricas de avaliação (com provedor simulado)."""
import copy
import json

import pytest

from avaliar_extracao import carregar_conjunto, chave_condicao, executar
from comum import DIR_REGRAS, DIR_SCHEMA
from extrator import extrair, interpretar_resposta, prompt_sistema, salvar_regra
from llm import provedor_simulado
import regra as mod_regra

CONJUNTO = carregar_conjunto()
SLA3 = json.loads((DIR_REGRAS / "sla3.json").read_text(encoding="utf-8"))


# --- interpretação da resposta -------------------------------------------------
def test_aceita_json_com_cercas_markdown_e_texto_extra():
    bruta = "Claro! Aqui está:\n```json\n" + json.dumps(SLA3["regra"]) + "\n```"
    situacao, regra, erro = interpretar_resposta(bruta)
    assert situacao == "regra" and regra == SLA3["regra"] and erro == ""


@pytest.mark.parametrize("bruta, situacao", [
    ("não sei responder", "json_invalido"),
    ('{"node_id": 3, "conectivo": "E",', "json_invalido"),
    ('[1, 2, 3]', "json_invalido"),
    ('{"fora_de_escopo": true, "motivo": "usa média"}', "fora_de_escopo"),
    ('{"fora_de_escopo": true, "extra": 1}', "esquema_invalido"),
    ('{"node_id": 3, "conectivo": "E", "condicoes": [{"tipo": "limiar", "variavel": "pressao", '
     '"operador": "<", "valor": 1}], "acao": {"evento": "X1x", "notificar_atuador": false}}', "esquema_invalido"),
])
def test_classifica_respostas_problematicas(bruta, situacao):
    assert interpretar_resposta(bruta)[0] == situacao


def test_prompt_cita_todas_as_variaveis_do_esquema():
    esquema = json.loads((DIR_SCHEMA / "regra.schema.json").read_text(encoding="utf-8"))
    texto = prompt_sistema()
    for v in esquema["$defs"]["variavel"]["enum"]:
        assert f'"{v}"' in texto


def test_exemplos_do_prompt_nao_estao_no_conjunto_de_avaliacao():
    exemplos = [l.removeprefix("Regra: ").strip() for l in prompt_sistema().splitlines() if l.startswith("Regra: ")]
    assert exemplos and not set(exemplos) & {it["texto"] for it in CONJUNTO}


def test_respostas_de_referencia_do_conjunto_sao_validas():
    for it in CONJUNTO:
        if not it["esperado"].get("fora_de_escopo"):
            mod_regra.validar(it["esperado"])


def test_chave_condicao_ignora_diferenca_de_float():
    a = {"tipo": "limiar", "variavel": "weight", "operador": ">", "valor": 27.5}
    b = dict(a, valor=27.500000001)
    assert chave_condicao(a) == chave_condicao(b)


# --- extrair + salvar ----------------------------------------------------------------
def test_extrair_e_salvar_regra(tmp_path):
    prov = provedor_simulado({SLA3["texto"]: SLA3["regra"]})
    res = extrair(SLA3["texto"], prov)
    assert res.situacao == "regra"
    arq = salvar_regra(res, "SLA9", tmp_path)
    meta, regra = mod_regra.carregar(arq)
    assert meta["id"] == "SLA9" and regra == SLA3["regra"]


# --- métricas -------------------------------------------------------------------------
def _executar(tmp_path, respostas):
    prov = provedor_simulado(respostas)
    return executar(prov, "teste", conjunto=CONJUNTO, destino=tmp_path, verbose=False)["metricas"]


def test_modelo_perfeito_tem_todas_as_metricas_maximas(tmp_path):
    m = _executar(tmp_path, {it["texto"]: it["esperado"] for it in CONJUNTO})
    assert m["respostas_validas_esquema"] == 1.0
    assert m["acerto_exato_regras"] == 1.0
    assert m["equivalencia_comportamental"] == 1.0
    assert m["condicoes"]["f1"] == 1.0
    assert m["fora_de_escopo"]["rejeicao_correta"] == 1.0
    assert m["fora_de_escopo"]["regras_validas_rejeitadas"] == 0
    assert m["compilacao"] == 1.0
    assert (tmp_path / "teste" / "relatorio.md").exists()


def test_metricas_com_erros_conhecidos(tmp_path):
    respostas = {it["texto"]: copy.deepcopy(it["esperado"]) for it in CONJUNTO}
    por_id = {it["id"]: it["texto"] for it in CONJUNTO}

    # R10: limiar 3.5 -> 3.49 em vez de < 3.5 vira <= 3.49 (JSON diferente, mesmo comportamento na base)
    r10 = respostas[por_id["R10"]]
    r10["condicoes"][0].update(operador="<=", valor=3.49)
    # R13: nó errado
    respostas[por_id["R13"]]["node_id"] = 1
    # R16: perde uma das duas condições
    respostas[por_id["R16"]]["condicoes"].pop()
    # R25: deveria ser fora de escopo, mas o modelo inventa uma regra
    respostas[por_id["R25"]] = copy.deepcopy(respostas[por_id["R13"]])
    # R19: regra válida rejeitada como fora de escopo
    respostas[por_id["R19"]] = {"fora_de_escopo": True, "motivo": "engano"}
    # R22: resposta que não é JSON
    respostas[por_id["R22"]] = "desculpe, não entendi"

    m = _executar(tmp_path, respostas)
    n_regras = sum(1 for it in CONJUNTO if not it["esperado"].get("fora_de_escopo"))
    assert m["acerto_exato_regras"] == round((n_regras - 5) / n_regras, 4)       # R10, R13, R16, R19, R22
    assert m["equivalencia_comportamental"] == round((n_regras - 4) / n_regras, 4)  # R10 é equivalente
    assert m["fora_de_escopo"]["rejeicao_correta"] == round(6 / 7, 4)
    assert m["fora_de_escopo"]["regras_validas_rejeitadas"] == 1
    assert m["respostas_validas_esquema"] == round(30 / 31, 4)
    assert m["condicoes"]["revocacao"] < 1.0 and m["condicoes"]["precisao"] < 1.0
