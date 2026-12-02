"""Acesso aos modelos de linguagem (LLMs) com uma interface única.

Provedores:
  gemini    – Google Gemini API (chave gratuita no Google AI Studio)      [padrão]
  anthropic – Claude API (requer créditos no Claude Console)
  ollama    – modelo local via Ollama (http://localhost:11434)
  simulado  – respostas pré-definidas, usado nos testes automáticos

Configuração no arquivo .env na raiz do projeto (nunca envie esse arquivo a ninguém):
    LLM_PROVEDOR=gemini
    GEMINI_API_KEY=...
    GEMINI_MODELO=gemini-3.5-flash
    LLM_TEMPERATURA=0

Para ver os modelos disponíveis para a sua chave do Gemini:
    python src/llm.py --listar
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from comum import RAIZ

MODELOS_PADRAO = {
    "gemini": "gemini-3.5-flash",
    "anthropic": "claude-haiku-5-5",
    "ollama": "llama3.1:8b",
    "simulado": "simulado",
}
TENTATIVAS = 5
ESPERA_INICIAL_S = 10
# Sobrecarga do servidor (503): cada tentativa consome a cota diária, então tenta menos e espera mais
TENTATIVAS_SOBRECARGA = 3
ESPERA_SOBRECARGA_S = 30


class CotaDiariaEsgotada(RuntimeError):
    """A cota diária do plano gratuito acabou: tentar de novo hoje não adianta."""


def carregar_env(caminho=RAIZ / ".env") -> None:
    """Lê variáveis do arquivo .env (formato CHAVE=valor) sem sobrescrever as já definidas."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        os.environ.setdefault(chave.strip(), valor.strip().strip('"').strip("'"))


@dataclass
class RespostaLLM:
    texto: str
    latencia_ms: float
    tokens_entrada: int | None = None
    tokens_saida: int | None = None
    tentativas: int = 1


@dataclass
class Provedor:
    nome: str
    modelo: str
    temperatura: float | None = 0.0
    _chamar: Callable[[str, str], tuple[str, int | None, int | None]] = field(repr=False, default=None)

    def completar(self, sistema: str, usuario: str) -> RespostaLLM:
        """Envia o prompt e devolve a resposta. Repete em caso de limite de uso ou indisponibilidade."""
        espera = ESPERA_INICIAL_S
        espera_503 = ESPERA_SOBRECARGA_S
        sobrecargas = 0
        for tentativa in range(1, TENTATIVAS + 1):
            inicio = time.perf_counter()
            try:
                texto, t_in, t_out = self._chamar(sistema, usuario)
                return RespostaLLM(texto, (time.perf_counter() - inicio) * 1000, t_in, t_out, tentativa)
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                if "PerDay" in msg or "per day" in msg.lower():
                    raise CotaDiariaEsgotada(
                        "Cota DIÁRIA do plano gratuito esgotada para este modelo. Espere a cota renovar "
                        "(normalmente à meia-noite do horário do Pacífico, ~5h em Brasília) ou use outro modelo/plano. "
                        f"Detalhe: {msg[:300]}") from e
                temporario = any(s in msg for s in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE",
                                                    "overloaded", "rate limit", "Rate limit", "529"))
                if not temporario or tentativa == TENTATIVAS:
                    raise
                if "503" in msg or "UNAVAILABLE" in msg or "overloaded" in msg or "529" in msg:
                    sobrecargas += 1
                    if sobrecargas >= TENTATIVAS_SOBRECARGA:
                        raise
                    print(f"  servidor sobrecarregado (503); nova tentativa em {espera_503} s")
                    time.sleep(espera_503)
                    espera_503 *= 2
                    continue
                print(f"  limite de uso/indisponível ({msg[:160]}...); nova tentativa em {espera} s")
                time.sleep(espera)
                espera *= 2
        raise RuntimeError("inalcançável")


