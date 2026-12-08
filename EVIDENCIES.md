# Evidências

Este documento mostra o sistema funcionando e conta como os testes são feitos. Cada imagem vem de uma execução real, feita em 7 de dezembro de 2026: a saída do terminal reproduzida como saiu, uma tela do Jaeger ou, na imagem 15, um gráfico das medições. As imagens 17 a 21 vêm de contêineres, na máquina do Hugo.

## Onde as evidências foram geradas

As imagens vêm de dois ambientes.

**Imagens 1 a 16: processos locais**, no ambiente de desenvolvimento, sem Docker. Cada componente rodou como processo, e os que fazem diferença para a demonstração eram reais:

| Componente | Nesta execução |
|---|---|
| Livro-razão | 5 nós PostgreSQL 16 com **Patroni 4.1.5**, quórum fixo de 3 de 5 (`ANY 2 (*)`) |
| Coordenação e travas | **etcd 3.5.17**, 3 membros |
| Serviços | `gateway`, 2 réplicas de `payments`, `ledger`, `integration`, `reconciliation`, `ext_sim`, cada um num processo `uvicorn` |
| Rastreamento | **Jaeger 1.62** recebendo OpenTelemetry de todos os serviços |
| Marcas e contadores | **Valkey 8.1.12**, compilado do código-fonte |
| Corte de rede | `iptables` descartando os pacotes entre os dois lados, com os processos no ar ([infra/local](infra/local/README.md)) |
| Kafka e segunda região | Não disponíveis neste ambiente; essa parte foi exercitada no **nível em memória**, que roda o mesmo código dos serviços no mesmo processo |

**Imagens 17 a 21: contêineres**, no MacBook do Hugo (Apple Silicon, Docker 29.9.3), com `make evidence`: as duas regiões completas, Kafka, Valkey, Jaeger e os dez nós Patroni, 39 contêineres. É aqui que o Kafka e a segunda região rodam de verdade.

