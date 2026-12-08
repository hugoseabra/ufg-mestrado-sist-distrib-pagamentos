# Sistema de pagamentos distribuído

Implementação do trabalho final da disciplina de Sistemas Distribuídos (mestrado, UFG, 2026/2). O sistema acompanha o pagamento de uma viagem em um aplicativo de mobilidade urbana: autoriza 40 no pedido e captura 40 no fim. Cada afirmação dos slides vira um cenário que roda contra a estrutura inteira no ar, com falhas injetadas de propósito.

Os conceitos seguem o livro *Distributed Systems*, 4ª ed., de van Steen e Tanenbaum. O código é todo em inglês; a documentação, em português.

![Uma captura de pagamento atravessando gateway, payments, ledger, integration e o banco simulado, vista no Jaeger](docs/img/12-jaeger-trace.png)

*Uma captura real, vista no Jaeger: o pedido entra pelo `gateway`, o `payments` confere o estado no `ledger`, chama o banco pela `integration` e só então grava o lançamento. São 31 spans em 5 serviços e 31 ms. Mais capturas em [EVIDENCIES.md](EVIDENCIES.md).*

As três perguntas da capa viram invariantes conferidos depois de cada cenário: **foi pago** (todo pagamento chega a um estado final), **uma vez só** (nenhuma chave de idempotência tem dois efeitos; débitos = créditos) e **todos concordam** (as cinco réplicas do livro-razão têm os mesmos lançamentos, na mesma ordem).

> **Evidências:** capturas de execuções reais (viagem, queda do primário, quórum, rede cortada em dois lados, respostas perdidas, retenção, conciliação, Valkey real, rastro no Jaeger, curva de R medida pelo gateway, e a plataforma inteira em contêineres com Kafka e duas regiões) e a história de como os testes são feitos estão em [EVIDENCIES.md](EVIDENCIES.md).

## Situação

As oito fases do plano estão implementadas.

| Fase | O que entrega | Cenários |
|---|---|---|
| 1. Esqueleto e caminho feliz | Contratos, máquina de estados, gateway, pagamento, livro-razão em PostgreSQL imutável, banco simulado | Viagem (slide 6) |
| 2. Idempotência e falhas de comunicação | Registro de idempotência, `UNKNOWN`, resolvedor de pendências, pontos de parada | Zoom 1, Fig. 8.21, falhas 2 e 3 |
| 3. Retenção | Validade, liberação, captura parcial, reembolso, expiração | Zoom 2, falhas 7, 8 e 9 |
| 4. Assíncrono | Caixa de saída, Kafka, notificações, visões, análise de fraude, antifraude | Falha 6 e bordas dos consumidores |
| 5. Replicação e coordenação | Livro-razão em 5 nós Patroni com quórum 3 de 5, trava por conta com versão (etcd), repasses | CAP, Zooms 3 e 4 |
| 6. Integração e conciliação | Roteador de provedores com reserva, disjuntor, avisos assinados, conciliação, corte do dia, cotação | Falha 10 e bordas |
| 7. Regiões e carga | Segunda região, ponte com fila persistente, roteamento pela região da conta, fórmula de R | Zooms 5 e 6, falha 11 |
| 8. Ensaio | Bateria completa três vezes com um comando, relatório HTML, rastreamento no Jaeger | — |

## Como rodar

Requisitos: Python 3.13, `make` e Docker (para os níveis com contêineres). Detalhes, portas e solução de problemas em [docs/como-rodar.md](docs/como-rodar.md).

```bash
make install        # ambiente virtual e dependências
make test           # níveis sem contêineres: unitário, memória, integração (sem banco, pula)
make battery        # sobe tudo (duas regiões) e roda a bateria de contêineres 3 vezes, com relatório
make evidence       # sobe tudo e grava a saída narrada de cada cenário em reports/evidence/
```

Por partes:

```bash
make up                     # a plataforma de uma região
make test-scenarios         # cenários em contêineres (narram os passos)
make up-regions             # acrescenta a segunda região e a ponte (Zoom 6)
make test-load              # Zoom 5 em processo (~1 min 30 s)
make test-load-scenarios    # Zoom 5 pelos contêineres (alguns minutos)
make rehearsal              # ensaio isolado do Patroni 3 de 5 (Fase 1)
make down-regions           # derruba tudo e apaga os volumes
```

O rastro de cada pagamento fica no Jaeger: <http://localhost:16686>, busca pela tag `payment.idempotency_key`.

## Três níveis de teste

