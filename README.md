# PoC — Gerador de contratos inteligentes a partir de regras em linguagem natural (apiário IoT)

Prova de conceito das disciplinas de Internet das Coisas (Prof. Dr. Antonio Rafael Braga) e Redes de Próxima Geração (Profa. Dra. Carina Teixeira de Oliveira) (PPGCC/IFCE).
Este pacote cobre as **Fases 1 a 6**: base de dados, representação intermediária (JSON), geração/compilação dos contratos, publicação + ingestão da telemetria + conferência com o gabarito, extração das regras em português com um LLM e a interface web.

Para executar e obter as saídas, siga o `PASSO_A_PASSO.md`.

## Estrutura

```
dados/        apiario_original.csv (exportação bruta) e apiario_tratado.csv (gerado)
schema/       regra.schema.json — formato da representação intermediária
prompts/      extracao_v1.txt — prompt do LLM (versionado: o hash entra nos resultados)
avaliacao/    conjunto_regras.json — 31 regras em português com o JSON de referência
regras/       sla1.json, sla2.json, sla3.json — os três SLAs escritos à mão; geradas/ — regras extraídas pelo LLM
templates/    contrato_sla.sol.j2 — template Solidity
src/
  comum.py          escala de ponto fixo, conversão de tempo, constantes compartilhadas
  preparar_base.py  Fase 1: limpeza, recorte e estatísticas
  regra.py          validação (esquema + semântica) e descrição legível
  avaliador.py      gabarito: avalia a regra sobre a base, com a mesma lógica do contrato
  gerador.py        Fase 3: JSON -> Solidity
  compilar.py       Fase 3: Solidity -> ABI + bytecode
  blockchain.py     publicar contrato, enviar leitura, ler eventos (web3.py)
  deploy.py         Fase 4: gera, compila e publica os contratos no Ganache
  ingestor.py       Fase 4: envia as leituras com taxa configurável e mede cada transação
  conferir.py       Fase 4: compara os eventos na blockchain com o gabarito
  llm.py            Fase 5: acesso aos LLMs (Gemini, Claude, Ollama) com interface única
  extrator.py       Fase 5: regra em português -> JSON validado
  avaliar_extracao.py  Fase 5: métricas da extração no conjunto de avaliação
  app.py            Fase 6: interface web (Streamlit) com o fluxo completo
contratos/    contratos gerados (.sol) e build/ (ABI + bytecode)
resultados/   estatisticas, gabaritos, implantacao.json, conferencia.md e logs/ da ingestão
tests/        testes automatizados (pytest)
```

## Instalação

Requisitos: Python 3.10+ e Node.js **18 ou 20 (LTS)**.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
npm install -g ganache@7
```

> Use Node 18/20 para o Ganache. Em Node 22 ele funciona, mas cai num modo de servidor mais lento
> (aviso "µWS is not compatible"), o que distorce as medições de desempenho da Fase 7.

## Executando

Na raiz do projeto:

```bash
python src/preparar_base.py      # Fase 1: gera dados/apiario_tratado.csv e resultados/estatisticas_base.md
python src/avaliador.py          # Fase 1: gera o gabarito de cada SLA em resultados/
python src/gerador.py --todas    # Fase 3: gera contratos/*.sol a partir de regras/*.json
python src/compilar.py           # Fase 3: compila para contratos/build/*.json

# Fase 4 (com o Ganache aberto em outro terminal)
python src/deploy.py             # publica os contratos -> resultados/implantacao.json
python src/ingestor.py           # envia as leituras -> resultados/logs/*.csv e *_resumo.json
python src/conferir.py           # eventos na blockchain x gabarito -> resultados/conferencia.md

# Fase 5 (requer .env com GEMINI_API_KEY; veja .env.exemplo)
python src/extrator.py "Se a tensão do nó 3 for menor que 3,5 V, registre manutenção da bateria."
python src/avaliar_extracao.py --rotulo gemini_v1   # -> resultados/extracao/gemini_v1/relatorio.md

