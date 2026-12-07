# Fase 2 — Idempotência e falhas de comunicação: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** passam Zoom 1 (`test_lost_reply_does_not_debit_twice`), Fig. 8.21 (`test_fig_8_21_no_strategy_is_always_right`), falha 2 (queda depois de o banco aprovar e antes de gravar) e falha 3 (banco não responde no prazo → `UNKNOWN`), mais os casos de borda da chave.

**Architecture:** a chave de idempotência atravessa tudo: o livro-razão guarda chave + resumo da requisição + pagamento (D4); o banco simulado também é idempotente por chave, então repetir uma chamada externa com a mesma chave nunca duplica efeito. O orquestrador trata "já está no estado-alvo com a mesma chave" como sucesso. Tempo esgotado no banco leva a `UNKNOWN`, nunca a sucesso ou recusa presumidos. Um resolvedor de pendências consulta o banco pela chave. Pontos de parada armáveis por teste derrubam o serviço num passo exato.

**Spec:** `docs/superpowers/specs/2026-12-07-sistema-de-pagamentos-design.md`

## Global Constraints

- Nomes existentes mantidos; `ProviderPort` ganha a chave como primeiro argumento.
- Só se repete chamada que move dinheiro com a mesma chave (D4).
- Controles de falha (`/internal/faults`, `/control/faults`) só existem com `FAULTS_ENABLED=1`.
- Mesma chave com corpo diferente → 409, nada executado.

## Review Focus

1. Duas requisições simultâneas com a mesma chave → uma retenção, um pagamento (Task 2).
2. Captura repetida com a mesma K2 depois de sucesso → resposta guardada, nenhum lançamento novo (Task 2).
3. Segunda captura com outra chave → 409 pelo estado (Task 2).
4. Banco recebe a autorização mas a resposta se perde → `UNKNOWN`; repetir com a mesma chave conclui sem segunda retenção (Task 3).
5. Resolvedor encontra pagamento `PENDING` que o banco nunca recebeu → `DECLINED`, sem retenção (Task 4).

---

### Task 1: Banco simulado idempotente por chave e com falhas programáveis
- `Bank.authorize(key, card_token, amount)`, `Bank.capture(key, hold_id, amount)`, `Bank.lookup(key) -> ProviderResult | None`; tabela `operations(key PK, kind, result)`.
- `ext_sim`: header `Idempotency-Key` obrigatório em `/bank/authorizations` e `/bank/captures`; `GET /bank/operations/{key}`; `POST /control/faults {operation, mode, seconds}` com modos `delay`, `lose_reply` (executa e segura a resposta), `drop` (não executa e segura), `clear`.
- Testes unitários: mesma chave devolve o mesmo `hold_id`; `lookup` de chave desconhecida é `None`.

### Task 2: Registro de idempotência no livro-razão e no orquestrador
- `NewPayment` ganha `request_hash`; `create_pending` devolve o existente para a mesma chave e hash, levanta `IdempotencyConflictError` (409) com hash diferente. PostgreSQL: `INSERT ... ON CONFLICT DO NOTHING` + leitura; migração `002_idempotency.sql` (colunas `request_hash`, `created_at`, `updated_at`; `idempotency_keys.payment_id`).
- `transition` idempotente: alvo já alcançado pela mesma chave → devolve o estado sem lançar; outra chave → `InvalidTransitionError`.
- Orquestrador: autorizar com chave existente em estado final devolve o guardado; em `PENDING`/`UNKNOWN` repete a chamada ao banco com a mesma chave. `payment_id` derivado da chave (`pay_<sha256(key)[:24]>`).
- Testes em memória: mesma chave → um pagamento e uma retenção; corpo diferente → 409; concorrência (2 `asyncio.gather`) → uma retenção; captura repetida → um lançamento; segunda captura com outra chave → 409.

### Task 3: `UNKNOWN`, cliente com repetição e Zoom 1
- Orquestrador: `httpx.TimeoutException`/`TransportError` no banco → `UNKNOWN` (resposta 202).
- `PaymentsClient`: `retries` (padrão 3) com recuo exponencial e variação aleatória, sempre com a mesma chave; repete em erro de transporte e 5xx/504.
- Gateway: ponto de parada `gateway.drop_reply` (executa e devolve 504).
- Testes: `test_lost_reply_does_not_debit_twice` (Zoom 1); `test_bank_timeout_goes_unknown_then_retry_settles` (falha 3).

### Task 4: Resolvedor de pendências e pontos de parada
- `paycore/faults.py`: `Breakpoints` (`arm(name, action)`, `hit(name)`); ação `crash` levanta `SimulatedCrash` em memória e chama `os._exit(1)` em contêiner (`FAULTS_EXIT=1`).
- Orquestrador chama `hit("payments.after_bank_authorize")` entre o banco e o livro-razão.
- `PendingResolver(ledger, provider).run_once(older_than_s) -> list[PaymentView]`; ledger lista `GET /payments?state=PENDING,UNKNOWN&older_than_s=`; `payments` expõe `POST /internal/resolver/run`.
- Testes: falha 2 (queda depois de aprovar → `PENDING` → resolvedor conclui `AUTHORIZED` com a mesma retenção); pendente que o banco nunca viu → `DECLINED`; `UNKNOWN` com banco ainda mudo continua `UNKNOWN`.

### Task 5: Fig. 8.21 e cenários em contêineres
- `tests/memory/fig821.py`: modelo do livro (servidor M→P e P→M; 6 casos de queda; 4 estratégias do cliente).
- `test_fig_8_21_no_strategy_is_always_right`: nenhuma estratégia dá exatamente uma impressão nos 6 casos; com chave, "sempre reenviar" acerta todos.
- `tests/scenarios`: Zoom 1, falha 2 (contêiner cai e o compose reinicia) e falha 3, com `FAULTS_ENABLED=1` no compose.