| Nível | O que roda | Para quê |
|---|---|---|
| `tests/unit` | Classes isoladas | Regras locais: máquina de estados, partida dobrada, banco simulado |
| `tests/memory` | Todos os serviços no mesmo processo, adaptadores em memória | A lógica distribuída sem Docker; é a reserva se o Docker falhar na sala |
| `tests/integration` | Adaptadores reais (PostgreSQL, etcd) | Os mesmos contratos em memória e no banco |
| `tests/scenarios` | A estrutura completa em contêineres | O que depende de processos reais: eleição, partição, queda no meio da jornada |
| `tests/rehearsal` | 5 PostgreSQL com Patroni, isolados | O quórum 3 de 5 antes de o livro-razão ir para ele |

## O que cada cenário demonstra

| Slide ou falha | Cenário | O que confere |
|---|---|---|
| Viagem (slide 6) | `test_ride_authorize_and_capture` | Autoriza 40 com K1: saldo 100, livre 60. Captura 40 com K2: saldo 60. Lançamento em ≥ 3 de 5 nós; notificação chega (`test_ride_notification_arrives`) |
| CAP | `test_partition_minority_refuses_writes` | O lado com primário e 1 réplica recusa escrita; extrato e notificações continuam respondendo (falha 5) |
| Zoom 1 | `test_lost_reply_does_not_debit_twice` | Resposta perdida; reenvio com a mesma chave devolve o resultado guardado; um débito só (falhas 1 e 8) |
| Fig. 8.21 | `test_fig_8_21_no_strategy_is_always_right` | O modelo reproduz a tabela do livro; com chave, "sempre reenviar" acerta todos os casos |
| Zoom 2 | `test_hold_reserves_without_debiting`, `test_hold_expires_when_app_dies` | Livre = saldo − retenções; retenção vence e o pagamento vai para `EXPIRED` (falha 7) |
| Zoom 3 | `test_without_total_order_replicas_diverge`, `test_primary_order_is_same_on_all_replicas` | 1.111 contra 1.110 sem ordem total; 200 capturas concorrentes na mesma ordem nos 5 nós, com um relógio 3 h adiantado |
| Zoom 4 | `test_primary_crash_loses_no_confirmed_write`, `test_two_replicas_down_still_writes_three_down_refuses` | Novo líder sem perder escrita confirmada; 2 fora escreve, 3 fora recusa |
| Zoom 5 | `test_response_time_follows_the_formula`, `test_doubling_the_replicas_lowers_utilization` | R medido ≈ S/(1−U) em U = 0,5 e 0,9; dobrar réplicas derruba U |
| Zoom 6 | `test_partition_between_regions` | Cada região atende suas contas; a transferência espera na fila e conclui quando a rede volta (falha 11) |
| Falha 2 | `test_crash_after_bank_approval_is_settled_by_resolver` | Queda entre o banco e o livro-razão; o resolvedor conclui pela chave |
| Falha 3 | `test_bank_timeout_goes_unknown_then_retry_settles` | Banco não responde: `UNKNOWN`; repetir ou conciliar conclui |
| Falha 6 | `test_duplicate_notification_is_ignored` | Evento entregue duas vezes; o lojista é avisado uma vez |
| Falha 9 | `test_capture_after_expiry_needs_a_new_charge` | Captura depois da validade é recusada; uma cobrança nova resolve |
| Falha 10 | `test_local_method_provider_down_routes_to_backup` | Provedor do meio local fora do ar; o reserva assume |

Casos de borda (todos com teste): mesma chave com corpo diferente, requisições simultâneas com a mesma chave, captura maior que a retenção, segunda captura com outra chave, reembolso maior que o capturado, dois débitos simultâneos com saldo para um, detentor da trava que congela e volta, aviso duplicado ou antes da resposta, evento fora de ordem no projetor, mensagem que sempre falha, antifraude que estoura o prazo, disjuntor que abre e fecha, cotação vencida, lançamento perto do corte com relógio errado, três divergências plantadas na liquidação, `UPDATE` direto em `entries`, captura parcial 40/32/8.

## Documentos

- Evidências e como os testes são feitos: [EVIDENCIES.md](EVIDENCIES.md)
- Desenho aprovado: [docs/superpowers/specs/2026-12-07-sistema-de-pagamentos-design.md](docs/superpowers/specs/2026-12-07-sistema-de-pagamentos-design.md)
- Plano de cada fase, com as decisões tomadas na execução: [docs/superpowers/plans/](docs/superpowers/plans/)
- Como rodar: [docs/como-rodar.md](docs/como-rodar.md)
- Medições de memória: [docs/fase-1-medicoes.md](docs/fase-1-medicoes.md)
