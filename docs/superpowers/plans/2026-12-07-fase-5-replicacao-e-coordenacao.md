# Fase 5 — Replicação e coordenação: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** passam CAP (`test_partition_minority_refuses_writes`), Zoom 3 (`test_without_total_order_replicas_diverge`, `test_primary_order_is_same_on_all_replicas`), Zoom 4 (`test_primary_crash_loses_no_confirmed_write`, 2 fora escreve, 3 fora recusa) e os casos de borda da trava.

**Architecture:** o livro-razão da plataforma passa a rodar sobre cinco PostgreSQL com Patroni e cinco membros de etcd. O `ledger` usa um DSN com os cinco nós e `target_session_attrs=read-write`: o driver acha o primário e, depois de uma eleição, reconecta. Sem primário ou sem quórum, o `ledger` responde 503 e o cliente repete com a mesma chave. A trava por conta (D8) fica no etcd: concessão com prazo e token que só cresce; o livro-razão guarda o maior token visto por conta e recusa lançamento com token menor.

## Decisões
- **Quórum fixo no PostgreSQL** (`synchronous_standby_names = 'ANY 2 (*)'`, `synchronous_mode: off`), não o modo `quorum` do Patroni. Medido no ensaio: o modo adaptativo do Patroni baixa a exigência quando nós saem (com 3 fora passou a `ANY 1`, confirmando com 2 cópias). O slide promete 3 de 5 ou recusa; com o valor fixo, 3 fora faz o commit esperar. `maximum_lag_on_failover: 0` faz só a réplica mais adiantada virar primário.
- **Commit que estoura o prazo**: o PostgreSQL já gravou localmente e só esperava as réplicas. O cliente recebe 503 sem saber o resultado; repetir com a mesma chave é seguro (D4). Fica declarado na apresentação.
- **Trava em todo lançamento** (decisão do Hugo): trava as contas de lojista tocadas pelo lançamento (captura, reembolso, repasse). Contas de compensação da plataforma (`clearing:bank`, `payouts:bank`) não travam: seriam uma fila única para todos os pagamentos.
- **Token de cerca**: a revisão do etcd em que a chave da trava foi criada; cresce sempre. Tabela `account_fences` no livro-razão.
- **Repasses** (RF7) entram aqui porque são o caso de "dois débitos na mesma conta com saldo para um": o livro-razão confere o saldo dentro da transação.
- **Relógio informativo**: `entries.client_time` guarda o horário que a réplica de `payments` acreditava ser; a ordem continua sendo o `seq`.

## Tarefas (feitas)
1. Porta `LockPort` (memória e etcd pela API HTTP), testada contra um etcd de 3 membros real.
2. Cercas no livro-razão (memória e PostgreSQL), `post_transfer`, `balance`, migração `004_fences.sql`.
3. Orquestrador: travas em captura, reembolso e repasse; `/payouts`; controles `/internal/clock` e `/internal/pause-after-lock`.
4. Livro-razão resiliente a eleição (503 em vez de 500), cliente HTTP do livro-razão com prazo maior que o do commit.
5. Compose: `ledger-pg1..5` (Patroni), `etcd1..5`; cenários `test_replication_containers.py`.
6. Ensaio e cenários de replicação rodados contra Patroni e etcd reais (processos locais, sem Docker): passam.
