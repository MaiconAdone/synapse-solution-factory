# Demonstracao pronta (dados inventados)

`config/demo_policy.json`, `scripts/synapse_demo.py`, `scripts/synapse_lib/demo/`.

Uma distribuidora ficticia passa pela jornada inteira com um comando: banco de testes, qualidade dos
dados, modelo Medalhao + Star Schema, grupos de clientes, previsao de vendas, KPIs, painel, kit Power BI
e chatbot que responde sobre politicas e numeros. Serve para apresentar o Synapse antes do primeiro
projeto real e como teste das tripulacoes juntas.

```powershell
python scripts/synapse_demo.py create   # cerca de 3 minutos
python scripts/synapse_demo.py drop     # apaga so os schemas da demonstracao no banco de testes
```

- **Precisa de:** SQL Server com o banco `synapse_ensaio` e as variaveis de ambiente citadas em
  `demo_policy.json#database` (so os nomes ficam no arquivo).
- **Resultado:** projeto em `Documents/Projetos/demo_synapse_distribuidora` (`--base` muda a pasta) e
  um roteiro (`roteiro.md`, na pasta docs/demo dele): 15 minutos, com os numeros e as respostas que acabaram de sair.
- **Mesmos numeros:** a semente e fixa; no mesmo dia, sai sempre igual. As datas acompanham o dia em que
  e criada, com pedidos ate a vespera.
- **Problemas de proposito:** pedidos e clientes repetidos, pedidos sem cliente cadastrado, nomes de coluna antigos.
- **Conferencia:** os numeros do painel e do chatbot sao comparados com os dados gerados (`checks`);
  qualquer diferenca faz o comando falhar.

## Limites

- Apaga somente `demo_fonte` e os schemas do modelo `demo`, pelo nome exato, e so com a marca que a
  propria demonstracao grava. Pasta anterior e renomeada, nunca apagada.
- As aprovacoes levam o rotulo "Demonstracao (dados inventados)", nunca o nome de uma pessoa; nada vai
  para producao; nenhum modelo pago e chamado.
- As respostas do dono (nomes dos grupos, escopo do chatbot, confianca minima) estao em `owner_answers`.
  Em projeto real elas sao perguntadas no chat.
- O projeto guarda um modelo de ML atual por vez: os grupos sao publicados primeiro e a previsao fica
  como modelo atual, acompanhada pela rotina diaria.
- Fica no Synapse: os projetos gerados nao a carregam.

## Questionario de inicio de projeto

`templates/business/kickoff_questionnaire.md` e o roteiro da primeira reuniao. Com ele preenchido,
`python scripts/synapse_kickoff.py <arquivo>` lista o que falta perguntar e, quando o minimo esta
completo, mostra o comando que cria o projeto. Ele nao cria nada sozinho.
