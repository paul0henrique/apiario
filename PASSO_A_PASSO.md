# Passo a passo — Fases 1 a 6 da PoC

Siga os passos na ordem, sempre a partir da pasta raiz do projeto (`poc/`).
Ao fim de cada passo há o que você deve ver, para conferir se deu certo.

---

## Passo 0 — Pré-requisitos

| Ferramenta | Versão | Como conferir |
|---|---|---|
| Python | 3.10 ou superior | `python --version` |
| Node.js | 18 ou 20 (LTS) | `node --version` |
| Ganache CLI | 7.x | `ganache --version` |

Se o comando `ganache` não existir (por exemplo, se você só tem o Ganache com janela), instale o CLI:

```bash
npm install -g ganache@7
```

> Com Node 22 o Ganache funciona, mas fica mais lento. Para os testes de agora não faz diferença;
> para as medições de desempenho (Fase 7), use Node 18 ou 20.

---

## Passo 1 — Criar o ambiente Python e instalar as dependências

**Linux / macOS**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell)**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Deve aparecer:** `Successfully installed ...` sem erros. Daqui em diante, mantenha o ambiente ativado
(o terminal mostra `(.venv)` no início da linha).

---

## Passo 2 — Fase 1: preparar a base

```bash
python src/preparar_base.py
```

**Deve aparecer:**
```
                                     etapa  linhas
                             Base original   31209
    1. Pacotes válidos (sensor 2, nós 1–4)   30984
2. Recorte: nós 1–3 a partir de 2024-12-09   15162
    3–4. Faixas físicas + linhas completas   10082
     5. Remoção de picos isolados (Hampel)    9811
        6. Timestamps duplicados removidos    9811
```

**Arquivos criados:**
- `dados/apiario_tratado.csv` — base limpa usada em todo o resto
- `resultados/estatisticas_base.md` — tabelas prontas para o relatório (Tabelas 2 e 3)
- `resultados/funil_limpeza.csv` — quantas linhas cada etapa de limpeza removeu

---

## Passo 3 — Fase 1: gerar o gabarito

```bash
python src/avaliador.py
```

**Deve aparecer:**
```
Regra  Leituras Disparos Normaliz.  Descrição
SLA1       2504       13        13  Nó 1 · peso > 27.5 kg E 60 % ≤ umidade ≤ 65 % → LoteProntoColheita
SLA2       5109       13        13  Nó 3 · temperatura < 32 °C OU queda de peso > 5 kg em 60 min → ...
SLA3       5109        5         4  Nó 3 · tensão < 3.5 V → ManutencaoBateria
```

**Arquivos criados:** `resultados/gabarito_SLA1.csv`, `gabarito_SLA2.csv`, `gabarito_SLA3.csv`
— a lista de leituras em que cada regra deveria disparar ou normalizar.

---

## Passo 4 — Fase 3: gerar os contratos

```bash
python src/gerador.py --todas
```

**Deve aparecer:**
```
sla1.json -> contratos/Sla1.sol
sla2.json -> contratos/Sla2.sol
sla3.json -> contratos/Sla3.sol
```

**Arquivos criados:** `contratos/Sla1.sol`, `Sla2.sol`, `Sla3.sol`. Abra um deles para ver o código gerado.

Para gerar só um contrato: `python src/gerador.py regras/sla2.json`

---

## Passo 5 — Fase 3: compilar os contratos

```bash
python src/compilar.py
```

Na primeira vez, aparece `Instalando solc 0.8.24...` (o compilador é baixado automaticamente; precisa de internet).

**Deve aparecer:**
```
Sla1.sol: OK (1200 bytes de bytecode) -> contratos/build/Sla1.json
Sla2.sol: OK (1723 bytes de bytecode) -> contratos/build/Sla2.json
Sla3.sol: OK (1162 bytes de bytecode) -> contratos/build/Sla3.json
```

**Arquivos criados:** `contratos/build/Sla1.json` etc., com a ABI e o *bytecode* de cada contrato.

---

## Passo 6 — Rodar os testes rápidos

```bash
pytest
```

