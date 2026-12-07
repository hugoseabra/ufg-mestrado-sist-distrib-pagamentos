# Fase 1 (brownfield) — completar esqueleto e caminho feliz: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** fechar a Fase 1 sobre o código existente: `test_ride_authorize_and_capture` passa em memória **e** em contêineres, e um ensaio isolado prova o quórum 3 de 5 do Patroni.

**Architecture:** o repositório já tem `paycore`, `paysdk`, `gateway`, `payments`, `ledger` (memória) e `ext_sim` (SQLite), ligados por `tests/memory/harness.py` via ASGI. Este plano mantém nomes e interfaces existentes, torna o armazenamento do livro-razão assíncrono atrás de um protocolo, acrescenta o adaptador PostgreSQL, os pontos de entrada, o compose, o nível `tests/scenarios` e o ensaio do Patroni.

**Tech Stack:** Python 3.13, FastAPI, Pydantic v2, httpx, asyncpg, SQLite, pytest + anyio + pytest-html, ruff, Docker Compose, PostgreSQL 17, Patroni, etcd.

**Spec:** `docs/superpowers/specs/2026-12-07-sistema-de-pagamentos-design.md`

## Global Constraints

- Manter os nomes existentes: `PaymentOrchestrator`, `PaymentsClient`, `InMemoryLedgerStore`, `Bank`, `NewPayment`, `TransitionRequest`, `Posting`, `Entry`, `amount_cents`, `create_pending`, `transition`.
- Dinheiro em centavos inteiros; `entries` só inserção; soma de cada transação zero (serviço e banco).
- Sem `from __future__ import annotations`; docstrings no estilo Google (o lint exige).
- Viagem: saldo 10000, autoriza 4000 com K1 (livre 6000), captura 4000 com K2 (saldo 6000); lançamentos `clearing:bank` débito e `merchant:rides` crédito.
- Idempotência por chave **não** é desta fase (Fase 2).

## Review Focus

1. Captura de pagamento que não está `AUTHORIZED` → recusada **antes** de chamar o banco; banco intacto (Task 2).
2. Livro-razão PostgreSQL reiniciado entre autorizar e capturar → captura funciona (Task 3).
3. `UPDATE`/`DELETE` em `entries` e transação desbalanceada inserida por SQL direto → banco recusa (Task 3).
4. Serviço sobe antes do Postgres estar pronto → healthcheck e `depends_on: service_healthy` evitam a corrida (Task 4).
5. Escrita com 3 de 5 nós fora → não confirma, em vez de confirmar sem quórum (Task 5).

---

### Task 1: Baseline commitado e verde

**Files:** Create `.gitignore` (`.venv/ .idea/ __pycache__/ .pytest_cache/ .ruff_cache/ reports/ *.db .DS_Store`); commit código existente e `README.md`.

- [ ] **Step 1:** `make install && make test && make lint` → todos os testes passam, lint limpo. Se falhar, corrigir antes de seguir.
- [ ] **Step 2:** Commit `chore: import phase 1 in-memory baseline`.

### Task 2: Captura checa o estado antes do banco

**Files:** Modify `services/payments/payments/orchestrator.py` (`capture`), `services/payments/payments/api.py`; Test `tests/memory/test_ride.py`.

**Interfaces:** `capture` chama `assert_transition(payment.state, PaymentState.CAPTURED)` antes de `self._provider.capture`. A API mapeia `InvalidTransitionError` → 409 e `NotFoundError` → 404 (também em `get_payment`).

- [ ] **Step 1: Teste que falha** `test_capture_of_declined_payment_does_not_touch_bank`: conta 3000, autoriza 4000 (DECLINED); capturar via gateway → status 409; `bank.account(CARD).balance_cents == 3000`; `entries() == []`; `assert_safety`.
- [ ] **Step 2:** Run `make test-memory` → FAIL (500/404 do banco).
- [ ] **Step 3:** Implementar.
- [ ] **Step 4:** Run → PASS. Commit `fix(payments): check state before calling the bank on capture`.

### Task 3: Livro-razão assíncrono e adaptador PostgreSQL

**Files:**
- Create `services/ledger/ledger/ports.py` (protocolo `LedgerStore`), `services/ledger/ledger/postgres.py`, `services/ledger/ledger/migrations/001_init.sql`.
- Modify `services/ledger/ledger/store.py` (métodos `async`), `services/ledger/ledger/api.py` (`await`), `tests/memory/harness.py` e `invariants.py` (`await`), `pyproject.toml` (+`asyncpg`), `Makefile` (`pg-up`, `pg-down`, `test-postgres`).
- Test `tests/integration/test_ledger_store.py` (parametrizado: memória e postgres; postgres marcado `postgres`, pulado sem `LEDGER_DSN`).

