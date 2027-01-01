# ADR — Fundação MCP remota (#99)

## Decisão e limites

O adaptador `income_analytics.mcp` usa o SDK Python MCP **2.4.1**, Streamable HTTP, stateless e JSON, com descoberta pelo cliente SDK independente. A fundação inicial teve catálogo vazio. O catálogo consultivo da issue #100 está descrito em [Ferramentas MCP da carteira](../engineering/mcp-portfolio-tools.md). A composição explícita preserva a aplicação ASGI web e seus controles; por padrão ela retorna a instância web original, sem registrar rotas MCP ou carregar o SDK. Nenhum schema, cálculo, configuração de produção ou credencial muda.

A fronteira reserva somente `/mcp` (POST) e `/.well-known/oauth-protected-resource/mcp` (GET). Exige HTTPS, host e origem configurados, bearer exclusivo, audiência e emissor exatos, validade, consentimento ativo e escopo `portfolio:read`. A autoridade consulta o consentimento a cada chamada. O vínculo de identidade e carteira vem da autoridade confiável e é conferido contra usuário e carteira ativos existentes no SQLite. Não há fallback para MAIN. Contextos de usuário/carteira são limitados à chamada. O rate limiter existente limita IP (60/min) e usuário (30/min); corpo máximo 128 KiB e orçamento de tempo 15 s. Logs da fronteira registram status, sem token ou payload. O proxy de uma futura ativação deve confiar apenas em cabeçalhos encaminhados pelo proxy autorizado, preservar Host e informar o esquema HTTPS, sem registrar tokens ou corpos.

## OAuth e consentimento

A decisão aprovada é integrar a autoridade OAuth existente ou futura por introspecção autenticada RFC 7662. O Firebase permanece responsável pelo login web. Seus ID tokens não possuem audiência nem consentimento por carteira adequados ao MCP. O adaptador `IntrospectionAuthority` consulta um endpoint HTTPS configurado pelo operador a cada chamada, com autenticação de cliente confidencial, sem redirects, cache ou proxy de ambiente. Respostas inválidas ou indisponibilidade negam acesso.

A autoridade deve oferecer descoberta OAuth, autorização com PKCE, consentimento, emissão e revogação, e devolver `active`, `iss`, `sub`, `aud`, `exp`, `scope`, `consent_active`, `identity_issuer`, `identity_subject` e `portfolio_id` na introspecção. Os quatro últimos campos representam concessão e vínculo mantidos pelo servidor OAuth, nunca dados fornecidos pelo cliente. A audiência deve identificar exclusivamente o recurso MCP. A implementação local valida novamente a identidade e a propriedade da carteira no SQLite. A decisão de arquitetura foi aprovada; emissor real, credenciais e configuração do consentimento permanecem requisitos de ativação, sem criação de infraestrutura neste PR.

## Instalação e validação local (Windows, Python 3.14)

Em ambiente descartável, instalar o lock existente e o overlay MCP de wheels adicionais com hashes. O lock de runtime atualmente publicado permanece intacto. O overlay não é incluído na entrega padrão; sua inclusão futura requer revisão de dependências e certificação aplicável.

```powershell
py -3.14 -m venv .venv
& .venv/Scripts/python.exe -m pip install --require-hashes --only-binary=:all: -r ci/requirements-windows-py314.lock -r ci/mcp-windows-py314.lock
& .venv/Scripts/python.exe -m pip check
& .venv/Scripts/python.exe -m pytest tests/mcp tests/mcp/sdk_integration.py -q
& .venv/Scripts/python.exe -m ruff check src/income_analytics/mcp tests/mcp
& .venv/Scripts/python.exe -m mypy src/income_analytics/mcp --follow-imports=silent --no-incremental
```

Os testes usam dois usuários e carteiras em SQLite temporário, autoridade de teste, cliente HTTP independente e SDK real. A suíte de fronteira integra a coleta normal; a suíte de SDK é executada explicitamente com o overlay. Não utilizar tokens reais ou banco produtivo.

O ponto de entrada opt-in é `income_analytics.mcp.asgi:create_app` com Uvicorn `--factory`. O launcher existente permanece intacto. `INCOME_MCP_ENABLED=0` é o padrão; a opção `1` exige `INCOME_MCP_ISSUER` e `INCOME_MCP_RESOURCE` HTTPS (recurso terminado em `/mcp`) e, para clientes browser, `INCOME_MCP_ORIGINS` com origens HTTPS exatas separadas por vírgulas. A opção habilitada também exige `INCOME_MCP_INTROSPECTION_ENDPOINT` (HTTPS), `INCOME_MCP_INTROSPECTION_CLIENT_ID` e `INCOME_MCP_INTROSPECTION_CLIENT_SECRET` fornecidos por configuração protegida. O servidor permanece privado até revisão da integração real, configuração TLS/proxy, testes de consentimento/revogação e certificação do artefato.

Referências: [RFC 7662](https://www.rfc-editor.org/rfc/rfc7662), [MCP Authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), [SDK Authorization](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/authorization.md), [SDK ASGI](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/asgi.md).
