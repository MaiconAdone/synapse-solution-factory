"""Eval for the data-driven recommendation: synthetic SQLite sources go through the
real read-only connector and data quality profiler, then the advisor must pick the
simplest universe the data supports for each business problem."""

from __future__ import annotations

import random
import sqlite3
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler
from scripts.synapse_lib.recommendation.advisor import recommend
from scripts.synapse_lib.recommendation.signals import load_policy, report_signals

NOW = datetime(2026, 6, 30, tzinfo=timezone.utc)
TEXTS = [
    "Cliente relata que o boleto foi gerado com valor diferente do contrato e pede revisao do calculo dos juros.",
    "Solicitacao de segunda via do contrato com detalhamento das parcelas pagas e das parcelas em aberto.",
    "Duvida sobre prazo de entrega do pedido e sobre a politica de troca quando o produto chega com defeito.",
    "Pedido de cancelamento da assinatura com estorno proporcional ao periodo nao utilizado no mes corrente.",
]


def _tables(kind: str, rng: random.Random) -> tuple[str, list[str], list[tuple[Any, ...]]]:
    rows: list[tuple[Any, ...]]
    regions, channels = ["sul", "norte", "leste", "oeste"], ["loja", "site", "app"]
    if kind == "vendas":
        rows = [(i, regions[i % 4], channels[i % 3], round(rng.uniform(20, 900), 2), (NOW.date() - timedelta(days=i % 40)).isoformat()) for i in range(1, 501)]
        return "vendas", ["id INTEGER", "regiao TEXT", "canal TEXT", "valor REAL", "data_venda DATE"], rows
    if kind == "clientes":
        rows = []
        for i in range(1, 3001):
            tenure = rng.randint(1, 60)
            churn = 1 if rng.random() < (0.45 if tenure < 12 else 0.1) else 0
            rows.append((i, regions[i % 4], tenure, round(rng.uniform(50, 400), 2), churn, (NOW.date() - timedelta(days=i % 30)).isoformat()))
        return "clientes", ["id INTEGER", "regiao TEXT", "meses_casa INTEGER", "mensalidade REAL", "churn INTEGER", "data_atualizacao DATE"], rows
    if kind == "tickets":
        rows = [(i, channels[i % 3], TEXTS[i % 4] + f" Protocolo interno de atendimento numero {i}.", (NOW.date() - timedelta(days=i % 20)).isoformat()) for i in range(1, 301)]
        return "tickets", ["id INTEGER", "canal TEXT", "descricao TEXT", "data_abertura DATE"], rows
    if kind == "historico":
        start = date(2023, 1, 1)
        rows = [(i, (start + timedelta(days=i)).isoformat(), round(100 + 20 * ((i % 7) / 7) + i * 0.05 + rng.uniform(-5, 5), 2), regions[i % 4]) for i in range(0, 1270)]
        return "historico_vendas", ["id INTEGER", "data_venda DATE", "valor REAL", "regiao TEXT"], rows
    if kind == "transacoes":  # no label: only segmentation or anomaly detection fit
        rows = [(i, channels[i % 3], round(rng.uniform(10, 900), 2), rng.randint(1, 30), (NOW.date() - timedelta(days=i % 25)).isoformat()) for i in range(1, 1501)]
        return "transacoes", ["id INTEGER", "canal TEXT", "valor REAL", "itens INTEGER", "data_transacao DATE"], rows
    if kind == "cesta":  # one row per item of an order: market basket
        products = ["cafe", "leite", "pao", "queijo", "arroz", "feijao"]
        rows = [(1 + i // 3, products[rng.randrange(6)], (NOW.date() - timedelta(days=i % 25)).isoformat()) for i in range(1500)]
        return "itens_pedido", ["pedido_id INTEGER", "produto TEXT", "data_pedido DATE"], rows
    if kind == "sujo":
        rows = [(i, None if i % 3 else regions[i % 4], None if i % 2 else round(rng.uniform(1, 9), 2), None if i % 4 else "x", (NOW.date() - timedelta(days=i % 15)).isoformat()) for i in range(1, 401)]
        return "cadastro", ["id INTEGER", "regiao TEXT", "valor REAL", "obs TEXT", "data_cadastro DATE"], rows
    raise ValueError(kind)


SCENARIOS = [
    {"id": "rec-001", "tables": ["vendas"], "problem": "painel de KPIs de vendas por regiao", "expect": "analytics", "status": "ready"},
    {"id": "rec-002", "tables": ["vendas"], "problem": None, "expect": "analytics", "status": "ready"},
    {"id": "rec-003", "tables": ["clientes"], "problem": "prever churn dos clientes", "expect": "ml", "status": "ready"},
    {"id": "rec-004", "tables": ["vendas"], "problem": "prever churn dos clientes", "expect": "analytics", "status": "insufficient_data"},
    {"id": "rec-005", "tables": ["tickets"], "problem": "chatbot para responder duvidas do atendimento", "expect": "chatbolt", "status": "ready"},
    {"id": "rec-006", "tables": ["clientes", "tickets"], "problem": "prever churn e chatbot de atendimento", "expect": "hybrid", "status": "ready"},
    {"id": "rec-007", "tables": ["historico"], "problem": "previsao de demanda de vendas", "expect": "ml", "status": "ready"},
    {"id": "rec-008", "tables": ["sujo"], "problem": "dashboard do cadastro", "expect": "analytics", "status": "needs_data_work"},
    {"id": "rec-009", "tables": ["clientes"], "problem": "dashboard de clientes", "expect": "analytics", "status": "ready", "opportunity": "ml"},
    {"id": "rec-010", "tables": ["transacoes"], "problem": "detectar anomalias nas transacoes", "expect": "ml", "status": "ready"},
    {"id": "rec-011", "tables": ["transacoes"], "problem": "segmentar clientes por comportamento de compra", "expect": "ml", "status": "ready"},
    {"id": "rec-012", "tables": ["vendas"], "problem": "segmentar clientes por comportamento de compra", "expect": "analytics", "status": "insufficient_data"},
    {"id": "rec-013", "tables": ["cesta"], "problem": "quais produtos sao comprados juntos", "expect": "ml", "status": "ready"},
    {"id": "rec-014", "tables": ["vendas"], "problem": "venda cruzada entre produtos", "expect": "analytics", "status": "insufficient_data"},
]


def run_scenario(case: dict[str, Any], root: Path) -> dict[str, Any]:
    rng = random.Random(11)
    policy = load_policy(root)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "data").mkdir()
        connection = sqlite3.connect(work / "data" / "eval.db")
        names = []
        try:
            for kind in case["tables"]:
                name, columns, rows = _tables(kind, rng)
                names.append(name)
                connection.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
                connection.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' for _ in columns)})", rows)
            connection.commit()
        finally:
            connection.close()
        source = {"id": "eval", "engine": "sqlite", "path": "data/eval.db", "allowed_tables": names}
        connector = ReadOnlyConnector(source, load_access_policy(root), work)
        try:
            report = DataQualityProfiler(connector, root, now=NOW).profile_source()
        finally:
            connector.close()
    result = recommend(report_signals(report, policy), policy, case.get("problem"))
    passed = result["recommended_universe"] == case["expect"] and result["status"] == case["status"]
    if case.get("opportunity"):
        passed = passed and case["opportunity"] in result["opportunities"]
    return {"id": case["id"], "expected": [case["expect"], case["status"]], "found": [result["recommended_universe"], result["status"]],
            "opportunities": result["opportunities"], "passed": passed}
