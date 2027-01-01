# ADR — Fundação MCP remota (#99)

## Decisão e limites

O adaptador `income_analytics.mcp` usa o SDK Python MCP **2.4.1**, Streamable HTTP, stateless e JSON, com descoberta pelo cliente SDK independente. O catálogo está vazio. As ferramentas de carteira pertencem à issue #100. A composição explícita preserva a aplicação ASGI web e seus controles; por padrão ela retorna a instância web original, sem registrar rotas MCP ou carregar o SDK. Nenhum schema, cálculo, configuração de produção ou credencial muda.

A fronteira reserva somente `/mcp` (POST) e `/.well-known/oauth-protected-resource/mcp` (GET). Exige HTTPS, host e origem configurados, bearer exclusivo, audiência e emissor exatos, validade, consentimento ativo e escopo `portfolio:read`. A autoridade consulta o consentimento a cada chamada. O vínculo de identidade e carteira vem da autoridade confiável e é conferido contra usuário e carteira ativos existentes no SQLite. Não há fallback para MAIN. Contextos de usuário/carteira são limitados à chamada. O rate limiter existente limita IP (60/min) e usuário (30/min); corpo máximo 128 KiB e orçamento de tempo 15 s. Logs da fronteira registram status, sem token ou payload. O proxy de uma futura ativação deve confiar apenas em cabeçalhos encaminhados pelo proxy autorizado, preservar Host e informar o esquema HTTPS, sem registrar tokens ou corpos.

## HUMAN_DECISION_REQUIRED — autoridade OAuth e consentimento

O Firebase atual autentica sessões web e emite ID tokens com audiência do projeto Firebase. A autenticação existente não fornece concessões OAuth de cliente independente com audiência do recurso MCP, consentimento por carteira e revogação verificável a cada chamada. É necessário decidir entre um servidor OAuth existente que suporte esses requisitos ou um broker OAuth revisado, usando Firebase para login e consentimento. A segunda opção requer autorização antes de introduzir infraestrutura, persistência de concessões ou credenciais. A fundação exige uma implementação confiável de `GrantAuthority.lookup`; ela deve validar criptograficamente tokens JWT ou usar introspecção autenticada para tokens opacos, validar emissor, audiência, expiração e revogação, e resolver consentimento e vínculo de identidade armazenados no servidor. Nenhuma implementação fictícia é usada no runtime. Ativação sem autoridade falha explicitamente.

## Instalação e validação local (Windows, Python 3.14)

Em ambiente descartável, instalar o lock existente e o overlay MCP de wheels adicionais com hashes. O lock de runtime atualmente publicado permanece intacto. O overlay não é incluído na entrega padrão; sua inclusão futura requer revisão de dependências e certificação aplicável.

```powershell
py -3.14 -m venv .venv
& .venv/Scripts/python.exe -m pip install --require-hashes --only-binary=:all: -r ci/requirements-windows-py314.lock -r ci/mcp-windows-py314.lock
& .venv/Scripts/python.exe -m pip check
& .venv/Scripts/python.exe -m pytest tests/mcp/test_boundary.py tests/mcp/sdk_integration.py -q
& .venv/Scripts/python.exe -m ruff check src/income_analytics/mcp tests/mcp
& .venv/Scripts/python.exe -m mypy src/income_analytics/mcp --follow-imports=silent --no-incremental
```

Os testes usam dois usuários e carteiras em SQLite temporário, autoridade de teste, cliente HTTP independente e SDK real. A suíte de fronteira integra a coleta normal; a suíte de SDK é executada explicitamente com o overlay. Não utilizar tokens reais ou banco produtivo.

Para uma futura ativação autorizada, a composição ASGI deve receber a aplicação web existente, `settings_from_environment()` e a autoridade aprovada. `INCOME_MCP_ENABLED=0` é o padrão; a opção `1` exige `INCOME_MCP_ISSUER` e `INCOME_MCP_RESOURCE` HTTPS (recurso terminado em `/mcp`) e, para clientes browser, `INCOME_MCP_ORIGINS` com origens HTTPS exatas separadas por vírgulas. O servidor permanece privado até revisão da integração real, configuração TLS/proxy, testes de consentimento/revogação e certificação do artefato.

Referências: [MCP Authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), [SDK Authorization](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/authorization.md), [SDK ASGI](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/asgi.md).
