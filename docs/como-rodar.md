# Como rodar

Tudo roda na sua máquina. Os comandos ficam no `Makefile` (`make help` lista todos).

## 1. Preparar

```bash
make install
make test            # unitário, memória e integração; não precisa de Docker
```

`make test` pula os testes que precisam de PostgreSQL ou etcd. Para rodá-los: `make pg-up test-postgres pg-down`.

## 2. Subir a plataforma

```bash
make up              # uma região
make up-regions      # duas regiões e a ponte (necessário para o Zoom 6)
```

A primeira subida constrói as imagens (inclusive a do Patroni) e leva alguns minutos.

| O quê | Onde |
|---|---|
| Gateway da região a | <http://localhost:8080> |
| Simulador externo (banco, provedores, caixa de mensagens) | <http://localhost:8090> |
| Antifraude | <http://localhost:8091> |
| Notificações (contadores) | <http://localhost:8092> |
| Visões de leitura (extrato, desvio) | <http://localhost:8093> |
| Integração (disjuntores) | <http://localhost:8094> |
| Conciliação | <http://localhost:8095> |
| Livro-razão: PostgreSQL dos 5 nós | `localhost:5551` a `5555` |
| Livro-razão: Patroni (REST) | `localhost:8021` a `8025` |
| etcd | `localhost:23791` a `23795` |
| Kafka (de fora) | `localhost:9094` |
| Jaeger | <http://localhost:16686> |
| Gateway, banco e livro-razão da região b | `8180`, `8190`, `8191` |

## 3. Rodar os cenários

```bash
make test-scenarios          # cada cenário narra seus passos (-s)
make test-load-scenarios     # Zoom 5 pelos contêineres
make battery                 # sobe as duas regiões e roda a bateria 3 vezes
```

O `make battery` grava em `reports/battery-<data>/` um relatório HTML por rodada e um `summary.txt`. Ele falha se qualquer rodada falhar: um cenário intermitente conta como falha.

## 4. Durante a apresentação

- Um cenário por vez: `.venv/bin/pytest -v -s -m scenario tests/scenarios -k ride`.
- O rastro do pagamento no Jaeger: serviço `gateway`, tag `payment.idempotency_key=<chave>`.
- Se o Docker falhar na sala: `make test-memory` roda a mesma lógica no mesmo processo.

## 5. Ensaio isolado do Patroni (Fase 1)

```bash
make rehearsal       # sobe 5 nós + 3 etcd e roda os 4 testes de quórum
make rehearsal-down
```

Não suba o ensaio junto com a plataforma: os dois usam bastante memória.

## Rodar sem Docker (processos locais)

Os cenários aceitam variáveis que apontam para processos locais, em vez de contêineres. Foi assim que eles foram validados durante o desenvolvimento, com PostgreSQL 16, Patroni e etcd locais:

| Variável | Para quê |
|---|---|
| `SCENARIO_LEDGER_DSN` | DSN do livro-razão (aceita vários hosts) |
| `SCENARIO_PAYMENTS_URLS` | URLs das réplicas de `payments`, separadas por vírgula (em vez de `docker compose exec`) |
| `SCENARIO_PG_PORT_BASE`, `SCENARIO_REST_PORT_BASE` | Portas dos nós (`base + N`) |
| `SCENARIO_NODE_CMD`, `SCENARIO_PARTITION_CMD` | Comando para parar, iniciar, derrubar ou isolar um nó (`{action}`, `{node}`) |
| `REHEARSAL_NODE_CMD` | O mesmo, para o ensaio isolado |

## Problemas conhecidos

- **`.lock` no `.git`**: se o git reclamar de `index.lock`, apague o arquivo (`rm .git/index.lock`) depois de conferir que nenhum git está rodando.
- **Porta ocupada**: `lsof -i :<porta>` mostra quem usa.
- **Memória**: a plataforma com duas regiões tem dezenas de contêineres. Meça com `make stats` e anote em `docs/fase-1-medicoes.md`. Se faltar, reduza `payments` para 1 réplica antes de mexer no quórum.