Os testes sobem um Ganache temporário sozinhos (não precisa abrir o Ganache antes) e verificam a validação do JSON,
o gerador e o comportamento dos contratos com leituras simuladas.

**Deve aparecer:** `44 passed, 3 deselected` (cerca de 1 minuto). Os testes da Fase 5 usam um
modelo simulado, então não precisam da chave do Gemini.

---

## Passo 7 — (Opcional) Reproduzir a base inteira na blockchain

```bash
pytest -m replay
```

Publica os três contratos, envia todas as leituras da base tratada (cerca de 12.700 transações) e confere se os
eventos registrados na blockchain são exatamente os do gabarito. É a verificação mais forte da PoC.

**Deve aparecer:** `3 passed` (leva de 3 a 10 minutos, dependendo da máquina e da versão do Node).

---

## Passo 8 — Fase 4: abrir o Ganache

A partir daqui o Ganache precisa ficar aberto. Abra **um segundo terminal** e deixe este comando rodando:

```bash
ganache --wallet.deterministic --chain.chainId 1337
```

`--wallet.deterministic` faz as contas (e, portanto, os endereços dos contratos) serem sempre as mesmas, o que
facilita a replicação. Cada vez que o Ganache é fechado, a blockchain é apagada.

> **Ganache com janela (GUI):** funciona também. Ele usa a porta 7545, então acrescente
> `--url http://127.0.0.1:7545` em todos os comandos dos Passos 9 a 11.

Volte ao primeiro terminal (com o ambiente Python ativado) para os próximos passos.

---

## Passo 9 — Fase 4: publicar os contratos

```bash
python src/deploy.py
```

O *script* gera o Solidity, compila e publica os três contratos.

**Deve aparecer** (com `--wallet.deterministic`, os endereços são estes):
```
Regra  Endereço                                   Gás deploy  Bloco
SLA1   0xe78A0F7E598Cc8b0Bb87894B0F60dD2a88d6a8Ab     300170      1
SLA2   0x5b1869D9A4C187F2EAa108f3062412ecf0526b24     413167      2
SLA3   0xCfEB869F69431e42cdB54A4F4f105C19C080A601     291966      3
```

**Arquivo criado:** `resultados/implantacao.json` — endereço, gás, bloco e *hashes* de proveniência de cada contrato.

---

## Passo 10 — Fase 4: enviar as leituras (ingestor)

Primeiro, um teste curto com 500 transações:

```bash
python src/ingestor.py --limite 500 --rotulo teste
```

Depois, a base inteira (cerca de 12.700 transações; de 4 a 10 minutos):

```bash
python src/ingestor.py --rotulo completa
```

O ingestor continua de onde parou: as leituras que o contrato já recebeu são puladas automaticamente.

**Deve aparecer** algo como (os tempos variam de máquina para máquina):
```
Transações: 12222  |  sucesso: 100.00%  |  revertidas: 0  |  falhas de envio: 0
Vazão: ~46 tx/s em ~265 s (12222 blocos)
Latência de confirmação (ms): média ~27  p50 ~24  p95 ~41  máx ~113
Gás por leitura SLA1: média 34974 ...
Gás por leitura SLA2: média 85196 ...
Gás por leitura SLA3: média 34764 ...
```

O gás por leitura não depende da máquina: os valores devem ficar praticamente iguais a esses. O SLA2 gasta mais porque percorre a janela
de leituras anteriores para calcular a queda de peso.

**Arquivos criados** em `resultados/logs/`:
- `<rotulo>.csv` — uma linha por transação: envio, recibo, latências, bloco, gás, *status*
- `<rotulo>_resumo.json` — os números do resumo acima

**Opções úteis:**

| Opção | Efeito |
|---|---|
| `--taxa 10` | envia 10 transações por segundo (sem a opção, envia o mais rápido possível) |
| `--limite 1000` | envia no máximo 1000 transações |
| `--regras SLA3` | envia só para o contrato do SLA3 |
| `--rotulo nome` | nome dos arquivos de saída |

---

## Passo 11 — Fase 4: conferir os eventos com o gabarito

```bash
python src/conferir.py
```

