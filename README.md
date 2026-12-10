# JurídicoSmart

Sistema web do escritório (Render + Turso): processos, prazos e intimações.

## Módulo 1 (piloto)
- **Processos**: cadastro pelo número CNJ; a ficha (tribunal, grau, sistema, classe, órgão, assuntos e movimentações) vem da API pública do DataJud/CNJ. Partes e valor da causa são preenchidos à mão (o DataJud não traz).
- **Prazos**: contados a partir da publicação no Diário (TecnoJuris); só sábado e domingo deixam de contar; prazo interno = 1 dia útil antes do vencimento; no cível, data opcional de ciência no portal (Tema 1.180), e o prazo interno usa o vencimento mais cedo.
- **Intimações**: recebidas do robô local (`robo/`), com botão para criar o prazo.

## Variáveis de ambiente (Render → Environment)
| Variável | Para quê |
|---|---|
| `TURSO_URL` | endereço do banco Turso |
| `TURSO_TOKEN` | token do banco (nunca no código) |
| `APP_USUARIO`, `APP_SENHA` | login da interface |
| `SECRET_KEY` | chave das sessões (o Render gera) |
| `ROBO_TOKEN` | chave do robô local; no Windows: `setx JURIDICOSMART_TOKEN "mesma-chave"` |
| `DATAJUD_API_KEY` | opcional, só se o CNJ trocar a chave pública |

Sem `TURSO_URL`, o servidor usa um SQLite local (`local.db`) — útil para testes.
