# Fase 1 — Esqueleto e caminho feliz: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `test_ride_authorize_and_capture` passa em memória e em contêineres, e um ensaio isolado prova o quórum 3 de 5 do Patroni.

**Architecture:** Monorepo Python com uma biblioteca comum (`paycore`: contratos, máquina de estados, portas), um SDK de cliente (`paysdk`) e quatro serviços FastAPI (`gateway`, `payments`, `ledger`, `ext_sim`). Serviços dependem de portas; o perfil escolhe o adaptador (memória ou real). O mesmo código roda em `tests/memory` (ASGI no mesmo processo) e em `tests/scenarios` (docker compose).

**Tech Stack:** Python 3.13, FastAPI, Pydantic v2, httpx, asyncpg, SQLite (stdlib), pytest + pytest-asyncio + pytest-html, ruff, mypy, uv, Docker Compose, PostgreSQL 17, Patroni, etcd.

**Spec:** `docs/superpowers/specs/2026-12-07-sistema-de-pagamentos-design.md` (detalhe técnico: plano em https://claude.ai/artifact/FywMavq1XkQYqn4T1AbJTh)

## Global Constraints

- Python 3.13; código, nomes de arquivo, chaves de configuração e comandos em inglês; documentos em português.
- Dinheiro sempre em centavos inteiros (`int`), nunca `float`.
- Toda operação que move dinheiro exige cabeçalho `Idempotency-Key`; o gateway recusa sem ele.
- `entries` é só inserção: o banco recusa `UPDATE` e `DELETE`; a soma de cada transação é zero (verificado no serviço e no banco).
- Estados do pagamento: `PENDING, AUTHORIZED, CAPTURED, DECLINED, UNKNOWN, EXPIRED, RELEASED, REFUNDED`.
- Sem `from __future__ import annotations`; auto-referência com `typing.Self`.
- Cenário da viagem: saldo 10000, autoriza 4000 com chave K (livre 6000), captura 4000 com chave K2 (saldo 6000).
- Tudo roda na máquina do Hugo; medir memória do compose no fim da fase.

## Review Focus

1. Mesma `Idempotency-Key` repetida no caminho feliz → mesmo resultado, um lançamento só (teste em Task 5).
2. Captura de pagamento que não está `AUTHORIZED` → recusada com 409, nada gravado (Task 5).
3. Autorização acima do saldo livre → `DECLINED`, nenhuma retenção no banco (Task 4 e Task 5).
4. Valor zero ou negativo → 422 no contrato, antes de qualquer serviço (Task 2).
5. `ledger` reiniciado entre autorizar e capturar (Postgres) → captura ainda funciona, estado lido do banco (Task 8).

---

## File Structure

```
pyproject.toml                 # workspace uv, ruff, mypy, pytest
Makefile                       # install, lint, test-unit, test-memory, up, down, test-scenarios, rehearsal, report
libs/core/paycore/
  money.py                     # Cents = int; validate_cents
  states.py                    # PaymentState, transition()
  errors.py                    # InvalidTransition, IdempotencyConflict, InsufficientFunds, NotFound
  contracts.py                 # Pydantic: requests, responses, Entry, LedgerTransaction
  ports.py                     # LedgerPort, ProviderPort (Protocol)
  http.py                      # make_client(base_url, timeout) com prazo
libs/sdk/paysdk/client.py      # PayClient: tokenize, authorize, capture, get
services/ext_sim/app.py        # banco + cofre de tokens (SQLite)
services/ledger/app.py, memory.py, postgres.py, migrations/001_init.sql
services/payments/app.py, orchestrator.py, provider_http.py, ledger_http.py
services/gateway/app.py
infra/compose/docker-compose.yml
infra/rehearsal/docker-compose.patroni.yml, patroni.yml
tests/unit, tests/memory, tests/scenarios (conftest.py, invariants.py), tests/rehearsal
```

---

### Task 1: Projeto, contratos e máquina de estados

**Files:**
- Create: `pyproject.toml`, `Makefile`, `.gitignore`, `libs/core/paycore/{__init__,money,states,errors,contracts,ports,http}.py`
- Test: `tests/unit/test_states.py`, `tests/unit/test_contracts.py`

**Interfaces:**
- Produces:
  - `class PaymentState(StrEnum)` com os 8 estados.
  - `transition(current: PaymentState, target: PaymentState) -> PaymentState` — levanta `InvalidTransition`. Válidas: PENDING→{AUTHORIZED, DECLINED, UNKNOWN}; UNKNOWN→{AUTHORIZED, DECLINED}; AUTHORIZED→{CAPTURED, RELEASED, EXPIRED}; CAPTURED→{REFUNDED}.
  - `AuthorizeRequest(account_id: str, merchant_id: str, card_token: str, amount: int)` (amount `gt=0`), `CaptureRequest(amount: int)` (`gt=0`), `PaymentView(payment_id: str, state: PaymentState, amount: int, captured: int, account_id: str, merchant_id: str)`.
  - `Entry(account: str, side: Literal["debit","credit"], amount: int)`, `LedgerTransaction(tx_id: str, idempotency_key: str, payment_id: str, entries: list[Entry])` com validador: soma débitos == soma créditos.
  - `class LedgerPort(Protocol)`: `async create_payment(key: str, view: PaymentView) -> PaymentView`; `async set_state(key: str, payment_id: str, state: PaymentState, captured: int = 0) -> PaymentView`; `async post(tx: LedgerTransaction) -> None`; `async get_payment(payment_id: str) -> PaymentView`; `async balance(account: str) -> int`; `async find_by_key(key: str) -> PaymentView | None`.
  - `class ProviderPort(Protocol)`: `async authorize(key: str, card_token: str, amount: int) -> str` (retorna `"approved"|"declined"`); `async capture(key: str, card_token: str, amount: int) -> str`.
  - `make_client(base_url: str, timeout_s: float = 2.0) -> httpx.AsyncClient`.

- [ ] **Step 1:** Criar `pyproject.toml` (uv, Python 3.13, deps listadas no Tech Stack; pytest `asyncio_mode = "auto"`, testpaths por nível) e `Makefile` com alvos `install lint test-unit test-memory up down test-scenarios rehearsal report`. Run: `make install` → sem erro.
- [ ] **Step 2: Testes que falham**
  - `test_valid_path_authorize_then_capture`: `transition(PENDING, AUTHORIZED) == AUTHORIZED`; `transition(AUTHORIZED, CAPTURED) == CAPTURED`.
  - `test_capture_from_pending_is_invalid`: `pytest.raises(InvalidTransition)`.
  - `test_amount_must_be_positive`: `AuthorizeRequest(..., amount=0)` e `amount=-1` levantam `ValidationError`.
  - `test_unbalanced_transaction_rejected`: débito 4000 + crédito 3999 → `ValidationError`.
- [ ] **Step 3:** Run `make test-unit` → FAIL (import).
- [ ] **Step 4:** Implementar os módulos acima.
- [ ] **Step 5:** Run `make test-unit lint` → PASS, lint limpo.
- [ ] **Step 6:** Commit `feat(core): contracts, state machine and ports`.

### Task 2: Livro-razão em memória e API do `ledger`

**Files:**
- Create: `services/ledger/{__init__,memory,app}.py`
- Test: `tests/unit/test_ledger_memory.py`

**Interfaces:**
- Consumes: `LedgerPort`, `LedgerTransaction`, `PaymentView`, erros (Task 1).
- Produces:
  - `class MemoryLedger(LedgerPort)`.
  - `create_app(ledger: LedgerPort) -> FastAPI` com rotas: `POST /payments` (header `Idempotency-Key`, body `PaymentView`) → 201 ou 200 com o guardado; `POST /payments/{id}/state` body `{state, captured}` + header; `POST /transactions` body `LedgerTransaction`; `GET /payments/{id}`; `GET /payments/by-key/{key}`; `GET /accounts/{account}/balance` → `{"balance": int}`.
  - Erros: `InvalidTransition`→409, `IdempotencyConflict`→409, `NotFound`→404.

- [ ] **Step 1: Testes que falham**
  - `test_same_key_returns_stored_payment`: dois `create_payment("K", view)` → mesmo objeto; um pagamento só.
  - `test_same_key_different_amount_conflicts`: segundo com amount diferente → `IdempotencyConflict`.
  - `test_post_is_once_per_key`: dois `post` com mesmo `idempotency_key` → um conjunto de entries; `balance("merchant:m1") == 4000`.
  - `test_set_state_respects_machine`: `set_state` PENDING→CAPTURED → `InvalidTransition`.
- [ ] **Step 2:** Run `pytest tests/unit/test_ledger_memory.py -v` → FAIL.
- [ ] **Step 3:** Implementar `MemoryLedger` (dicts + `asyncio.Lock`) e `create_app`. Saldo = soma créditos − débitos por conta.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(ledger): in-memory ledger and HTTP API`.

### Task 3: Simulador externo — banco e cofre de tokens (`ext_sim`)

**Files:**
- Create: `services/ext_sim/{__init__,bank,app}.py`
- Test: `tests/unit/test_ext_sim_bank.py`

**Interfaces:**
- Produces:
  - `class Bank(db_path: str)`: `open_account(card_token: str, balance: int) -> None`; `hold(key: str, card_token: str, amount: int) -> str` (`"approved"|"declined"`; idempotente por key); `capture(key: str, hold_key: str, amount: int) -> str`; `balance(card_token) -> int`; `free_balance(card_token) -> int` = saldo − retenções ativas.
  - `class Vault`: `tokenize(pan: str) -> str` (token `tok_<uuid>`, determinístico por PAN dentro da execução).
  - `create_app(bank: Bank, vault: Vault) -> FastAPI`: `POST /vault/tokens {pan}`→`{token}`; `POST /bank/accounts {card_token, balance}`; `POST /bank/holds` header key, body `{card_token, amount}`; `POST /bank/captures` header key, body `{hold_key, amount}`; `GET /bank/accounts/{token}` → `{balance, free_balance}`.

- [ ] **Step 1: Testes que falham**
  - `test_hold_reduces_free_not_balance`: conta 10000, `hold("K", t, 4000)` → `balance==10000`, `free_balance==6000`.
  - `test_capture_debits_and_clears_hold`: após captura de 4000 → `balance==6000`, `free_balance==6000`.
  - `test_hold_above_free_is_declined`: `hold` de 10001 → `"declined"`, `free_balance==10000`.
  - `test_hold_same_key_once`: dois `hold("K",...)` → uma retenção.
  - `test_capture_above_hold_declined`: captura 4001 de retenção 4000 → `"declined"`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implementar com `sqlite3` (tabelas `accounts`, `holds`, `ops(key PK, result)`), uma transação por operação.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(ext_sim): simulated bank with holds and token vault`.

### Task 4: Serviço de pagamento (`payments`)

**Files:**
- Create: `services/payments/{__init__,orchestrator,provider_http,ledger_http,app}.py`
- Test: `tests/unit/test_orchestrator.py`

**Interfaces:**
- Consumes: `LedgerPort`, `ProviderPort`, contratos.
- Produces:
  - `class Orchestrator(ledger: LedgerPort, provider: ProviderPort)`: `async authorize(key: str, req: AuthorizeRequest) -> PaymentView`; `async capture(key: str, payment_id: str, req: CaptureRequest) -> PaymentView`; `async get(payment_id: str) -> PaymentView`.
  - Autorizar: `find_by_key(key)` → se existe, devolve; senão `create_payment` PENDING → `provider.authorize(key,...)` → `set_state` AUTHORIZED ou DECLINED.
  - Capturar: lê pagamento; `transition` para CAPTURED (409 se inválido); `provider.capture(key, ..., amount)`; `post` transação `tx_id=key` com débito `customer:{account_id}` e crédito `merchant:{merchant_id}`; `set_state(CAPTURED, captured=amount)`. Captura repetida com mesma key devolve o guardado.
  - `HttpProvider(base_url)` e `HttpLedger(base_url)` implementam as portas sobre as rotas das Tasks 2 e 3 (o `hold_key` da captura é o `Idempotency-Key` da autorização, guardado no `PaymentView` como `payment_id` = key da autorização). *Decisão: `payment_id` = `pay_<K>`, e o provider usa `K` como `hold_key`.*
  - `create_app(orch: Orchestrator) -> FastAPI`: `POST /payments/authorize`, `POST /payments/{id}/capture`, `GET /payments/{id}`; header `Idempotency-Key` obrigatório nos dois POST.

- [ ] **Step 1: Testes que falham** (com `MemoryLedger` e um `FakeProvider` em memória)
  - `test_authorize_then_capture`: estado final `CAPTURED`, `captured==4000`, `balance("merchant:m1")==4000`.
  - `test_declined_by_provider`: FakeProvider recusa → `DECLINED`; capturar depois → `InvalidTransition`.
  - `test_authorize_repeated_key_calls_provider_once`: contador do FakeProvider == 1.
  - `test_capture_repeated_key_posts_once`: duas capturas com K2 → `balance("merchant:m1")==4000`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implementar.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(payments): orchestrator for authorize and capture`.

### Task 5: Gateway, SDK e cenário em memória

**Files:**
- Create: `services/gateway/{__init__,app}.py`, `libs/sdk/paysdk/{__init__,client}.py`
- Create: `tests/memory/conftest.py`, `tests/memory/test_ride.py`, `tests/memory/test_gateway_guards.py`

**Interfaces:**
- Produces:
  - Gateway `create_app(payments_url: str, api_keys: set[str], transport: httpx.AsyncBaseTransport | None = None) -> FastAPI`: exige header `X-Api-Key` (401) e `Idempotency-Key` em POST (400); repassa para `payments`.
  - `PayClient(base_url: str, api_key: str, transport=None)`: `tokenize(pan) -> str` (via URL do vault, parâmetro `vault_url`), `authorize(req, key: str | None = None) -> PaymentView` (gera `uuid4` se `None`), `capture(payment_id, amount, key=None) -> PaymentView`, `get(payment_id)`.
  - `tests/memory/conftest.py`: fixture `stack` que monta os quatro apps no mesmo processo ligados por `httpx.ASGITransport` (sem rede), banco SQLite em `tmp_path`.

- [ ] **Step 1: Testes que falham**
  - `test_ride_authorize_and_capture` (memória): conta 10000; autoriza 4000 com K → `AUTHORIZED`, `free_balance==6000`, `balance==10000`; captura 4000 com K2 → `CAPTURED`, `balance==6000`, ledger `merchant:m1`==4000.
  - `test_ride_retry_same_key_one_effect`: autorizar duas vezes com K → um hold, mesmo `payment_id`.
  - `test_gateway_rejects_missing_idempotency_key` → 400; `test_gateway_rejects_bad_api_key` → 401.
- [ ] **Step 2:** Run `make test-memory` → FAIL.
- [ ] **Step 3:** Implementar gateway, SDK e fixture.
- [ ] **Step 4:** Run `make test-memory` → PASS.
- [ ] **Step 5:** Commit `feat: gateway, sdk and in-memory ride scenario`.

### Task 6: Livro-razão em PostgreSQL

**Files:**
- Create: `services/ledger/postgres.py`, `services/ledger/migrations/001_init.sql`
- Test: `tests/integration/test_ledger_postgres.py` (marcador `postgres`; sobe com `make pg-up`, um `postgres:17` no compose de teste)

**Interfaces:**
- Consumes: `LedgerPort`.
- Produces: `class PostgresLedger(LedgerPort)` com `@classmethod async connect(dsn: str) -> Self`; aplica migrações na subida. Seleção por env `LEDGER_BACKEND=memory|postgres` e `LEDGER_DSN`.
- Esquema (`001_init.sql`): `accounts`, `payments`, `idempotency_keys(key PK, request_hash, response jsonb)`, `entries(seq bigserial, tx_id, account, side, amount bigint CHECK (amount>0))`, `outbox(seq, event jsonb, published bool)` (criada agora, usada na Fase 4). `holds` fica para a Fase 3. Gatilho `BEFORE UPDATE OR DELETE ON entries` levanta exceção; gatilho de restrição `DEFERRABLE INITIALLY DEFERRED` confere soma zero por `tx_id`; `REVOKE UPDATE, DELETE ON entries FROM PUBLIC`.

- [ ] **Step 1: Testes que falham** — rodar os mesmos 4 testes da Task 2 parametrizados sobre `PostgresLedger`, mais:
  - `test_update_entries_refused`: `UPDATE entries SET amount=1` → `asyncpg.RaiseError`.
  - `test_unbalanced_insert_refused_at_commit`: inserir só um débito direto no SQL → erro no commit.
  - `test_state_survives_reconnect`: `create_payment`, fechar pool, `connect` de novo → `get_payment` igual.
- [ ] **Step 2:** Run `make pg-up && pytest -m postgres -v` → FAIL.
- [ ] **Step 3:** Implementar com `asyncpg`; `post` grava entries e chave na mesma transação.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(ledger): postgres adapter with immutable double-entry`.

### Task 7: Compose e cenário em contêineres

**Files:**
- Create: `Dockerfile` (uma imagem, `SERVICE` escolhe o app via `uvicorn services.${SERVICE}.app:main`), `infra/compose/docker-compose.yml`, `infra/compose/.env`
- Create: `tests/scenarios/conftest.py`, `tests/scenarios/invariants.py`, `tests/scenarios/test_ride.py`

**Interfaces:**
- Cada `services/<s>/app.py` expõe `main() -> FastAPI` que lê env e monta adaptadores reais.
- Compose: `ledger-db` (postgres:17), `ledger`, `ext-sim` (volume SQLite), `payments` (2 réplicas), `gateway` (porta 8080), `jaeger` adiado para Fase 4. Healthchecks em `/health` em todos.
- `invariants.py`: `async check_all(ledger_dsn: str, bank_url: str) -> None` com, nesta fase: débitos == créditos; nenhuma chave com mais de uma transação; `free_balance == balance - holds ativos` no banco simulado; todo pagamento em estado final (`CAPTURED|DECLINED|RELEASED|EXPIRED|REFUNDED`) ou `AUTHORIZED` explicitamente esperado pelo cenário.
- Fixture `stack` (sessão): `docker compose up -d --wait` se não estiver no ar; `check_all` após cada teste.

- [ ] **Step 1:** Escrever `tests/scenarios/test_ride.py::test_ride_authorize_and_capture` com as mesmas asserções da Task 5, via `PayClient("http://localhost:8080", ...)`, com docstring "Slide: A viagem de ponta a ponta". As asserções de 3 réplicas e notificação ficam marcadas `TODO(Fase 5/Fase 4)` no docstring, não no código.
- [ ] **Step 2:** Run `make up test-scenarios` → FAIL (sem imagem).
- [ ] **Step 3:** Escrever Dockerfile, compose, `main()` de cada serviço.
- [ ] **Step 4:** Run `make up test-scenarios` → PASS; `make report` gera `reports/scenarios.html`.
- [ ] **Step 5:** Run `docker stats --no-stream` com tudo no ar; anotar memória total em `docs/fase-1-medicoes.md`.
- [ ] **Step 6:** Commit `feat: compose stack and containerized ride scenario`.

### Task 8: Ensaio isolado — 5 PostgreSQL com Patroni em quórum

**Files:**
- Create: `infra/rehearsal/docker-compose.patroni.yml` (3 etcd + 5 nós Patroni/PG17), `infra/rehearsal/patroni.yml`, `tests/rehearsal/test_patroni_quorum.py`

**Interfaces:**
- Patroni: `synchronous_mode: quorum`, `synchronous_node_count: 2` (primário + 2 de 4 = 3 de 5). Consultar a doc atual do Patroni (Context7) antes de escrever a config.
- Helper `primary_dsn() -> str` consultando a API REST do Patroni (`/primary` retorna 200 só no líder). Reaproveitado na Fase 5.

- [ ] **Step 1: Testes que falham** (marcador `rehearsal`)
  - `test_write_confirmed_on_three_nodes`: INSERT no primário → linha visível em ≥3 nós.
  - `test_two_replicas_down_still_writes`: `docker stop` em 2 réplicas → INSERT confirma em ≤5 s.
  - `test_three_down_refuses_commit`: com 3 nós parados → INSERT não confirma (timeout de 5 s no commit).
  - `test_primary_crash_elects_new_leader_without_loss`: mata o primário após 100 INSERTs confirmados → novo líder em ≤30 s, os 100 presentes.
- [ ] **Step 2:** Run `make rehearsal` → FAIL.
- [ ] **Step 3:** Escrever compose e config.
- [ ] **Step 4:** Run `make rehearsal` → PASS duas vezes seguidas; anotar memória em `docs/fase-1-medicoes.md`.
- [ ] **Step 5:** Commit `test(rehearsal): patroni quorum 3 of 5`.

---

**Pronto quando:** `make test-unit test-memory`, `make up test-scenarios` e `make rehearsal` passam; `docs/fase-1-medicoes.md` tem a memória medida.
