# JurídicoSmart

Sistema web do escritório (Render + Turso): processos, prazos e intimações.

## Módulo 1 (piloto)
- **Processos**: cadastro só pelo número CNJ. A ficha junta duas fontes públicas do CNJ:
  - **DataJud**: tribunal, grau, sistema, classe, assuntos, ajuizamento e movimentações;
  - **DJEN**: polo ativo/passivo, advogados, publicações (com link do documento) e qual parte o escritório representa — preenche cliente, polo e parte contrária sozinho.
  Valor da causa continua manual (nenhuma das duas fontes traz).
- **Prazos**: contados a partir da publicação no Diário (TecnoJuris); só sábado e domingo deixam de contar; prazo interno = 1 dia útil antes do vencimento; no cível, data opcional de ciência no portal (Tema 1.180), e o prazo interno usa o vencimento mais cedo.
- **Intimações**: recebidas do robô local (`robo/`), com botão para criar o prazo.

## Variáveis de ambiente (Render → Environment)
| Variável | Para quê |
|---|---|
| `TURSO_URL` | endereço do banco Turso |
| `TURSO_TOKEN` | token do banco (nunca no código) |
| `APP_USUARIO`, `APP_SENHA` | login da interface |
| `SECRET_KEY` | opcional (sem ela, é derivada da senha) |
| `DATAJUD_API_KEY` | opcional, só se o CNJ trocar a chave pública |

Sem `TURSO_URL`, o servidor usa um SQLite local (`local.db`) — útil para testes.
