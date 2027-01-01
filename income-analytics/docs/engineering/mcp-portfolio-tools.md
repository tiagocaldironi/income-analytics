# Ferramentas MCP da carteira — contrato 1.0 (#100)

A fundação autorizada no ADR-013 fornece as quatro ferramentas consultivas descritas aqui. O MCP continua desativado por padrão. Quando habilitado em modo Firebase/SaaS, cada chamada exige bearer OAuth validado, consentimento de leitura para a carteira, principal/contexto verificado e propriedade ativa conferida novamente antes da leitura. A seleção de carteira pertence ao consentimento. Qualquer argumento fora da assinatura permitida é recusado.

## Contrato

As entradas são campos JSON de primeiro nível dos argumentos da ferramenta. `portfolio_id` é o UUID concedido pelo servidor de autorização. `ticker` opcional segue o value object de mercado (1 a 20 caracteres), normalizado para maiúsculas. Paginação por offset inteiro `cursor` (0 a 10000, padrão 0), `limit` de 1 a 100 (padrão 50), ordenação estável por ticker ou por data e ID. `next_cursor=null` indica fim da página. Como são leituras da carteira atual, mudanças no ledger entre páginas podem deslocar a seleção; o cliente deve reiniciar a paginação nesse caso. Agrupamentos maiores que 100 e respostas acima de 128 KiB são recusados. O orçamento da requisição é de 15 s, incluindo autenticação, com rate limiting da fundação.

| Tool | Argumentos adicionais | Retorno |
| --- | --- | --- |
| `get_portfolio_summary` | nenhum | patrimônio confirmado, reconstruído, valor de mercado e subtotal conhecido, cobertura de posições, confiabilidade de abertura |
| `get_positions` | `asset_class?`, `ticker?`, `limit?`, `cursor?` | posições abertas, classificação, quantidade, moeda nativa e valor convertido, datas de cotação e FX, método e qualidade |
| `get_allocation` | `group_by?` (`asset_class` padrão, `currency`, `ticker`) | composição atual dos ativos abertos em moeda-base, percentuais, subtotal conhecido e posições sem avaliação |
| `get_dividends` | `start_date`, `end_date`, `ticker?`, `limit?`, `cursor?` | eventos efetivamente registrados por data efetiva, tipo, ticker, valor, moeda e totais de todo o período por moeda |

Datas ISO 8601 inclusivas; proventos aceitam até 366 dias e terminam no máximo na data corrente. `version=1.0`, `as_of`, `base_currency`, `complete`, `freshness` e `warnings` fazem parte de todos os retornos. Valores monetários, quantidades e percentuais são strings decimais JSON (sem conversão binária) ou `null` se indisponíveis. O percentual usa escala de 0 a 100. `CURRENT` significa cotação disponível dentro do limite de idade de 7 dias usado pelo projetor de performance, `STALE` informa cotação mais antiga, `ESTIMATED` indica método estimado e `PARTIAL` informa lacuna na avaliação; `LEDGER` descreve a leitura de eventos, sem promessa de sincronização externa. O campo `complete` descreve a disponibilidade no respectivo escopo, independentemente da atualização. As flags de estimativa e atraso por posição permanecem disponíveis quando coexistem. O resultado de proventos declara `recorded_ledger_only=true`, informa a primeira data observada e sinaliza janelas anteriores a ela. Totais são do período filtrado inteiro, independentemente da página, e jamais somam moedas diferentes. Os eventos canônicos atualmente suportados são `DIVIDEND`, `INTEREST_ON_EQUITY` (JCP) e `FII_INCOME`. `FIXED_INCOME_INTEREST` e `STAKING_REWARD` não são interpretados pelo motor financeiro atual; registros desses tipos no período em questão sinalizam lacuna. Nenhuma projeção, resgate ou aporte é contado como rendimento.

## Paridade e lacunas financeiras