# Fase 6 (com o Ganache aberto)
streamlit run src/app.py                            # abre http://localhost:8501
```

## Testes

```bash
pytest                 # 44 testes, incluindo as Fases 4 a 6 (LLM simulado; interface sem navegador) (~1 min)
pytest -m replay       # reproduz a base inteira nos 3 contratos e compara com o gabarito (~8 min)
```

Os testes sobem um Ganache temporário sozinhos; não é preciso iniciá-lo antes.

## Decisões de projeto (para o relatório)

**Limpeza da base** (detalhes e contagens em `resultados/estatisticas_base.md`):
1. Mantidos só pacotes com `id_sensor = 2` e `node_id` de 1 a 4. Os demais valores são pacotes corrompidos.
2. Recorte: nós 1, 2 e 3 a partir de 09/12/2024. Antes disso as balanças marcavam ~1 kg (sem colmeia);
   o nó 4 nunca teve peso de colmeia.
3. Valores fora de faixas físicas viram ausentes, inclusive o `0`, que o firmware grava quando o sensor falha.
4. Só linhas com as quatro variáveis monitoradas (temperatura, umidade, peso, tensão).
5. Filtro de Hampel (janela de 11 leituras, 3 desvios robustos) remove picos isolados e preserva mudanças de patamar.

**Ponto fixo:** todo valor físico é multiplicado por 100 e arredondado (`40,25 kg → 4025`), porque
Solidity não tem números com casas decimais. O gabarito usa os mesmos inteiros, então não há divergência de arredondamento.

**Tempo:** o contrato usa o campo `time` da base (convertido para segundos Unix), e não o horário do bloco,
porque a PoC reproduz dados históricos.

**Disparo por borda:** o evento da ação é emitido quando a regra passa de falsa para verdadeira, e
`RegraNormalizada` quando volta a ser falsa. Isso evita repetir o mesmo alerta a cada leitura.

**Janela temporal (`variacao`):** compara a leitura atual com as leituras anteriores do mesmo nó cujo instante
seja maior que `agora − janela` (janela deslizante). Queda = maior valor da janela − valor atual. O contrato guarda
até 16 leituras anteriores; na base, o máximo observado dentro de 1 hora é 9.

**Proveniência:** cada contrato guarda o `keccak256` do texto original da regra (`HASH_TEXTO`) e da
representação intermediária (`HASH_REGRA`), permitindo auditar de qual regra ele foi gerado.

**Segurança:** apenas a conta que publicou o contrato pode registrar leituras; leituras de outro nó ou fora de
ordem são rejeitadas. Nenhum texto livre entra no código gerado: o esquema restringe variáveis, operadores e
o nome do evento.

**Medição no ingestor (Fase 4):** um fio envia as transações no ritmo pedido (`--taxa`) e outro coleta os recibos,
para que a taxa de envio não dependa do tempo de confirmação. A latência de confirmação é medida no cliente, do envio
até o recibo estar disponível, consultando o nó a cada 5 ms (essa é a resolução da medida). Cada transação leva um teto
de gás fixo (500.000) para evitar uma chamada extra de estimativa de gás, que distorceria a latência.

**Extração híbrida (Fase 5):** o LLM só converte o texto em JSON; o JSON passa pelas mesmas validações das Fases 2 e 3
antes de virar contrato. Respostas fora do formato são recusadas, nunca "consertadas". O prompt fica em arquivo próprio,
e o SHA-256 dele é registrado em cada avaliação e em cada regra salva, para saber exatamente qual versão produziu
cada resultado. Os exemplos do prompt (few-shot) não aparecem no conjunto de avaliação (há um teste que garante isso).

**Equivalência comportamental:** além do acerto exato do JSON, cada regra extraída é avaliada sobre a base real e
comparada com a de referência. Duas regras são equivalentes se disparam e normalizam exatamente nas mesmas leituras.
Quando nenhuma das duas dispara na base, a equivalência fica indeterminada e sai do cálculo.

**Interface (Fase 6):** a interface não tem lógica própria: chama os mesmos módulos usados pelos scripts (extrator,
gerador, compilador, deploy, ingestor e conferência), então o que é testado nos scripts vale para a interface. A revisão
humana é obrigatória: o contrato só é gerado a partir de um JSON validado pelo operador. Correções feitas na revisão ficam
registradas na regra salva (`corrigida_pelo_operador`). Os testes da interface rodam com o `AppTest` do Streamlit, sem
navegador, e gravam em pasta temporária.
