# Synapse Studio (Fase 9b)

O Synapse tem duas entradas para a mesma fabrica:

1. **Claude Code desktop** (chat). E o caminho principal para briefing,
   decisoes e implementacao.
2. **Synapse Studio**: uma interface web local para o time. Ela conduz a
   jornada completa ou so os modulos contratados.

Fonte de verdade: `config/studio_policy.json`. O Studio nao tem logica propria
de solucao: toda acao e um comando fixo da fabrica (`create_ai_project.ps1`)
ou do projeto gerado (`synapse_data`, `synapse_de`, `synapse_analytics`,
`synapse_qa`, `synapse_ci`, `run_evals`).

## Como usar

```powershell
# 1. Contas (no terminal; cada pessoa digita a propria senha)
python scripts/synapse_studio.py user add --username maicon --name "Maicon Adone" --role admin
python scripts/synapse_studio.py user list

# 2. So nesta maquina
python scripts/synapse_studio.py serve

# 3. Para o time na rede (exige TLS)
python scripts/synapse_studio.py serve --host 0.0.0.0 --tls-cert cert.pem --tls-key key.pem
```

- Endereco padrao: `http://127.0.0.1:8765`.
- Os projetos ficam em `SYNAPSE_PROJECTS_ROOT` (padrao `~/Documents/Projetos`),
  a mesma pasta da fabrica.

## O que a tela faz

- **Novo projeto:** briefing minimo (nome, objetivo, problema, metrica, fontes
  e risco), igual aos chats. O cliente escolhe os modulos por caixas na ordem
  da jornada ou por atalho (ML, IA, Hibrido, Chatbolt, Analise, Engenharia de
  Dados, Completo). A interface chama `create_ai_project.ps1 -Modulos ...`.
- **Jornada do projeto:** cada etapa aparece como concluida, pendente ou nao
  contratada, com a proxima etapa destacada e o progresso.
  - Briefing, QA de dados, QA e UAT e CI/CD valem para todo projeto.
  - Engenharia de Dados, Analise, ML, IA e Chatbot aparecem conforme os
    modulos contratados.
  - A etapa so conta como concluida com evidencia real no projeto: relatorio de
    QA de dados, execucao da engenharia de dados, dashboard gerado, modelo
    registrado, indice de RAG construido, plano de QA aprovado, ultimo CI
    aprovado.
- **Acoes:** botoes por etapa, executados como job em segundo plano. A saida
  aparece na tela com segredos mascarados. So uma acao por projeto por vez.
- **Pergunte a IA:** a pergunta passa pelo `LlmGateway` (tier, orcamento,
  custo, bloqueio de segredos e dados pessoais, guardrails de saida). O
  contexto e o resumo da jornada, nunca dados do cliente. Sem
  `pip install anthropic` e `ANTHROPIC_API_KEY`, a tela avisa que a IA esta
  indisponivel.
- **Auditoria:** quem fez o que e quando (login, acoes, negacoes, perguntas
  com modelo e custo). Visivel so para admin.

## Perfis

| Perfil | Ver e perguntar | Criar projeto e rodar acoes | Aprovar | Auditoria |
|--------|:---------------:|:---------------------------:|:-------:|:---------:|
| viewer | sim | - | - | - |
| operator | sim | sim | - | - |
| approver | sim | sim | sim | - |
| admin | sim | sim | sim | sim |

- A aprovacao assina com o nome de exibicao de quem esta logado, nunca com um
  nome digitado.
- Prod exige que esse nome esteja em `config/cicd_policy.json` (`approvers.prod`).

## Seguranca

- Contas so pelo CLI. A senha e digitada pela pessoa, com minimo de 12
  caracteres, e guardada como hash PBKDF2-SHA256 com sal.
- O arquivo `config/studio_users.json` fica fora do Git e nunca vai para os
  projetos gerados.
- Sessao em cookie `HttpOnly` e `SameSite=Strict` (`Secure` com TLS), com
  token CSRF em todo POST. A sessao expira em 8 horas. A conta bloqueia por
  15 minutos depois de 5 tentativas erradas.
- Acesso pela rede so com TLS (`lan_requires_tls`).
- Sem comandos livres: so acoes da lista da politica, com parametros validados
  por regex e argumentos fixos, sem shell. Nome de projeto nao pode sair da
  pasta de projetos.
- A pagina nao usa CDN e insere todo valor por `textContent`. CSP restrita,
  `frame-ancestors 'none'`, `nosniff`, `no-referrer`.
- Os logs do servidor registram so o caminho da requisicao, sem query nem
  corpo.

## Verificacao

- `pytest tests/test_studio.py`: contas, bloqueio, expiracao, CSRF, perfis,
  parametros, aprovacoes, briefing, jornada por modulo, IA pelo gateway,
  cabecalhos e TLS.
