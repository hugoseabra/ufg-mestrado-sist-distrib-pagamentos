# Fase 6 — Integração e conciliação: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** passa a falha 10 (provedor de meio local fora do ar → provedor reserva) e os casos de borda: disjuntor abre e fecha, aviso duplicado ou antes da resposta tem um efeito só, três divergências plantadas na liquidação são achadas e compensadas, lançamento perto do corte com relógio errado fica do lado decidido pela posição no log, cotação vencida pede nova cotação.

**Architecture:** o `payments` passa a falar só com o serviço `integration` (rotas `/provider/*`), que escolhe o provedor por meio de pagamento com reserva (D14). Cartão: `bank` e `backup` (adquirentes do mesmo banco emissor). Transferência (meio local, confirmação posterior): `transfer` e `transfer-backup`. Avisos chegam assinados (HMAC) em `/webhooks/{provider}`, repetidos são descartados (Valkey) e o resultado vai para `/internal/confirmations` do `payments`. O serviço `reconciliation` fecha o dia no livro-razão (um corte por posição do log, D16), compara as capturas com o relatório de liquidação pela chave e compensa cada divergência com um lançamento novo (D12).

## Decisões
- **Reserva só para "indisponível"**: conexão recusada ou 503 (nada foi feito) passa para o próximo provedor; tempo esgotado nunca troca de provedor, porque o dinheiro pode ter se movido no primeiro.
- **Referência carrega o provedor** (`bank|hold_x`): captura, liberação, reembolso e status voltam ao provedor que tem a retenção.
- **Transferência confirmada depois**: o pagamento fica `UNKNOWN` (resultado em aberto) até o aviso; o aviso que chega antes da resposta resolve o pagamento, e a resposta tardia não o desfaz.
- **Corte do dia**: `day_closes(day, from_seq, to_seq)`; o fechamento trava `entries` em modo `SHARE`, então nenhum lançamento com `seq` menor confirma depois do corte.
- **Compensações**: faltou no provedor → estorna do lojista; valor diferente → lança a diferença; o provedor tem e nós não → conta de suspensão `suspense:reconciliation` para análise humana. Uma compensação por dia e chave (idempotente).
- **Cotação travada** (D17): token assinado com taxa e validade; o `payments` não guarda estado da cotação (D2). Vencida → 409 `quote_expired`.
- Relatórios de conciliação em pasta local (`reports/reconciliation`); na AWS, S3 (só no desenho).

## Tarefas (feitas)
1. Simulador: provedores `bank`/`backup`/`transfer`/`transfer-backup`, provedor fora do ar, avisos assinados, liquidação com divergências plantadas, câmbio.
2. Serviço `integration`: adaptadores, roteador com reserva, disjuntor, receptor de avisos.
3. `payments`: provedor via `integration`, confirmações, cotação.
4. Livro-razão: fechamento do dia e consulta de capturas por intervalo de `seq` (memória e PostgreSQL).
5. Serviço `reconciliation`.
6. Testes em memória, integração e contêineres; rodados também contra processos locais com Patroni e etcd reais.
