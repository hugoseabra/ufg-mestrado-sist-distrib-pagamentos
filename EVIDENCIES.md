# Evidências

Este documento mostra o sistema funcionando e conta como os testes são feitos. Cada imagem é a captura de uma execução real, feita em 7 de dezembro de 2026, com a saída do terminal reproduzida como saiu.

## Onde as evidências foram geradas

As execuções aconteceram no ambiente de desenvolvimento, sem Docker. Cada componente rodou como processo, e os que fazem diferença para a demonstração eram reais:

| Componente | Nesta execução |
|---|---|
| Livro-razão | 5 nós PostgreSQL 16 com **Patroni 4.1.5**, quórum fixo de 3 de 5 (`ANY 2 (*)`) |
| Coordenação e travas | **etcd 3.5.17**, 3 membros |
| Serviços | `gateway`, 2 réplicas de `payments`, `ledger`, `integration`, `reconciliation`, `ext_sim`, cada um num processo `uvicorn` |
| Rastreamento | **Jaeger 1.62** recebendo OpenTelemetry de todos os serviços |
| Kafka, Valkey, segunda região | Não disponíveis neste ambiente; essa parte foi exercitada no **nível em memória**, que roda o mesmo código dos serviços no mesmo processo |

Na máquina do Hugo, o mesmo conjunto roda em contêineres com `make battery` (Kafka, Valkey, Jaeger e a segunda região inclusive). Os cenários são os mesmos arquivos: só as variáveis de ambiente mudam (ver [docs/como-rodar.md](docs/como-rodar.md#rodar-sem-docker-processos-locais)).

## Como os testes são feitos

### A ideia

Cada afirmação dos slides vira um teste que **quebra alguma coisa de propósito** e confere que o sistema se comporta como o slide diz. Ninguém precisa acreditar no desenho: o teste derruba o primário, perde a resposta, adianta o relógio, tira o provedor do ar, e mostra o resultado.

### Quatro níveis, o mesmo código

1. **Unitário** (`tests/unit`): regras locais isoladas, como a máquina de estados, a partida dobrada e o banco simulado.
2. **Memória** (`tests/memory`): todos os serviços sobem no mesmo processo. As chamadas HTTP passam por transporte ASGI, sem rede, e o barramento, as travas e os contadores usam adaptadores em memória. É a lógica distribuída inteira, sem Docker. Também é a reserva se o Docker falhar na sala.
3. **Integração** (`tests/integration`): os mesmos contratos, rodados contra o adaptador em memória **e** contra o real (PostgreSQL, etcd). Se os dois passam no mesmo teste, o adaptador real cumpre o contrato.
4. **Cenários** (`tests/scenarios`): a estrutura completa no ar. O teste é só mais um cliente: usa o SDK, como o aplicativo de mobilidade usaria.

### Como as falhas são injetadas

| Falha | Mecanismo |
|---|---|
| Processo cai no meio da jornada | **Ponto de parada** armado por rota interna (`/internal/faults`). No passo exato, por exemplo entre a aprovação do banco e a gravação no livro-razão, o processo morre (`os._exit`) |
| Resposta que se perde | O gateway executa o pedido e devolve 504 (`gateway.drop_reply`) |
| Banco lento, mudo ou que perde a resposta | Controles do simulador (`/control/faults`): `delay`, `drop`, `lose_reply` |
| Nó do livro-razão cai ou é isolado | `kill -9`, `stop` ou desligamento da rede do nó, por um comando configurável (Docker ou processo local) |
| Relógio errado | Uma réplica de `payments` roda adiantada (`/internal/clock`); o banco simulado tem relógio próprio que o teste adianta |
| Provedor fora do ar | `/control/providers/{nome}/down` |
| Divergência na liquidação | `/control/settlement` planta linha faltando, valor diferente ou linha estranha |
| Detentor da trava que congela | `/internal/pause-after-lock` faz o processo parar segurando a trava, mais tempo que a concessão |

Todos esses controles só existem com `FAULTS_ENABLED=1`, que vale no perfil de simulação.

### O que é conferido depois de **todo** cenário

Uma fixture automática confere, ao fim de cada cenário de contêiner, as três perguntas da capa:

- **uma vez só**: débitos = créditos no livro-razão, e nenhuma chave de idempotência serve a duas transações;
- **todos concordam**: os 5 nós do livro-razão têm os mesmos lançamentos, na mesma ordem;
- **o banco fecha a conta**: saldo livre = saldo − retenções ativas, em todas as contas do banco simulado.

O livro-razão também se defende sozinho: o PostgreSQL recusa `UPDATE`/`DELETE` em `entries` e recusa, no commit, qualquer transação cuja soma não seja zero.

### Narração

Os cenários narram os passos com `->` (a fixture `say`). Rodados com `-s`, contam a história no terminal, e a mesma narração aparece no relatório HTML.

---

## As evidências

### O livro-razão antes de tudo

Cinco nós: um líder e quatro réplicas em `streaming`, sem atraso.

![Cluster Patroni antes](docs/img/01-cluster.png)

### Slide 6 — a viagem de ponta a ponta

Autoriza 40 com a chave K1: no banco, saldo 100 e livre 60 (nada debitado). Captura 40 com K2: o lançamento débito/crédito está **nos 5 nós**.

![Viagem](docs/img/02-ride.png)

O mesmo pagamento visto por dentro, no Jaeger. A captura atravessa `gateway` → `payments` → `ledger`, `integration` → `ext-sim` (o banco) → `ledger` de novo: 31 spans em 5 serviços, 31 ms.

![Rastro no Jaeger](docs/img/12-jaeger-trace.png)

O mapa de chamadas que o Jaeger montou sozinho, a partir dos rastros. Os números são quantas chamadas passaram por cada ligação durante a bateria.

![Arquitetura no Jaeger](docs/img/13-jaeger-architecture.png)

### Zoom 1 e falhas 2 e 3 — respostas que se perdem

- **Zoom 1**: o gateway perde a resposta da captura. O cliente reenvia com a mesma K2, recebe o resultado guardado, e o banco debita uma vez só.
- **Falha 3**: o banco reserva, mas responde depois do prazo. O pagamento fica `UNKNOWN`, sem presumir nada. Repetir com a mesma chave conclui sem criar uma segunda retenção.
- **Falha 2**: `payments` morre entre a aprovação do banco e a gravação. O pagamento fica `PENDING`, e o resolvedor pergunta ao banco pela chave e conclui com a mesma retenção.

![Respostas que se perdem](docs/img/03-communication.png)

### Zoom 2 e falhas 7 e 9 — retenção

- Reservar não é debitar: livre = saldo − retido.
- **Falha 7**: o aplicativo some; a retenção vence e o pagamento termina `EXPIRED`, com o dinheiro livre de novo.
- **Falha 9**: a captura chega depois da validade e é recusada, sem débito.

![Retenção](docs/img/04-holds.png)

### Zooms 3 e 4 — ordem e queda do primário

- **Zoom 4**: 20 capturas confirmadas; o primário `pg4` leva `kill -9`; `pg3` é eleito, as 20 estão lá, e a plataforma volta a escrever.
- **Quórum**: com 2 nós fora, a escrita confirma (3 de 5); com 3 fora, é recusada com 503.
- **Zoom 3**: 200 capturas concorrentes, com uma réplica de `payments` 3 horas adiantada. Os 5 nós terminam com os mesmos 452 lançamentos, na mesma ordem.

![Replicação](docs/img/05-replication.png)

Depois da queda: outro líder, e a linha do tempo (TL) do Patroni avançou.

![Cluster depois da queda](docs/img/06-cluster-after.png)

### Falha 10 e conciliação

- **Falha 10**: o provedor `transfer` (meio local, confirmado por aviso) está fora do ar e o `transfer-backup` assume. O aviso assinado chega duas vezes e tem um efeito só.
- O disjuntor do adquirente abre depois de 3 falhas.
- **Conciliação**: três divergências plantadas no relatório de liquidação (linha faltando, valor diferente, linha estranha) são achadas, e cada uma é compensada com um lançamento novo.

![Integração e conciliação](docs/img/07-integration.png)

### Falha 6, consumidores e idempotência (nível em memória)

Caixa de saída gravada junto com a mudança; notificação entregue duas vezes e aplicada uma; publicador que morre depois de publicar (duplica, nunca pula); evento fora de ordem no projetor; mensagem que sempre falha indo para mensagens mortas; antifraude lento aplicando a política de falha; mesma chave com corpo diferente; requisições simultâneas com a mesma chave.

![Assíncrono e idempotência](docs/img/08-async-memory.png)

### Zoom 6, Fig. 8.21 e trava (nível em memória)

- **Zoom 6**: duas regiões inteiras e a ponte entre elas. Com o link cortado, cada região atende suas contas e a transferência espera na fila; quando o link volta, ela chega. Recusa na outra região é estornada na origem.
- **Fig. 8.21**: o modelo reproduz célula a célula a tabela do livro; com a chave, "sempre reenviar" acerta todos os casos.
- **Trava**: dois repasses simultâneos com saldo para um, onde só um passa; o detentor que congelou é barrado pela versão antiga.

![Regiões, Fig. 8.21 e trava](docs/img/09-regions-memory.png)

### Zoom 5 — R = S / (1 − U)

Um servidor M/M/1 e chegadas de Poisson. Com S = 2 ms (o slide usa 20 ms; o tempo foi dividido por 10 para a execução caber em um minuto e meio, e R escala igual):

| | Medido | Fórmula |
|---|---|---|
| U = 0,5 | 4,64 ms | 4,00 ms |
| U = 0,9 | 19,77 ms | 20,00 ms |
| 2 réplicas, U = 0,45 cada | 3,68 ms | 3,64 ms |

![Zoom 5](docs/img/10-load-memory.png)

### A bateria sem contêineres

Unitário, memória e integração, com o PostgreSQL/Patroni e o etcd reais nos testes de integração: 113 testes.

![Bateria](docs/img/11-all.png)

---

## O que estas evidências não cobrem

- **Kafka, Valkey e a segunda região em contêineres** não rodaram aqui; a lógica correspondente foi mostrada no nível em memória. Os cenários de contêiner que dependem deles (`test_async_containers.py`, a parte de leitura do CAP e `test_regions_containers.py`) rodam com `make battery`.
- **CAP com partição de rede**: o cenário usa `docker network disconnect` e só roda em contêineres.
- **Zoom 5 pelos contêineres** (S = 20 ms através do gateway): `make test-load-scenarios`. Uma medição local pelo gateway deu 45,5 ms para os 40 ms esperados em U = 0,5.

## Como reproduzir

```bash
make install
make battery              # tudo em contêineres, 3 rodadas, relatórios HTML em reports/
make test-load            # Zoom 5 em memória
```

Para gerar capturas como estas: os cenários com `-s` imprimem a narração; o Jaeger fica em <http://localhost:16686>.
