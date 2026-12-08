# Fase 1 — medições de memória

Medido em 7 de dezembro de 2026, no MacBook do Hugo (Apple Silicon, Docker 29.9.3), com as duas regiões no ar e logo depois da bateria de cenários (`make evidence`, saída de `docker stats` em `reports/evidence/26-memory.txt`).

## Plataforma completa (`make up-regions`)

| Grupo | Contêineres | Memória |
|---|---|---|
| Livro-razão região a (5 Patroni) | 5 | 447 MiB |
| Livro-razão região b (5 Patroni) | 5 | 402 MiB |
| etcd (5 + 3 membros) | 8 | 375 MiB |
| Kafka | 1 | 421 MiB |
| Jaeger | 1 | 92 MiB |
| Valkey e banco de visões | 2 | 38 MiB |
| Serviços Python (as duas regiões e a ponte) | 17 | 951 MiB |
| **Total** | **39** | **2726 MiB (2.7 GiB)** |

O nó mais pesado é o primário do livro-razão da região a (131 MiB). Os demais nós Patroni ficam entre 76 e 89 MiB; cada serviço Python, entre 38 e 72 MiB.

Cabe com folga numa máquina de 16 GB: não foi preciso reduzir réplicas nem mexer no quórum.

## Ensaio do Patroni (`make rehearsal`)

Não medido separadamente. São 5 nós Patroni e 3 etcd; pelos números acima, a estimativa é de 0,6 GiB.