**Interfaces:**
- `class LedgerStore(Protocol)`: `async create_pending(payment: NewPayment) -> PaymentView`; `async get_payment(payment_id: str) -> PaymentView`; `async transition(payment_id, target, idempotency_key, provider_reference, postings) -> PaymentView`; `async entries() -> list[Entry]`; `async transactions_by_key() -> dict[str, str]`; `async payments() -> list[PaymentView]`.
- `class PostgresLedgerStore`: `@classmethod async connect(dsn: str) -> Self` (pool asyncpg + aplica migrações); `async close() -> None`.
- `001_init.sql`: `payments(payment_id PK, state, merchant_id, card_token, amount_cents bigint, currency, provider_reference)`, `idempotency_keys(key PK, transaction_id)`, `entries(seq bigserial PK, transaction_id, account_id, direction CHECK IN ('debit','credit'), amount_cents bigint CHECK >0)`, `outbox(seq bigserial PK, event jsonb, published bool default false)`. Gatilho `BEFORE UPDATE OR DELETE ON entries` levanta exceção; constraint trigger `DEFERRABLE INITIALLY DEFERRED AFTER INSERT ON entries` confere soma zero por `transaction_id`. `transition` faz `SELECT ... FOR UPDATE` no pagamento, `assert_transition`, insere entries e chave e atualiza estado numa transação.

- [ ] **Step 1: Testes que falham** (rodam nas duas implementações): `test_pending_then_authorized`; `test_invalid_transition_leaves_ledger_unchanged`; `test_unbalanced_postings_rejected_nothing_written`; `test_captured_posts_two_entries_in_order`. Só postgres: `test_update_entries_refused`, `test_unbalanced_sql_insert_refused_at_commit`, `test_state_survives_reconnect`.
- [ ] **Step 2:** Run `make test && make pg-up && make test-postgres` → FAIL.
- [ ] **Step 3:** Implementar; ajustar harness/invariantes para `await`.
- [ ] **Step 4:** Run → PASS; `make lint` limpo. Commit `feat(ledger): async store protocol and postgres adapter`.

### Task 4: Pontos de entrada, compose e `tests/scenarios`

**Files:**
- Create `services/<svc>/<svc>/main.py` com `app: FastAPI` montado de variáveis de ambiente (`LEDGER_DSN`, `LEDGER_URL`, `BANK_URL`, `PAYMENTS_URL`, `API_KEYS`, `BANK_DB`) e `GET /health` em cada app; ext_sim ganha rotas de teste `POST /bank/accounts {card_number, balance_cents}` e `GET /bank/accounts/{card_number}` (perfil simulação).
- Create `Dockerfile` (uma imagem; `ARG/ENV SERVICE`; `uvicorn ${SERVICE}.main:app`), `infra/compose/docker-compose.yml` (`ledger-db` postgres:17, `ledger`, `ext-sim`, `payments` ×2, `gateway` porta 8080; healthchecks; `depends_on: service_healthy`).
- Create `tests/scenarios/{conftest,invariants,test_ride}.py`; Makefile `up`, `down`, `test-scenarios`, `stats`.

**Interfaces:** fixture `stack` (sessão) sobe `docker compose up -d --wait` se o gateway não responder; `invariants.check_all(dsn, bank_url)` com as mesmas 4 verificações de `tests/memory/invariants.py`, lendo Postgres e ext_sim.

- [ ] **Step 1:** Escrever `tests/scenarios/test_ride.py::test_ride_authorize_and_capture` com as asserções do teste de memória (cartão único por execução), docstring "Slide 6"; 3 réplicas e notificação ficam como `TODO(Fase 5/4)` no docstring.
- [ ] **Step 2:** Run `make up test-scenarios` → FAIL.
- [ ] **Step 3:** Implementar.
- [ ] **Step 4:** Run → PASS; `make report`; `make stats` e anotar memória em `docs/fase-1-medicoes.md`. Commit `feat: compose stack and containerized ride scenario`.

### Task 5: Ensaio isolado — Patroni 3 de 5

**Files:** Create `infra/rehearsal/docker-compose.patroni.yml` (3 etcd + 5 Patroni/PG17), `infra/rehearsal/patroni.yml`, `tests/rehearsal/test_patroni_quorum.py`, `tests/rehearsal/patroni.py`; Makefile `rehearsal`.

**Interfaces:** `synchronous_mode: quorum`, `synchronous_node_count: 2` (conferir na doc atual do Patroni via Context7). `primary_dsn() -> str` pela API REST (`/primary` 200 só no líder), reaproveitado na Fase 5.

- [ ] **Step 1: Testes** (marcador `rehearsal`): `test_write_confirmed_on_three_nodes`; `test_two_replicas_down_still_writes`; `test_three_down_refuses_commit` (commit não confirma em 5 s); `test_primary_crash_elects_new_leader_without_loss` (100 INSERTs, mata líder, novo líder ≤30 s, 100 presentes).
- [ ] **Step 2:** Run `make rehearsal` → FAIL; implementar; Run → PASS duas vezes; anotar memória. Commit `test(rehearsal): patroni quorum 3 of 5`.

**Pronto quando:** `make test`, `make test-postgres`, `make test-scenarios` e `make rehearsal` passam e `docs/fase-1-medicoes.md` existe.
