# Design: sistema de pagamentos distribuído (demo executável)

Data: 2026-12-07 · Autor: Hugo Seabra · Fonte detalhada: [Plano de implementação](https://claude.ai/artifact/FywMavq1XkQYqn4T1AbJTh)

Este documento fixa **o que** será construído e **em que ordem**. Os detalhes de cada componente, esquema, tabela de cenários e mapeamento AWS ficam no plano; quando houver diferença, vale este documento para escopo e decisões, e o plano para detalhe técnico.

## Intenção e porquê

A apresentação final da disciplina de Sistemas Distribuídos (UFG, 2026/2) afirma, slide a slide, que um sistema de pagamentos garante três coisas: **foi pago, uma vez só, todos concordam**. A demo prova cada afirmação rodando: uma bateria de cenários em pytest contra a estrutura inteira no ar, com falhas injetadas de propósito (queda, congelamento, partição, relógio errado, provedor fora). A plateia vê o cenário passar, o invariante ser conferido e, se quiser, o rastro no Jaeger.

## Metas

- Todos os cenários do plano passam: um por slide de conteúdo (viagem, CAP, Zooms 1 a 6, Fig. 8.21), as 11 falhas do racional e a lista de casos de borda.
- **Escopo: as 8 fases completas, até regiões e carga** (decidido pelo Hugo em 2026-12-07; sem prazo que corte fases).
- Um comando sobe tudo (`docker compose`) e um comando roda a bateria, com relatório HTML; a bateria passa 3 vezes seguidas sem intermitência.
- Os seis invariantes do plano são conferidos depois de todo cenário.

## Não-metas

- Terraform ou qualquer implantação na AWS. A AWS fica só como desenho no plano.
- Segurança/PCI além do mínimo para rodar (RNF2 fora do recorte).
- Particionamento do livro-razão dentro da região (D13): primeira versão com um único grupo de réplicas.
- Emulador da AWS (LocalStack).

## Anti-metas (falharia mesmo "funcionando")

- Um cenário que passa porque um stub esconde o mecanismo (ex.: quórum simulado em memória quando o slide promete Patroni de verdade). No nível `tests/scenarios` tudo é processo real.
- Testes intermitentes: um cenário que falha 1 em 10 na sala desmonta a afirmação do slide.
- Dinheiro em ponto flutuante, `UPDATE` em `entries`, ou repetição de chamada que move dinheiro sem chave de idempotência.

## Restrições

- Python 3.13, FastAPI, asyncio, Pydantic. Código, nomes de arquivos, chaves e comandos em inglês; documentos em português.
- Roda inteiro na máquina do Hugo (macOS, Docker). Memória medida na Fase 1; se não couber, reduzir réplicas de serviços sem estado antes de mexer no quórum.
- Portas e adaptadores (`LedgerPort`, `LockPort`, `EventBusPort`, `ProviderPort`, `ReportStorePort`), cada uma com adaptador real e em memória.
- Três níveis de teste: `tests/unit`, `tests/memory` (reserva se o Docker falhar na sala), `tests/scenarios` (contêineres).
- Repositório: `hugoseabra/ufg-mestrado-sist-distrib-pagamentos`, hoje só com `README.md`. O código da Fase 1 feito em 2026-12-04 (zip) não está aqui; **a Fase 1 é refeita do zero**.

## Abordagens consideradas

1. **Fase por fase, na ordem do plano — escolhida.** Cada fase tem seu plano de implementação e termina com seus cenários passando em memória e em contêineres. O ensaio isolado do Patroni 3 de 5 começa na Fase 1, porque é o maior risco. Mais lenta no total, mas sempre há algo demonstrável.
2. Esqueleto largo primeiro (11 serviços stub + compose completo). Descartada: muito tempo sem cenário real passando; stubs mascaram problemas (anti-meta).
3. Ondas paralelas (Cadence) desde o início. Descartada por ora: Fases 1 a 3 são sequenciais e disputam `libs/core`. Pode ser adotada a partir da Fase 4, quando os consumidores ficam independentes.

## Decisões do Hugo

- Livro-razão em PostgreSQL; simulação com 5 réplicas, Patroni em modo de quórum (3 de 5) e etcd para eleição.
- Segunda região com 5 réplicas.
- Saldo retido mora no banco simulado (`ext_sim`), em SQLite.
- Travas: etcd na simulação atrás de `LockPort`.
- **Trava por conta (D8): todo lançamento trava as contas envolvidas**, como o D8 está escrito (decidido em 2026-12-07). Consequência aceita: um lojista processa um pagamento por vez. Um cenário mostra essa serialização explicitamente.
- Barramento Kafka publicado da caixa de saída; visões em PostgreSQL separado; contadores em Valkey.
- Exemplo do deck: autoriza 40, captura 40. O caso 40/32/8 entra como caso de borda.

## Fases (cada uma fechada por cenários que passam)

1. **Esqueleto e caminho feliz.** `libs/core`, `libs/sdk`, `gateway`, `payments`, `ledger` (um PostgreSQL), `ext_sim` (banco + cofre de tokens), compose, Makefile. Em paralelo, ensaio isolado dos 5 PostgreSQL com Patroni + etcd. Pronto: `test_ride_authorize_and_capture` passa em memória e em contêineres; ensaio mostra 3 de 5 confirmando e recusa sem maioria.
2. **Idempotência e falhas de comunicação.** Pronto: Zoom 1, Fig. 8.21, falhas 2 e 3.
3. **Retenção.** Pronto: Zoom 2, falhas 7, 8, 9.
4. **Assíncrono** (outbox, publisher, Kafka, notifications, read_views, fraud_analytics). Pronto: falha 6 e bordas dos consumidores.
5. **Replicação e coordenação** (livro-razão passa a usar o grupo Patroni; trava com versão). Pronto: CAP, Zooms 3 e 4, bordas da trava.
6. **Integração e conciliação.** Pronto: falha 10 e bordas correspondentes.
7. **Regiões e carga.** Pronto: Zooms 5 e 6.
8. **Ensaio.** Bateria completa 3x seguidas, um comando, relatório HTML.

Cada fase gera seu próprio plano (`docs/superpowers/plans/`) só quando a anterior fecha.

## Deixado ao construtor (com as escolhas que fiz)

- Ferramentas: `uv` para dependências, `ruff` + `mypy` para lint, `pytest-html` para relatório, `testcontainers` não — o compose é a fonte única e o pytest o controla via Docker SDK. *(minha escolha)*
- Layout: `libs/core/paycore`, `libs/sdk/paysdk`, `services/<nome>`, `infra/compose`, `tests/{unit,memory,scenarios}`. *(minha escolha, igual à Fase 1 anterior)*
- Migrações SQL em arquivos versionados aplicados pelo `ledger` na subida. *(minha escolha)*
- Pontos de parada configurados por endpoint de controle interno habilitado só no perfil de simulação. *(minha escolha)*