def _gemini(modelo: str, temperatura: float | None) -> Callable:
    from google import genai
    from google.genai import types

    chave = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not chave:
        raise RuntimeError("GEMINI_API_KEY não definida. Crie a chave no Google AI Studio e coloque no arquivo .env.")
    cliente = genai.Client(api_key=chave)

    def chamar(sistema: str, usuario: str):
        config = types.GenerateContentConfig(system_instruction=sistema, response_mime_type="application/json",
                                             temperature=temperatura)
        r = cliente.models.generate_content(model=modelo, contents=usuario, config=config)
        uso = r.usage_metadata
        return (r.text or "", getattr(uso, "prompt_token_count", None), getattr(uso, "candidates_token_count", None))
    return chamar


def _anthropic(modelo: str, temperatura: float | None) -> Callable:
    import anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY não definida (crie no Claude Console e coloque no .env).")
    cliente = anthropic.Anthropic()

    def chamar(sistema: str, usuario: str):
        args = {"model": modelo, "max_tokens": 1024, "system": sistema,
                "messages": [{"role": "user", "content": usuario}]}
        if temperatura is not None:
            args["temperature"] = temperatura
        r = cliente.messages.create(**args)
        texto = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        return texto, r.usage.input_tokens, r.usage.output_tokens
    return chamar


def _ollama(modelo: str, temperatura: float | None) -> Callable:
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434") + "/api/chat"

    def chamar(sistema: str, usuario: str):
        corpo = {"model": modelo, "stream": False, "format": "json",
                 "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": usuario}],
                 "options": {} if temperatura is None else {"temperature": temperatura}}
        req = urllib.request.Request(url, data=json.dumps(corpo).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as resp:
            dados = json.loads(resp.read())
        return dados["message"]["content"], dados.get("prompt_eval_count"), dados.get("eval_count")
    return chamar


def provedor_simulado(respostas: dict[str, str | dict], padrao: str | dict | None = None) -> Provedor:
    """Provedor de teste: devolve a resposta associada ao texto da regra (mensagem do usuário)."""
    padrao = padrao if padrao is not None else {"fora_de_escopo": True, "motivo": "simulado"}

    def chamar(sistema: str, usuario: str):
        r = respostas.get(usuario.removeprefix("Regra: ").strip(), padrao)
        return (r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)), None, None
    return Provedor("simulado", "simulado", 0.0, chamar)


def obter_provedor(nome: str | None = None, modelo: str | None = None) -> Provedor:
    carregar_env()
    nome = (nome or os.environ.get("LLM_PROVEDOR", "gemini")).lower()
    if nome not in MODELOS_PADRAO or nome == "simulado":
        raise ValueError(f"Provedor desconhecido: {nome}. Use gemini, anthropic ou ollama.")
    modelo = modelo or os.environ.get(f"{nome.upper()}_MODELO") or MODELOS_PADRAO[nome]
    temp_txt = os.environ.get("LLM_TEMPERATURA", "0").strip().lower()
    temperatura = None if temp_txt in ("", "padrao", "padrão", "none") else float(temp_txt)
    fabrica = {"gemini": _gemini, "anthropic": _anthropic, "ollama": _ollama}[nome]
    return Provedor(nome, modelo, temperatura, fabrica(modelo, temperatura))


def listar_modelos_gemini() -> list[str]:
    from google import genai
    carregar_env()
    cliente = genai.Client(api_key=os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    nomes = []
    for m in cliente.models.list():
        acoes = getattr(m, "supported_actions", None) or []
        if not acoes or "generateContent" in acoes:
            nomes.append(m.name.removeprefix("models/"))
    return sorted(nomes)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Teste rápido do provedor de LLM")
    p.add_argument("--listar", action="store_true", help="lista os modelos Gemini disponíveis para a sua chave")
    p.add_argument("--provedor", default=None)
    p.add_argument("--modelo", default=None)
    a = p.parse_args()
    if a.listar:
        print("\n".join(listar_modelos_gemini()))
    else:
        try:
            prov = obter_provedor(a.provedor, a.modelo)
        except (RuntimeError, ValueError, ImportError) as e:
            raise SystemExit(f"Erro: {e}")
        r = prov.completar('Responda apenas com o JSON {"ok": true}.', "Teste de conexão.")
        print(f"{prov.nome} / {prov.modelo}: {r.texto.strip()} ({r.latencia_ms:.0f} ms)")
