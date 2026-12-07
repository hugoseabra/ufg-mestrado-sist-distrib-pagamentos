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
make evidence                # sobe as duas regiões e grava a saída narrada de cada cenário
```

O `make battery` grava em `reports/battery-<data>/` um relatório HTML por rodada e um `summary.txt`. Ele falha se qualquer rodada falhar: um cenário intermitente conta como falha.

O `make evidence` roda cada arquivo de cenário uma vez e grava a saída do terminal, com cores, em `reports/evidence/`. São esses arquivos que viram as imagens do [EVIDENCIES.md](../EVIDENCIES.md) (`scripts/render_capture.py` converte um deles em PNG). Com `LOAD=1 make evidence`, o Zoom 5 pelos contêineres entra junto.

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

Numa máquina Linux, como root, o conjunto roda como processos: `make local-up`, `make test-local`, `make local-down`. O passo a passo e o mecanismo do corte de rede estão em [infra/local/README.md](../infra/local/README.md).

Os cenários são os mesmos arquivos dos contêineres. O que muda são as variáveis de ambiente, que o `infra/local/scenario.env` define:

| Variável | Para quê |
|---|---|
| `SCENARIO_LEDGER_DSN` | DSN do livro-razão (aceita vários hosts) |
| `SCENARIO_PAYMENTS_URLS` | URLs das réplicas de `payments`, separadas por vírgula (em vez de `docker compose exec`) |
| `SCENARIO_PG_PORT_BASE`, `SCENARIO_REST_PORT_BASE` | Portas dos nós (`base + N`) |
| `SCENARIO_NODE_CMD`, `SCENARIO_PARTITION_CMD` | Comando para parar, iniciar, derrubar ou isolar um nó (`{action}`, `{node}`) |
| `SCENARIO_SPLIT_CMD`, `SCENARIO_HEAL_CMD` | Corte da rede em dois lados (`{nodes}`) e a cura. Sem elas, o cenário de dois lados é pulado |
| `SCENARIO_NODE_SQL_CMD` | SQL rodado no próprio nó (`{node}`, `{sql}`), que funciona mesmo com o nó isolado |
| `REHEARSAL_NODE_CMD` | O mesmo de `SCENARIO_NODE_CMD`, para o ensaio isolado |

Os testes de integração usam o adaptador real quando a variável dele existe: `LEDGER_DSN` (PostgreSQL), `ETCD_ENDPOINTS` (etcd) e `VALKEY_URL` (Valkey).

## Problemas conhecidos

- **`.lock` no `.git`**: se o git reclamar de `index.lock`, apague o arquivo (`rm .git/index.lock`) depois de conferir que nenhum git está rodando.
- **Porta ocupada**: `sudo lsof -nP -iTCP:<porta> -sTCP:LISTEN` mostra quem usa (sem `sudo`, processos de outros usuários não aparecem). Se for uma das portas REST do Patroni (8021 a 8025), dá para trocá-las sem achar o culpado: `LEDGER_REST_PORT_PREFIX=1802 make evidence` publica em 18021 a 18025, e os cenários leem a mesma variável.
- **Memória**: a plataforma com duas regiões tem dezenas de contêineres. Meça com `make stats` e anote em `docs/fase-1-medicoes.md`. Se faltar, reduza `payments` para 1 réplica antes de mexer no quórum.
