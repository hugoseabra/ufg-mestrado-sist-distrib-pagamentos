# Fase 8 — Ensaio: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** a bateria completa roda três vezes seguidas sem falha intermitente, com um comando só e relatório HTML.

## Decisões
- **Um comando**: `make battery` sobe as duas regiões e chama `scripts/battery.sh`, que roda os níveis sem contêineres uma vez e os cenários de contêineres três vezes, com um relatório HTML por rodada em `reports/battery-<data>/`. Qualquer falha em qualquer rodada faz o comando falhar.
- **Invariantes depois de todo cenário**: fixture automática em `tests/scenarios/conftest.py` confere débitos = créditos, uma transação por chave, a aritmética do banco simulado e que os 5 nós do livro-razão têm os mesmos lançamentos na mesma ordem.
- **Narração**: a fixture `say` imprime os passos do cenário no terminal (`-s`) e eles aparecem no relatório HTML.
- **Rastreamento**: OpenTelemetry em todos os serviços (FastAPI e httpx), exportando para o Jaeger por OTLP/HTTP; a chave de idempotência vai como atributo do span, para achar o rastro de um pagamento. Ligado só quando `OTEL_EXPORTER_OTLP_ENDPOINT` está definido.
- **Cenários de carga** (`load`) fora da bateria padrão: levam minutos e têm variância natural perto da saturação.

## Situação da validação
- Sem Docker (ambiente de desenvolvimento): unitário, memória e integração passam; os cenários que não dependem de Kafka foram rodados três vezes seguidas contra processos locais com PostgreSQL, Patroni (5 nós) e etcd (3 membros) reais, sem falha. O ensaio do Patroni passou duas vezes.
- Com Docker (máquina do Hugo): `make battery` ainda precisa ser rodado. É a primeira execução dos cenários que dependem de Kafka, Valkey e da segunda região em contêineres.