Lê os eventos registrados na blockchain e compara, um a um, com o gabarito do Passo 3.

**Deve aparecer** (depois da ingestão completa):
```
| Regra | Leituras registradas | Disparos esperados | Disparos na blockchain | ... | Situação |
| SLA1 | 2504 de 2504 | 13 | 13 | ... | OK |
| SLA2 | 5109 de 5109 | 13 | 13 | ... | OK |
| SLA3 | 5109 de 5109 | 5 | 5 | ... | OK |

Todos os eventos registrados na blockchain coincidem com o gabarito.
```

Pode rodar a conferência a qualquer momento, inclusive no meio da ingestão: ela compara só até a última leitura registrada.

**Arquivos criados:** `resultados/conferencia.md` (tabela pronta para o relatório) e
`resultados/conferencia_divergencias.csv` (vazio quando tudo coincide).

---

## Passo 12 — Fase 5: instalar o SDK do Gemini e configurar a chave

1. Instale a dependência nova (com o ambiente ativado):
   ```bash
   pip install -r requirements.txt
   ```
2. Crie a chave: acesse **https://aistudio.google.com**, entre com sua conta Google e clique em
   **Get API key → Create API key**. Copie a chave.
3. Na raiz do projeto, copie o arquivo `.env.exemplo` para um arquivo chamado `.env`
   (no VS Code: clique com o botão direito em `.env.exemplo` → Copy → Paste, e renomeie para `.env`).
4. Abra o `.env` e cole a chave na linha `GEMINI_API_KEY=`.

> O `.env` já está no `.gitignore`: ele não vai para o GitHub. Não compartilhe esse arquivo.

---

## Passo 13 — Fase 5: testar a conexão e escolher o modelo

```bash
python src/llm.py --listar
```

Mostra os modelos que a sua chave pode usar. Prefira um modelo **Flash** (rápido e incluído no plano gratuito).
Se o modelo que está no `.env` (`GEMINI_MODELO=gemini-3.5-flash`) não aparecer na lista, troque por um que apareça.

Depois, teste uma chamada:

```bash
python src/llm.py
```

**Deve aparecer** algo como: `gemini / gemini-3.5-flash: {"ok": true} (850 ms)`

---

## Passo 14 — Fase 5: extrair uma regra

```bash
python src/extrator.py "Se a tensão do nó 3 for menor que 3,5 V, registre o status de manutenção da bateria."
```

**Deve aparecer** algo como:
```
Situação: regra
Interpretação: Nó 3 · tensão < 3.5 V → ManutencaoBateria
{
  "node_id": 3,
  "conectivo": "E",
  "condicoes": [ { "tipo": "limiar", "variavel": "voltage", "operador": "<", "valor": 3.5 } ],
  "acao": { "evento": "ManutencaoBateria", "notificar_atuador": false }
}
```

Experimente também uma regra fora de escopo, como
`"Se a média de peso do nó 2 na última semana for maior que 45 kg, registre boa produção."`.
A situação deve ser `fora_de_escopo`, com o motivo.

---

## Passo 15 — Fase 5: avaliar o modelo no conjunto de 31 regras

```bash
python src/avaliar_extracao.py --rotulo gemini_v1
```

Envia as 31 regras de `avaliacao/conjunto_regras.json` ao modelo, com 4 segundos entre as chamadas para respeitar
o limite do plano gratuito (cerca de 2 a 3 minutos no total). Se for interrompido, rode o mesmo comando de novo:
ele continua de onde parou.

Para medir a estabilidade das respostas, rode com repetições (93 chamadas):

```bash
python src/avaliar_extracao.py --rotulo gemini_v1_rep3 --repeticoes 3
```

**Arquivos criados** em `resultados/extracao/gemini_v1/`:
- `relatorio.md` — tabela de métricas pronta para o relatório e lista das respostas erradas
- `metricas.json` — os mesmos números em formato de dados
- `detalhes.csv` — uma linha por regra, com a comparação campo a campo
- `respostas.jsonl` — as respostas brutas do modelo (para auditoria)

**O que cada métrica quer dizer:**

