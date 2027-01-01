"""Invented data of the demonstration: same seed and same day, same numbers.

Deliberate problems, so the quality checks have something to show: repeated orders, orders
whose customer is not registered, repeated customers and legacy column names.
"""

from __future__ import annotations

import calendar
import math
import random
from datetime import date, timedelta
from typing import Any

CITIES = [("Curitiba", "PR"), ("Londrina", "PR"), ("Joinville", "SC"), ("Blumenau", "SC"), ("Caxias do Sul", "RS"), ("Porto Alegre", "RS"),
          ("Campinas", "SP"), ("Santos", "SP")]
CATEGORIES = ["Bebidas", "Limpeza", "Mercearia"]
CHANNELS = (["Loja", "Site", "Televendas"], [5, 3, 2])

TABLES: dict[str, list[tuple[str, str]]] = {
    "CLIENTES": [("COD_CLIENTE", "INT NOT NULL"), ("RAZAO_SOCIAL", "VARCHAR(80)"), ("EMAIL", "VARCHAR(80)"), ("CIDADE", "VARCHAR(40)"),
                 ("UF", "CHAR(2)"), ("SEGMENTO", "VARCHAR(20)")],
    "VENDEDORES": [("ID", "INT PRIMARY KEY"), ("NOME", "VARCHAR(60)"), ("REGIAO", "VARCHAR(20)")],
    "PRODUTOS": [("COD_PRODUTO", "VARCHAR(10) NOT NULL"), ("DESCRICAO", "VARCHAR(60)"), ("CATEGORIA", "VARCHAR(20)")],
    "PEDIDOS": [("NUMERO", "INT"), ("CLIENTE_ID", "INT"), ("RESPONSAVEL", "INT"), ("DATA_PEDIDO", "DATE"), ("CANAL", "VARCHAR(15)"),
                ("VALOR_TOTAL", "DECIMAL(12,2)")],
    "PEDIDO_ITENS": [("PEDIDO_ID", "INT"), ("ITEM", "INT"), ("COD_PRODUTO", "VARCHAR(10)"), ("QUANTIDADE", "INT"), ("VALOR", "DECIMAL(12,2)")],
}


def first_month(today: date, months: int) -> date:
    index = today.year * 12 + today.month - 1 - (months - 1)
    return date(index // 12, index % 12 + 1, 1)


def generate(today: date, options: dict[str, Any]) -> dict[str, list[tuple[Any, ...]]]:
    """Rows of each table, with orders up to the day before `today`."""
    rng = random.Random(options["seed"])
    customers, products = int(options["customers"]), int(options["products"])
    until = today - timedelta(days=1)
    clients = [(1000 + i, f"Mercado {i + 1:03d}", f"compras{i + 1:03d}@exemplo.com.br", *CITIES[(i * 7) % len(CITIES)],
                rng.choice(["Varejo", "Atacado", "Governo"])) for i in range(customers)]
    big, regular = customers // 5, customers * 3 // 5  # the others stopped buying
    weight = {code: 9.0 if i < big else 3.0 if i < regular else 1.5 for i, (code, *_rest) in enumerate(clients)}
    stopped = {code: today - timedelta(days=rng.randint(520, 600)) for i, (code, *_rest) in enumerate(clients) if i >= regular}
    price = {n: round(rng.uniform(18, 95), 2) for n in range(1, products + 1)}

    orders: list[tuple[Any, ...]] = []
    items: list[tuple[Any, ...]] = []
    number = 50000
    start = first_month(today, int(options["months"]))
    for index in range(int(options["months"])):
        month = start.month - 1 + index
        year, month = start.year + month // 12, month % 12 + 1
        season = 1 + 0.35 * math.cos(2 * math.pi * (month - 12) / 12)  # peak at the end of the year
        for _ in range(round(60 * 1.01**index * season * rng.gauss(1, 0.04))):
            day = date(year, month, rng.randint(1, calendar.monthrange(year, month)[1]))
            active = [code for code in weight if code not in stopped or day <= stopped[code]]
            client = rng.choices(active, [weight[code] for code in active])[0]
            number += 1
            total = 0.0
            lines = []
            for position, product in enumerate(rng.sample(range(1, products + 1), rng.randint(2, 5)), 1):
                quantity = rng.randint(8, 20) + {9.0: 12, 1.5: -5}.get(weight[client], 0)
                value = round(quantity * price[product], 2)
                total += value
                lines.append((number, position, f"P{product:03d}", quantity, value))
            channel = rng.choices(*CHANNELS)[0]
            if day <= until:
                orders.append((number, client, rng.randint(1, int(options["sellers"])), day, channel, round(total, 2)))
                items.extend(lines)
    for position in range(int(options["orders_without_customer"])):
        row = orders[-10 - position * 7]
        orders[-10 - position * 7] = (row[0], 9000 + position, *row[2:])
    return {
        "CLIENTES": clients + clients[: int(options["repeated_customers"])],
        "VENDEDORES": [(i, f"Vendedor {i:02d}", ["Sul", "Sudeste", "Litoral"][i % 3]) for i in range(1, int(options["sellers"]) + 1)],
        "PRODUTOS": [(f"P{i:03d}", f"Produto {i:02d}", CATEGORIES[i % 3]) for i in range(1, products + 1)],
        "PEDIDOS": orders + orders[: int(options["repeated_orders"])],
        "PEDIDO_ITENS": items,
    }


def totals(data: dict[str, list[tuple[Any, ...]]]) -> dict[str, Any]:
    """What the source says, to check the numbers of the dashboard and of the chatbot."""
    head = {row[0]: row for row in data["PEDIDOS"]}
    by_month: dict[str, float] = {}
    by_channel: dict[str, float] = {}
    by_category: dict[str, float] = {}
    category = {row[0]: row[2] for row in data["PRODUTOS"]}
    for order, _item, product, _quantity, value in data["PEDIDO_ITENS"]:
        month, channel = head[order][3].strftime("%Y-%m"), head[order][4]
        by_month[month] = by_month.get(month, 0.0) + value
        by_channel[channel] = by_channel.get(channel, 0.0) + value
        by_category[category[product]] = by_category.get(category[product], 0.0) + value
    return {"orders": len(head), "total": round(sum(by_month.values()), 2),
            "by_month": {k: round(v, 2) for k, v in sorted(by_month.items())},
            "by_channel": {k: round(v, 2) for k, v in sorted(by_channel.items(), key=lambda pair: -pair[1])},
            "by_category": {k: round(v, 2) for k, v in sorted(by_category.items(), key=lambda pair: -pair[1])}}
