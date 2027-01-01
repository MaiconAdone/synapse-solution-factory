"""Data discovery and data quality diagnosis over the read-only connectors.

Counts, nulls and distinct values come from SQL aggregates over the whole table
(guarded SELECTs); distribution checks (duplicates, types stored as text,
Tukey outlier fences, freshness, category consistency, PII in free text) use the
capped and masked sample. Nothing is ever written to the database, and reports
carry statistics only - never row values. Thresholds shared with the data
treatment policy come from config/data_treatment_policy.json. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector
from scripts.synapse_lib.connectors.guard import QueryRejected
from scripts.synapse_lib.data_quality.structure import StructureProfiler

NUMERIC_TYPES = ("int", "decimal", "numeric", "float", "real", "double", "money", "number", "serial")
DATE_TYPES = ("date", "time", "timestamp")
NO_DISTINCT_TYPES = ("text", "ntext", "clob", "blob", "image", "xml", "json", "binary", "bytea", "lob")
FRESHNESS_NAMES = re.compile(r"(^data|^dt_|_data$|_date$|_at$|^date|created|updated|atualiz|cadastro|timestamp|emissao|venda)", re.IGNORECASE)
REDACTION_TOKENS = ("<email>", "<cpf>", "<secret>")
BR_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
NO_DATE = re.compile(r"^\s*(0{4}-00-00|00/00/0{4})([ T][0:.]*)?\s*$")  # how old systems and MySQL write "no date"


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "data_quality_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "data_quality_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_treatment_thresholds(root: Path) -> dict[str, Any]:
    path = root / "config" / "data_treatment_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "data_treatment_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))["default_thresholds"]


def plurals(base: str) -> tuple[str, ...]:
    """Table names a <base>_id column may point to: cliente, clientes, vendedores, transacoes, filiais."""
    irregular = {"ao": "oes", "al": "ais", "el": "eis", "il": "is", "m": "ns"}
    return (base, base + "s", base + "es", *(base[:-len(end)] + plural for end, plural in irregular.items() if base.endswith(end)))


def conventional_keys(table: str, columns: list[str]) -> list[str]:
    """Columns named like the key of the table: id, <table>_id, <singular>_id or id_<singular>."""
    base = table.split(".")[-1].lower()
    singular = base[:-1] if base.endswith("s") else base
    return [name for name in columns if name.lower() in {"id", f"{base}_id", f"{singular}_id", f"id_{singular}"}]


@dataclass
class Issue:
    code: str
    table: str
    column: str | None
    severity: str
    dimension: str
    detail: str
    action: str
    metric: float | None = None


@dataclass
class TableReport:
    table: str
    row_count: int
    sample_rows: int
    sample_truncated: bool
    columns: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    score: float = 100.0
    band: str = "good"
    dimension_issues: dict[str, int] = field(default_factory=dict)


def _kind(declared_type: str, values: list[Any]) -> str:
    lowered = (declared_type or "").lower()
    if any(token in lowered for token in DATE_TYPES):
        return "date"
    if any(token in lowered for token in NUMERIC_TYPES):
        return "numeric"
    present = [value for value in values if value is not None]
    if present and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in present):
        return "numeric"
    if present and all(isinstance(value, (datetime, date)) for value in present):
        return "date"
    return "text"


def _parse_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace(",", "."))
    except ValueError:
        return None


def is_no_date(value: Any) -> bool:
    """A zeroed date (0000-00-00, 00/00/0000) means empty, not an invalid date."""
    return isinstance(value, str) and bool(NO_DATE.match(value))


def _parse_date(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    try:
        if BR_DATE.match(text):
            parsed = datetime.strptime(text, "%d/%m/%Y")
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class DataQualityProfiler:
    def __init__(
        self,
        connector: ReadOnlyConnector,
        root: Path,
        policy: dict[str, Any] | None = None,
        treatment: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> None:
        self.connector = connector
        self.root = root
        self.policy = policy or load_policy(root)
        self.treatment = treatment or load_treatment_thresholds(root)
        self.limits = self.policy["thresholds"]
        self.now = now or datetime.now(timezone.utc)
        self.engine = connector.engine
        source = getattr(connector, "source", {}) or {}
        self.optional_columns = {item.lower() for item in source.get("optional_columns", [])}
        self.historical_tables = {item.lower() for item in source.get("historical_tables", [])}
        self._constraints: list[dict[str, Any]] | None = None
        self._structure: StructureProfiler | None = None
        self.pii_scan_exclude = {item.lower() for item in source.get("pii_scan_exclude", [])}

    # --- discovery ----------------------------------------------------------------------
    def constraints(self) -> list[dict[str, Any]]:
        """Keys and foreign keys of the database catalog; empty when the engine has none or the login cannot read them."""
        if self._constraints is None:
            try:
                self._constraints = self.connector.list_constraints() if hasattr(self.connector, "list_constraints") else []
            except Exception:  # noqa: BLE001 - driver errors differ per engine; the profile goes on without the catalog
                self._constraints = []
        return self._constraints

    def discover(self) -> dict[str, Any]:
        tables = []
        for item in self.connector.list_tables():
            name = item["table"] if item["schema"] in {"main", ""} else f"{item['schema']}.{item['table']}"
            if not self._allowed(name):
                name = item["table"]
            columns = self.connector.describe_table(name)
            tables.append({"table": name, "type": item["type"], "row_count": self._row_count(name), "columns": columns})
        return {
            "schema": "synapse-data-catalog.v1",
            "source": self.connector.source["id"],
            "engine": self.connector.source["engine"],
            "discovered_at": self.now.isoformat(),
            "tables": tables,
            "relationships": self.relationships(
                [str(table["table"]) for table in tables],
                {str(table["table"]): list(table["columns"]) for table in tables},  # type: ignore[call-overload]
            ),
        }

    def relationships(self, tables: list[str], columns: dict[str, list[dict[str, Any]]]) -> list[dict[str, str]]:
        declared = [
            {"from": item["from"], "to": item["to"], "origin": "declared"}
            for item in self.connector.source.get("relationships", [])
        ]
        taken = {item["from"] for item in declared}
        declared += [
            {"from": f"{item['table']}.{item['columns'][0]}", "to": f"{item['ref_table']}.{item['ref_columns'][0]}", "origin": "database"}
            for item in self.constraints()
            if item["kind"] == "FK" and len(item["columns"]) == 1 and item["ref_table"] in tables and f"{item['table']}.{item['columns'][0]}" not in taken
        ]
        names = {table.split(".")[-1].lower(): table for table in tables}
        inferred = []
        for table in tables:
            for column in columns.get(table, []):
                name = column["column"]
                if not name.lower().endswith("_id") or name.lower() == "id":
                    continue
                base = name[:-3].lower()
                parent = next((names[candidate] for candidate in plurals(base) if candidate in names), None)
                if not parent or parent == table:
                    continue
                found = {col["column"].lower(): col["column"] for col in columns.get(parent, [])}
                key = found.get("id") or found.get(name.lower())  # clientes.id, or clientes.cliente_id named like the child column
                if key:
                    inferred.append({"from": f"{table}.{name}", "to": f"{parent}.{key}", "origin": "inferred"})
        known = {item["from"] for item in declared}  # what the owner or the database says wins over the name of the column
        return declared + [item for item in inferred if item["from"] not in known]

    def _structural(self, catalog: dict[str, Any]) -> dict[str, Any] | None:
        """Keys, grain and relationships proved by the values; corrects the catalog that the model design reads."""
        if self._structure is None:
            return None
        structure = self._structure.report()
        measured = {(r["from"], r["to"]): r for r in structure["relationships"]}
        kept = [r for r in catalog["relationships"]
                if r["origin"] != "inferred" or measured.get((r["from"], r["to"]), {}).get("confidence") != "rejected"]
        taken = {r["from"] for r in kept}
        kept += [{"from": r["from"], "to": r["to"], "origin": "profiled"} for r in structure["relationships"]
                 if r["origin"] == "name_and_values" and r["confidence"] == "high" and r["from"] not in taken]
        catalog["relationships"] = kept
        return structure

    # --- profiling ----------------------------------------------------------------------
    def profile_source(self, tables: list[str] | None = None) -> dict[str, Any]:
        catalog = self.discover()
        if hasattr(self.connector, "source") and self.policy.get("structure", {}).get("enabled"):
            self._structure = StructureProfiler(self.connector, self.policy, self.constraints())
        selected = [table for table in catalog["tables"] if not tables or table["table"] in tables]
        reports = [self.profile_table(table["table"], table["columns"]) for table in selected]
        by_table = {report.table: report for report in reports}
        structure = self._structural(catalog)
        for relation in catalog["relationships"]:
            child_table = relation["from"].rsplit(".", 1)[0]
            if child_table in by_table:
                issue = self._orphans(relation)
                if issue:
                    by_table[child_table].issues.append(issue)
        for report in reports:
            self._score(report)
        return {
            "schema": "synapse-data-quality-report.v1",
            "source": catalog["source"],
            "engine": catalog["engine"],
            "generated_at": self.now.isoformat(),
            "catalog": catalog,
            "tables": [self._public(report) for report in reports],
            "structure": structure,
            "summary": {
                "tables": len(reports),
                "average_score": round(sum(r.score for r in reports) / len(reports), 1) if reports else None,
                "critical_issues": sum(1 for r in reports for i in r.issues if i.severity == "critical"),
                "high_issues": sum(1 for r in reports for i in r.issues if i.severity == "high"),
                "tables_needing_attention": sorted(r.table for r in reports if r.band != "good"),
            },
        }

    def profile_table(self, table: str, columns: list[dict[str, Any]] | None = None) -> TableReport:
        columns = columns or self.connector.describe_table(table)
        quoted = self.engine.quote_table(table)
        row_count = self._row_count(table)
        aggregates = self._aggregates(quoted, columns)
        cap = int(getattr(self.connector, "limits", {}).get("max_rows", 0) or 0)
        randomize = bool(self.policy.get("sampling", {}).get("random_when_truncated")) and cap and row_count > cap
        # 1.5x the cap so the random filter still fills the sample; the connector truncates at the cap
        sql = self.engine.sample_query(quoted, 150.0 * cap / row_count) if randomize else f"SELECT * FROM {quoted}"
        sample = self.connector.run_query(sql) if row_count else None
        rows = sample.rows if sample else []
        index = {name: position for position, name in enumerate(sample.columns)} if sample else {}
        report = TableReport(table, row_count, len(rows), bool(sample and sample.truncated))
        report.columns["__sample__"] = {"method": "random" if randomize else "full" if not (sample and sample.truncated) else "first_rows", "rows": len(rows)}
        if row_count == 0:
            report.issues.append(self._issue("table_empty", table, None, "table has no rows"))
        keys = self._keys(table, columns)
        sample_dupes = len(rows) - len({hashlib.sha256(json.dumps(row, default=str).encode()).hexdigest() for row in rows})
        if rows and sample_dupes / len(rows) > self.limits["duplicate_row_rate_warning"]:
            report.issues.append(self._issue("duplicate_rows", table, None, f"{sample_dupes} duplicated rows in a sample of {len(rows)}", sample_dupes / len(rows)))
        for position, column in enumerate(columns):
            name = column["column"]
            values = [row[index[name]] for row in rows] if name in index else []
            stats = self._column(table, column, position, aggregates, row_count, values, keys, report)
            report.columns[name] = stats
        if self._structure is not None and row_count:
            info = self._structure.add_table(table, columns, {k: v for k, v in report.columns.items()}, row_count, rows, index,
                                             conventional_keys(table, [c["column"] for c in columns]))
            for key in info["near_keys"]:
                if key["origin"] == "declared" and len(key["columns"]) > 1:
                    report.issues.append(self._issue("key_duplicated", table, None, f"{key['repeated']} rows repeat the key {' + '.join(key['columns'])}"))
        self._freshness(table, report, {c["column"]: [row[index[c["column"]]] for row in rows] for c in columns if c["column"] in index}, columns)
        return report

    # --- per column -------------------------------------------------------------------
    def _column(self, table, column, position, aggregates, row_count, values, keys, report) -> dict[str, Any]:
        name = column["column"]
        non_null = aggregates.get(f"nn_{position}")
        distinct = aggregates.get(f"d_{position}")
        null_rate = (1 - non_null / row_count) if row_count and non_null is not None else None
        kind = _kind(column.get("type", ""), values)
        stats: dict[str, Any] = {"type": column.get("type", ""), "kind": kind, "null_rate": None if null_rate is None else round(null_rate, 4), "distinct": distinct, "sensitive": column.get("sensitive", False)}
        if column.get("sensitive"):
            report.issues.append(self._issue("sensitive_column", table, name, "column name indicates personal or sensitive data"))
        if null_rate is not None and row_count:
            if non_null == 0:
                report.issues.append(self._issue("column_all_null", table, name, "every value is null", 1.0))
            elif null_rate >= self.limits["null_rate_high"]:
                optional = name.lower() in self.optional_columns or f"{table}.{name}".lower() in self.optional_columns
                code = "null_rate_optional" if optional else "null_rate_high"
                report.issues.append(self._issue(code, table, name, f"null rate {null_rate:.1%}", null_rate))
            elif null_rate > self.limits["null_rate_warning"]:
                report.issues.append(self._issue("null_rate_warning", table, name, f"null rate {null_rate:.1%}", null_rate))
        if name in keys:
            if non_null is not None and non_null < row_count:
                report.issues.append(self._issue("key_null", table, name, f"{row_count - non_null} rows without key"))
            # each column of a composite key repeats by design; the whole key is checked by the structure profile
            composite = len(keys) > 1 and bool(self._declared_key(table))
            if not composite and distinct is not None and non_null and distinct < non_null:
                report.issues.append(self._issue("key_duplicated", table, name, f"{non_null - distinct} duplicated key values"))
        if column.get("sensitive"):
            return stats
        present = [value for value in values if value is not None]
        if not present:
            return stats
        counts: dict[str, int] = {}
        for value in present:
            counts[str(value)] = counts.get(str(value), 0) + 1
        top_share = max(counts.values()) / len(present)
        # signals for the data-driven recommendation (config/solution_recommendation_policy.json)
        stats["sample_distinct"] = len(counts)
        stats["top_share"] = round(top_share, 4)
        if len(present) >= 10 and top_share >= self.treatment["quasi_constant_ratio"] and name not in keys:
            report.issues.append(self._issue("constant_column", table, name, f"top value covers {top_share:.1%} of the sample", top_share))
        if kind == "text":
            stats["avg_length"] = round(sum(len(str(value)) for value in present) / len(present), 1)
            self._text_checks(table, name, present, counts, report, stats)
        if kind == "date" or stats.get("parsed_as") == "date":
            dates = [d for d in (_parse_date(value) for value in present) if d is not None]
            if dates:
                stats["date_min"], stats["date_max"] = min(dates).date().isoformat(), max(dates).date().isoformat()
        if kind == "numeric" or stats.get("parsed_as") == "numeric":
            numbers = [n for n in (_parse_number(v) for v in present) if n is not None]
            identifier = name in keys or name.lower() == "id" or name.lower().endswith("_id") or name.lower().startswith("id_")
            if not identifier:
                self._outliers(table, name, numbers, report, stats)
        return stats

    def _text_checks(self, table, name, present, counts, report, stats) -> None:
        texts = [str(value) for value in present]
        excluded = name.lower() in self.pii_scan_exclude or f"{table}.{name}".lower() in self.pii_scan_exclude
        if any(token in text for text in texts for token in REDACTION_TOKENS):
            if excluded:  # confirmed false positive (e.g. an 11-digit order number); values stay masked
                stats["pii_scan_excluded"] = True
                return
            report.issues.append(self._issue("pii_in_free_text", table, name, "free text contains e-mail/CPF/secrets (masked in this report)"))
            return
        numeric_rate = sum(_parse_number(text) is not None for text in texts) / len(texts)
        dated = [text for text in texts if not is_no_date(text)]
        date_rate = sum(_parse_date(text) is not None for text in dated) / len(dated) if dated else 0.0
        if numeric_rate >= self.limits["numeric_text_parse_rate"]:
            stats["parsed_as"] = "numeric"
            report.issues.append(self._issue("numeric_stored_as_text", table, name, f"{numeric_rate:.0%} of the values are numbers stored as text", numeric_rate))
        elif date_rate >= self.limits["date_text_parse_rate"]:
            stats["parsed_as"] = "date"
            report.issues.append(self._issue("date_stored_as_text", table, name, f"{date_rate:.0%} of the values are dates stored as text", date_rate))
        elif len(counts) <= max(2, len(texts) * 0.5):
            normalized = {re.sub(r"\s+", " ", text.strip().lower()) for text in counts}
            if len(normalized) < len(counts):
                report.issues.append(self._issue("inconsistent_categories", table, name, f"{len(counts) - len(normalized)} categories differ only by case/whitespace"))

    def _outliers(self, table, name, numbers, report, stats) -> None:
        if len(numbers) < 20:
            return
        q1, _, q3 = statistics.quantiles(numbers, n=4, method="inclusive")
        iqr = q3 - q1
        stats.update({"min": min(numbers), "max": max(numbers), "q1": q1, "q3": q3})
        if iqr == 0:
            return
        k, far = float(self.treatment["iqr_multiplier"]), float(self.limits["far_out_multiplier"])
        outside = [n for n in numbers if n < q1 - k * iqr or n > q3 + k * iqr]
        far_out = [n for n in numbers if n < q1 - far * iqr or n > q3 + far * iqr]
        rate = len(outside) / len(numbers)
        stats["outlier_rate"] = round(rate, 4)
        if far_out:
            report.issues.append(self._issue("far_out_values", table, name, f"{len(far_out)} values beyond the Tukey far-out fence ({far} x IQR)", len(far_out) / len(numbers)))
        elif rate > self.limits["outlier_rate_warning"]:
            report.issues.append(self._issue("outliers", table, name, f"{rate:.1%} outside the Tukey fences ({k} x IQR)", rate))

    def _freshness(self, table, report, values_by_column, columns) -> None:
        latest: datetime | None = None
        future = 0
        for column in columns:
            name = column["column"]
            if column.get("sensitive") or not FRESHNESS_NAMES.search(name):
                continue
            kind = report.columns.get(name, {}).get("kind")
            if kind != "date" and report.columns.get(name, {}).get("parsed_as") != "date":
                continue
            dates = [d for d in (_parse_date(v) for v in values_by_column.get(name, []) if v is not None) if d is not None]
            if not dates:
                continue
            latest = max([latest, max(dates)] if latest else [max(dates)])
            future += sum(1 for d in dates if d > self.now + timedelta(days=1))
        if latest is None:
            return
        age = (self.now - latest).days
        report.columns.setdefault("__freshness__", {})["latest_age_days"] = age
        if table.lower() in self.historical_tables:
            report.columns["__freshness__"]["historical"] = True
        elif age > self.limits["freshness_max_age_days"]:
            report.issues.append(self._issue("stale_data", table, None, f"most recent date is {age} days old", float(age)))
        if future:
            report.issues.append(self._issue("future_dates", table, None, f"{future} dates in the future", float(future)))

    # --- SQL helpers ------------------------------------------------------------------
    def _row_count(self, table: str) -> int:
        result = self.connector.run_query(f"SELECT COUNT(*) AS n FROM {self.engine.quote_table(table)}")
        return int(result.rows[0][0]) if result.rows else 0

    def _aggregates(self, quoted: str, columns: list[dict[str, Any]]) -> dict[str, int]:
        if not columns:
            return {}
        return self._measure_columns(quoted, list(enumerate(columns)))

    def _measure_columns(self, quoted: str, columns: list[tuple[int, dict[str, Any]]]) -> dict[str, int]:
        """Counts of the columns in one query; a query too heavy for the time limit is split in two, down to one column."""
        parts = []
        for position, column in columns:
            name = self.engine.quote(column["column"])
            parts.append(f"COUNT({name}) AS nn_{position}")
            if not any(token in column.get("type", "").lower() for token in NO_DISTINCT_TYPES):
                parts.append(f"COUNT(DISTINCT {name}) AS d_{position}")
        try:
            result = self.connector.run_query(f"SELECT {', '.join(parts)} FROM {quoted}")
        except QueryRejected:
            return {}  # e.g. a column named like a SQL keyword; distribution checks still run on the sample
        except Exception:  # noqa: BLE001 - driver errors differ per engine (timeout on a big table)
            self._reconnect()
            if len(columns) == 1:
                return {}  # this column is described by the sample only
            half = len(columns) // 2
            return {**self._measure_columns(quoted, columns[:half]), **self._measure_columns(quoted, columns[half:])}
        return {column.lower(): int(value) for column, value in zip(result.columns, result.rows[0])} if result.rows else {}

    def _reconnect(self) -> None:
        """A timeout can leave the connection unusable; the next query opens another one."""
        try:
            self.connector.close()
        except Exception:  # noqa: BLE001 - the connection is already broken
            self.connector._connection = None

    def _declared_key(self, table: str) -> list[str]:
        """Key said by the owner (primary_keys) or by the primary key of the database."""
        source = getattr(self.connector, "source", {}) or {}
        database: list[str] = next((c["columns"] for c in self.constraints() if c["kind"] == "PK" and c["table"] == table), [])
        return list(source.get("primary_keys", {}).get(table) or database)

    def _keys(self, table: str, columns: list[dict[str, Any]]) -> set[str]:
        declared = self._declared_key(table)
        if declared:
            return set(declared)
        return set(conventional_keys(table, [c["column"] for c in columns]))

    def _orphans(self, relation: dict[str, str]) -> Issue | None:
        child, fk = relation["from"].rsplit(".", 1)
        parent, pk = relation["to"].rsplit(".", 1)
        if not (self._allowed(child) and self._allowed(parent)):
            return None
        quote = self.engine.quote
        sql = (
            f"SELECT COUNT(*) AS orphans FROM {self.engine.quote_table(child)} c "
            f"LEFT JOIN {self.engine.quote_table(parent)} p ON c.{quote(fk)} = p.{quote(pk)} "
            f"WHERE c.{quote(fk)} IS NOT NULL AND p.{quote(pk)} IS NULL"
        )
        try:
            orphans = int(self.connector.run_query(sql).rows[0][0])
        except QueryRejected:
            raise
        except Exception:  # noqa: BLE001 - too heavy for the time limit; the structure profile says what it could not check
            self._reconnect()
            return None
        if orphans > self.limits["orphan_rate_warning"]:
            return self._issue("orphan_foreign_keys", child, fk, f"{orphans} rows point to missing {parent}.{pk} ({relation['origin']})", float(orphans))
        return None

    def _allowed(self, table: str) -> bool:
        from scripts.synapse_lib.connectors.guard import table_allowed  # noqa: PLC0415

        return table_allowed(table, self.connector.allowed)

    # --- scoring ------------------------------------------------------------------------
    def _issue(self, code: str, table: str, column: str | None, detail: str, metric: float | None = None) -> Issue:
        check = self.policy["checks"][code]
        return Issue(code, table, column, check["severity"], check["dimension"], detail, check["action"], None if metric is None else round(metric, 4))

    def _score(self, report: TableReport) -> None:
        penalties = self.policy["severity_penalty"]
        scoring = self.policy.get("scoring", {})
        scale = float(scoring.get("scale", 100))
        markers = set(scoring.get("markers", []))
        full_severities = set(scoring.get("full_weight_severities", ["critical", "high"]))
        columns = max(1, sum(1 for name in report.columns if not name.startswith("__")))
        full = dense = 0.0
        for issue in report.issues:
            if issue.code in markers:
                continue  # markers (sensitive, optional) describe the column; they are not defects
            if issue.column is None or issue.severity in full_severities:
                full += penalties[issue.severity]
            else:
                dense += penalties[issue.severity]
        total = full + dense / columns * float(scoring.get("density_weight", 10))
        report.score = round(100.0 * scale / (scale + total), 1)
        bands = self.policy["score_bands"]
        report.band = "good" if report.score >= bands["good"] else "attention" if report.score >= bands["attention"] else "critical"
        counts: dict[str, int] = {}
        for issue in report.issues:
            counts[issue.dimension] = counts.get(issue.dimension, 0) + 1
        report.dimension_issues = counts

    @staticmethod
    def _public(report: TableReport) -> dict[str, Any]:
        data = asdict(report)
        data["issues"] = sorted(data["issues"], key=lambda item: ["critical", "high", "medium", "low"].index(item["severity"]))
        return data
