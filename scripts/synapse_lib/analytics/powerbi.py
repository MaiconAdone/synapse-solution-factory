"""Power BI kit: curated data, model description, DAX measures and expected KPI values.

A .pbix cannot be generated reliably outside Power BI Desktop, so the kit carries
everything needed to build the report and to reconcile it: every DAX measure must
show the value listed in expected_kpis.json.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.kpis import CuratedTable

DAX_AGG = {"sum": "SUM", "avg": "AVERAGE", "min": "MIN", "max": "MAX", "count_distinct": "DISTINCTCOUNT"}
DAX_FORMAT = {"currency_brl": "\"R$\" #,##0.00", "percent": "0.0%", "integer": "#,##0", "number": "#,##0.00"}


def _dax_literal(value: Any, numeric: bool) -> str:
    return str(float(value)) if numeric else '"' + str(value).replace('"', '""') + '"'


def dax_measure(spec: dict[str, Any], table: CuratedTable) -> str:
    name = spec["title"].replace("]", ")")
    measure, ref = spec["measure"], f"'{table.dataset}'"
    agg = measure["agg"]
    weight = measure.get("weight")
    if weight and agg == "count":
        base = f"SUM({ref}[{weight}])"
    elif weight and agg == "avg":
        base = f"DIVIDE(SUM({ref}[{measure['column']}]), SUM({ref}[{weight}]))"
    else:
        base = f"COUNTROWS({ref})" if agg == "count" else f"{DAX_AGG[agg]}({ref}[{measure['column']}])"
    conditions = []
    for flt in spec.get("filters", []):
        column, numeric = f"{ref}[{flt['column']}]", flt["column"] in table.numeric
        if flt["op"] == "in":
            conditions.append(f"{column} IN {{{', '.join(_dax_literal(v, numeric) for v in flt['value'])}}}")
        else:
            conditions.append(f"{column} {flt['op'].replace('!=', '<>')} {_dax_literal(flt['value'], numeric)}")
    body = f"CALCULATE({base}, {', '.join(conditions)})" if conditions else base
    return f"[{name}] = {body}\n    // format: {DAX_FORMAT.get(spec.get('format', 'number'), DAX_FORMAT['number'])}"


def export_kit(target: Path, tables: dict[str, CuratedTable], kpi_specs: list[dict[str, Any]], kpi_results: list[dict[str, Any]], store_root: Path) -> list[str]:
    if target.exists():
        shutil.rmtree(target)
    (target / "data").mkdir(parents=True)
    model: dict[str, list[dict[str, Any]]] = {"tables": [], "relationships": []}
    for name, table in tables.items():
        shutil.copyfile(store_root / "datasets" / "curated" / name / table.manifest["version"] / "data.csv", target / "data" / f"{name}.csv")
        model["tables"].append({
            "name": name, "source": f"data/{name}.csv", "dataset_version": table.manifest["version"],
            "columns": [{"name": column, "dataType": "double" if column in table.numeric else "string"} for column in table.header],
        })
    (target / "model.json").write_text(json.dumps(model, indent=2, ensure_ascii=False), encoding="utf-8")
    measures = [dax_measure(spec, tables[spec["dataset"]]) for spec in kpi_specs]
    (target / "measures.dax").write_text("\n\n".join(measures) + "\n", encoding="utf-8")
    expected = {result["title"]: {"value": result["value"], "dataset": result["dataset"], "version": result["version"]} for result in kpi_results}
    (target / "expected_kpis.json").write_text(json.dumps(expected, indent=2, ensure_ascii=False), encoding="utf-8")
    (target / "README.md").write_text(
        "# Kit Power BI\n\n"
        "1. Power BI Desktop > Obter dados > Texto/CSV: importe cada arquivo de `data/` com o nome da tabela em `model.json`.\n"
        "2. Confira os tipos das colunas conforme `model.json`.\n"
        "3. Crie as medidas de `measures.dax` (Nova medida) e aplique o formato indicado no comentario.\n"
        "4. Reconcilie: cada medida deve mostrar o valor de `expected_kpis.json` (mesma versao do dataset).\n"
        "5. Siga as regras de design de `config/analytics_policy.json` (titulos com a mensagem, barras a partir de zero, uma cor de destaque).\n",
        encoding="utf-8",
    )
    return sorted(str(path.relative_to(target)).replace("\\", "/") for path in target.rglob("*") if path.is_file())