Os cenários são os mesmos arquivos nos dois ambientes: só as variáveis de ambiente mudam (ver [docs/como-rodar.md](docs/como-rodar.md#rodar-sem-docker-processos-locais)).

## Como os testes são feitos

### A ideia

Cada afirmação dos slides vira um teste que **quebra alguma coisa de propósito** e confere que o sistema se comporta como o slide diz. Ninguém precisa acreditar no desenho: o teste derruba o primário, perde a resposta, adianta o relógio, tira o provedor do ar, e mostra o resultado.

### Quatro níveis, o mesmo código

1. **Unitário** (`tests/unit`): regras locais isoladas, como a máquina de estados, a partida dobrada e o banco simulado.
2. **Memória** (`tests/memory`): todos os serviços sobem no mesmo processo. As chamadas HTTP passam por transporte ASGI, sem rede, e o barramento, as travas e os contadores usam adaptadores em memória. É a lógica distribuída inteira, sem Docker. Também é a reserva se o Docker falhar na sala.
3. **Integração** (`tests/integration`): os mesmos contratos, rodados contra o adaptador em memória **e** contra o real (PostgreSQL, etcd, Valkey). Se os dois passam no mesmo teste, o adaptador real cumpre o contrato.
4. **Cenários** (`tests/scenarios`): a estrutura completa no ar. O teste é só mais um cliente: usa o SDK, como o aplicativo de mobilidade usaria.

### Como as falhas são injetadas

| Falha | Mecanismo |
|---|---|
| Processo cai no meio da jornada | **Ponto de parada** armado por rota interna (`/internal/faults`). No passo exato, por exemplo entre a aprovação do banco e a gravação no livro-razão, o processo morre (`os._exit`) |
| Resposta que se perde | O gateway executa o pedido e devolve 504 (`gateway.drop_reply`) |
| Banco lento, mudo ou que perde a resposta | Controles do simulador (`/control/faults`): `delay`, `drop`, `lose_reply` |
| Nó do livro-razão cai ou é isolado | `kill -9`, `stop` ou desligamento da rede do nó, por um comando configurável (Docker ou processo local) |
| Rede cortada em dois lados | `iptables` descarta os pacotes entre dois grupos de nós; nenhum processo para (só nos processos locais) |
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

### 9. CAP — a rede cortada em dois

![Partição de rede em dois lados](docs/img/14-partition.png)

**O que mostra:** a rede é cortada com o primário `pg4` e uma réplica de um lado, e três réplicas, o etcd e os serviços do outro. Nenhum processo é parado. O teste narra o que cada lado faz:
- **lado menor:** sem alcançar o etcd, `pg4` deixa de ser primário em 8 s e recusa escrita; `pg1` ainda responde leitura, com dado antigo;
- **lado maior:** `pg5` é eleito em 21 s e confirma 3 capturas durante a partição;
- **depois da cura:** `pg4` volta como réplica em 12 s, e o `patronictl list` mostra os 5 nós na mesma linha do tempo, com `Lag` 0 e as 8 capturas.

**Por que importa:**
- É o teorema CAP acontecendo: com a rede partida, só o lado com maioria aceita escrita. O outro lado prefere ficar indisponível para escrita a criar uma segunda versão do livro-razão (D5, D10).
- O antigo primário não depende de ninguém avisá-lo. Ele mesmo se rebaixa quando perde o etcd, e por isso nunca há dois primários aceitando escrita.
- Parar um processo e cortar a rede são falhas diferentes, e este teste achou um defeito que os outros não achavam. Um nó parado recusa a conexão na hora; um nó isolado não responde nada. O `ledger` procurava o primário percorrendo a lista de nós em ordem, com um prazo único, e ficava preso no nó isolado sem chegar ao primário novo. Agora ele pergunta a todos os nós ao mesmo tempo (`connect_to_primary`), e a troca custa o tempo de uma conexão.

### 10. Falha 10 e conciliação

![Integração e conciliação](docs/img/07-integration.png)

**O que mostra:**
- com o provedor `transfer` fora do ar, o `transfer-backup` assume, e o aviso que chega duas vezes tem um efeito só;
- o disjuntor do adquirente abre depois de 3 falhas;
- a conciliação acha as três divergências plantadas e gera uma compensação para cada uma.

**Por que importa:**
- A queda de um provedor não derruba o meio de pagamento (D14).
- A troca de provedor só acontece quando nada foi feito no primeiro. Por isso não há cobrança dupla.
- Do que escapa a tudo isso, a conciliação é a última defesa: corrige com lançamento novo, sem editar o passado (D9, D12).

### 11. Falha 6, consumidores e idempotência (nível em memória)

![Assíncrono e idempotência](docs/img/08-async-memory.png)

**O que mostra:** os testes do caminho assíncrono e da chave de idempotência passando: caixa de saída, entrega duplicada, publicador que cai depois de publicar, evento fora de ordem, mensagem que sempre falha, antifraude lento, chave reaproveitada e requisições simultâneas.

**Por que importa:** com o evento gravado na mesma transação do lançamento (D12) e consumidores que reconhecem o que já aplicaram (D3), a fila pode entregar de novo, atrasar ou embaralhar, e o resultado continua igual ao livro-razão. Aqui o Kafka é substituído por um barramento em memória com as mesmas garantias de entrega.

### 12. Marcas e contadores no Valkey real

![Valkey real](docs/img/15-valkey.png)

**O que mostra:**
- o contrato de marcas e contadores passando contra o adaptador em memória e contra um **Valkey 8.1.12** real: marcar uma vez só, 50 marcações simultâneas com um único vencedor, contador com prazo, e eventos entregues três vezes aplicados uma vez;
- um consumidor que reinicia, com conexão nova, e ainda pula o que já tinha aplicado;
- o serviço `integration` recebendo o mesmo aviso do provedor duas vezes e aplicando uma; a marca desse aviso (`notice:...`) aparece no Valkey.

**Por que importa:** o consumidor idempotente depende de um detalhe: a marca de "já apliquei" precisa valer para todas as réplicas e sobreviver a um reinício, e duas réplicas que marcam ao mesmo tempo não podem ganhar as duas. Um dicionário em memória não prova nada disso. Aqui é o `SET NX` do Valkey real que decide (D3, D11). O que ainda falta para este caminho é o Kafka no lugar do barramento em memória.

### 13. Zoom 6, Fig. 8.21 e trava (nível em memória)

![Regiões, Fig. 8.21 e trava](docs/img/09-regions-memory.png)

**O que mostra:**
- duas regiões e a ponte entre elas, com o link cortado e restaurado;
- o modelo da Fig. 8.21 conferido contra a tabela do livro;
- a trava por conta com dois repasses disputando o mesmo saldo e um detentor que congelou.

**Por que importa:**
- Uma partição entre regiões não para nenhuma delas: o que cruza a fronteira espera numa fila persistente em vez de falhar (D9, D15).
- A Fig. 8.21 explica por que a chave é necessária: sem ela, nenhuma estratégia de reenvio acerta sempre.
- O token da trava impede que um processo que perdeu a vez grave por cima de quem a recebeu depois (D8).

### 14. Zoom 5 — R = S / (1 − U)

![Zoom 5](docs/img/10-load-memory.png)

**O que mostra:** tempo de resposta medido contra a fórmula, num servidor com chegadas aleatórias:

| | Medido | Fórmula |
|---|---|---|
| U = 0,5 | 4,64 ms | 4,00 ms |
| U = 0,9 | 19,77 ms | 20,00 ms |
| 2 réplicas, U = 0,45 cada | 3,68 ms | 3,64 ms |

O tempo de serviço é 2 ms, o do slide (20 ms) dividido por 10 para a execução caber em um minuto e meio; R escala na mesma proporção.

**Por que importa:** o tempo de resposta não cresce em linha reta com a carga. De 50% para 90% de uso, ele quintuplica. Por isso a escala automática mira manter U longe de 1, e dobrar réplicas derruba o tempo de resposta muito mais do que pela metade (D2).

### 15. Zoom 5 pelo gateway — a curva inteira

![Zoom 5 pelo gateway](docs/img/16-zoom5-gateway.png)

**O que mostra:** o tempo de resposta médio medido por HTTP real, do cliente ao `gateway` e ao `payments`, em cinco níveis de uso, com S = 20 ms:

| U | Requisições | R medido | S / (1 − U) | Com o caminho HTTP | Faixa esperada (95%) |
|---|---|---|---|---|---|
| 0,3 | 1285 | 35,9 ms | 28,6 ms | 34,5 ms | 32 a 37 ms |
| 0,5 | 1800 | 47,5 ms | 40,0 ms | 45,9 ms | 41 a 52 ms |
| 0,7 | 2999 | 62,7 ms | 66,7 ms | 72,6 ms | 61 a 89 ms |
| 0,8 | 4500 | 120,0 ms | 100,0 ms | 105,9 ms | 86 a 138 ms |
| 0,9 | 9000 | 167,5 ms | 200,0 ms | 205,9 ms | 149 a 300 ms |

- A linha tracejada é a fórmula pura. A linha cheia soma 5,9 ms, o custo fixo do caminho HTTP, medido antes com quase nenhuma carga (U = 0,05), quando não há fila.
- As barras cinza vêm de uma simulação da mesma fila com o mesmo número de requisições: mostram onde a média cai em 95% das execuções.
- Os cinco pontos medidos caem dentro da faixa.

**Por que importa:**
- A fórmula vale no sistema de verdade, e não só no modelo em memória da imagem anterior: a curva medida dobra para cima do mesmo jeito conforme U se aproxima de 1 (D2).
- A diferença para a fórmula pura tem causa conhecida. O caminho HTTP custa um valor fixo, que não entra na fila e por isso se soma a R sem ser multiplicado por 1 / (1 − U).
- Perto da saturação, uma medição sozinha oscila muito. Em U = 0,9, a média de 9 mil requisições pode cair de 149 a 300 ms. Um alarme de latência nessa região precisa de janelas longas.

### 16. A bateria sem contêineres

![Bateria](docs/img/11-all.png)

**O que mostra:** 125 testes passando: unitário, memória e integração. Na integração, contra o PostgreSQL com Patroni, o etcd e o Valkey reais.

**Por que importa:** os mesmos contratos passam com os adaptadores em memória e com os reais. Isso mostra que o nível em memória, usado nas imagens 11 e 13, exercita o mesmo comportamento do sistema real.

---

## Em contêineres: a plataforma inteira

As imagens a seguir saíram de `make evidence`, que sobe as duas regiões e roda cada arquivo de cenário uma vez, gravando a saída do terminal. Os testes são os mesmos dos processos locais; o que muda é que agora Kafka, Valkey e a segunda região estão no ar.

### 17. As duas regiões no ar

![39 contêineres](docs/img/17-containers.png)

**O que mostra:** os 39 contêineres das duas regiões em pé e saudáveis: 10 nós Patroni (5 por região), 8 membros etcd, Kafka, Valkey, o banco de visões, Jaeger, os serviços de cada região e a ponte entre elas.

**Por que importa:** é a arquitetura do desenho inteira numa máquina só, e a prova de que ela cabe: somando o `docker stats` da mesma rodada, o conjunto usa cerca de 2,7 GiB, dos quais o Kafka sozinho é 0,4 GiB ([medições](docs/fase-1-medicoes.md)).

### 18. Falha 6 com Kafka e Valkey de verdade

![Assíncrono em contêineres](docs/img/18-async-containers.png)

**O que mostra:**
- a corrida capturada vira evento na caixa de saída, passa pelo Kafka e chega ao lojista como dois avisos;
- os mesmos eventos são publicados de novo no Kafka, e o consumidor pula todos pela marca no Valkey: o lojista continua com 2 avisos;
- o extrato, montado só a partir dos eventos, chega aos 40,00 do livro-razão, com atraso de 0 evento;
- com o antifraude lento, vale a política de falha: valor pequeno passa, valor alto é recusado.

**Por que importa:** é o mesmo comportamento da imagem 11, agora com o broker real no meio. O Kafka entrega pelo menos uma vez, não exatamente uma vez; quem garante o "uma vez só" é o consumidor, com a marca que sobrevive a ele (D3, D12). E o extrato é dado derivado: pode atrasar, mas chega ao mesmo número do livro-razão (D11).

### 19. Zoom 6 com duas regiões de verdade

![Regiões em contêineres](docs/img/19-regions-containers.png)

**O que mostra:**
- com o enlace entre as regiões cortado, uma transferência de a para b é aceita em a e fica na fila; cada região continua atendendo as próprias contas; o destino em b fica com saldo 0;
- com o enlace de volta, a transferência chega a b uma única vez;
- um cliente que chama o gateway de a para pagar um lojista de b tem o pagamento feito e lançado em b.

**Por que importa:** é a imagem 13 com a ponte, o Kafka e dois livros-razão separados. Uma partição entre regiões não para nenhuma delas: o que cruza a fronteira espera numa fila persistente (D9, D15). O dinheiro mora na região da conta, não na do cliente. Esta rodada achou um defeito que o nível em memória não cobria: a captura, que só carrega o id do pagamento, ia para a região errada e recebia 404. Agora o gateway pergunta às outras regiões quando a sua não conhece o pagamento.

### 20. CAP em contêineres: a leitura derivada continua

![CAP em contêineres](docs/img/20-cap-containers.png)

**O que mostra:** três réplicas isoladas da rede com `docker network disconnect`; o primário fica com uma réplica, sem quórum, e a escrita é recusada (503). O extrato e os avisos, que vêm do Kafka e das visões, continuam respondendo.

**Por que importa:** completa a imagem 9. O livro-razão escolhe consistência e para de escrever; o resto da plataforma escolhe disponibilidade e continua lendo o que já sabe. As duas escolhas convivem porque o que é derivado pode ficar velho por um tempo, e o livro-razão não pode (D10, D11).

### 21. A bateria de cenários em contêineres

![Bateria em contêineres](docs/img/21-all-containers.png)

**O que mostra:** os 21 cenários na mesma rodada: 20 passam e 1 é pulado. O pulado é o corte em dois lados, que só existe nos processos locais (imagem 9). A conferência que roda ao fim de cada cenário (débitos = créditos, os 5 nós concordam, o banco fecha a conta) passou em todos.

**Por que importa:** cada slide tem um cenário, e todos passam juntos na plataforma completa. A rodada também mostrou o que só a plataforma completa mostra. Quatro testes que passavam nos processos locais falharam em contêineres, e cada falha era do teste, não do sistema: o antifraude recusando um cartão usado 20 vezes, uma réplica de `payments` reiniciando depois de uma queda provocada, e uma réplica reconectada que demorava 60 s para perceber a conexão de replicação morta. Este último virou configuração: `wal_receiver_timeout` de 5 s.

---

## O que estas evidências não cobrem

- **O corte em dois lados em contêineres**: a imagem 9 vem dos processos locais. O `docker network disconnect` isola um contêiner por vez, e o cenário de contêiner (imagem 20) usa esse corte.
- **Zoom 5 pelos contêineres**: a curva da imagem 15 foi medida nos processos locais. A rodada em contêineres com uma e duas réplicas está em `LOAD=1 make evidence` e ainda não foi capturada.

## Como reproduzir

```bash
make install
make battery              # tudo em contêineres, 3 rodadas, relatórios HTML em reports/
make evidence             # tudo em contêineres, 1 rodada, saída narrada em reports/evidence/
make test-load            # Zoom 5 em memória
```

As capturas dos processos locais (Linux, root, sem Docker) saem assim; os detalhes estão em [infra/local/README.md](infra/local/README.md):

```bash
make local-up test-local                                   # inclui o corte de rede em dois lados
PYTHONPATH=libs/core .venv/bin/python scripts/zoom5_curve.py   # mede a curva do Zoom 5
python3 scripts/zoom5_chart.py reports/zoom5.json docs/img/16-zoom5-gateway.png   # as medições desta imagem: docs/zoom5-gateway.json
.venv/bin/python scripts/render_capture.py saida.txt imagem.png --title "título"
```

Os cenários com `-s` imprimem a narração; o Jaeger fica em <http://localhost:16686>.