- `PortfolioSession` carrega os repositórios da carteira verificada em SaaS. `PortfolioProjector`, `BaseCurrencyValuationProjector`, `PortfolioHistoryBoundary`, `PerformanceProjector` e `AssetCompositionProjector` mantêm os cálculos existentes. O leitor consulta observações armazenadas e a curva contratual; não chama handlers web, APIs externas, atualização de cotação, sync, jobs ou persistência de snapshots. O schema e o modelo financeiro permanecem intactos. O snapshot JSON do dashboard é evitado porque sua serialização histórica usa números de ponto flutuante.
- O patrimônio total confirmado continua indisponível quando a origem do patrimônio/cash de abertura não é confiável. Nessa situação `portfolio_equity=null`; `reconstructed_equity` reproduz a avaliação reconstruída canônica quando a cobertura de avaliação é completa. O valor total dos ativos abertos é independente da confiabilidade do caixa de abertura; `known_market_value` é explicitamente o subtotal avaliável. Uma carteira vazia tem valor de mercado zero e patrimônio confirmado desconhecido, segundo a fronteira de histórico existente.
- #94 permanece aberta. O leitor exclui posições zeradas e ativos cadastrados como metas; valores faltantes recebem `null`. Quando algum grupo não é avaliável integralmente, os pesos da distribuição ficam indisponíveis, com subtotais conhecidos e posições faltantes explicitados. A lista de desconhecidos é limitada a 100, com contagem total. A alocação usa moeda-base de ativos abertos, sem metas, caixa ou posições encerradas. A paridade com a visão de classes é verificada para cobertura completa.
- #95 permanece aberta. O leitor usa a curva contratual e observações já disponíveis no motor, com flag de estimativa para `CONTRACT_CURVE`, `MANUAL_ESTIMATE` e `MARKET_MODEL_ESTIMATE`. A reconstrução histórica de contratos, TWR, projeção de saldos e benchmarking seguem as limitações dessa issue; estas ferramentas são consultas atuais e de proventos registrados. Cotações desatualizadas, FX ausente/invalidado e valores indisponíveis são sinalizados, sem preencher lacunas.

## Exemplos fictícios

```json
{"name":"get_positions","arguments":{"portfolio_id":"11111111-1111-4111-8111-111111111111","asset_class":"INTERNATIONAL","limit":10,"cursor":0}}
```

Uma posição fictícia pode conter `{"ticker":"USAA","asset_class":"INTERNATIONAL","asset_type":"STOCK","quantity":"2.5","currency":"USD","market_value":"100.25","market_value_base":null,"quote_date":"2026-12-31","fx_date":null,"fx_status":"MISSING_FX","valuation_method":"MARKET_PRICE","estimated":false,"stale":false}`. A resposta possui `complete=false` e `warnings=["INCOMPLETE_POSITION_VALUATION","CANONICAL_VALUATION_PARTIAL"]`.

```json
{"name":"get_dividends","arguments":{"portfolio_id":"11111111-1111-4111-8111-111111111111","start_date":"2026-12-01","end_date":"2026-12-31"}}
```

Exemplo fictício de totais do período: `{"BRL":"6.37","USD":"4.25"}`. Um `null` em uma moeda indica valor incompleto. As quatro ferramentas publicam schema de entrada e saída pelo SDK com anotações read-only, sem ferramentas de transação. Erros de validação/autorização têm mensagens estáveis e sanitizadas; logs do servidor não recebem dados do portfólio.

## Teste e ativação

Usar o procedimento de instalação de locks do [ADR-013](../adr/ADR-013-mcp-foundation.md). Em ambiente descartável, executar `python -m pytest tests/mcp tests/mcp/sdk_integration.py -q`. A suíte de paridade usa SQLite com fixture representativa, compara com a projeção e o read model da API e observa `SELECT` exclusivamente durante as consultas. O teste SDK explícito valida o catálogo, as quatro chamadas, paginadores, formatos decimais, parâmetros extras, carteiras alheias, sessões concorrentes e revogação. A instalação/ativação do emissor OAuth real e a certificação financeira aplicável à publicação continuam sujeitas ao fluxo de release existente.
