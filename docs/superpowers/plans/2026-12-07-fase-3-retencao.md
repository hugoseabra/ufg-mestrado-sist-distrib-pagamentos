# Fase 3 — Retenção: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** passam Zoom 2 (`test_hold_reserves_without_debiting`, `test_hold_expires_when_app_dies`) e as falhas 7, 8 e 9, mais as bordas de retenção (captura maior que a retenção, captura parcial 40/32/8, reembolso maior que o capturado).

**Architecture:** o banco simulado é dono da retenção (D18): cada retenção tem validade (`BANK_HOLD_TTL_S`), e o banco tem relógio próprio que o teste adianta (`/control/clock`). O livro-razão espelha a validade declarada pelo banco e os valores capturado e reembolsado. O resolvedor também pergunta ao banco pelas retenções de pagamentos `AUTHORIZED`: retenção vencida encerra o pagamento em `EXPIRED`.

## Decisões
- Espelho da retenção em colunas de `payments` (`hold_expires_at`, `captured_cents`, `refunded_cents`), não em tabela `holds` separada: um pagamento tem uma retenção só.
- Captura menor que a retenção: o banco debita o capturado e libera o resto na mesma operação.
- Captura depois da validade: o banco recusa (`hold_expired`), o pagamento vai para `EXPIRED` e a API devolve 422; o cliente faz uma cobrança nova com chaves novas.
- Reembolso: um só por pagamento (`CAPTURED → REFUNDED`), de até o valor capturado, com o lançamento inverso.
- A validade é informação do banco; a ordem dos fatos continua vindo do livro-razão (D7).

## Tarefas (feitas)
1. Banco: validade, relógio ajustável, liberar, captura parcial, reembolso, status da retenção; testes unitários.
2. Portas e contratos: `release`, `refund`, `hold_status`; `PaymentView` com valores; migração `003_holds.sql`.
3. Orquestrador e API: `/release`, `/refund`, expiração na captura tardia, verificação de retenções no resolvedor.
4. Testes em memória (`tests/memory/test_holds.py`) e em contêineres (`tests/scenarios/test_holds_containers.py`).
