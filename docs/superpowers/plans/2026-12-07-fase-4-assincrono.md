# Fase 4 — Assíncrono: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** passam a falha 6 (notificação entregue duas vezes é ignorada) e os casos de borda dos consumidores: evento fora de ordem no projetor, mensagem que sempre falha vai para mensagens mortas, antifraude que estoura o prazo aplica a política de falha.

**Architecture:** cada mudança de estado grava um evento na caixa de saída do livro-razão, na mesma transação (D12). O `publisher` lê a caixa de saída em ordem e publica no Kafka com chave igual ao pagamento; só marca como publicado depois da confirmação do broker, então pode repetir mas nunca pula. Os consumidores (`notifications`, `read_views`, `fraud_analytics`) passam pelo consumidor idempotente comum: guardam no Valkey o `event_id` já aplicado, mandam falhas para o tópico de nova tentativa e, depois do limite, para mensagens mortas (D3). O `antifraud` síncrono lê os contadores que a análise aprofundada mantém (D11).

## Decisões
- Ordem de publicação: `WHERE NOT published ORDER BY seq`, em vez de "depois do último seq": um seq menor confirmado mais tarde não é pulado.
- `event_id` determinístico (`<payment_id>:<STATE>`): o mesmo evento republicado tem o mesmo id.
- Marcas de "já aplicado" e contadores no Valkey: dado derivado, perda tolerada (D11).
- Visões: cada pagamento guarda o estado do evento de maior `seq`; evento antigo é ignorado, então a ordem de chegada não muda o resultado final.
- Política de falha do antifraude: sem resposta em `ANTIFRAUD_TIMEOUT_S`, aprova até `ANTIFRAUD_FAIL_OPEN_MAX_CENTS` e recusa acima.
- Alerta de fraude ao atingir o limite de velocidade; o antifraude recusa a partir dele.
- Rastreamento (OpenTelemetry/Jaeger) fica para a Fase 8.

## Tarefas (feitas)
1. Caixa de saída no livro-razão (memória e PostgreSQL), rotas `/outbox/*`.
2. Portas do barramento (memória e Kafka), contadores (memória e Valkey), consumidor idempotente.
3. Serviços `publisher`, `notifications`, `read_views`, `fraud_analytics`, `antifraud`; política de falha no `payments`.
4. Compose com Kafka (KRaft), Valkey, banco das visões e os cinco serviços.
5. Testes em memória (`test_async.py`), integração (`test_views_store.py`) e contêineres (`test_async_containers.py`).
