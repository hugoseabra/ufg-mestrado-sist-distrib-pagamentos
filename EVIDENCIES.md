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

Cada imagem traz duas partes: **o que mostra** (o que ler nela) e **por que importa** (qual afirmação ela sustenta).

### 1. O livro-razão antes dos testes

![Cluster Patroni antes](docs/img/01-cluster.png)

**O que mostra:** a saída de `patronictl list` com os cinco nós: um `Leader` e quatro `Replica` em `streaming`, todos com o mesmo LSN e `Lag` 0.

**Por que importa:** é o ponto de partida de todos os cenários de replicação. As cinco cópias estão em dia, então qualquer diferença depois foi causada pelo teste, não pelo ambiente.

### 2. Slide 6 — a viagem de ponta a ponta

![Viagem](docs/img/02-ride.png)

**O que mostra:** autorizar 40 deixa o saldo em 100 e o livre em 60; capturar 40 grava o par débito/crédito, presente nos 5 nós.

**Por que importa:** é o caminho feliz que os outros cenários quebram. Mostra a separação central do desenho: a autorização só reserva dinheiro no banco (D18) e o livro-razão só registra quando o dinheiro de fato se move, com a escrita replicada antes de o cliente receber a confirmação (D5).

### 3. O mesmo pagamento por dentro (Jaeger)

![Rastro no Jaeger](docs/img/12-jaeger-trace.png)

**O que mostra:** uma captura, com 31 spans em 5 serviços e 31 ms de duração total. As barras mostram a ordem: `payments` lê o pagamento no `ledger`, chama `integration`, que chama o banco simulado (`ext-sim`), e só então grava no `ledger`.

**Por que importa:** a ordem dos passos é a garantia. O banco é chamado antes de o livro-razão gravar, e a checagem de estado vem antes do banco. Com o rastro, dá para provar a sequência real de qualquer pagamento, buscando pela chave de idempotência.

### 4. O mapa de chamadas

![Arquitetura no Jaeger](docs/img/13-jaeger-architecture.png)

**O que mostra:** o grafo que o Jaeger montou sozinho a partir dos rastros da bateria, com o número de chamadas em cada ligação.

**Por que importa:** confirma, pelo tráfego real e não pelo diagrama, que só o `ledger` guarda estado e que ninguém fala com o banco sem passar pela camada de integração (D2, D14).

### 5. Zoom 1 e falhas 2 e 3 — respostas que se perdem

![Respostas que se perdem](docs/img/03-communication.png)

**O que mostra:** três situações em que alguém fica sem resposta:
- o gateway perde a resposta e o cliente reenvia (2 tentativas, 1 débito);
- o banco responde tarde demais e o pagamento fica `UNKNOWN` até a repetição;
- `payments` morre no meio do caminho, o pagamento fica `PENDING`, e o resolvedor conclui pela chave.

**Por que importa:** em rede, "não recebi a resposta" não diz se a operação aconteceu. Nos três casos, o sistema nunca presume sucesso ou falha. Ele repete ou pergunta usando a mesma chave, e o dinheiro se move exatamente uma vez (D4, D9, D12).

### 6. Zoom 2 e falhas 7 e 9 — retenção

![Retenção](docs/img/04-holds.png)

**O que mostra:** saldo, retido e livre durante uma reserva; uma reserva que vence sem captura e termina `EXPIRED`; uma captura tardia recusada (422) sem débito.

**Por que importa:** quem guarda o dinheiro reservado é o banco, com prazo dele. Se o aplicativo some, a plataforma não precisa estar viva para o dinheiro voltar ao cliente. Uma captura atrasada não consegue cobrar uma reserva que já não existe (D18).

### 7. Zooms 3 e 4 — ordem e queda do primário

![Replicação](docs/img/05-replication.png)

**O que mostra:**
- o primário `pg4` leva `kill -9`, `pg3` é eleito, e as 20 capturas confirmadas antes estão nele;
- com 2 nós fora a escrita confirma, com 3 fora ela é recusada (503);
- 200 capturas concorrentes, com um relógio 3 h adiantado, terminam com os mesmos 452 lançamentos nos 5 nós, na mesma ordem.

