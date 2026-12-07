# Fase 7 — Regiões e carga: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** passam Zoom 5 (`test_response_time_follows_the_formula`, réplicas dobradas derrubam U) e Zoom 6 (`test_partition_between_regions`, falha 11), mais o roteamento pela região da conta.

**Architecture:** a segunda região roda o mesmo código com livro-razão próprio (cinco nós Patroni), banco próprio e `payments`/`gateway` próprios, numa rede separada (`region_b`). Uma transferência para outra região é, na origem, uma transação local que debita o remetente para a conta em trânsito e grava o evento na caixa de saída (D12). O `publisher` publica no tópico `interregion.transfers`; o `region_bridge` entrega à outra região com a mesma chave. Se a outra região recusa, o remetente é compensado (D9). Sob partição, a mensagem não é consumida: espera na fila e segue quando a rede volta (D15). O `gateway` manda cada pagamento para a região do lojista (`b-...` vive na região b).

## Decisões
- **Caixa de saída genérica**: cada linha tem tópico, chave e conteúdo; os eventos de pagamento e os de transferência entre regiões saem pelo mesmo caminho (migração `006_outbox_topics.sql`).
- **Esperar em vez de mandar para nova tentativa**: com a outra região inacessível, o consumidor para o lote e volta a ler a mesma mensagem (`RetryLaterError` + `rewind`), sem gastar tentativas nem cair em mensagens mortas.
- **Recusa na outra região** (conta fechada: prefixo `closed-` no simulador): estorno na origem, com chave própria.
- **Zoom 5** com um servidor M/M/1 por réplica (`/internal/work`, `SERVICE_TIME_S`, padrão 20 ms) e gerador de carga com chegadas de Poisson (`paycore.load`). O servidor agenda cada atendimento na própria linha do tempo, então o atraso do laço de eventos não se soma ao serviço do próximo. Em memória o tempo é dividido por 10 (2 ms) para caber em um minuto; perto da saturação (U = 0,9) a média converge devagar e precisa de muitas requisições.
- Testes de carga marcados `load`, fora da bateria padrão (`make test-load`).

## Tarefas (feitas)
1. Caixa de saída por tópico; consumidor com espera e retorno.
2. `payments`: enviar, receber e compensar transferência entre regiões; `region_bridge`.
3. `gateway`: roteamento pela região da conta; rota `/work`.
4. `paycore.load`: servidor M/M/1 e gerador de carga.
5. Compose da segunda região (`docker-compose.region-b.yml`, perfil `region-b`; `make up-regions`).
6. Testes em memória (`test_regions.py`, `test_load.py`) e em contêineres (`test_regions_containers.py`).