| Métrica | Significado |
|---|---|
| Respostas válidas pelo esquema | O modelo devolveu um JSON no formato certo |
| Acerto exato | O JSON é idêntico ao de referência (ordem das condições e nome do evento não importam) |
| Equivalência comportamental | A regra extraída dispara exatamente nas mesmas leituras da base que a de referência, mesmo que o JSON seja diferente (ex.: `< 3.5` e `<= 3.49`) |
| Condições — P / R / F1 | Precisão, revocação e F1 das condições extraídas |
| Fora de escopo rejeitadas | Das 7 regras impossíveis de representar, quantas o modelo recusou |
| Regras válidas rejeitadas | Regras representáveis que o modelo recusou por engano |
| Contratos que compilam | Das regras extraídas, quantas geraram contrato compilável |

---

## Passo 16 — Fase 5: do texto à blockchain

Com o Ganache aberto (Passo 8) e os contratos dos SLAs já publicados (Passo 9):

```bash
python src/extrator.py "Se o peso do nó 2 cair mais de 3 kg em 30 minutos, registre possível enxameação e notifique o atuador." --salvar SLA4
python src/deploy.py regras/geradas/sla4.json --acrescentar
python src/ingestor.py --regras SLA4 --rotulo sla4
python src/conferir.py
```

1. O LLM interpreta a regra e ela é salva em `regras/geradas/sla4.json` (com o modelo e a versão do *prompt* usados).
2. O contrato é gerado, compilado e publicado, **sem apagar** os contratos dos SLAs 1 a 3 (`--acrescentar`).
3. O ingestor envia as leituras do nó 2 só para esse contrato.
4. A conferência compara os eventos com o gabarito, incluindo a regra nova.

Esse é o fluxo completo da proposta: regra em português → contrato inteligente → telemetria → eventos auditáveis.

---

## Passo 17 — Fase 6: abrir a interface web

Com o Ganache aberto no outro terminal (Passo 8):

```bash
streamlit run src/app.py
```

O navegador abre sozinho em **http://localhost:8501**. (Para encerrar a interface, use Ctrl+C no terminal.)

A barra lateral mostra se a blockchain está conectada e qual LLM está configurado. Se a cota do Gemini tiver
acabado ou não houver chave, aparece um aviso, mas a interface continua funcionando no modo *JSON manual*.

**Roteiro de demonstração:**

1. **Barra lateral → Publicar SLAs 1–3** (se ainda não estiverem publicados nesta blockchain).
2. **Aba 1 · Regra:** escolha um exemplo (ou escreva uma regra) e clique em **Interpretar com o LLM**.
   Aparece a interpretação legível (ex.: *Nó 2 · queda de peso > 3 kg em 30 min → PossivelEnxameacao + notificar atuador*).
   Abra **JSON da regra** para revisar; se o modelo errou algo, corrija ali mesmo. Clique em **Validar e usar esta regra**.
   - Sem LLM: abra **JSON da regra**, escreva o JSON à mão e clique em **Validar e usar esta regra**.
3. **Aba 2 · Contrato:** veja o código Solidity gerado e o resultado da compilação. Clique em **Publicar na blockchain**:
   aparecem o endereço, o bloco, o gás e os *hashes* de proveniência.
4. **Aba 3 · Painel:**
   - a tabela mostra todos os contratos, quantas leituras cada um já recebeu e quantos disparos teve;
   - **Enviar leituras** envia as próximas leituras da base (até o máximo escolhido) aos contratos selecionados;
   - em **Eventos registrados**, escolha a regra para ver o gráfico da variável, com o limiar (linha cinza) e os
     disparos (vermelho) e normalizações (verde), além da tabela de eventos;
   - regras com notificação mostram o painel do **Atuador** (quantas vezes foi acionado e quando);
   - **Conferir** compara os eventos da blockchain com o gabarito.

Se uma regra foi corrigida à mão na revisão, isso fica registrado no arquivo da regra em `regras/geradas/`
(`"corrigida_pelo_operador": true`), o que permite contar, depois, quantas vezes o operador precisou intervir.

---

## (Opcional) Experimentar o modo com bloco a cada 1 segundo