**Por que importa:**
- Escrita confirmada ao cliente não se perde quando o líder morre, porque estava em pelo menos 3 de 5 cópias (D5, D6).
- Sem maioria o sistema prefere recusar a arriscar uma divergência: é o lado C do CAP (D10).
- A ordem vem do log do primário, não do relógio de quem escreve, então réplicas nunca divergem (D7, D16).

### 8. O livro-razão depois da queda

![Cluster depois da queda](docs/img/06-cluster-after.png)

**O que mostra:** outro líder (`pg3`) e a linha do tempo (`TL`) avançada; o antigo primário voltou como réplica e está em dia.

**Por que importa:** a eleição foi automática e o nó que caiu voltou sem intervenção manual, já subordinado ao novo líder. É o que permite à plataforma seguir escrevendo depois de uma falha.

### 9. Falha 10 e conciliação

![Integração e conciliação](docs/img/07-integration.png)

**O que mostra:**
- com o provedor `transfer` fora do ar, o `transfer-backup` assume, e o aviso que chega duas vezes tem um efeito só;
- o disjuntor do adquirente abre depois de 3 falhas;
- a conciliação acha as três divergências plantadas e gera uma compensação para cada uma.

**Por que importa:**
- A queda de um provedor não derruba o meio de pagamento (D14).
- A troca de provedor só acontece quando nada foi feito no primeiro. Por isso não há cobrança dupla.
- Do que escapa a tudo isso, a conciliação é a última defesa: corrige com lançamento novo, sem editar o passado (D9, D12).

### 10. Falha 6, consumidores e idempotência (nível em memória)

![Assíncrono e idempotência](docs/img/08-async-memory.png)

**O que mostra:** os testes do caminho assíncrono e da chave de idempotência passando: caixa de saída, entrega duplicada, publicador que cai depois de publicar, evento fora de ordem, mensagem que sempre falha, antifraude lento, chave reaproveitada e requisições simultâneas.

**Por que importa:** com o evento gravado na mesma transação do lançamento (D12) e consumidores que reconhecem o que já aplicaram (D3), a fila pode entregar de novo, atrasar ou embaralhar, e o resultado continua igual ao livro-razão. Aqui o Kafka é substituído por um barramento em memória com as mesmas garantias de entrega.

### 11. Zoom 6, Fig. 8.21 e trava (nível em memória)

![Regiões, Fig. 8.21 e trava](docs/img/09-regions-memory.png)

**O que mostra:**
- duas regiões e a ponte entre elas, com o link cortado e restaurado;
- o modelo da Fig. 8.21 conferido contra a tabela do livro;
- a trava por conta com dois repasses disputando o mesmo saldo e um detentor que congelou.

**Por que importa:**
- Uma partição entre regiões não para nenhuma delas: o que cruza a fronteira espera numa fila persistente em vez de falhar (D9, D15).
- A Fig. 8.21 explica por que a chave é necessária: sem ela, nenhuma estratégia de reenvio acerta sempre.
- O token da trava impede que um processo que perdeu a vez grave por cima de quem a recebeu depois (D8).

### 12. Zoom 5 — R = S / (1 − U)

![Zoom 5](docs/img/10-load-memory.png)

**O que mostra:** tempo de resposta medido contra a fórmula, num servidor com chegadas aleatórias:

| | Medido | Fórmula |
|---|---|---|
| U = 0,5 | 4,64 ms | 4,00 ms |
| U = 0,9 | 19,77 ms | 20,00 ms |
| 2 réplicas, U = 0,45 cada | 3,68 ms | 3,64 ms |

O tempo de serviço é 2 ms, o do slide (20 ms) dividido por 10 para a execução caber em um minuto e meio; R escala na mesma proporção.

**Por que importa:** o tempo de resposta não cresce em linha reta com a carga. De 50% para 90% de uso, ele quintuplica. Por isso a escala automática mira manter U longe de 1, e dobrar réplicas derruba o tempo de resposta muito mais do que pela metade (D2).

### 13. A bateria sem contêineres

![Bateria](docs/img/11-all.png)

**O que mostra:** 113 testes passando: unitário, memória e integração. Na integração, contra o PostgreSQL com Patroni e o etcd reais.

**Por que importa:** os mesmos contratos passam com os adaptadores em memória e com os reais. Isso mostra que o nível em memória, usado nas imagens 10 e 11, exercita o mesmo comportamento do sistema real.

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
