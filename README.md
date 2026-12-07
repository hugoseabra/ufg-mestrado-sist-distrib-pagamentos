# Sistema de pagamentos distribuído

Implementação do trabalho final da disciplina de Sistemas Distribuídos (mestrado, UFG). O sistema acompanha o pagamento de uma viagem em um aplicativo de mobilidade urbana: autoriza 40 no pedido e captura 40 no fim.

Os conceitos seguem o livro *Distributed Systems*, 4ª ed., de van Steen e Tanenbaum. Os requisitos vêm do guia *Design a Payment System*, do System Design Handbook.

O código é todo em inglês. A documentação é em português.

## Situação atual

Fases 1 a 7 concluídas no código: caminho feliz, idempotência e falhas de comunicação, retenção, caminho assíncrono, replicação e coordenação, integração e conciliação, e regiões e carga. Os níveis com contêineres rodam na sua máquina.

| Parte | Situação |
|---|---|
| Regras locais (máquina de estados, partida dobrada) | Pronto, com testes |
| Viagem de ponta a ponta em memória | Pronto, com testes |
| Livro-razão em PostgreSQL (lançamentos imutáveis, soma zero conferida pelo banco) | Pronto, com testes (`make pg-up test-postgres`) |
| Estrutura em contêineres (`docker compose`) e viagem em contêineres | Pronto (`make up test-scenarios`) |
| Ensaio isolado: 5 PostgreSQL com Patroni, quórum 3 de 5 | Pronto (`make rehearsal`) |
| Idempotência por chave, `UNKNOWN`, resolvedor de pendências, pontos de parada | Pronto (Zoom 1, Fig. 8.21, falhas 2 e 3) |
| Retenção com validade, liberação, captura parcial, reembolso, expiração | Pronto (Zoom 2, falhas 7, 8 e 9) |
| Caixa de saída, Kafka, notificações, visões, análise de fraude, antifraude | Pronto (falha 6 e bordas dos consumidores) |
| Livro-razão em 5 nós Patroni (quórum 3 de 5), trava por conta com versão no etcd, repasses | Pronto (CAP, Zooms 3 e 4) |
| Integração com provedores (reserva, disjuntor, avisos assinados), conciliação, fechamento do dia, cotação | Pronto (falha 10 e bordas) |
| Segunda região, ponte com fila persistente, roteamento pela região da conta, fórmula R = S/(1−U) | Pronto (Zooms 5 e 6, falha 11) |
| Ensaio final (bateria 3 vezes, relatório, rastreamento) | Fase 8 |

Enquanto a caixa de saída e o Kafka não existem (Fase 4), a captura é síncrona.

## Como rodar

Requisitos: Python 3.13, `make` e Docker (para os níveis com contêineres).

```bash
make install   # cria o ambiente virtual e instala as dependências
make test      # roda todos os testes
make report    # roda os testes e gera reports/tests.html
make lint      # confere formatação, estilo e docstrings
```

`make help` lista todos os comandos.

## O que cada teste demonstra

| Teste | Slide | O que confere |
|---|---|---|
| `test_ride_authorize_and_capture` | 6, a viagem | Autoriza 40 com a chave K1: saldo 100, livre 60. Captura 40 com a chave K2: saldo 60. O livro-razão recebe um débito e um crédito de 40, em sequência |
| `test_authorization_is_declined_when_funds_are_insufficient` | 6 | O banco recusa a reserva; o pagamento termina em `DECLINED` e nada é lançado |
| `test_gateway_refuses_money_movement_without_idempotency_key` | 7, a chave | Pedido que move dinheiro sem chave não passa do gateway |
| `test_lost_reply_does_not_debit_twice` | Zoom 1 | A resposta da captura se perde no gateway; o cliente reenvia com K2 e recebe o resultado guardado; um débito só |
| `test_fig_8_21_no_strategy_is_always_right` | Fig. 8.21 | O modelo reproduz a tabela do livro; sem chave nenhuma estratégia acerta sempre, com chave "sempre reenviar" acerta todos os casos |
| `test_crash_after_bank_approval_is_settled_by_resolver` | Falha 2 | `payments` cai depois de o banco aprovar; o pagamento fica `PENDING` e o resolvedor conclui pela chave, com a mesma retenção |
| `test_bank_timeout_goes_unknown_then_retry_settles` | Falha 3 | O banco reserva mas responde tarde: `UNKNOWN`; repetir com a mesma chave conclui sem segunda retenção |
| `test_gateway_refuses_unknown_api_key` | 5, a arquitetura | Chave de lojista desconhecida não chega ao serviço de pagamento |
| `tests/unit/test_payment_state_machine.py` | 3, *liveness* e *safety* | Só transições válidas; `PENDING` e `UNKNOWN` não são estados finais |
| `tests/unit/test_double_entry.py` | 5, o livro-razão na arquitetura | Transação desbalanceada é recusada inteira; os lançamentos recebem `seq` crescente |

Depois de cada cenário, `tests/memory/invariants.py` confere:

- a soma dos débitos é igual à soma dos créditos;
- nenhuma transação atende a duas chaves;
- no banco simulado, saldo livre = saldo − retenções ativas;
- o pagamento chegou a um estado final.

Os valores são sempre em centavos inteiros: 40 reais aparecem como `4_000`.

## Estrutura

```
libs/core/paycore      contratos, máquina de estados, portas e erros comuns
libs/sdk/paysdk        cliente usado pelo aplicativo: token, chave por operação
services/gateway       ponto único de acesso: autenticação e regra da chave
services/payments      orquestrador, sem estado próprio
services/ledger        livro-razão: lançamentos só por inserção, partida dobrada
services/ext_sim       banco emissor e cofre de tokens simulados (SQLite)
tests/unit             regras locais, sem entrada e saída
tests/memory           os serviços reais no mesmo processo, ligados por HTTP interno
```

Cada serviço depende de portas (`LedgerPort`, `ProviderPort`), e o perfil de execução escolhe o adaptador. No nível `tests/memory` os serviços são as aplicações FastAPI reais; só mudam o transporte (dentro do processo, sem rede) e o armazenamento (memória no lugar do PostgreSQL).

## Níveis de teste

| Nível | O que roda | Situação |
|---|---|---|
| `tests/unit` | Classes isoladas | Disponível |
| `tests/memory` | Todos os serviços em um processo | Disponível |
| `tests/scenarios` | A estrutura completa em contêineres, com falhas injetadas | A fazer |