Feche o Ganache (Ctrl+C) e abra de novo com mineração por intervalo, que se aproxima mais de uma rede real:

```bash
ganache --wallet.deterministic --chain.chainId 1337 --miner.blockTime 1
```

Depois repita os Passos 9 a 11, por exemplo com `python src/ingestor.py --limite 200 --taxa 20 --rotulo bloco1s`.
A latência de confirmação sobe de dezenas de milissegundos para centenas, porque cada transação espera o próximo bloco.
Essa comparação é a base dos experimentos da Fase 7.

---

## (Opcional) Conferir com o Truffle

1. Copie `contratos/*.sol` para a pasta `contracts/` de um projeto Truffle.
2. No `truffle-config.js`, configure o compilador:
   ```js
   compilers: {
     solc: {
       version: "0.8.24",
       settings: { optimizer: { enabled: true, runs: 200 }, evmVersion: "paris" }
     }
   }
   ```
3. Rode `truffle compile`.

---

## Problemas comuns

| Mensagem | Causa e solução |
|---|---|
| `ModuleNotFoundError: No module named 'web3'` | O ambiente virtual não está ativado. Repita a ativação do Passo 1. |
| `FileNotFoundError: ... apiario_tratado.csv` | O Passo 2 não foi executado antes do Passo 3. |
| `pytest` mostra `skipped ... Ganache não encontrado` | O comando `ganache` não está no PATH. Instale com `npm install -g ganache@7`. |
| Erro ao baixar o solc no Passo 5 | Sem internet ou bloqueado por proxy. Instale manualmente: `python -c "import solcx; solcx.install_solc('0.8.24')"`. |
| `ConnectionError: Não foi possível conectar ao nó` | O Ganache não está aberto (Passo 8) ou está em outra porta: use `--url http://127.0.0.1:7545` para o Ganache com janela. |
| `implantacao.json não existe` | Rode o Passo 9 antes do ingestor ou da conferência. |
| `Nada a enviar: os contratos já receberam todas as leituras` | A ingestão já foi concluída. Para recomeçar, rode o Passo 9 de novo (publica contratos novos). |
| Conferência mostra `DIVERGENTE` depois de reiniciar o Ganache | O `implantacao.json` aponta para contratos de uma blockchain que foi apagada. Rode o Passo 9 de novo. |
| `GEMINI_API_KEY não definida` | Falta o arquivo `.env` com a chave (Passo 12). Confira se o nome é exatamente `.env`, na raiz do projeto. |
| `404 ... model not found` | O modelo do `.env` não existe para a sua chave. Rode `python src/llm.py --listar` e troque `GEMINI_MODELO`. |
| `429 RESOURCE_EXHAUSTED` | Limite do plano gratuito. O programa já tenta de novo sozinho; se persistir, aumente `--intervalo` (ex.: `--intervalo 10`) ou espere a cota renovar. |
| `403 PERMISSION_DENIED` | Chave inválida ou API não disponível para a conta. Gere outra chave no AI Studio. |
| Muitas respostas `json_invalido` | Experimente outro modelo (`--modelo ...`) ou `LLM_TEMPERATURA=padrao` no `.env`. |
| A interface mostra "Sem conexão" | O Ganache não está aberto, ou está em outra porta: ajuste o campo **Nó da blockchain** na barra lateral (7545 para o Ganache com janela). |
| A aba 3 diz que não há contratos | A blockchain foi reiniciada. Use **Publicar SLAs 1–3** ou publique uma regra pela aba 2. |
| `streamlit: command not found` | O ambiente virtual não está ativado, ou falta rodar `pip install -r requirements.txt`. |
| `µWS is not compatible with your Node.js build` | Aviso do Ganache em Node 22. Não impede a execução; para medições de desempenho, use Node 18/20. |

---

## Para recomeçar do zero

Apague o que foi gerado e repita a partir do Passo 2:

```bash
# Linux / macOS
rm -rf dados/apiario_tratado.csv resultados contratos
```
```powershell
# Windows (PowerShell)
Remove-Item -Recurse -Force dados\apiario_tratado.csv, resultados, contratos
```
