# Livro-razão e serviços como processos locais

Roda o conjunto sem Docker, numa máquina Linux, como root. Serve para dois fins: desenvolver onde não há Docker e fazer o **corte de rede em dois lados**, que o `docker network disconnect` não faz (ele isola um contêiner por vez).

## O que sobe

| Peça | Como roda |
|---|---|
| etcd | 3 membros, portas 21379, 22379 e 23379 |
| Livro-razão | 5 nós PostgreSQL com Patroni, portas 5541 a 5545 (REST 8011 a 8015), com a mesma configuração de quórum dos contêineres (`infra/rehearsal/patroni.yml`) |
| Serviços | `gateway` (8080), 2 `payments`, `ledger`, `integration`, `reconciliation` e `ext_sim`, um `uvicorn` cada |

## Como o corte de rede funciona

Cada nó roda com um usuário Unix próprio (`pgnode1` a `pgnode5`) e fala com o seu PostgreSQL por socket Unix. Assim, toda conexão TCP que um nó abre vai para outro nó, para o etcd ou para um serviço.

O `iptables` marca cada conexão nova com as duas pontas: quem abriu (pelo usuário) e para quem vai (pela porta). Cortar a rede é descartar os pacotes das conexões que atravessam o corte, nos dois sentidos. Nenhum processo é parado: os dois lados continuam no ar, sem se enxergar.

## Uso

```bash
export ETCD_BIN=/caminho/etcd                # se não estiver no PATH
export PATRONI_PY=/caminho/venv/bin/python   # o Python que tem o Patroni instalado

make local-up PATRONI_PY=$PATRONI_PY         # etcd, 5 nós e os serviços
make test-local PATRONI_PY=$PATRONI_PY       # os cenários, com o corte de rede real
make local-down PATRONI_PY=$PATRONI_PY
```

À mão, com `$PATRONI_PY infra/local/cluster.py <comando>`:

| Comando | Efeito |
|---|---|
| `status` | Papel e estado de cada nó, e se a rede está cortada |
| `stop`, `start`, `kill <nó>` | Para, inicia ou derruba (`kill -9`) um nó |
| `disconnect`, `connect <nó>` | Isola um nó de todo o resto, ou devolve a rede a ele |
| `split <nó> [<nó> ...]` | Corta a rede em dois: esses nós de um lado, o resto do outro |
| `heal` | Desfaz todos os cortes |
| `sql <nó> "<comando>"` | Roda SQL no próprio nó, pelo socket; funciona mesmo com o nó isolado |

Requisitos: Linux, root, PostgreSQL 16, Patroni, etcd e `iptables` com os módulos `owner` e `connmark`.
