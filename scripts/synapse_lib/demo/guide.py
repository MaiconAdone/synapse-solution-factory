"""Texts of the demonstration: chart titles with the message, checks against the source and the presentation script."""

from __future__ import annotations

from datetime import date
from typing import Any

MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _month(today: date, back: int) -> tuple[str, str]:
    index = today.year * 12 + today.month - 1 - back
    return f"{index // 12}-{index % 12 + 1:02d}", MONTHS[index % 12]


def months(today: date) -> dict[str, str]:
    """The last complete month and the one before it."""
    return {"mes": _month(today, 1)[1], "mes_anterior": _month(today, 2)[1]}


def brl(value: float) -> str:
    return "R$ " + f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def chart_title(chart: dict[str, Any], truth: dict[str, Any], today: date) -> str:
    plain = str(chart["title"]).split(" (revise")[0]
    if chart.get("forecast"):
        return plain
    if chart.get("source") == "ml_segments":
        measure = str(chart["y"].get("column") or "")
        return {"": "Quantos clientes há em cada grupo", "total_comprado": "Quanto cada cliente comprou, em média, por grupo",
                "pedidos": "Quantos pedidos cada cliente fez, em média, por grupo"}.get(measure, plain)
    if chart.get("x_grain") == "month":
        last, name = _month(today, 1)
        before = truth["by_month"].get(_month(today, 13)[0])
        if not before:
            return plain
        change = truth["by_month"][last] / before - 1
        return f"{plain}: {name} ficou {abs(change):.0%} {'acima' if change >= 0 else 'abaixo'} do mesmo mês do ano anterior"
    shares = {"canal": truth["by_channel"], "categoria": truth["by_category"]}.get(str(chart.get("x")))
    if not shares:
        return plain
    top = max(shares, key=lambda key: shares[key])
    return f"{plain}: {top} responde por {shares[top] / sum(shares.values()):.0%}"


def checks(validation: dict[str, Any], truth: dict[str, Any], talks: list[dict[str, str]], today: date) -> dict[str, bool]:
    """Numbers shown to the audience against the generated data, not against the pipeline itself."""
    values = [float(k["value"]) for k in validation["kpis"] if k.get("value") is not None]
    said = {(t["who"], i): t for i, t in enumerate(talks)}
    manager = [t for (who, _), t in said.items() if who == "gestao"]
    team = [t for (who, _), t in said.items() if who == "equipe"]
    channels = manager[3]["answer"]
    return {
        "total_matches_source": any(abs(v - truth["total"]) < 0.01 for v in values),
        "orders_match_source": any(abs(v - truth["orders"]) < 0.01 for v in values),
        "last_month_in_chatbot": brl(truth["by_month"][_month(today, 1)[0]]) in manager[0]["answer"],
        "previous_month_in_chatbot": brl(truth["by_month"][_month(today, 2)[0]]) in manager[1]["answer"],
        "channels_in_chatbot": all(brl(v) in channels for v in truth["by_channel"].values()),
        "forecast_in_chatbot": manager[4]["route"] == "number",
        "documents_answered_with_source": team[0]["route"] == team[1]["route"] == "answer",
        "numbers_refused_without_permission": "R$" not in team[2]["answer"],
        "off_topic_refused": team[3]["route"] not in ("answer", "number"),
    }


def script(policy: dict[str, Any], truth: dict[str, Any], talks: list[dict[str, str]], spec: dict[str, Any], today: date) -> str:
    def talk(who: str) -> list[str]:
        lines: list[str] = []
        for turn in (t for t in talks if t["who"] == who):
            lines += [f"> **Pergunta:** {turn['question']}", ">"]
            lines += [f"> {line}" if line.strip() else ">" for line in f"**Resposta:** {turn['answer']}".splitlines()] + [""]
        return lines

    data = policy["data"]
    names = policy["owner_answers"]["segments"]["names"]
    return "\n".join([
        f"# Roteiro da demonstração: {policy['project']['company']}", "",
        f"Gerado em {today:%d/%m/%Y}. Empresa e dados inventados. Duração: 15 minutos.", "",
        "## Antes de começar", "",
        "- Abra `artifacts/analytics/dashboard.html` no navegador.",
        "- Deixe um terminal aberto na pasta deste projeto.",
        "- Diga logo no início que a empresa e os números são fictícios.", "",
        "## 1. O problema (2 min)", "",
        f"{policy['briefing']['problem']}.", "",
        "**Pergunte:** quem na sua empresa responde hoje quanto vocês venderam no mês passado, e em quanto tempo?", "",
        "## 2. Do banco aos dados confiáveis (3 min)", "",
        f"O Synapse leu o banco sem alterar nada na origem e encontrou {data['repeated_orders']} pedidos repetidos, "
        f"{data['repeated_customers']} clientes repetidos e {data['orders_without_customer']} pedidos sem cliente cadastrado.",
        "Ele organiza os dados e só libera os números quando os totais batem com a origem.", "",
        f"**Mostre:** o total do painel é {brl(truth['total'])} em {truth['orders']:,} pedidos, igual à origem.".replace(f"{truth['orders']:,}", f"{truth['orders']:,}".replace(",", ".")), "",
        "## 3. O painel (3 min)", "",
        "Abra o painel e leia os títulos: cada gráfico já diz a mensagem principal. Os indicadores só entram depois que o dono aprova a definição.",
        "O mesmo conteúdo sai em um kit para o Power BI, em `artifacts/analytics/powerbi`.", "",
        "## 4. O que vem pela frente (3 min)", "",
        f"A previsão cobre os próximos {spec.get('horizon')} meses e só foi aceita porque errou menos que repetir o passado.",
        "Os clientes foram separados por comportamento, e cada grupo tem uma ação:", "",
        *[f"- {name}" for name in names.values()], "",
        "## 5. O chatbot (3 min)", "",
        "**Como gestão** (`python scripts/synapse_chatbot.py chat --principal gestao`):", "", *talk("gestao"),
        "**Como equipe, sem acesso aos números** (`python scripts/synapse_chatbot.py chat`):", "", *talk("equipe"),
        "## 6. Fechamento (1 min)", "",
        "- Nada vai para produção sem a aprovação de uma pessoa.",
        "- A empresa pode contratar todos os módulos ou só parte.",
        "- **Próximo passo:** marcar a conversa do questionário de início de projeto.", "",
        "## O que não prometer", "",
        "- A previsão é uma estimativa com faixa de erro, não uma garantia.",
        "- O chatbot responde com o que está nos documentos. Se a pergunta usar palavras muito diferentes das do texto, ele pede esclarecimento.",
        "- Em um projeto real, o prazo depende da qualidade dos dados e da disponibilidade de quem aprova.", "",
    ])
